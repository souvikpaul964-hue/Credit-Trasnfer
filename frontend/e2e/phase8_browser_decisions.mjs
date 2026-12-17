// Phase 8 browser-executed decision workflows (isolated synthetic DB).
// Fixture seeding (separate step, Lab-based) creates cases A (direct
// eligible), B (recovery-required), C (policy-blocked) + users. Every
// academic action below runs through the real UI.
// Env: P8_UI, P8_CASE_A/B/C case ids + codes via seed output defaults.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const UI = process.env.P8_UI || "http://127.0.0.1:5183";
const PW = "Phase8-Browser-2026";
const CASES = {
  A: { id: Number(process.env.P8_CASE_A || 7), code: process.env.P8_CODE_A || "P8B-1-8542ab" },
  B: { id: Number(process.env.P8_CASE_B || 8), code: process.env.P8_CODE_B || "P8B-2-1ad8ba" },
  C: { id: Number(process.env.P8_CASE_C || 9), code: process.env.P8_CODE_C || "P8B-3-e5470c" },
};
const SHOTS = path.join(process.env.TEMP || ".", "opencode", "p8_screenshots");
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
async function fresh(browser, username) {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await login(page, username);
  return { ctx, page };
}
async function openDetailFor(page, caseCode) {
  const handle = await page.evaluateHandle((code) => {
    const starts = [...document.querySelectorAll("*")].filter(
      (e) => e.children.length === 0 && e.textContent.includes(code)
    );
    for (const s of starts) {
      let el = s;
      for (let i = 0; i < 12 && el.parentElement; i++) {
        el = el.parentElement;
        const b = [...el.querySelectorAll("button")].find((x) =>
          x.textContent.includes("Open decision view")
        );
        if (b) return b;
      }
    }
    return null;
  }, caseCode);
  const el = handle.asElement();
  if (!el) return false;
  await el.click();
  await page.waitForTimeout(3000);
  return true;
}

async function publishApproval(page, caseCode, label) {
  const input = page.locator(`[aria-label="Re-entry semester for ${caseCode}"]`).first();
  const has = (await input.count()) > 0;
  check(`${label}: approver publish form visible`, has);
  if (!has) return false;
  await input.click();
  await input.pressSequentially("2026 Sem 1", { delay: 30 });
  // Scope the Publish button to THIS case's queue row (demo seed cases also
  // appear in the approver queue ahead of ours).
  const btnHandle = await page.evaluateHandle((code) => {
    const inp = document.querySelector(`[aria-label="Re-entry semester for ${code}"]`);
    if (!inp) return null;
    let el = inp;
    for (let i = 0; i < 10 && el.parentElement; i++) {
      el = el.parentElement;
      const b = [...el.querySelectorAll("button")].find((x) => x.textContent.trim() === "Publish approved");
      if (b) return b;
    }
    return null;
  }, caseCode);
  const btn = btnHandle.asElement();
  // wait until React state enables the button (controlled input)
  for (let i = 0; i < 30; i++) {
    if (await btn.isEnabled()) break;
    await page.waitForTimeout(300);
  }
  await btn.click();
  await page.waitForTimeout(3500);
  const ok = await visible(page, /Decision published in one transaction: approved/);
  check(`${label}: approval published from UI`, ok);
  return ok;
}

const browser = await chromium.launch();
try {
  // ============ Scenario A — direct re-entry approval =====================
  {
    const { ctx, page } = await fresh(browser, "p8bapprover");
    await page.goto(`${UI}/decisions`, { waitUntil: "networkidle" });
    await page.waitForTimeout(3000);
    check("A: approver queue shows direct case", await visible(page, new RegExp(CASES.A.code)));
    await publishApproval(page, CASES.A.code, "A");
    await shot(page, "A_published.png");
    await ctx.close();

    const s = await fresh(browser, "p8bstua");
    await s.page.goto(`${UI}/my-result`, { waitUntil: "networkidle" });
    await s.page.waitForTimeout(3500);
    check("A: student result shows approved decision", await visible(s.page, /approved/i));
    await shot(s.page, "A_student_result.png");
    await s.ctx.close();
  }

  // ============ Scenario B — recovery-blocked, complete, approve ==========
  {
    let { ctx, page } = await fresh(browser, "p8bapprover");
    await page.goto(`${UI}/decisions`, { waitUntil: "networkidle" });
    await page.waitForTimeout(3000);
    check("B: queue shows recovery blocker before completion",
      await visible(page, /Mandatory bridge|mandatory_recovery|blocker/i));
    await ctx.close();

    ({ ctx, page } = await fresh(browser, "p8bfaculty"));
    await page.goto(`${UI}/recovery?case_id=${CASES.B.id}`, { waitUntil: "networkidle" });
    await page.waitForTimeout(3000);
    await page.getByRole("button", { name: /^Generate plan$/ }).first().click();
    await page.waitForTimeout(3000);
    check("B: generated item inherits configured criteria", await visible(page, /Browser rubric B/));
    const auth = page.getByRole("button", { name: /Authorize plan \(all items mandatory\)/ }).first();
    const hasAuth = (await auth.count()) > 0;
    check("B: plan authorizable in UI", hasAuth);
    if (hasAuth) { await auth.click(); await page.waitForTimeout(2500); }
    await ctx.close();

    ({ ctx, page } = await fresh(browser, "p8bstub"));
    await page.goto(`${UI}/applications`, { waitUntil: "networkidle" });
    await page.waitForTimeout(3000);
    const openBtn = page.getByRole("button", { name: /view|open/i }).first();
    if (await openBtn.count()) { await openBtn.click().catch(() => {}); await page.waitForTimeout(2000); }
    const box = page.locator('textarea[placeholder*="Must satisfy"]').first();
    const hasBox = (await box.count()) > 0;
    check("B: student submission box visible", hasBox);
    if (hasBox) {
      await box.fill("Phase 8 browser evidence B.");
      await page.getByRole("button", { name: /^Submit work$/ }).first().click();
      await page.waitForTimeout(3000);
    }
    await ctx.close();

    ({ ctx, page } = await fresh(browser, "p8bfaculty"));
    await page.goto(`${UI}/faculty-workspace?case_id=${CASES.B.id}&tab=bridge`, { waitUntil: "networkidle" });
    await page.waitForTimeout(3000);
    const expl = page.locator('[aria-label^="Assessment explanation for submission"]').last();
    const hasForm = (await expl.count()) > 0;
    check("B: faculty assessment form visible", hasForm);
    if (hasForm) {
      await expl.fill("Phase 8 browser assessment B: criteria met.");
      await page.getByRole("button", { name: /^Record assessment$/ }).last().click();
      await page.waitForTimeout(3000);
    }
    await ctx.close();

    ({ ctx, page } = await fresh(browser, "p8bapprover"));
    await page.goto(`${UI}/decisions`, { waitUntil: "networkidle" });
    await page.waitForTimeout(3000);
    await publishApproval(page, CASES.B.code, "B");
    await shot(page, "B_published.png");

    // Canonical context card for B in the decision detail view.
    await page.goto(`${UI}/decisions`, { waitUntil: "networkidle" });
    await page.waitForTimeout(2500);
    const pubTab = await page.evaluateHandle(() => {
      const b = [...document.querySelectorAll("button")].find((x) =>
        x.textContent.trim().startsWith("Published")
      );
      return b || null;
    });
    if (pubTab.asElement()) await pubTab.asElement().click().catch(() => {});
    await page.waitForTimeout(2500);
    await openDetailFor(page, CASES.B.code);
    check("B: explainable decision context renders", await visible(page, /Explainable decision context/));
    check("B: context shows published state", await visible(page, /decision published/i));
    await ctx.close();

    const s = await fresh(browser, "p8bstub");
    await s.page.goto(`${UI}/my-result`, { waitUntil: "networkidle" });
    await s.page.waitForTimeout(3500);
    check("B: student result shows approved decision", await visible(s.page, /approved/i));
    await s.ctx.close();
  }

  // ============ Scenario C — policy blocked ===============================
  {
    const { ctx, page } = await fresh(browser, "p8bapprover");
    await page.goto(`${UI}/decisions`, { waitUntil: "networkidle" });
    await page.waitForTimeout(3000);
    check("C: queue shows policy-blocked case", await visible(page, new RegExp(CASES.C.code)));
    check("C: policy blocker visible in queue", await visible(page, /policy|Min grade|min_grade|eligible/i));
    const opened = await openDetailFor(page, CASES.C.code);
    check("C: decision detail opens for policy-blocked case", opened);
    if (opened) {
      check("C: context card categorizes policy blocked",
        await visible(page, /policy blocked/i));
    }
    await shot(page, "C_policy_blocked.png");
    await ctx.close();

    const s = await fresh(browser, "p8bstuc");
    await s.page.goto(`${UI}/decisions`, { waitUntil: "networkidle" });
    await s.page.waitForTimeout(3000);
    const body = await s.page.locator("body").innerText();
    check("C: student sees no publish control", !/Publish approved/.test(body));
    await s.ctx.close();
  }
} finally {
  await browser.close();
}
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} phase8 browser checks passed`);
process.exit(failed.length ? 1 : 0);
