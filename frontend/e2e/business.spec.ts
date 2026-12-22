import { expect, test } from "@playwright/test";
import { API, ACCOUNTS, apiToken, createFreeSlot, futureDate, loginAs, sql } from "./helpers";

async function addSlot(page: import("@playwright/test").Page, date: string, start: string, end: string) {
  const form = page.getByRole("form", { name: "New slot" });
  await form.getByLabel("Date").fill(date);
  await form.getByLabel("Start").fill(start);
  await form.getByLabel("End").fill(end);
  await form.getByRole("button", { name: "Add slot" }).click();
}

test("owner creates slots grouped by date and deletes one with confirmation", async ({ page }) => {
  const offset = 60 + Math.floor(Math.random() * 200);
  const d1 = futureDate(offset);
  const d2 = futureDate(offset + 1);
  await loginAs(page, "business");
  await expect(page.getByRole("heading", { name: "Appointment slots" })).toBeVisible();

  await addSlot(page, d1, "07:00", "07:30");
  await addSlot(page, d1, "06:00", "06:30");
  await addSlot(page, d2, "07:00", "08:00");

  const group1 = page.getByTestId(`slot-group-${d1}`);
  const group2 = page.getByTestId(`slot-group-${d2}`);
  await expect(group1.locator("li")).toHaveCount(2);
  await expect(group2.locator("li")).toHaveCount(1);
  // chronological inside the date section
  await expect(group1.locator("li").first()).toHaveAttribute("data-slot-time", "06:00-06:30");

  // overlap is rejected with a message
  await addSlot(page, d1, "07:15", "07:45");
  await expect(page.getByRole("form", { name: "New slot" }).getByRole("alert")).toContainText("overlaps");

  const target = group1.locator('li[data-slot-time="07:00-07:30"]');
  await target.getByRole("button", { name: /Delete slot/ }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Delete this slot?");
  await dialog.getByRole("button", { name: "No" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(target).toHaveCount(1);

  await target.getByRole("button", { name: /Delete slot/ }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Yes" }).click();
  await expect(target).toHaveCount(0);
  await expect(group1.locator("li")).toHaveCount(1);
});

test("booked slot shows as occupied and cannot be deleted", async ({ page }) => {
  const owner = await apiToken("business", ACCOUNTS.business);
  const created = await createFreeSlot(owner);
  const profile = await (await fetch(`${API}/api/business/profile`, { headers: { Authorization: `Bearer ${owner}` } })).json();
  // Bookings come from receptionists or the AI; insert one directly so this test only depends on F03.
  sql(
    `INSERT INTO bookings (id, slot_id, business_id, customer_name, customer_email, customer_phone, booked_by_type)
     VALUES (gen_random_uuid(), '${created.id}', '${profile.id}', 'Erika Musterfrau', 'erika@example.com',
             '+491517654321', 'receptionist')`,
  );

  await loginAs(page, "business");
  const row = page.getByTestId(`slot-${created.id}`);
  await expect(row).toContainText("Booked · Erika Musterfrau");
  await expect(row).toContainText("erika@example.com");
  await expect(row).toContainText("+491517654321");
  await row.getByRole("button", { name: /Delete slot/ }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Yes" }).click();
  await expect(page.getByRole("alert")).toContainText("Unbook the appointment first");
  await expect(row).toHaveCount(1);
});

test("owner registers a new phone number and edits the profile", async ({ page }) => {
  const suffix = String(Math.floor(Math.random() * 900) + 100);
  await loginAs(page, "business");
  await page.getByRole("link", { name: "Settings" }).click();

  const numbers = page.getByRole("region", { name: "Phone numbers" });
  await numbers.getByLabel("Number", { exact: true }).fill(`+49 69 90009 ${suffix}`);
  await numbers.getByLabel("Label", { exact: true }).fill("Sales");
  await numbers.getByRole("button", { name: "Add number" }).click();
  await expect(numbers.getByText(`+49 69 90009${suffix}`)).toBeVisible();

  await numbers.getByLabel("Number", { exact: true }).fill("0301234");
  await numbers.getByRole("button", { name: "Add number" }).click();
  await expect(numbers.getByRole("alert")).toContainText("international format");

  const profile = page.getByRole("form", { name: "Business profile" });
  await profile.getByLabel("Opening hours").fill("Monday–Friday 08:00–18:00, Saturday 09:00–13:00");
  await profile.getByRole("button", { name: "Save profile" }).click();
  await expect(profile.getByRole("status")).toHaveText("Profile saved");
  await page.reload();
  await expect(page.getByRole("form", { name: "Business profile" }).getByLabel("Opening hours")).toHaveValue(
    "Monday–Friday 08:00–18:00, Saturday 09:00–13:00",
  );
});
