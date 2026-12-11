"use strict";

const element = (id) => document.getElementById(id);
const samplePath = "/demo-assets/receipt.png";
const fieldNames = {
  date: "开票日期",
  document_id: "单据编号",
  total_including_tax: "含税合计",
};
const statuses = {
  ok: "有结果",
  missing: "缺少证据",
  conflict: "证据冲突",
  unsupported: "暂不支持",
};
const state = { file: null, previewUrl: null, document: null, fields: null, answer: null, evidence: [], busy: false };
const reviewState = { selected: null, offset: 0, nextOffset: null, evidence: [], queueRequest: 0 };
const reviewFlags = {
  amount_conflict: "含税合计冲突",
  suspected_wrong_column: "疑似错列",
  insufficient_evidence: "证据不足",
  arithmetic_discrepancy: "金额差异",
  feedback: "人工反馈",
};
const image = element("preview-image");
const canvas = element("evidence-overlay");
const reviewImage = element("review-image");

function textNode(tag, className, content) {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = content;
  return node;
}

function notice(id, message, result = "") {
  const node = element(id);
  node.textContent = message;
  node.dataset.result = result;
}

async function request(path, options) {
  const response = await fetch(path, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const code = body.error?.code ?? response.status;
    const message = body.error?.message ?? "服务未能完成请求";
    const requestId = body.request_id ?? response.headers.get("X-Request-ID");
    throw new Error(`${message} [${code}]${requestId ? ` · ${requestId}` : ""}`);
  }
  return body;
}

function jsonPost(data) {
  return { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) };
}

function documentPath(suffix) {
  return `/v1/documents/${encodeURIComponent(state.document.document_id)}/${suffix}`;
}

async function refreshHealth() {
  try {
    const health = await request("/health");
    element("health").dataset.state = "ok";
    element("health").textContent = "服务在线";
    element("ocr-count").textContent = health.ocr_predict_calls;
  } catch {
    element("health").dataset.state = "error";
    element("health").textContent = "服务未连接";
    element("ocr-count").textContent = "—";
  }
}

function syncControls() {
  for (const id of ["upload", "file", "use-sample"]) element(id).disabled = state.busy;
  for (const id of ["reload-fields", "question", "ask"]) element(id).disabled = state.busy || !state.document;
  for (const id of ["feedback-target", "correction", "feedback-submit"]) {
    element(id).disabled = state.busy || (!state.fields && !state.answer);
  }
  for (const id of ["review-filter", "review-refresh", "review-save"]) element(id).disabled = state.busy;
  for (const button of element("review-list").querySelectorAll("button")) button.disabled = state.busy;
  element("review-prev").disabled = state.busy || reviewState.offset === 0;
  element("review-next").disabled = state.busy || reviewState.nextOffset === null;
}

async function run(statusId, pending, operation) {
  if (state.busy) return;
  state.busy = true;
  syncControls();
  notice(statusId, pending);
  try {
    await operation();
  } catch (error) {
    notice(statusId, error.message, "error");
  } finally {
    await refreshHealth();
    state.busy = false;
    syncControls();
  }
}

function drawEvidence(preview, overlay, evidence, imageSize) {
  const width = overlay.clientWidth;
  const height = overlay.clientHeight;
  const scale = window.devicePixelRatio || 1;
  overlay.width = Math.round(width * scale);
  overlay.height = Math.round(height * scale);
  if (!preview.naturalWidth || !preview.naturalHeight || !width || !height) return;
  const context = overlay.getContext("2d");
  context.scale(scale, scale);
  context.strokeStyle = "#4056dc";
  context.fillStyle = "#5369ff22";
  context.lineWidth = 2;
  const [originalWidth, originalHeight] = imageSize ?? [preview.naturalWidth, preview.naturalHeight];
  for (const proof of evidence) {
    context.beginPath();
    proof.line.polygon.forEach(([x, y], index) => {
      const point = [x * width / originalWidth, y * height / originalHeight];
      if (index === 0) context.moveTo(...point);
      else context.lineTo(...point);
    });
    context.closePath();
    context.fill();
    context.stroke();
  }
}

function drawOverlay() {
  drawEvidence(image, canvas, state.evidence, state.document?.ocr_snapshot?.image_size);
}

function drawReviewOverlay() {
  drawEvidence(reviewImage, element("review-overlay"), reviewState.evidence, reviewState.selected?.ocr_snapshot?.image_size);
}

function showEvidence(title, evidence) {
  state.evidence = evidence;
  element("evidence-source").textContent = title;
  element("evidence-empty").hidden = evidence.length > 0;
  const entries = evidence.map(({ line, line_index: index }) => {
    const row = textNode("li", "evidence-item", line.text);
    const confidence = `${(line.confidence * 100).toFixed(1)}%`;
    row.append(textNode("span", "evidence-meta", `OCR 行 ${index + 1} · ${confidence} · ${JSON.stringify(line.polygon)}`));
    return row;
  });
  element("evidence-list").replaceChildren(...entries);
  drawOverlay();
}

function badge(node, status) {
  node.textContent = statuses[status] ?? "待识别";
  node.dataset.status = status;
}

function renderFields() {
  const cards = Object.entries(fieldNames).map(([key, name]) => {
    const field = state.fields?.fields[key];
    const card = textNode("article", "field", "");
    card.dataset.field = key;
    const label = textNode("span", "field-name", name);
    const value = textNode("strong", "field-value", field?.value ?? "—");
    const footer = textNode("div", "field-footer", "");
    if (field) {
      const tag = textNode("span", "tag", "");
      badge(tag, field.status);
      footer.append(tag);
      if (field.evidence.length) {
        const proof = textNode("button", "subtle", "证据");
        proof.type = "button";
        proof.setAttribute("aria-label", `查看${name}证据`);
        proof.addEventListener("click", () => showEvidence(name, field.evidence));
        footer.append(proof);
      }
    }
    card.append(label, value, footer);
    return card;
  });
  element("field-grid").replaceChildren(...cards);
}

function renderAnswer() {
  element("answer-area").hidden = !state.answer;
  if (!state.answer) {
    notice("qa-meta", "可询问日期、编号或含税合计。");
    return;
  }
  badge(element("answer-status"), state.answer.status);
  element("answer-value").textContent = state.answer.answer ?? "—";
  element("answer-evidence").hidden = !state.answer.evidence.length;
  notice("qa-meta", `规则 ${state.answer.version} · 请求 ${state.answer.request_id}`);
}

function renderFeedbackTargets() {
  const select = element("feedback-target");
  const previous = select.value;
  select.replaceChildren();
  if (state.fields) {
    for (const [key, label] of Object.entries(fieldNames)) select.add(new Option(label, key));
  }
  if (state.answer) select.add(new Option("本次问答", "answer"));
  if (Array.from(select.options).some((option) => option.value === previous)) select.value = previous;
}

function selectFile(file) {
  if (state.previewUrl) URL.revokeObjectURL(state.previewUrl);
  state.file = file;
  state.previewUrl = file ? URL.createObjectURL(file) : null;
  image.hidden = false;
  image.src = state.previewUrl ?? samplePath;
  element("file-name").textContent = file?.name ?? "receipt-001.png";
  element("source-label").textContent = file ? "本地图片" : "项目合成样例";
  element("image-size").textContent = "";
  element("use-sample").hidden = !file;
  state.document = state.fields = state.answer = null;
  element("document-meta").hidden = true;
  element("correction").value = "";
  notice("upload-status", "支持单帧 PNG、JPEG、BMP、WebP，最大 8 MiB。");
  notice("fields-meta", "识别完成后显示字段及证据。");
  notice("feedback-status", "反馈关联所选响应的请求 ID 和规则版本。");
  renderFields();
  renderAnswer();
  renderFeedbackTargets();
  showEvidence("", []);
  syncControls();
}

async function loadFields() {
  const fields = await request(documentPath("fields"));
  if (state.fields?.version && state.fields.version !== fields.version) {
    state.answer = null;
    renderAnswer();
  }
  state.fields = fields;
  renderFields();
  renderFeedbackTargets();
  showEvidence("", []);
  notice("fields-meta", `规则 ${fields.version} · 请求 ${fields.request_id}`);
  await loadReviewQueue();
}

function reviewPath(id, suffix = "") {
  return `/v1/reviews/${encodeURIComponent(id)}${suffix}`;
}

async function loadReviewQueue() {
  const active = ++reviewState.queueRequest;
  try {
    const filter = element("review-filter").value;
    const queue = await request(`/v1/reviews?status=${filter}&offset=${reviewState.offset}`);
    if (active !== reviewState.queueRequest) return;
    reviewState.nextOffset = queue.next_offset;
    const entries = queue.reviews.map((review) => {
      const row = textNode("li", "", "");
      const flag = reviewFlags[review.flags[0]] ?? "复核";
      const label = fieldNames[review.target_field] ?? "问答反馈";
      const button = textNode("button", "subtle", `${flag} · ${label}`);
      button.type = "button";
      button.dataset.review = review.review_id;
      button.setAttribute("aria-pressed", String(reviewState.selected?.review_id === review.review_id));
      button.append(textNode("span", "small-label", review.review_id.slice(0, 8)));
      button.addEventListener("click", () => run("review-status", "正在读取原请求。", async () => {
        await openReview(review.review_id);
        notice("review-status", "");
      }));
      row.append(button);
      return row;
    });
    element("review-list").replaceChildren(...entries);
    element("review-pages").hidden = reviewState.offset === 0 && queue.next_offset === null;
    notice("review-queue-status", entries.length ? "" : "此页暂无复核记录。");
  } catch (error) {
    if (active === reviewState.queueRequest) notice("review-queue-status", error.message, "error");
  }
  syncControls();
}

function reviewLine(proof) {
  const row = textNode("li", "", "");
  const button = textNode("button", "review-line subtle", `第 ${proof.line_index + 1} 行 · ${proof.line.text}`);
  button.type = "button";
  button.addEventListener("click", () => {
    reviewState.evidence = [proof];
    const location = JSON.stringify(proof.line.polygon);
    notice("review-focus", `已选择第 ${proof.line_index + 1} 行 · ${location}`);
    drawReviewOverlay();
    if (!element("review-preview").hidden) element("review-preview").scrollIntoView({ block: "nearest" });
  });
  row.append(button);
  return row;
}

function syncReviewDecision() {
  const confirmed = element("review-decision").value === "confirmed";
  element("review-value-label").hidden = !confirmed;
  element("review-value").required = confirmed;
}

async function openReview(id) {
  const record = await request(reviewPath(id));
  reviewState.selected = record;
  const original = record.original_result;
  const meta = [
    ["复核 ID", record.review_id], ["文档 ID", record.document_id], ["原请求", record.target_request_id],
    ["规则", record.version], ["原结果", `${statuses[original.status]} · ${original.value ?? "—"}`],
  ];
  if (record.feedback_id) meta.push(["反馈 ID", record.feedback_id], ["建议值", record.proposed_correction]);
  if (record.question) meta.push(["原问题", record.question]);
  if (original.origin === "reconstructed") meta.push(["原结果来源", "按原规则和已存快照重建"]);
  if (record.decision) {
    meta.push(["结论", record.decision === "confirmed" ? `确认 · ${record.confirmed_value}` : "驳回"],
      ["理由", record.reason], ["复核时间 (UTC)", record.reviewed_at]);
  }
  element("review-meta").replaceChildren(...meta.flatMap(([label, value]) => [textNode("dt", "", label), textNode("dd", "", value)]));
  element("review-state").textContent = record.status === "pending" ? "待处理" : "已复核";
  element("review-state").dataset.status = record.status === "reviewed" ? "ok" : "pending";
  element("review-detail").hidden = false;
  const hint = record.arithmetic_hint;
  element("review-arithmetic").hidden = !hint;
  if (hint) notice("review-arithmetic", `${hint.currency} 未税小计 ${hint.subtotal} + 税额 ${hint.tax} = ${hint.calculated_total}。票面含税 ${hint.printed_total}，差额 ${hint.difference}。请核对原文。`);
  const evidence = new Map(original.evidence.map((proof) => [proof.line_index, proof]));
  for (const index of record.candidate_lines) evidence.set(index, record.ocr_lines[index]);
  for (const proof of hint?.evidence ?? []) evidence.set(proof.line_index, proof);
  reviewState.evidence = [...evidence.values()];
  element("review-evidence").replaceChildren(...reviewState.evidence.map(reviewLine));
  element("review-ocr-list").replaceChildren(...record.ocr_lines.map(reviewLine));
  element("review-all-ocr").open = false;
  element("review-all-ocr").hidden = !record.ocr_lines.length;
  element("review-preview").hidden = !record.has_image;
  notice("review-image-notice", record.has_image ? "" : "此文档的原图未留存，可查看已保存的 OCR 原文和坐标。");
  const initialFocus = record.ocr_lines.length ? "可展开全部 OCR 原文查找位置。" : "此快照无 OCR 原文。";
  notice("review-focus", evidence.size ? "点选 OCR 行可单独标记位置。" : initialFocus);
  if (record.has_image) reviewImage.src = reviewPath(id, "/image");
  else reviewImage.removeAttribute("src");
  drawReviewOverlay();
  element("review-form").hidden = record.status !== "pending";
  element("review-decision").value = "confirmed";
  element("review-value").value = record.proposed_correction ?? "";
  element("review-reason").value = "";
  syncReviewDecision();
  for (const button of element("review-list").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.dataset.review === id));
  }
}

async function loadArchive() {
  try {
    const record = await request("/demo-assets/evaluation");
    const baseline = record.quality.baseline;
    const candidate = record.quality.candidate;
    const count = (item) => `${item.correct}/${item.total}`;
    const result = record.p95["预热后上传"];
    const metrics = [
      ["整单通过", `${count(baseline.all.all_fields_on_document)} → ${count(candidate.all.all_fields_on_document)}`],
      ["问答有答案正确", `${count(baseline.all.qa_answerable)} → ${count(candidate.all.qa_answerable)}`],
      ["预热上传 P95", `${(result.baseline_p95_ms / 1000).toFixed(2)} → ${(result.candidate_p95_ms / 1000).toFixed(2)} 秒`],
      ["整单新增失败", `${record.changes.all.documents.regressed_samples.length} 张`],
    ];
    element("evaluation-versions").textContent = `${record.rules_versions.baseline[0]} → ${record.rules_versions.candidate[0]}`;
    element("evaluation-grid").replaceChildren(...metrics.map(([label, value]) => {
      const card = textNode("div", "metric", label);
      card.append(textNode("strong", "", value));
      return card;
    }));
    notice("evaluation-status", `${baseline.all.all_fields_on_document.total} 张合成单据 · 候选${record.passed ? "通过" : "未通过"}门禁 · 历史评测`);
  } catch (error) {
    notice("evaluation-status", `评测档案读取失败：${error.message}`, "error");
  }
}

image.addEventListener("load", () => {
  element("image-size").textContent = `${image.naturalWidth} × ${image.naturalHeight}`;
  drawOverlay();
});
image.addEventListener("error", () => { image.hidden = true; });
new ResizeObserver(drawOverlay).observe(element("preview-stage"));
element("file").addEventListener("change", (event) => {
  if (event.target.files[0]) selectFile(event.target.files[0]);
});
element("use-sample").addEventListener("click", () => {
  element("file").value = "";
  selectFile(null);
});
element("upload").addEventListener("click", () => run("upload-status", "正在上传和识别，首次运行会加载 CPU 模型。", async () => {
  const form = new FormData();
  if (state.file) form.append("file", state.file);
  else {
    const sample = await fetch(samplePath);
    if (!sample.ok) throw new Error("合成样例读取失败");
    form.append("file", await sample.blob(), "receipt-001.png");
  }
  state.document = await request("/v1/documents", { method: "POST", body: form });
  state.fields = state.answer = null;
  element("document-id").textContent = state.document.document_id;
  element("upload-request").textContent = state.document.request_id;
  element("ocr-version").textContent = state.document.ocr_version;
  element("document-meta").hidden = false;
  element("correction").value = "";
  notice("feedback-status", "反馈关联所选响应的请求 ID 和规则版本。");
  renderFields();
  renderAnswer();
  renderFeedbackTargets();
  showEvidence("", []);
  notice("upload-status", "识别已完成。", "success");
  try {
    await loadFields();
  } catch (error) {
    notice("fields-meta", `字段读取失败，可重读字段。 ${error.message}`, "error");
  }
}));
element("reload-fields").addEventListener("click", () => run("fields-meta", "正在读取已保存单据。", loadFields));
element("ask-form").addEventListener("submit", (event) => {
  event.preventDefault();
  run("qa-meta", "正在查询答案。", async () => {
    state.answer = await request(documentPath("questions"), jsonPost({ question: element("question").value.trim() }));
    renderAnswer();
    renderFeedbackTargets();
    showEvidence("本次问答", state.answer.evidence);
    await loadReviewQueue();
  });
});
element("answer-evidence").addEventListener("click", () => showEvidence("本次问答", state.answer.evidence));
element("feedback-form").addEventListener("submit", (event) => {
  event.preventDefault();
  run("feedback-status", "正在保存反馈。", async () => {
    const target = element("feedback-target").value;
    const response = target === "answer" ? state.answer : state.fields;
    const body = {
      document_id: state.document.document_id,
      target_request_id: response.request_id,
      correction: element("correction").value.trim(),
    };
    if (target !== "answer") body.field = target;
    const saved = await request("/v1/feedback", jsonPost(body));
    element("correction").value = "";
    notice("feedback-status", `已保存 · ${saved.version} · 反馈 ${saved.feedback_id}`, "success");
    await loadReviewQueue();
  });
});

reviewImage.addEventListener("load", drawReviewOverlay);
reviewImage.addEventListener("error", () => {
  if (element("review-preview").hidden) return;
  element("review-preview").hidden = true;
  notice("review-image-notice", "原图读取失败，可继续查看 OCR 原文与坐标。", "error");
});
new ResizeObserver(drawReviewOverlay).observe(element("review-preview-stage"));
element("review-filter").addEventListener("change", () => run("review-status", "正在读取复核队列。", async () => {
  reviewState.offset = 0;
  await loadReviewQueue();
  notice("review-status", "");
}));
for (const [id, offset] of [["review-refresh", () => 0], ["review-prev", () => Math.max(0, reviewState.offset - 30)],
  ["review-next", () => reviewState.nextOffset]]) {
  element(id).addEventListener("click", () => run("review-status", "正在读取复核队列。", async () => {
    reviewState.offset = offset();
    await loadReviewQueue();
    notice("review-status", "");
  }));
}
element("review-decision").addEventListener("change", syncReviewDecision);
element("review-form").addEventListener("submit", (event) => {
  event.preventDefault();
  run("review-status", "正在保存复核结论。", async () => {
    const id = reviewState.selected.review_id;
    const decision = element("review-decision").value;
    const body = { decision, reason: element("review-reason").value.trim() };
    if (decision === "confirmed") body.correction = element("review-value").value.trim();
    await request(reviewPath(id, "/decision"), jsonPost(body));
    await openReview(id);
    reviewState.offset = 0;
    await loadReviewQueue();
    notice("review-status", "复核结论已保存。", "success");
  });
});

renderFields();
syncControls();
if (image.complete) element("image-size").textContent = `${image.naturalWidth} × ${image.naturalHeight}`;
refreshHealth();
loadArchive();
loadReviewQueue();
