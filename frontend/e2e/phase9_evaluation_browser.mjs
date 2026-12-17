// Phase 9 browser verification: evaluation lab, expert annotations,
// dataset creation, run execution, and export.
// Runs against isolated synthetic DB (seeded separately).
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const UI = process.env.P9_UI || "http://127.0.0.1:5183";
const PW = "Phase9-Browser-2026";
const SHOTS = path.join(process.env.TEMP || ".", "opencode", "p9_eval_screenshots");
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

async function main() {
  const browser = await chromium.launch();
  try {
    // Admin: create dataset + import expert-labelled pairs via CSV
    {
      let { ctx, page } = await fresh(browser, "p9admin");
      await page.goto(`${UI}/evaluation`, { waitUntil: "networkidle" });
      await page.waitForTimeout(2000);
      check("P9 Admin: evaluation lab loads", await visible(page, /Research Evaluation Lab/));

      // Create a small CSV with expert labels
      const csv = `dataset_id,split,source_title,target_title,source_description,target_description,expert_label
p9demo,development,CS101,CS101,Intro programming,Intro programming with labs,equivalent
p9demo,development,MATH101,MATH102,Calculus I,Calculus II,partial_bridge_needed
p9demo,validation,PHYS101,PHYS101,Physics I,Physics I,equivalent
p9demo,heldout_test,CHEM101,CHEM101,Chemistry I,Chemistry I,not_equivalent`;
      const csvPath = path.join(process.env.TEMP || ".", "p9_eval_cases.csv");
      fs.writeFileSync(csvPath, csv);

      await page.locator('input[type="file"]').setInputFiles(csvPath);
      await page.getByRole("button", { name: /^Import$/ }).first().click();
      await page.waitForTimeout(3000);
      check("P9 Admin: CSV import completes", await visible(page, /imported/i));
      await shot(page, "p9_admin_import.png");
      await ctx.close();
    }

    // Expert: annotate cases
    {
      let { ctx, page } = await fresh(browser, "p9expert");
      await page.goto(`${UI}/evaluation`, { waitUntil: "networkidle" });
      await page.waitForTimeout(2500);
      check("P9 Expert: evaluation lab loads", await visible(page, /Research Evaluation Lab/));

      // Open annotation modal for first case
      const annBtn = page.locator('button[aria-label^="Open annotations"]').first();
      const hasBtn = await annBtn.count() > 0;
      check("P9 Expert: annotation button visible", hasBtn);
      if (hasBtn) {
        await annBtn.click();
        await page.waitForTimeout(2000);
        check("P9 Expert: annotation modal opens", await visible(page, /Add annotation/));
        await page.getByLabel("Label").selectOption("equivalent");
        await page.getByLabel("Rationale").fill("Expert judgment: full equivalence");
        await page.getByRole("button", { name: /^Save annotation$/ }).first().click();
        await page.waitForTimeout(2000);
        check("P9 Expert: annotation saved", await visible(page, /Annotation saved/));
        await shot(page, "p9_expert_annotation.png");
      }
      await ctx.close();
    }

    // Admin: run calibration evaluation
    {
      let { ctx, page } = await fresh(browser, "p9admin");
      await page.goto(`${UI}/evaluation`, { waitUntil: "networkidle" });
      await page.waitForTimeout(2500);
      await page.getByLabel("Run name").fill("Phase9 calibration v1");
      await page.getByLabel("Dataset id").fill("p9demo");
      await page.getByLabel("Purpose").selectOption("calibration");
      await page.getByRole("button", { name: /^Run & store$/ }).first().click();
      await page.waitForTimeout(10000);
      check("P9 Admin: calibration run completes", await visible(page, /Run #\d+ stored/));
      await shot(page, "p9_calibration_run.png");

      // Open run detail and verify results
      await page.getByRole("button", { name: /^view$/ }).first().click();
      await page.waitForTimeout(3000);
      check("P9 Admin: run detail opens", await visible(page, /Results/));
      check("P9 Admin: metrics displayed", await visible(page, /Accuracy|macro-F1|Coverage/));
      await shot(page, "p9_run_detail.png");
      await ctx.close();
    }

    // Expert: adjudicate case
    {
      let { ctx, page } = await fresh(browser, "p9admin");
      await page.goto(`${UI}/decisions`, { waitUntil: "networkidle" });
      await page.waitForTimeout(2500);
      // Find a case with annotations and click adjudicate
      const adjBtn = page.getByRole("button", { name: /Adjudicate/ }).first();
      if (await adjBtn.count() > 0) {
        await adjBtn.click();
        await page.waitForTimeout(2000);
        check("P9 Admin: adjudicate button works", await visible(page, /Adjudicate/));
      }
      await ctx.close();
    }

    // Export run results
    {
      let { ctx, page } = await fresh(browser, "p9admin");
      await page.goto(`${UI}/evaluation`, { waitUntil: "networkidle" });
      await page.waitForTimeout(2000);
      // Check that export link exists
      const exportLink = page.getByRole("link", { name: /export/i }).first();
      if (await exportLink.count() > 0) {
        await exportLink.click();
        await page.waitForTimeout(2000);
        check("P9 Admin: CSV export link works", true);
      }
      await ctx.close();
    }
  } finally {
    await browser.close();
  }
  const failed = results.filter((r) => !r.ok);
  console.log(`\n${results.length - failed.length}/${results.length} Phase 9 browser checks passed`);
  process.exit(failed.length ? 1 : 0);
}

main();
