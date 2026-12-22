/**
 * Receptionist live-call UI over the real voice pipeline (LiveKit + Deepgram + ElevenLabs; scripted LLM in --e2e).
 * Requires: backend `devstack --e2e --voice`. Skipped unless E2E_VOICE=1.
 */
import { expect, test, type Page } from "@playwright/test";
import { API, ACCOUNTS, apiToken, loginAs, sql } from "./helpers";
import { callerBrowser, callerWav, endCallQuietly, placeCall } from "./voice";

test.skip(process.env.E2E_VOICE !== "1", "set E2E_VOICE=1 with the voice worker running");
test.setTimeout(240_000);

const HANDOFF_UTTERANCE = "Hi, my name is John Smith. Can I please talk to a human receptionist? I speak English.";

async function waitForOffer(pages: Page[], timeout = 90_000): Promise<Page> {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    for (const p of pages) {
      if (await p.getByRole("alertdialog", { name: "Incoming call" }).isVisible()) return p;
    }
    await pages[0].waitForTimeout(250);
  }
  throw new Error("no receptionist received an offer");
}

test("receptionist accepts, sees the AI context, talks live, books with prefilled details and ends the call", async ({
  page: anna,
  baseURL,
}) => {
  await loginAs(anna, "receptionist", ACCOUNTS.anna);
  await expect(anna.getByTestId("connection-indicator")).toHaveText("Online");

  const browser = await callerBrowser(callerWav("handoff-en", HANDOFF_UTTERANCE));
  const caller = await (await browser.newContext({ permissions: ["microphone"] })).newPage();
  let callId: string | undefined;
  try {
    ({ callId } = await placeCall(caller, baseURL!, "+494066969102"));

    // AC-12.1 — the ring overlay with business, language, concern, countdown and green/red buttons
    const overlay = anna.getByRole("alertdialog", { name: "Incoming call" });
    await expect(overlay).toBeVisible({ timeout: 90_000 });
    await expect(overlay.getByTestId("incoming-business")).toHaveText("Müller Haustechnik GmbH");
    await expect(overlay.getByTestId("incoming-language")).toContainText("English");
    await expect(overlay.getByTestId("incoming-concern")).toContainText(/human/i);
    await expect(overlay.getByTestId("incoming-countdown")).toContainText("Offer expires in");
    await expect(overlay.getByRole("button", { name: "Decline call" })).toBeVisible();
    await overlay.getByRole("button", { name: "Accept call" }).click();

    // AC-12.2 — the caller's business workspace with transcript, concern, details, slots and search
    await expect(anna).toHaveURL(new RegExp(`/receptionist/businesses/.+\\?call=${callId}$`));
    const transcript = anna.getByTestId("call-transcript");
    await expect(transcript).toContainText("Hello, thank you for calling Müller Haustechnik GmbH");
    await expect(transcript).toContainText(/human/i);
    await expect(anna.getByTestId("call-concern")).toContainText(/human/i);
    await expect(anna.getByTestId("caller-name")).toHaveText("John Smith", { timeout: 15_000 });
    await expect(anna.getByTestId("caller-preferred-language")).toHaveText("English");
    await expect(anna.getByRole("region", { name: "Appointment slots" })).toBeVisible();
    await expect(anna.getByRole("region", { name: "Knowledge search" })).toBeVisible();

    // AC-12.3 — live only after the AI stopped; the caller hears the receptionist, the agent left
    await expect(anna.getByTestId("live-call-status")).toHaveText("Live with caller", { timeout: 45_000 });
    await expect(caller.getByTestId("call-status")).toHaveText("Speaking with Anna Schmidt", { timeout: 30_000 });
    await expect(caller.getByTestId("participants")).not.toContainText("AI assistant");

    // AC-12.7 — a reload restores the live call panel
    await anna.reload();
    await expect(anna.getByTestId("live-call-status")).toHaveText("Live with caller", { timeout: 30_000 });

    // AC-12.4 — booking prefilled with what the AI collected, linked to the call
    const slots = anna.getByRole("region", { name: "Appointment slots" });
    await slots.getByRole("button", { name: "Book", exact: true }).first().click();
    const modal = anna.getByRole("dialog");
    await expect(modal.getByLabel("Customer name")).toHaveValue("John Smith");
    await expect(modal.getByLabel("Phone")).toHaveValue("+494066969102");
    await modal.getByLabel("Email").fill("john.smith@example.com");
    await modal.getByRole("button", { name: "Confirm booking" }).click();
    await expect(modal).toHaveCount(0);
    expect(sql(`SELECT count(*) FROM bookings WHERE call_id = '${callId}' AND status = 'booked'`)).toBe("1");

    // AC-12.6 — ending updates both sides and frees the receptionist
    await anna.getByRole("button", { name: "End call" }).click();
    await anna.getByRole("dialog").getByRole("button", { name: "End call" }).click();
    await expect(anna.getByTestId("call-ended-banner")).toHaveText("You ended the call.");
    await expect(caller.getByRole("heading", { name: "Call ended" })).toBeVisible({ timeout: 20_000 });
    expect(sql(`SELECT status FROM calls WHERE id = '${callId}'`)).toBe("ended");
  } finally {
    await endCallQuietly(API, await apiToken("receptionist", ACCOUNTS.anna), callId);
    await browser.close();
  }
});

test("declining passes the call to the next eligible receptionist", async ({ browser, baseURL }) => {
  const annaCtx = await browser.newContext();
  const raviCtx = await browser.newContext();
  const anna = await annaCtx.newPage();
  const ravi = await raviCtx.newPage();
  await loginAs(anna, "receptionist", ACCOUNTS.anna);
  await loginAs(ravi, "receptionist", ACCOUNTS.ravi);
  await expect(anna.getByTestId("connection-indicator")).toHaveText("Online");
  await expect(ravi.getByTestId("connection-indicator")).toHaveText("Online");

  const callerBrowserInstance = await callerBrowser(callerWav("handoff-en", HANDOFF_UTTERANCE));
  const caller = await (await callerBrowserInstance.newContext({ permissions: ["microphone"] })).newPage();
  let callId: string | undefined;
  try {
    ({ callId } = await placeCall(caller, baseURL!, "+494066969102"));
    const first = await waitForOffer([anna, ravi]);
    const second = first === anna ? ravi : anna;
    await first.getByRole("button", { name: "Decline call" }).click();
    await expect(first.getByRole("alertdialog", { name: "Incoming call" })).toHaveCount(0);

    const overlay = second.getByRole("alertdialog", { name: "Incoming call" });
    await expect(overlay).toBeVisible({ timeout: 30_000 });
    await overlay.getByRole("button", { name: "Accept call" }).click();
    await expect(second.getByTestId("live-call-status")).toHaveText("Live with caller", { timeout: 45_000 });
    const expectedName = second === anna ? "Anna Schmidt" : "Ravi Kumar";
    await expect(caller.getByTestId("call-status")).toHaveText(`Speaking with ${expectedName}`, { timeout: 30_000 });

    await second.getByRole("button", { name: "End call" }).click();
    await second.getByRole("dialog").getByRole("button", { name: "End call" }).click();
    await expect(second.getByTestId("call-ended-banner")).toBeVisible();
  } finally {
    for (const account of [ACCOUNTS.anna, ACCOUNTS.ravi]) {
      await endCallQuietly(API, await apiToken("receptionist", account), callId);
    }
    await callerBrowserInstance.close();
    await annaCtx.close();
    await raviCtx.close();
  }
});
