import { expect, test } from "@playwright/test";
import { loginAs, uniqueSuffix } from "./helpers";

test("admin creates a receptionist, assigns and unassigns them", async ({ page }) => {
  const suffix = uniqueSuffix();
  const email = `test.person.${suffix}@guptagu.demo`;
  await loginAs(page, "admin");
  await expect(page.getByRole("heading", { name: "Admin dashboard" })).toBeVisible();

  const form = page.getByRole("form", { name: "New receptionist" });
  await form.getByLabel("Full name").fill(`Test Person ${suffix}`);
  await form.getByLabel("Email").fill(email);
  await form.getByLabel("Initial password").fill("Bonjour2026");
  await form.getByRole("checkbox", { name: /French/ }).click();
  await form.getByRole("checkbox", { name: /English/ }).click();
  await form.getByRole("button", { name: "Create receptionist" }).click();
  await expect(form.getByText(`Created Test Person ${suffix}`)).toBeVisible();

  const row = page.getByTestId(`receptionist-row-${email}`);
  await expect(row).toContainText("French");
  await expect(row).toContainText("English");
  await expect(row).toContainText("Unassigned");

  await page.getByRole("tab", { name: "businesses" }).click();
  const card = page.getByRole("region", { name: "Müller Haustechnik GmbH" });
  await expect(card).toContainText("Customer languages");
  // Lukas speaks German, which Müller's customers speak → marked as a match
  const lukas = card.locator("li", { hasText: "Lukas Weber" });
  await expect(lukas.getByLabel("matches")).toHaveCount(1);

  const picker = card.getByLabel("Assign receptionist");
  const optionLabel = await picker.locator("option", { hasText: `Test Person ${suffix}` }).textContent();
  expect(optionLabel).toContain("✓ speaks en");
  await picker.selectOption({ label: optionLabel!.trim() });
  await card.getByRole("button", { name: "Assign" }).click();
  await expect(card.locator("li", { hasText: `Test Person ${suffix}` })).toBeVisible();

  await page.getByRole("tab", { name: "receptionists" }).click();
  await expect(page.getByTestId(`receptionist-row-${email}`)).toContainText("Müller Haustechnik GmbH");

  await page.getByRole("tab", { name: "businesses" }).click();
  await card.getByRole("button", { name: `Remove Test Person ${suffix}` }).click();
  await expect(card.locator("li", { hasText: `Test Person ${suffix}` })).toHaveCount(0);
  await page.getByRole("tab", { name: "receptionists" }).click();
  await expect(page.getByTestId(`receptionist-row-${email}`)).toContainText("Unassigned");
});

test("receptionist changes their password", async ({ page }) => {
  const suffix = uniqueSuffix();
  const email = `pw.${suffix}@guptagu.demo`;
  await loginAs(page, "admin");
  const form = page.getByRole("form", { name: "New receptionist" });
  await form.getByLabel("Full name").fill(`Pass Word ${suffix}`);
  await form.getByLabel("Email").fill(email);
  await form.getByLabel("Initial password").fill("OldPass123");
  await form.getByRole("checkbox", { name: /German/ }).click();
  await form.getByRole("button", { name: "Create receptionist" }).click();
  await expect(form.getByText(`Created Pass Word ${suffix}`)).toBeVisible();
  await page.getByRole("button", { name: "Log out" }).click();

  await loginAs(page, "receptionist", { email, password: "OldPass123" });
  await page.getByRole("link", { name: "Change password" }).click();
  await page.getByLabel("Current password").fill("OldPass123");
  await page.getByLabel("New password", { exact: true }).fill("NewPass456");
  await page.getByLabel("Confirm new password").fill("NewPass999");
  await expect(page.getByText("Passwords do not match")).toBeVisible();
  await page.getByLabel("Confirm new password").fill("NewPass456");
  await page.getByRole("button", { name: "Change password" }).click();
  await expect(page.getByRole("status")).toContainText("Password changed");

  // still signed in after the change (fresh token)
  await page.getByRole("link", { name: "Dashboard" }).click();
  await expect(page.getByRole("heading", { name: "Receptionist dashboard" })).toBeVisible();

  await page.getByRole("button", { name: "Log out" }).click();
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill("OldPass123");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert")).toHaveText("Invalid credentials");

  await page.getByLabel("Password").fill("NewPass456");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/receptionist$/);
});
