"use strict";

const assert = require("node:assert/strict");
const { copyFileSync, mkdirSync, mkdtempSync, openSync, closeSync, readFileSync, writeFileSync } = require("node:fs");
const { join, resolve } = require("node:path");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { setTimeout: sleep } = require("node:timers/promises");
const { chromium } = require(process.env.PLAYWRIGHT_CORE_PATH || "playwright-core");

const root = resolve(__dirname, "..");
const [pythonArg, outputArg, port = "18831"] = process.argv.slice(2);
if (!pythonArg || !outputArg) throw new Error("Usage: node scripts/check_review_browser.cjs <python.exe> <output> [port]");
const output = resolve(outputArg);
const url = `http://127.0.0.1:${port}`;
mkdirSync(join(root, ".service-data"), { recursive: true });
mkdirSync(output, { recursive: true });
const scratch = mkdtempSync(join(root, ".service-data", "review-browser-"));
const database = join(scratch, "reviews.sqlite3");
copyFileSync(join(root, "artifacts", "phase4", "feedback.sqlite3"), database);
const cache = join(root, ".ocr-runtime");
const env = { ...process.env, USERPROFILE: cache, PADDLE_PDX_CACHE_HOME: join(cache, "paddlex"),
  MULTIMOPAAS_DB: database, MULTIMOPAAS_MODELS: join(root, ".ocr-models"), MULTIMOPAAS_RULES_VERSION: "receipt-rules-v1" };
let child;

async function start(label) {
  const log = openSync(join(output, `${label}-server.log`), "w");
  try {
    child = spawn(resolve(pythonArg), ["-m", "uvicorn", "scripts.demo_app:app", "--host", "127.0.0.1", "--port", port],
      { env, cwd: root, windowsHide: true, stdio: ["ignore", log, log] });
  } finally {
    closeSync(log);
  }
  await once(child, "spawn");
  const deadline = Date.now() + 20_000;
  while (Date.now() < deadline && child.exitCode === null) {
    const health = await fetch(`${url}/health`, { signal: AbortSignal.timeout(500) }).catch(() => null);
    if (health?.ok) return;
    await sleep(100);
  }
  throw new Error(`Service did not start. See ${label}-server.log`);
}

async function stop() {
  if (!child || child.exitCode !== null || child.signalCode !== null) return;
  const exited = once(child, "exit");
  child.kill();
  await exited;
}

async function after(page, method, path, action, status = 200) {
  const waiting = page.waitForResponse((item) => new URL(item.url()).pathname === path && item.request().method() === method,
    { timeout: 90_000 });
  await action();
  const response = await waiting;
  const body = await response.json();
  assert.equal(response.status(), status, JSON.stringify(body));
  assert.equal(response.headers()["x-request-id"], body.request_id);
  return body;
}

async function run() {
  let browser;
  try {
    await start("initial");
    browser = await chromium.launch({ executablePath: process.env.DEMO_CHROMIUM });
    const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(`${url}/demo/`);
    const selectReview = (id) => after(page, "GET", `/v1/reviews/${id}`, () => page.locator(`[data-review="${id}"]`).click());
    const readQueue = async () => (await (await fetch(`${url}/v1/reviews`)).json()).reviews;
    const count = async () => (await (await fetch(`${url}/health`)).json()).ocr_predict_calls;
    const [legacyRow] = await readQueue();
    const legacy = await selectReview(legacyRow.review_id);
    assert(!legacy.has_image && legacy.original_result.origin === "reconstructed" && legacy.ocr_lines.length);
    await page.getByText(/原图未留存/).waitFor();

    const uploaded = await after(page, "POST", "/v1/documents", () => page.locator("#upload").click(), 201);
    const answer = await after(page, "POST", `/v1/documents/${uploaded.document_id}/questions`, () => page.locator("#ask").click());
    await page.locator("#feedback-target").selectOption("answer");
    await page.locator("#correction").fill("128.50");
    const feedback = await after(page, "POST", "/v1/feedback", () => page.locator("#feedback-submit").click(), 201);
    const review = await selectReview(feedback.review_id);
    assert.equal(review.target_request_id, answer.request_id);
    assert.deepEqual(review.original_result.evidence, answer.evidence);
    const imageRoute = `/v1/reviews/${review.review_id}/image`;
    const retained = await fetch(url + imageRoute);
    assert.equal(retained.headers.get("cache-control"), "no-store");
    assert(Buffer.from(await retained.arrayBuffer()).equals(readFileSync(join(root, "samples", "ocr", "receipt-001.png"))));
    await page.locator("#review-evidence button").first().click();
    await page.waitForFunction(() => {
      const overlay = document.getElementById("review-overlay");
      const rgba = overlay.getContext("2d").getImageData(0, 0, overlay.width, overlay.height).data;
      return rgba.some((value, index) => index % 4 === 3 && value > 0);
    });
    await page.locator("#review-reason").fill("核对票面 TOTAL，确认 128.50。");
    const confirmed = await after(page, "POST", `/v1/reviews/${review.review_id}/decision`, () => page.locator("#review-save").click());
    assert.equal(confirmed.confirmed_value, "128.50");

    const conflictImage = join(root, "samples", "receipt-eval", "amount-images", "amt-counter-conflict.png");
    await page.locator("#file").setInputFiles(conflictImage);
    const second = await after(page, "POST", "/v1/documents", () => page.locator("#upload").click(), 201);
    await page.getByRole("button", { name: /含税合计冲突/ }).waitFor();
    const conflictRow = (await readQueue()).find((item) => item.document_id === second.document_id);
    const conflict = await selectReview(conflictRow.review_id);
    assert.equal(conflict.original_result.status, "conflict");
    assert(conflict.original_result.evidence.length >= 2);
    await page.locator("#review-decision").selectOption("rejected");
    await page.locator("#review-reason").fill("两处总额冲突，退回补充票面依据。");
    const rejected = await after(page, "POST", `/v1/reviews/${conflict.review_id}/decision`, () => page.locator("#review-save").click());
    assert.equal(rejected.decision, "rejected");
    assert.equal(await count(), 2);

    await stop();
    await start("restart");
    await page.reload();
    await page.locator("#review-filter").selectOption("reviewed");
    const restored = await selectReview(review.review_id);
    assert.equal(restored.confirmed_value, "128.50");
    assert.equal(restored.target_request_id, answer.request_id);
    assert.equal((await selectReview(conflict.review_id)).reason, rejected.reason);
    assert.equal(await count(), 0);
    await page.locator("#reviews").screenshot({ path: join(output, "review-desktop.png") });
    const mobile = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
    await mobile.goto(`${url}/demo/`);
    await mobile.locator("#review-filter").selectOption("reviewed");
    await mobile.locator(`[data-review="${review.review_id}"]`).click();
    await mobile.locator("#review-state").filter({ hasText: "已复核" }).waitFor();
    assert(await mobile.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    assert.deepEqual(errors, []);
    writeFileSync(join(output, "browser-results.json"), JSON.stringify({
      legacy: { review_id: legacy.review_id, origin: legacy.original_result.origin, has_image: legacy.has_image },
      confirmed, rejected, exact_original_image_bytes: true, canvas_highlight: true,
      prev_ocr_calls: 2, restarted_ocr_calls: 0, restart_persisted_both_decisions: true, mobile_no_overflow: true,
    }, null, 2) + "\n");
    console.log("Browser review, persisted image overlay, conflict, confirmation, rejection and restart passed.");
  } finally {
    await browser?.close();
    await stop();
  }
}

run().catch((error) => { console.error(error); process.exitCode = 1; });
