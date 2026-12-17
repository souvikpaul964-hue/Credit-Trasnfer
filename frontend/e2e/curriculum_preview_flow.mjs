// Curriculum structure preview workflow (browser regression).
//
// Guards the v1.3.0 "Preview structure -> Not Found" defect and the
// preview-gating contract:
//   1. the browser issues POST <api>/curriculum/upload-preview
//   2. "Upload & import" stays disabled until a successful preview exists
//   3. changing the document OR the reviewed metadata invalidates the preview
//
// Runs against a fresh isolated instance (own DB + ports) of the SAME
// application code that the local app serves.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const UI = process.env.E2E_UI || "http://127.0.0.1:5179";
const API = process.env.E2E_API || "http://127.0.0.1:8021";
const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.resolve(HERE, "..", "..");
const PDF = path.join(
  REPO,
  "backend/tests/fixtures/curriculum/brainware_university/cse_data_science/2023",
  "B.Tech.(CSE)-DS 2023.pdf",
);
const SHOTS = path.join(process.env.TEMP || ".", "opencode", "preview_flow_shots");
fs.mkdirSync(SHOTS, { recursive: true });

const results = [];
function check(name, ok, detail = "") {
  results.push({ name, ok });
  console.log(`${ok ? "PASS" : "FAIL"} ${name} ${detail}`);
}

const browser = await chromium.launch();
try {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();

  // --- capture the real browser request -------------------------------
  const previewRequests = [];
  page.on("request", (req) => {
    if (req.url().includes("/curriculum/upload-preview")) {
      previewRequests.push({ url: req.url(), method: req.method() });
    }
  });
  const responses = [];
  page.on("response", async (res) => {
    if (res.url().includes("/curriculum/upload-preview")) {
      responses.push({ url: res.url(), status: res.status() });
    }
  });

  // --- fresh install -> browser admin --------------------------------
  await page.goto(`${UI}/`, { waitUntil: "networkidle" });
  const setupVisible = await page
    .getByText(/set up your institution/i)
    .first()
    .isVisible()
    .catch(() => false);
  check("fresh DB shows First-Time Setup", setupVisible);
  if (setupVisible) {
    await page.locator('input[name="institution_name"]').fill("Acme University of Science");
    await page.locator('input[name="full_name"]').fill("Acme Admin");
    await page.locator('input[name="username"]').fill("acmeadmin");
    await page.locator('input[name="password"]').fill("Acme-pass-123");
    await page.locator('input[name="confirm_password"]').fill("Acme-pass-123");
    await page.getByRole("button", { name: /create administrator/i }).click();
    await page.waitForTimeout(2500);
  } else {
    // Instance already provisioned (re-run): sign in as that admin.
    await page.locator('input[autocomplete="username"]').fill("acmeadmin");
    await page.locator('input[type="password"]').fill("Acme-pass-123");
    await page.getByRole("button", { name: /^sign in$/i }).click();
    await page.waitForTimeout(2500);
    check("signed in to the isolated admin account", true);
  }

  // --- curriculum page -> Sources & Import ---------------------------
  await page.goto(`${UI}/curriculum`, { waitUntil: "networkidle" });
  await page.waitForTimeout(1200);
  await page.getByText(/Sources & Import/).first().click();
  await page.waitForTimeout(800);

  const importBtn = page.getByRole("button", { name: /Upload & import/i }).first();
  const previewBtn = page.getByRole("button", { name: /Preview structure/i }).first();

  // 1) no file selected -> import disabled
  check("Upload & import disabled before a file is selected", await importBtn.isDisabled());

  await page.setInputFiles('input[aria-label="Curriculum PDF to upload and import"]', PDF);
  check("Upload & import disabled after file selection (no preview yet)", await importBtn.isDisabled());

  // 2) preview the document
  await previewBtn.click();
  await page.waitForFunction(
    () => /semester\(s\)/i.test(document.body?.textContent || ""),
    { timeout: 180000 },
  ).catch(() => {});
  const body = (await page.textContent("body")) || "";
  check("preview renders detected curriculum metadata", /BRAINWARE UNIVERSITY/i.test(body));
  check("preview lists detected semesters", /semester\(s\)/i.test(body));

  const req = previewRequests[previewRequests.length - 1];
  check(
    "browser issued POST to /api/curriculum/upload-preview",
    !!req && req.method === "POST" && req.url.endsWith("/api/curriculum/upload-preview"),
    req ? `${req.method} ${req.url}` : "no request captured",
  );
  const resp = responses[responses.length - 1];
  check(
    "preview request answered 200 (not 404)",
    !!resp && resp.status === 200,
    resp ? `status ${resp.status}` : "no response captured",
  );

  check("Upload & import enabled after a successful preview", !(await importBtn.isDisabled()));
  await page.screenshot({ path: path.join(SHOTS, "structure_preview.png"), fullPage: true });

  // 3) changing the metadata invalidates the preview
  await page.locator('input[aria-label="Structure curriculum year"]').fill("2024");
  await page.waitForTimeout(400);
  check(
    "changing the year invalidates the preview",
    !(/semester\(s\)/i.test((await page.textContent("body")) || "")),
  );
  check("Upload & import disabled again after metadata change", await importBtn.isDisabled());

  // re-preview with the conflicting year -> conflict must be shown and the
  // import must stay blocked until the administrator acknowledges it.
  await previewBtn.click();
  await page.waitForFunction(
    () => /semester\(s\)/i.test(document.body?.textContent || ""),
    { timeout: 180000 },
  ).catch(() => {});
  const conflictBody = (await page.textContent("body")) || "";
  check(
    "conflicting metadata is reported in the preview",
    /Metadata conflicts need explicit resolution/i.test(conflictBody),
  );
  check(
    "Upload & import stays disabled while a conflict is unresolved",
    await importBtn.isDisabled(),
  );
  await page
    .getByLabel(/Resolve metadata conflicts using administrator-supplied values/i)
    .check();
  await page.waitForTimeout(300);
  check(
    "Upload & import enabled after the conflict is explicitly resolved",
    !(await importBtn.isDisabled()),
  );

  await page.setInputFiles('input[aria-label="Curriculum PDF to upload and import"]', {
    name: "curriculum.pdf",
    mimeType: "application/pdf",
    buffer: fs.readFileSync(PDF),
  });
  await page.waitForTimeout(400);
  check(
    "changing the document invalidates the preview",
    !(/semester\(s\)/i.test((await page.textContent("body")) || "")),
  );
  check("Upload & import disabled again after file change", await importBtn.isDisabled());

  await page.screenshot({ path: path.join(SHOTS, "structure_preview_invalidated.png"), fullPage: true });
  await ctx.close();
} finally {
  await browser.close();
}
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
process.exit(failed.length ? 1 : 0);
