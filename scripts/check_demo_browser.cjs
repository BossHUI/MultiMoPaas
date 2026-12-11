"use strict";

const assert = require("node:assert/strict");
const { mkdirSync, mkdtempSync, openSync, closeSync, writeFileSync } = require("node:fs");
const { join, resolve } = require("node:path");
const { spawn, spawnSync } = require("node:child_process");
const { once } = require("node:events");
const { performance } = require("node:perf_hooks");
const { setTimeout: sleep } = require("node:timers/promises");
const { chromium } = require(process.env.PLAYWRIGHT_CORE_PATH || "playwright-core");

const root = resolve(__dirname, "..");
const [pythonArg, outputArg, port = "18765"] = process.argv.slice(2);
if (!pythonArg || !outputArg) throw new Error("Usage: node scripts/check_demo_browser.cjs <python.exe> <output> [port]");
const python = resolve(pythonArg);
const output = resolve(outputArg);
const phase4 = join(root, "artifacts", "phase4");
const url = `http://127.0.0.1:${port}`;
const dataDir = join(root, ".service-data");
mkdirSync(dataDir, { recursive: true });
mkdirSync(output, { recursive: true });
const scratch = mkdtempSync(join(dataDir, "demo-browser-"));
const releaseFile = join(scratch, "release.json");
const cache = join(root, ".ocr-runtime");
mkdirSync(cache, { recursive: true });
const env = {
  ...process.env,
  USERPROFILE: cache,
  PADDLE_PDX_CACHE_HOME: join(cache, "paddlex"),
  MULTIMOPAAS_DB: join(scratch, "receipts.sqlite3"),
  MULTIMOPAAS_MODELS: join(root, ".ocr-models"),
  MULTIMOPAAS_RELEASE_FILE: releaseFile,
  PYTHONUNBUFFERED: "1",
  PYTHONIOENCODING: "utf-8",
};
delete env.MULTIMOPAAS_RULES_VERSION;

function release(action) {
  const args = ["scripts/release_receipts.py", action, "--state", releaseFile,
    "--output", join(output, `browser-${action}.json`)];
  if (action === "promote") args.push("--baseline", join(phase4, "baseline"), "--candidate", join(phase4, "candidate"));
  const result = spawnSync(python, args, { cwd: root, env, stdio: "inherit", windowsHide: true });
  assert.equal(result.status, 0, `Release action failed: ${action}`);
}

let server;
async function stop() {
  if (!server || server.exitCode !== null || server.signalCode !== null) return;
  const exited = once(server, "exit");
  server.kill();
  await exited;
}

async function start(label) {
  const log = openSync(join(output, `browser-${label}.log`), "w");
  try {
    server = spawn(python, ["-m", "uvicorn", "scripts.demo_app:app", "--host", "127.0.0.1", "--port", port],
      { cwd: root, env, stdio: ["ignore", log, log], windowsHide: true });
  } finally {
    closeSync(log);
  }
  await once(server, "spawn");
  const deadline = performance.now() + 20_000;
  while (performance.now() < deadline && server.exitCode === null) {
    try {
      if ((await fetch(`${url}/health`, { signal: AbortSignal.timeout(1000) })).ok) return;
    } catch {
      // The TCP listener may not be ready yet.
    }
    await sleep(100);
  }
  throw new Error(`Local demo did not start. See browser-${label}.log`);
}

async function requestAfter(page, method, path, action, status = 200) {
  const response = page.waitForResponse((item) => new URL(item.url()).pathname === path
    && item.request().method() === method, { timeout: 90_000 });
  await action();
  const result = await response;
  const body = await result.json();
  assert.equal(result.status(), status, JSON.stringify(body));
  assert.equal(result.headers()["x-request-id"], body.request_id);
  return body;
}

async function run() {
  let browser;
  try {
    release("promote");
    await start("candidate");
    browser = await chromium.launch({ executablePath: process.env.DEMO_CHROMIUM });
    const page = await browser.newPage({ viewport: { width: 1366, height: 900 }, acceptDownloads: true });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const timed = performance.now();
    await page.goto(url);
    await page.getByText("服务在线", { exact: true }).waitFor();
    const upload = await requestAfter(page, "POST", "/v1/documents", () => page.locator("#upload").click(), 201);
    const documentRoute = `/v1/documents/${upload.document_id}`;
    await page.getByText(/规则 receipt-rules-v2 · 请求/).waitFor();
    assert.equal(await page.locator('[data-field="document_id"] .field-value').textContent(), "DEMO-001");
    assert.equal(await page.locator('[data-field="date"] .field-value').textContent(), "2026-12-10");
    assert.equal(await page.locator('[data-field="total_including_tax"] .field-value').textContent(), "128.50");
    await page.getByRole("button", { name: "查看含税合计证据" }).click();
    await page.locator("#evidence-list").getByText("TOTAL: 128.50", { exact: false }).waitFor();
    assert(await page.locator("#evidence-overlay").evaluate((canvas) => {
      const pixels = canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height).data;
      return pixels.some((value, index) => index % 4 === 3 && value > 0);
    }));
    const answer = await requestAfter(page, "POST", `${documentRoute}/questions`, () => page.locator("#ask").click());
    assert.equal(answer.answer, "128.50");
    assert.equal(answer.version, "receipt-rules-v2");
    await page.locator("#feedback-target").selectOption("answer");
    await page.locator("#correction").fill("128.50");
    const feedback = await requestAfter(page, "POST", "/v1/feedback", () => page.locator("#feedback-submit").click(), 201);
    assert.equal(feedback.target_request_id, answer.request_id);
    await page.getByText(feedback.feedback_id, { exact: false }).waitFor();
    await page.getByText("17/22 → 19/22", { exact: true }).waitFor();
    assert.equal((await (await fetch(`${url}/health`)).json()).ocr_predict_calls, 1);
    await page.screenshot({ path: join(output, "demo-desktop.png"), fullPage: true });

    await stop();
    release("rollback");
    await start("rollback");
    const fields = await requestAfter(page, "GET", `${documentRoute}/fields`, () => page.locator("#reload-fields").click());
    assert.equal(fields.version, "receipt-rules-v1");
    assert.equal(fields.document_id, upload.document_id);
    assert.equal(fields.ocr_version, upload.ocr_version);
    assert.equal(await page.locator("#document-id").textContent(), upload.document_id);
    await page.waitForFunction(() => document.getElementById("fields-meta").textContent.includes("receipt-rules-v1"));
    assert.equal((await (await fetch(`${url}/health`)).json()).ocr_predict_calls, 0);
    const elapsed_seconds = (performance.now() - timed) / 1000;

    const mobile = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
    mobile.on("pageerror", (error) => errors.push(error.message));
    await mobile.goto(`${url}/demo/`);
    await mobile.getByText("17/22 → 19/22", { exact: true }).waitFor();
    assert(await mobile.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    await mobile.screenshot({ path: join(output, "demo-mobile.png"), fullPage: true });
    await mobile.locator("#file").setInputFiles({ name: "invalid.png", mimeType: "image/png", buffer: Buffer.from("invalid") });
    const invalid = await requestAfter(mobile, "POST", "/v1/documents", () => mobile.locator("#upload").click(), 415);
    assert.equal(invalid.error.code, "invalid_image");
    await mobile.getByText(invalid.request_id, { exact: false }).waitFor();
    assert.equal((await (await fetch(`${url}/health`)).json()).ocr_predict_calls, 0);
    assert.deepEqual(errors, []);
    writeFileSync(join(output, "browser-results.json"), JSON.stringify({
      upload, answer, feedback, rolled_back_fields: fields, invalid, elapsed_seconds,
      ocr_calls_before_rollback: 1, ocr_calls_after_rollback: 0, mobile_width: 390, browser_errors: errors,
    }, null, 2) + "\n", "utf8");
    console.log(`Browser walkthrough passed in ${elapsed_seconds.toFixed(2)} seconds through the rollback view.`);
  } finally {
    if (browser) await browser.close();
    await stop();
    release("rollback");
  }
}

run().catch((error) => { console.error(error); process.exitCode = 1; });
