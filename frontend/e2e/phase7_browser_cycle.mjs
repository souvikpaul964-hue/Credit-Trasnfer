// Phase 7 browser-executed recovery cycles (isolated synthetic DB).
// Fixture seeding (separate step) creates cases A/B/C + users on an isolated
// DB copy; every academic action below (pathway selection, plan generation,
// authorization, evidence submission, faculty assessment, revision
// authorization, reassessment) is performed through the real UI.
// Env: P7_UI (default http://127.0.0.1:5182), P7_CASE_A/B/C case ids.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const UI = process.env.P7_UI || "http://127.0.0.1:5182";
const PW = "Phase7-Browser-2026";
const CASES = {
  A: Number(process.env.P7_CASE_A || 7),
  B: Number(process.env.P7_CASE_B || 8),
  C: Number(process.env.P7_CASE_C || 9),
};
const SHOTS = path.join(process.env.TEMP || ".", "opencode", "p7_cycle_screenshots");
fs.mkdirSync(SHOTS, { recursive: true });

const results = [];
const check = (name, ok, detail = "") => {
  results.push({ name, ok });
  console.log(`${ok ? "PASS" : "FAIL"} ${name} ${detail}`);
};
const shot = async (page, n) => page.screenshot({ path: path.join(SHOTS, n), fullPage: true });
async function visible(page, re, timeout = 20000) {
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
async function freshPage(browser, username) {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await login(page, username);
  return { ctx, page };
}

// --- shared UI steps -------------------------------------------------------
async function facultySelectsPathway(page, caseId, label) {
  // Pathway comparison lives in the Course Review tab.
  await page.goto(`${UI}/faculty-workspace?case_id=${caseId}&tab=course`, { waitUntil: "networkidle" });
  await page.getByText(/Academic pathways/).first().waitFor({ timeout: 30000 }).catch(() => {});
  await page.waitForTimeout(1500);
  const btn = page.getByRole("button", { name: /^Select candidate-/ }).first();
  const has = (await btn.count()) > 0;
  check(`${label}: pathway candidate selectable in UI`, has);
  if (has) {
    await btn.click();
    await page.waitForTimeout(2000);
    check(`${label}: selection recorded in UI`, await visible(page, /Selected: candidate-/));
  }
}
async function facultyGeneratesAndAuthorizes(page, caseId, label, { expectCriteriaRe } = {}) {
  await page.goto(`${UI}/recovery?case_id=${caseId}`, { waitUntil: "networkidle" });
  await page.waitForTimeout(2500);
  await page.getByRole("button", { name: /^Generate plan$/ }).first().click();
  await page.waitForTimeout(3000);
  if (expectCriteriaRe) {
    check(`${label}: generated item shows inherited authorized criteria`,
      await visible(page, expectCriteriaRe));
  }
  const auth = page.getByRole("button", { name: /Authorize plan \(all items mandatory\)/ }).first();
  const has = (await auth.count()) > 0;
  check(`${label}: proposed plan authorizable in UI`, has);
  if (has) {
    await auth.click();
    await page.waitForTimeout(2500);
    check(`${label}: plan authorized in UI`, await visible(page, /Authorized by/));
  }
}
async function studentSubmits(page, label, content, { last = false } = {}) {
  await page.goto(`${UI}/applications`, { waitUntil: "networkidle" });
  await page.waitForTimeout(3000);
  // open the student's submitted case if a case list is shown
  const openBtn = page.getByRole("button", { name: /view|open/i }).first();
  if (await openBtn.count()) { await openBtn.click().catch(() => {}); await page.waitForTimeout(2000); }
  // Tasks render oldest-first; a revision's item is the LAST task card.
  const boxes = page.locator('textarea[placeholder*="Must satisfy"], textarea[placeholder*="Describe or attach"]');
  const count = await boxes.count();
  const box = last ? boxes.last() : boxes.first();
  const has = count > 0;
  check(`${label}: student submission box visible`, has);
  if (has) {
    await box.fill(content);
    const submits = page.getByRole("button", { name: /^Submit work$/ });
    await (last ? submits.last() : submits.first()).click();
    await page.waitForTimeout(3000);
    check(`${label}: submission awaiting assessment in UI`,
      await visible(page, /awaiting assessment|waiting for/i));
  }
}
async function facultyAssesses(page, caseId, label, outcome, explanation) {
  await page.goto(`${UI}/faculty-workspace?case_id=${caseId}&tab=bridge`, { waitUntil: "networkidle" });
  await page.waitForTimeout(3000);
  // Assessment forms live in the Bridge Tasks tab.
  if ((await page.locator('[aria-label^="Assessment outcome for submission"]').count()) === 0) {
    await page.getByRole("button", { name: /Bridge Tasks/ }).first().click().catch(() => {});
    await page.waitForTimeout(2500);
  }
  // Newest task renders last; both old and new cards may show a form.
  const outcomeSel = page.locator('[aria-label^="Assessment outcome for submission"]').last();
  const has = (await outcomeSel.count()) > 0;
  check(`${label}: faculty assessment form visible`, has);
  if (!has) return;
  if (outcome === "insufficient") {
    await outcomeSel.selectOption("insufficient");
    await page.waitForTimeout(600);
    const cb = page.locator('[aria-label^="Request resubmission for submission"]').last();
    if (await cb.count()) await cb.check().catch(() => {});
  }
  await page.locator('[aria-label^="Assessment explanation for submission"]').last().fill(explanation);
  await page.getByRole("button", { name: /^Record assessment$/ }).last().click();
  await page.waitForTimeout(3000);
}

const browser = await chromium.launch();
try {
  // ================= Scenario A — successful recovery =====================
  {
    let { ctx, page } = await freshPage(browser, "p7bfaculty");
    await facultySelectsPathway(page, CASES.A, "A");
    await facultyGeneratesAndAuthorizes(page, CASES.A, "A", { expectCriteriaRe: /Browser rubric A/ });
    await shot(page, "A_faculty_authorized.png");

    ({ ctx, page } = await freshPage(browser, "p7bstua"));
    await studentSubmits(page, "A", "Browser evidence A: bridge module completed work.");
    await shot(page, "A_student_submitted.png");
    await ctx.close().catch(() => {});

    ({ ctx, page } = await freshPage(browser, "p7bfaculty"));
    await facultyAssesses(page, CASES.A, "A", "sufficient", "Browser assessment A: criteria met.");
    check("A: competency validated shown in UI", await visible(page, /Competency validation:\s*validated|competency validated/i));
    await shot(page, "A_faculty_validated.png");
    await ctx.close();
  }

  // ================= Scenario B — adaptive recovery =======================
  {
    let { ctx, page } = await freshPage(browser, "p7bfaculty");
    await facultySelectsPathway(page, CASES.B, "B");
    await facultyGeneratesAndAuthorizes(page, CASES.B, "B", { expectCriteriaRe: /Browser rubric B/ });
    await ctx.close();

    ({ ctx, page } = await freshPage(browser, "p7bstub"));
    await studentSubmits(page, "B:first", "Browser evidence B attempt 1.");
    await ctx.close().catch(() => {});

    ({ ctx, page } = await freshPage(browser, "p7bfaculty"));
    await facultyAssesses(page, CASES.B, "B:first", "insufficient", "Browser assessment B1: core concept not yet demonstrated.");
    check("B: insufficient outcome recorded in UI", await visible(page, /insufficient/i));

    // Revision auto-proposed -> authorize it in Recovery UI
    await page.goto(`${UI}/recovery?case_id=${CASES.B}`, { waitUntil: "networkidle" });
    await page.waitForTimeout(3000);
    const auth = page.getByRole("button", { name: /Authorize plan \(all items mandatory\)/ }).first();
    const hasRev = (await auth.count()) > 0;
    check("B: revised plan proposed and authorizable", hasRev);
    if (hasRev) {
      await auth.click();
      await page.waitForTimeout(2500);
      await page.reload({ waitUntil: "networkidle" });
      await page.waitForTimeout(2500);
      check("B: predecessor superseded shown in UI", await visible(page, /Superseded by a revised plan/));
    }
    await shot(page, "B_faculty_revision_authorized.png");
    await ctx.close();

    ({ ctx, page } = await freshPage(browser, "p7bstub"));
    await studentSubmits(page, "B:second", "Browser evidence B attempt 2 after revision.", { last: true });
    await ctx.close().catch(() => {});

    ({ ctx, page } = await freshPage(browser, "p7bfaculty"));
    await facultyAssesses(page, CASES.B, "B:second", "sufficient", "Browser assessment B2: now demonstrated.");
    check("B: competency validated after reassessment", await visible(page, /Competency validation:\s*validated|competency validated/i));
    check("B: first (insufficient) attempt preserved in UI history",
      await visible(page, /Browser assessment B1/i));
    await shot(page, "B_faculty_validated.png");
    await ctx.close();
  }

  // ================= Scenario C — missing configuration ===================
  {
    let { ctx, page } = await freshPage(browser, "p7bfaculty");
    await facultySelectsPathway(page, CASES.C, "C");
    await page.goto(`${UI}/recovery?case_id=${CASES.C}`, { waitUntil: "networkidle" });
    await page.waitForTimeout(2500);
    await page.getByRole("button", { name: /^Generate plan$/ }).first().click();
    await page.waitForTimeout(3000);
    check("C: missing criteria reported honestly (no fabrication)",
      await visible(page, /No assessment criteria configured/i));
    const auth = page.getByRole("button", { name: /Authorize plan \(all items mandatory\)/ }).first();
    if (await auth.count()) { await auth.click(); await page.waitForTimeout(2500); }
    await ctx.close();

    ({ ctx, page } = await freshPage(browser, "p7bstuc"));
    await studentSubmits(page, "C", "Browser evidence C without configured criteria.");
    await ctx.close().catch(() => {});

    ({ ctx, page } = await freshPage(browser, "p7bfaculty"));
    await facultyAssesses(page, CASES.C, "C", "sufficient", "Browser assessment C: task looks complete.");
    check("C: task completion NOT mistaken for competency validation",
      await visible(page, /missing assessment criteria|cannot validate/i));
    await shot(page, "C_faculty_missing_criteria.png");
    await ctx.close();
  }
} finally {
  await browser.close();
}
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} browser-cycle checks passed`);
process.exit(failed.length ? 1 : 0);
