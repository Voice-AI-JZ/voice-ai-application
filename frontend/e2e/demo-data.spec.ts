import { expect, test } from "@playwright/test";
import { ACCOUNTS, loginAs } from "./helpers";

// Bundled with the backend (app/demo_data/documents/riverside-dental) and uploaded by the API at startup.
const RIVERSIDE_DOCUMENTS = ["new-patient-faq.md", "patient-policies.md", "treatment-price-list.md"];

test("the UK demo businesses take calls and their documents are ingested", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("Riverside Dental Practice").first()).toBeVisible();
  await expect(page.getByText("+44 20 7946 0100").first()).toBeVisible();
  await expect(page.getByText("Northgate Auto Care").first()).toBeVisible();
  await expect(page.getByText("+44 161 496 0100").first()).toBeVisible();

  await loginAs(page, "business", ACCOUNTS.riverside);
  await page.getByRole("link", { name: "Knowledge base" }).click();
  await expect(page.getByRole("heading", { name: "Knowledge base" })).toBeVisible();
  await expect(async () => {
    await page.reload();
    for (const name of RIVERSIDE_DOCUMENTS) {
      await expect(page.getByTestId(`doc-row-${name}`).getByTestId("doc-status")).toHaveText("Ready", {
        timeout: 2_000,
      });
    }
  }).toPass({ timeout: 90_000 });
});

test("an English-speaking receptionist works for both UK businesses", async ({ page }) => {
  await loginAs(page, "receptionist", ACCOUNTS.emily);
  await expect(page.getByRole("link", { name: /Riverside Dental Practice/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /Northgate Auto Care/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /Müller Haustechnik GmbH/ })).toHaveCount(0);
  await expect(page.getByText("+44 20 7946 0100")).toBeVisible();
});
