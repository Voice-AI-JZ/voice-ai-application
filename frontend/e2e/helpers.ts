import { expect, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";

export const API = process.env.E2E_API_URL ?? "http://127.0.0.1:8000";

export const ACCOUNTS = {
  admin: { email: "admin@guptagu.demo", password: "Admin@12345" },
  business: { email: "owner@mueller-haustechnik.demo", password: "Business@12345" },
  anna: { email: "anna.schmidt@guptagu.demo", password: "Reception@123" },
  ravi: { email: "ravi.kumar@guptagu.demo", password: "Reception@123" },
  lukas: { email: "lukas.weber@guptagu.demo", password: "Reception@123" },
  sofia: { email: "sofia.garcia@guptagu.demo", password: "Reception@123" },
  riverside: { email: "owner@riverside-dental.demo", password: "Business@12345" },
  emily: { email: "emily.clarke@guptagu.demo", password: "Reception@123" },
} as const;

export async function loginAs(
  page: Page,
  role: "admin" | "business" | "receptionist",
  account?: { email: string; password: string },
) {
  await page.goto(`/${role}/login`);
  if (account) {
    await page.getByLabel("Email").fill(account.email);
    await page.getByLabel("Password").fill(account.password);
  }
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(new RegExp(`/${role}$`));
}

/** Run SQL against the e2e database (for fixtures the public API cannot create). */
export function sql(statement: string): string {
  return execFileSync(
    "docker",
    ["exec", "-i", "voiceai-postgres-1", "psql", "-U", "voiceai", "-d", "voiceai_e2e", "-tA", "-c", statement],
    { encoding: "utf-8" },
  ).trim();
}

export function uniqueSuffix(): string {
  return `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
}

export async function apiToken(role: "admin" | "business" | "receptionist", account: { email: string; password: string }) {
  const response = await fetch(`${API}/api/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...account, role }),
  });
  if (!response.ok) throw new Error(`login failed: ${response.status}`);
  return ((await response.json()) as { access_token: string }).access_token;
}

/** A date far enough ahead to never collide with the seeded demo slots (next 7 working days). */
export function futureDate(daysAhead: number): string {
  const d = new Date();
  d.setDate(d.getDate() + daysAhead);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

/** Create a slot via the API on a random far-future day, retrying if that time is already taken. */
export async function createFreeSlot(token: string): Promise<{ id: string; date: string }> {
  for (let attempt = 0; attempt < 20; attempt++) {
    const date = futureDate(90 + Math.floor(Math.random() * 600));
    const response = await fetch(`${API}/api/business/slots`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify({ date, start_time: "08:00", end_time: "08:30" }),
    });
    if (response.status === 201) return response.json();
  }
  throw new Error("could not find a free slot time");
}
