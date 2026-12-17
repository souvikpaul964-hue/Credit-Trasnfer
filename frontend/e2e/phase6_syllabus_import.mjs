// Phase 6 browser detailed-syllabus import rehearsal (rehearsal DB :8011).
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const UI = process.env.P6_UI || "http://127.0.0.1:5180";
const SHOTS = path.join(process.env.TEMP || ".", "opencode", "p6_screenshots");
fs.mkdirSync(SHOTS, { recursive: true });
const PDF = path.resolve(
  "C:/Users/Souvik/Desktop/Credit/data/curriculum/brainware_university/cse_data_science_semwise/2023/sem_3/599_B.Tech.(CSE)-DS Semester-3.pdf",
);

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
  const named = page.locator('input[name="username"]').first();
  await ((await named.count()) ? named : page.locator("form input").first()).fill("p5admin");
  await page.locator('input[name="password"], input[type="password"]').first().fill("P5admin-pass-1");
  await page.getByRole("button", { name: /sign in|login/i }).first().click();
  await page.waitForTimeout(2000);

  await page.goto(`${UI}/curriculum`, { waitUntil: "networkidle" });
  await page.waitForTimeout(1500);
  await page.getByText(/Sources & Import/).first().click();
  await page.waitForTimeout(1000);
  check("detailed syllabus card visible", await page.getByText(/Detailed syllabus import/).first().isVisible());

  // Programme select: first non-empty option (existing programme).
  const progSelect = page.locator('select[aria-label="Syllabus programme"]');
  const opts = await progSelect.locator("option").all();
  let chosen = "";
  for (const o of opts) {
    const v = await o.getAttribute("value");
    if (v) { chosen = v; break; }
  }
  if (chosen) await progSelect.selectOption(chosen);
  await page.locator('input[aria-label="Syllabus curriculum year"]').fill("2023");
  await page.locator('select[aria-label="Syllabus semester"]').selectOption("3");
  await page.locator('select[aria-label="Syllabus authority"]').selectOption("university_provided");
  await page.setInputFiles('input[aria-label="Detailed syllabus PDF to preview and import"]', PDF);

  await page.getByRole("button", { name: /preview import/i }).click();
  await page.waitForTimeout(6000);
  const bodyAfterPreview = (await page.textContent("body")) || "";
  check("preview rendered with courses", /course\(s\)/.test(bodyAfterPreview) && /Semester-3|ESCD302|BES00023|Course/i.test(bodyAfterPreview));
  await page.screenshot({ path: path.join(SHOTS, "syllabus_preview.png"), fullPage: true });

  await page.getByRole("button", { name: /confirm import/i }).click();
  await page.waitForTimeout(8000);
  const bodyAfterImport = (await page.textContent("body")) || "";
  check("import confirmation result shown", /Detailed syllabus imported/.test(bodyAfterImport));
  check("coverage summary updated", /Detailed syllabus coverage:/.test(bodyAfterImport));
  await page.screenshot({ path: path.join(SHOTS, "syllabus_imported.png"), fullPage: true });
  await ctx.close();
} finally {
  await browser.close();
}
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
process.exit(failed.length ? 1 : 0);
