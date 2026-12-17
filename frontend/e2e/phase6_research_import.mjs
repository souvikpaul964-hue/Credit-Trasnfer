// Phase 6 pre-merge: fresh-DB browser import of the real research PDFs.
// Servers: backend :8021 on a FRESH empty DB, UI :5179 proxied to it.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const UI = process.env.P6_UI || "http://127.0.0.1:5179";
const SHOTS = path.join(process.env.TEMP || ".", "opencode", "p6_screenshots");
fs.mkdirSync(SHOTS, { recursive: true });
const BASE =
  "C:/Users/Souvik/Desktop/Credit/data/curriculum/brainware_university/cse_data_science_semwise";

const DOCS = [
  { file: `${BASE}/2023/sem_1/Credit_Curriculum_2023_Semester_1_Parser_Ready.pdf`, year: "2023", sem: "1", auth: "ai_reconstructed_provisional" },
  { file: `${BASE}/2023/sem_2/Credit_Curriculum_2023_Semester_2_Parser_Ready.pdf`, year: "2023", sem: "2", auth: "ai_reconstructed_provisional" },
  { file: `${BASE}/2026/sem_1/Credit_Curriculum_2026_Semester_1_Parser_Ready.pdf`, year: "2026", sem: "1", auth: "ai_reconstructed_provisional" },
  { file: `${BASE}/2026/sem_2/Credit_Curriculum_2026_Semester_2_Parser_Ready.pdf`, year: "2026", sem: "2", auth: "ai_reconstructed_provisional" },
  { file: `${BASE}/2023/sem_3/599_B.Tech.(CSE)-DS Semester-3.pdf`, year: "2023", sem: "3", auth: "university_provided" },
];

const results = [];
function check(name, ok, detail = "") {
  results.push({ name, ok });
  console.log(`${ok ? "PASS" : "FAIL"} ${name} ${detail}`);
}
const browser = await chromium.launch();
try {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  // 1) First-time setup through the browser.
  await page.goto(`${UI}/`, { waitUntil: "networkidle" });
  await page
    .waitForFunction(() => /set up your institution/i.test(document.body?.textContent || ""), {
      timeout: 30000,
    })
    .catch(() => {});
  const setupVisible = await page.getByText(/set up your institution/i).first().isVisible().catch(() => false);
  const loginVisible = await page.locator('input[name="username"]').count().catch(() => 0);
  check("fresh DB shows First-Time Setup (or login if already set up)", setupVisible || loginVisible > 0);
  if (setupVisible) {
    await page.locator('input[name="institution_name"]').fill("Brainware University");
    await page.locator('input[name="full_name"]').fill("Research Admin");
    await page.locator('input[name="username"]').fill("researchadmin");
    await page.locator('input[name="password"]').fill("Research-pass-123");
    await page.locator('input[name="confirm_password"]').fill("Research-pass-123");
    await page.getByRole("button", { name: /create administrator/i }).click();
    await page.waitForTimeout(2500);
  } else {
    // Already initialized (re-run): log in as the setup administrator.
    const named = page.locator('input[name="username"]').first();
    await ((await named.count()) ? named : page.locator("form input").first()).fill("researchadmin");
    await page.locator('input[name="password"], input[type="password"]').first().fill("Research-pass-123");
    await page.getByRole("button", { name: /sign in|login/i }).first().click();
    await page.waitForTimeout(2500);
  }

  // 2) Curriculum structure import through the UI (server PDFs).
  await page.goto(`${UI}/curriculum`, { waitUntil: "networkidle" });
  await page.waitForTimeout(1500);
  await page.getByText(/Sources & Import/).first().click();
  await page.waitForTimeout(800);
  await page.getByRole("button", { name: /Import PDFs \(skip already-imported\)/ }).click();
  await page
    .waitForFunction(
      () => /imported \(\d+ courses\)/.test(document.body?.textContent || ""),
      { timeout: 180000 },
    )
    .catch(() => {});
  const body1 = (await page.textContent("body")) || "";
  check("structure import via UI", /(imported \(\d+ courses\)|skipped)/.test(body1));

  // Select the imported Brainware programme by its option value.
  const progSelect = page.locator('select[aria-label="Syllabus programme"]');
  await page.waitForFunction(
    () => document.querySelector('select[aria-label="Syllabus programme"]')?.options.length > 1,
    { timeout: 30000 },
  );
  const firstValue = await progSelect.locator("option").nth(1).getAttribute("value").catch(() => null);
  if (firstValue) await progSelect.selectOption(firstValue);
  await page.waitForTimeout(500);
  const selVal = await progSelect.inputValue().catch(() => "");
  console.log("programme select value:", selVal);

  // 3) Wrong year/semester preview warning (2026 Sem1 file as 2023/Sem2).
  const wrong = DOCS[2];
  await page.locator('input[aria-label="Syllabus curriculum year"]').fill("2023");
  await page.locator('select[aria-label="Syllabus semester"]').selectOption("2");
  await page.locator('select[aria-label="Syllabus authority"]').selectOption("ai_reconstructed_provisional");
  await page.setInputFiles('input[aria-label="Detailed syllabus PDF to preview and import"]', wrong.file);
  await page.getByRole("button", { name: /preview import/i }).click();
  await page.waitForTimeout(6000);
  let body = (await page.textContent("body")) || "";
  check("wrong year warning shown", /Filename suggests curriculum year 2026/.test(body));
  check("wrong semester warning shown", /Filename suggests semester 1/.test(body));

  // 4) Import all five research PDFs through the UI.
  for (const d of DOCS) {
    await page.locator('input[aria-label="Syllabus curriculum year"]').fill(d.year);
    await page.locator('select[aria-label="Syllabus semester"]').selectOption(d.sem);
    await page.locator('select[aria-label="Syllabus authority"]').selectOption(d.auth);
    await page.setInputFiles('input[aria-label="Detailed syllabus PDF to preview and import"]', d.file);
    await page.getByRole("button", { name: /preview import/i }).click();
    await page.waitForFunction(
      () => {
        const btns = [...document.querySelectorAll("button")];
        const confirm = btns.find((b) => /confirm import/i.test(b.textContent || ""));
        return confirm && !confirm.disabled;
      },
      { timeout: 120000 },
    );
    await page.getByRole("button", { name: /confirm import/i }).click();
    await page.waitForTimeout(7000);
    body = (await page.textContent("body")) || "";
    const errHint = (body.match(/(Select a programme[^<]*|Import failed[^<]*)/i) || [""])[0];
    check(`import ${path.basename(d.file)}`, /Detailed syllabus imported/.test(body), errHint);
  }
  await page.screenshot({ path: path.join(SHOTS, "research_imports_done.png"), fullPage: true });

  // 5) Duplicate import is idempotent (same file again -> success, no dup doc).
  const dup = DOCS[4];
  await page.locator('input[aria-label="Syllabus curriculum year"]').fill(dup.year);
  await page.locator('select[aria-label="Syllabus semester"]').selectOption(dup.sem);
  await page.locator('select[aria-label="Syllabus authority"]').selectOption(dup.auth);
  await page.setInputFiles('input[aria-label="Detailed syllabus PDF to preview and import"]', dup.file);
  await page.getByRole("button", { name: /preview import/i }).click();
  await page.waitForTimeout(5000);
  body = (await page.textContent("body")) || "";
  check("duplicate preview flags same-hash document", /already imported \(same file hash\)/.test(body));
  await ctx.close();
} finally {
  await browser.close();
}
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
process.exit(failed.length ? 1 : 0);
