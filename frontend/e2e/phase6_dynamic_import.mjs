// Phase 6 pre-merge: fresh-DB browser verification with a synthetic
// non-Brainware combined PDF (generic filename curriculum.pdf).
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const UI = process.env.P6_UI || "http://127.0.0.1:5179";
const SHOTS = path.join(process.env.TEMP || ".", "opencode", "p6_screenshots");
fs.mkdirSync(SHOTS, { recursive: true });
const PDF = path.join(process.env.TEMP || ".", "opencode", "curriculum.pdf");

const results = [];
function check(name, ok, detail = "") {
  results.push({ name, ok });
  console.log(`${ok ? "PASS" : "FAIL"} ${name} ${detail}`);
}

const browser = await chromium.launch();
try {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await page.goto(`${UI}/`, { waitUntil: "networkidle" });
  await page.waitForFunction(
    () => /set up your institution/i.test(document.body?.textContent || ""),
    { timeout: 30000 },
  ).catch(() => {});
  const setupVisible = await page.getByText(/set up your institution/i).first().isVisible().catch(() => false);
  check("fresh DB shows First-Time Setup", setupVisible);
  if (setupVisible) {
    await page.locator('input[name="institution_name"]').fill("Acme University of Science");
    await page.locator('input[name="full_name"]').fill("Acme Admin");
    await page.locator('input[name="username"]').fill("acmeadmin");
    await page.locator('input[name="password"]').fill("Acme-pass-123");
    await page.locator('input[name="confirm_password"]').fill("Acme-pass-123");
    await page.getByRole("button", { name: /create administrator/i }).click();
    await page.waitForTimeout(2500);
  }

  await page.goto(`${UI}/curriculum`, { waitUntil: "networkidle" });
  await page.waitForTimeout(1500);
  await page.getByText(/Sources & Import/).first().click();
  await page.waitForTimeout(1000);

  // Detailed syllabus combined import with NEW programme/university.
  await page.locator('input[placeholder="e.g. B.Tech Data Science"]').fill("B.Tech Robotics (Synthetic)");
  await page.locator('input[placeholder="Institution name"]').fill("Acme University of Science");
  await page.locator('input[aria-label="Syllabus curriculum year"]').fill("2099");
  await page.locator('select[aria-label="Syllabus semester"]').selectOption("1");
  await page.locator('select[aria-label="Syllabus authority"]').selectOption("university_provided");
  await page.setInputFiles('input[aria-label="Detailed syllabus PDF to preview and import"]', PDF);
  await page.getByRole("button", { name: /preview import/i }).click();
  await page.waitForFunction(
    () => {
      const btns = [...document.querySelectorAll("button")];
      const confirm = btns.find((b) => /confirm import/i.test(b.textContent || ""));
      return confirm && !confirm.disabled;
    },
    { timeout: 120000 },
  ).catch(() => {});
  let body = (await page.textContent("body")) || "";
  check("preview shows parsed courses (CS1001/CS1002)", /CS1001/.test(body) && /CS1002/.test(body));
  check("preview warns version/courses will be created", /will create curriculum version 2099/.test(body));
  await page.screenshot({ path: path.join(SHOTS, "dynamic_preview.png"), fullPage: true });

  await page.getByRole("button", { name: /confirm import/i }).click();
  await page.waitForTimeout(8000);
  body = (await page.textContent("body")) || "";
  check("combined import succeeded", /Detailed syllabus imported/.test(body));
  await page.screenshot({ path: path.join(SHOTS, "dynamic_imported.png"), fullPage: true });

  // Dashboard: no misleading portcome text on the fresh installation.
  await page.goto(`${UI}/`, { waitUntil: "networkidle" });
  await page.waitForTimeout(2500);
  body = (await page.textContent("body")) || "";
  check("dashboard has no :8000 text", !/:8000/.test(body));

  // Duplicate preview flags same-hash document.
  await page.goto(`${UI}/curriculum`, { waitUntil: "networkidle" });
  await page.waitForTimeout(1200);
  await page.getByText(/Sources & Import/).first().click();
  await page.waitForTimeout(800);
  await page.setInputFiles('input[aria-label="Detailed syllabus PDF to preview and import"]', PDF);
  await page.getByRole("button", { name: /preview import/i }).click();
  await page.waitForTimeout(6000);
  body = (await page.textContent("body")) || "";
  check("duplicate preview flags same-hash", /already imported \(same file hash\)/.test(body));
  await ctx.close();
} finally {
  await browser.close();
}
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
process.exit(failed.length ? 1 : 0);
