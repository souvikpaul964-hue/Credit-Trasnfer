// Phase 7 browser verification (isolated staging copy, ports 8031/5181).
// Browser-executed UI checks only; full academic cycle is API-verified in
// backend/tests/test_phase7_recovery_cycle.py.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const UI = "http://127.0.0.1:5181";
const PW = "Phase7-Browser-2026";
const SHOTS = path.join(process.env.TEMP || ".", "opencode", "p7_screenshots");
fs.mkdirSync(SHOTS, { recursive: true });

const results = [];
const check = (name, ok, detail = "") => {
  results.push({ name, ok });
  console.log(`${ok ? "PASS" : "FAIL"} ${name} ${detail}`);
};
const shot = async (page, n) => page.screenshot({ path: path.join(SHOTS, n), fullPage: true });
async function visible(page, re, timeout = 15000) {
  try { await page.getByText(re).first().waitFor({ timeout }); return true; }
  catch { return false; }
}
async function login(page, username) {
  await page.goto(`${UI}/`, { waitUntil: "networkidle" });
  const named = page.locator('input[name="username"]').first();
  await ((await named.count()) ? named : page.locator("form input").first()).fill(username);
  await page.locator('input[name="password"], input[type="password"]').first().fill(PW);
  await page.getByRole("button", { name: /sign in|login/i }).first().click();
  await page.waitForTimeout(2500);
}

const browser = await chromium.launch();
try {
  // ---- Admin: Settings structured mechanism form (no JSON hand-editing) ----
  let ctx = await browser.newContext();
  let page = await ctx.newPage();
  await login(page, "admin");
  await page.goto(`${UI}/settings`, { waitUntil: "networkidle" });
  check("admin settings loads", await visible(page, /pathway configuration|assessment mechanism/i));
  await page.getByLabel("Assessment mechanism code").fill("P7-BROWSER-MECH");
  await page.getByLabel("Assessment mechanism title").fill("Browser-verified practical");
  await page.getByLabel("Mechanism competency codes").fill("P7-BROWSER-COMP");
  await page.locator('[aria-label="Mechanism rubric"]').fill("Demonstrate the competency");
  await page.getByLabel("Mechanism required score").fill("60");
  await page.getByRole("button", { name: /add assessment mechanism/i }).click();
  await page.waitForTimeout(800);
  check("mechanism form appends entry (no JSON edit)", await visible(page, /entry added to the list/i));
  const jsonHasCode = await page.locator("textarea").evaluateAll((els) =>
    els.some((e) => e.value.includes("P7-BROWSER-MECH")));
  check("appended mechanism present in list payload", jsonHasCode);
  await page.getByRole("button", { name: /save pathway configuration/i }).click();
  await page.waitForTimeout(1500);
  check("pathway configuration saves via UI", await visible(page, /saved|updated/i));
  await shot(page, "admin_settings_mechanism.png");

  // Admin recovery page renders catalogue + lifecycle surfaces
  await page.goto(`${UI}/recovery`, { waitUntil: "networkidle" });
  await page.waitForTimeout(1500);
  check("recovery page loads for admin", await visible(page, /recovery resource catalogue/i));
  await shot(page, "admin_recovery.png");
  await ctx.close();

  // ---- Faculty: workspace + recovery lifecycle surfaces ----
  ctx = await browser.newContext();
  page = await ctx.newPage();
  await login(page, "p7faculty");
  await page.goto(`${UI}/faculty-workspace`, { waitUntil: "networkidle" });
  await page.waitForTimeout(2000);
  check("faculty workspace loads", await visible(page, /faculty workspace/i));
  await page.goto(`${UI}/recovery`, { waitUntil: "networkidle" });
  await page.waitForTimeout(1500);
  check("faculty recovery page shows generation surface", await visible(page, /generate for case/i));
  await shot(page, "faculty_recovery.png");
  await ctx.close();

  // ---- Student: recovery generation hidden actions + applications ----
  ctx = await browser.newContext();
  page = await ctx.newPage();
  await login(page, "p7student");
  await page.goto(`${UI}/applications`, { waitUntil: "networkidle" });
  await page.waitForTimeout(2000);
  check("student applications loads", await visible(page, /application|recovery/i));
  await shot(page, "student_applications.png");
  await page.goto(`${UI}/recovery`, { waitUntil: "networkidle" });
  await page.waitForTimeout(1500);
  const bodyText = await page.locator("body").innerText();
  check("student sees no authorize control", !/authorize plan/i.test(bodyText));
  await shot(page, "student_recovery.png");
  await ctx.close();
} finally {
  await browser.close();
}
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} browser checks passed`);
process.exit(failed.length ? 1 : 0);
