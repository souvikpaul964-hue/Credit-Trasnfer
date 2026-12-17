// Phase 6 fresh-install browser E2E (isolated empty DB).
// Servers (started by the operator):
//   backend: ACADEMIC_DB_PATH=<fresh empty db> uvicorn --port 8021
//   ui:      VITE_PROXY_TARGET=http://127.0.0.1:8021 vite --port 5179
// Run: node e2e/phase6_setup.mjs   (screenshots -> %TEMP%/opencode/p6_screenshots)
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const UI = process.env.P6_UI || "http://127.0.0.1:5179";
const API = process.env.P6_API || "http://127.0.0.1:8021";
const SHOTS = path.join(process.env.TEMP || ".", "opencode", "p6_screenshots");
fs.mkdirSync(SHOTS, { recursive: true });

const results = [];
function check(name, ok, detail = "") {
  results.push({ name, ok });
  console.log(`${ok ? "PASS" : "FAIL"} ${name} ${detail}`);
}
async function shot(page, name) {
  await page.screenshot({ path: path.join(SHOTS, name), fullPage: true });
}
async function visible(page, re, timeout = 15000) {
  try {
    await page.getByText(re).first().waitFor({ timeout });
    return true;
  } catch {
    return false;
  }
}
async function fillByName(page, name, value) {
  await page.locator(`input[name="${name}"]`).first().fill(value);
}
async function logoutUi(page) {
  const btn = page.getByRole("button", { name: /sign out|logout/i }).first();
  if (await btn.count()) {
    await btn.click();
    await page.waitForTimeout(1200);
  }
}
async function loginUi(page, username, password) {
  await page.goto(`${UI}/`, { waitUntil: "networkidle" });
  const named = page.locator('input[name="username"]').first();
  const userInput = (await named.count()) ? named : page.locator("form input").first();
  await userInput.fill(username);
  await page.locator('input[name="password"], input[type="password"]').first().fill(password);
  await page.getByRole("button", { name: /sign in|login/i }).first().click();
  await page.waitForTimeout(2000);
}

const browser = await chromium.launch();
try {
  // 1) Fresh install -> setup page, not login.
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await page.goto(`${UI}/`, { waitUntil: "networkidle" });
  check("fresh install shows First-Time Setup", await visible(page, /set up your institution/));
  await shot(page, "setup_page.png");

  // 2) Create initial administrator.
  await fillByName(page, "institution_name", "Fresh Test University");
  await fillByName(page, "full_name", "Setup Administrator");
  await fillByName(page, "username", "setupadmin");
  await fillByName(page, "password", "Setup-pass-123");
  await fillByName(page, "confirm_password", "Setup-pass-123");
  await page.getByRole("button", { name: /create administrator/i }).click();
  await page.waitForTimeout(2500);
  const st = await (await fetch(`${API}/api/auth/setup/status`)).json();
  check("setup completed + permanently closed", st.setup_required === false && st.initialized === true);

  // 3) Admin creates faculty through the Users page (browser).
  await page.goto(`${UI}/users`, { waitUntil: "networkidle" });
  await page.waitForTimeout(1500);
  await fillByName(page, "full_name", "Fresh Faculty");
  await fillByName(page, "username", "freshfaculty");
  await fillByName(page, "password", "Faculty-pass-123");
  await page.locator('select[name="role"]').selectOption("faculty");
  await page.getByRole("button", { name: /^create account$/i }).click();
  await page.waitForTimeout(2000);
  check("admin created faculty via Users UI", await visible(page, /freshfaculty/));
  await shot(page, "users_page.png");
  await ctx.close();

  // 4) Faculty login + password change on Account page.
  const fctx = await browser.newContext();
  const fp = await fctx.newPage();
  await loginUi(fp, "freshfaculty", "Faculty-pass-123");
  await fp.goto(`${UI}/account`, { waitUntil: "networkidle" });
  await fillByName(fp, "current_password", "Faculty-pass-123");
  await fillByName(fp, "new_password", "Faculty-new-123");
  await fillByName(fp, "confirm_new_password", "Faculty-new-123");
  await fp.getByRole("button", { name: /change password/i }).click();
  await fp.waitForTimeout(1500);
  check("password change succeeds in UI", await visible(fp, /Password changed/));
  await shot(fp, "account_page.png");
  await logoutUi(fp);
  await loginUi(fp, "freshfaculty", "Faculty-new-123");
  check("login with new password works", await visible(fp, /Fresh Faculty|Dashboard|Home/));
  await fctx.close();

  // 5) Student self-registration still works on the fresh install.
  const sctx = await browser.newContext();
  const sp = await sctx.newPage();
  await sp.goto(`${UI}/register`, { waitUntil: "networkidle" });
  await fillByName(sp, "full_name", "Fresh Student");
  await fillByName(sp, "username", "freshstudent");
  await fillByName(sp, "password", "Student-pass-123");
  await fillByName(sp, "confirm_password", "Student-pass-123");
  await sp.getByRole("button", { name: /create student account/i }).click();
  await sp.waitForTimeout(2500);
  const body = (await sp.textContent("body")) || "";
  check("student registration works on fresh install", !/Create your student account/.test(body));
  await shot(sp, "student_register.png");
  await sctx.close();

  // 6) Reload keeps the session (persistence across page loads/restarts is
  // covered at API level; cookie session survives reload here).
  const rctx = await browser.newContext();
  const rp = await rctx.newPage();
  await loginUi(rp, "setupadmin", "Setup-pass-123");
  await rp.reload({ waitUntil: "networkidle" });
  await rp.waitForTimeout(1500);
  const rbody = (await rp.textContent("body")) || "";
  check("admin session persists across reload", !/Server-enforced access/.test(rbody));
  await rctx.close();
} finally {
  await browser.close();
}
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
process.exit(failed.length ? 1 : 0);
