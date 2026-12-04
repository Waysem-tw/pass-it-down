// 設定頁與首次設定精靈。
// ?wizard=1：只顯示整理方式與轉錄模型兩區，完成後回主畫面。
"use strict";

const $ = (id) => document.getElementById(id);
const WIZARD = new URLSearchParams(location.search).has("wizard");
let current = null;      // GET /v1/settings 的內容（不含金鑰）
let templates = [];
let editingTpl = null;   // null＝新增；字串＝修改中的模板名稱

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function api(path, opts = {}) {
  const resp = await fetch(path, opts);
  const isJson = (resp.headers.get("content-type") || "").includes("json");
  const body = isJson ? await resp.json() : await resp.text();
  if (!resp.ok) throw new Error((body && body.detail) || `HTTP ${resp.status}`);
  return body;
}

function msg(text, bad = false) { const m = $("save-msg"); m.textContent = text; m.className = bad ? "bad" : ""; }

// ---- 單選卡片：選到的才展開子欄位 ----

function syncChoices() {
  document.querySelectorAll(".choice").forEach((label) => {
    const radio = label.querySelector("input[type=radio]");
    label.classList.toggle("on", radio.checked);
  });
  document.querySelectorAll(".sub-host .sub").forEach((sub) => sub.classList.toggle("on", sub._radio.checked));
}

// 精靈：整理方式三個選項排成一列，各選項的欄位搬到選項列下方（只顯示選中的那個），避免左欄過高、右欄留白
if (WIZARD) {
  const section = $("sec-llm");
  const labels = [...section.querySelectorAll(":scope > label.choice")];
  const row = document.createElement("div");
  row.className = "choice-row";
  const host = document.createElement("div");
  host.className = "sub-host";
  labels[0].before(row);
  row.after(host);
  labels.forEach((label) => {
    row.append(label);
    const sub = label.querySelector(".sub");
    if (sub) { sub._radio = label.querySelector("input[type=radio]"); host.append(sub); }
  });
}
document.querySelectorAll(".choice input[type=radio]").forEach((r) => r.addEventListener("change", syncChoices));
document.querySelectorAll(".choice .sub").forEach((s) => s.addEventListener("click", (e) => e.stopPropagation()));

// ---- 載入 ----

async function load() {
  const [settings, status, tpls] = await Promise.all([api("/v1/settings"), api("/v1/status"), api("/v1/templates")]);
  current = settings; templates = tpls;

  const llm = settings.llm;
  const llmType = !llm ? "none" : llm.type;
  document.querySelector(`input[name=llm][value=${llmType}]`).checked = true;
  if (llm && llm.type === "gemini") $("gemini-model").value = llm.model || "gemini-2.5-pro";
  if (llm && llm.type === "openai") { $("openai-url").value = llm.base_url || ""; $("openai-model").value = llm.model || ""; }
  describeDestination("openai-url", "openai-dest", "逐字稿");
  if (llmType === "openai") refreshLocalModels();

  const asr = settings.asr || { type: "local", model: "small" };
  document.querySelector(`input[name=asr][value=${asr.type}]`).checked = true;
  if (asr.type === "openai") { $("asr-url").value = asr.base_url || ""; $("asr-model").value = asr.model || "whisper-1"; }
  $("asr-intro").value = asr.intro || "";
  describeAudio();
  showKeyState();
  await renderModels(asr.type === "local" ? (asr.model || "small") : "small");

  renderTemplates();
  $("storage-dir").value = settings.storage_dir;
  $("keep-copy").checked = settings.keep_audio_copy;
  $("auto-extract").checked = settings.auto_extract !== false;
  $("watch-dir").value = settings.watch_dir || "";
  $("port").value = settings.port;
  $("autostart").checked = settings.autostart;
  syncChoices();
  if (status.config_error && !WIZARD) msg(`目前設定有問題：${status.config_error}`, true);
}

// ---- 依服務位址即時說明資料去向（地端或雲端）----

function isLocalHost(host) {
  if (host === "localhost" || host.endsWith(".local") || host === "[::1]") return true;
  const m = host.match(/^(\d+)\.(\d+)\.(\d+)\.(\d+)$/);
  if (!m) return false;
  const [a, b] = [Number(m[1]), Number(m[2])];
  return a === 127 || a === 10 || (a === 192 && b === 168) || (a === 172 && b >= 16 && b <= 31);
}

function hostOf(inputId) {
  try { return new URL($(inputId).value.trim()).hostname.toLowerCase(); } catch { return ""; }
}

function describeDestination(inputId, hintId, what) {
  const host = hostOf(inputId);
  if (!host) $(hintId).textContent = "";
  else $(hintId).textContent = isLocalHost(host)
    ? `地端位址（${host}）：${what}不離開這台電腦或工廠內網`
    : `雲端位址：${what}會送到 ${host}`;
}
$("openai-url").addEventListener("input", () => { describeDestination("openai-url", "openai-dest", "逐字稿"); showKeyState(); });

// 整理方式裡提到錄音的句子，跟著「轉錄模型」目前的選擇變：改用遠端轉錄時，錄音檔確實會送出去

function describeAudio() {
  describeDestination("asr-url", "asr-dest", "錄音檔");
  const remote = document.querySelector("input[name=asr]:checked").value === "openai";
  if (!remote) {
    $("audio-dest").innerHTML = "錄音只在本機轉成逐字稿，<b>錄音檔不會送出</b>";
    $("audio-dest-none").textContent = "錄音與逐字稿皆留在本機";
    $("audio-dest-gemini").textContent = "錄音不送出";
    return;
  }
  const host = hostOf("asr-url");
  const where = !host ? "「轉錄模型」填的位址"
    : isLocalHost(host) ? ` ${host}（地端位址，不離開這台電腦或工廠內網）` : ` ${host}`;
  $("audio-dest").innerHTML = `<b>錄音檔會送到${esc(where)}</b>，由該服務轉成逐字稿`;
  $("audio-dest-none").textContent = `錄音檔會送到${where}，逐字稿不送去整理`;
  $("audio-dest-gemini").textContent = `錄音檔會送到${where}`;
}
$("asr-url").addEventListener("input", () => { describeAudio(); showKeyState(); });
document.querySelectorAll("input[name=asr]").forEach((r) => r.addEventListener("change", describeAudio));

// ---- 地端模型清單：只有地端位址才向服務查詢；雲端位址不發出任何查詢、維持手動輸入 ----
// 伺服器端（/v1/llm/models）會再判斷一次地端，這裡只是不送出無謂的請求。金鑰只帶畫面上當下填的。

let modelTicket = 0;  // 位址連續變動時，只採用最後一次查詢的結果
async function refreshLocalModels() {
  const url = $("openai-url").value.trim();
  const list = $("openai-models"), state = $("openai-models-state");
  const ticket = ++modelTicket;
  let host = "";
  try { host = new URL(url).hostname.toLowerCase(); } catch { list.innerHTML = ""; state.textContent = ""; return; }
  if (!isLocalHost(host)) { list.innerHTML = ""; state.textContent = "；雲端位址不自動查詢模型"; return; }
  state.textContent = "；查詢模型中…";
  try {
    const r = await api("/v1/llm/models", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ base_url: url, api_key: $("openai-key").value.trim() || null }) });
    if (ticket !== modelTicket) return;
    list.innerHTML = r.models.map((m) => `<option value="${esc(m)}">`).join("");
    state.textContent = r.models.length ? `；找到 ${r.models.length} 個模型，可下拉選取` : "；服務上沒有模型";
  } catch (err) {
    if (ticket !== modelTicket) return;
    list.innerHTML = "";
    state.textContent = `；查不到模型（${err.message}）`;
  }
}
let modelTimer = null;
$("openai-url").addEventListener("input", () => { clearTimeout(modelTimer); modelTimer = setTimeout(refreshLocalModels, 600); });
$("openai-refresh").addEventListener("click", (e) => { e.preventDefault(); refreshLocalModels(); });
document.querySelector("input[name=llm][value=openai]").addEventListener("change", refreshLocalModels);

// ---- 轉錄模型 ----

let selectedModel = "small";
async function renderModels(selected) {
  selectedModel = selected || selectedModel;
  const models = await api("/v1/models");
  const STATE = { ready: "已下載", missing: "未下載", downloading: "下載中…" };
  $("models").innerHTML = models.map((m) => `
    <tr><td><label class="inline"><input type="radio" name="model" value="${esc(m.name)}" ${m.name === selectedModel ? "checked" : ""}> <b>${esc(m.name)}</b></label></td>
      <td class="hint">${esc(m.size)}｜${esc(m.note)}</td>
      <td>${esc(STATE[m.state] || m.state)}</td>
      <td>${m.state === "missing" || m.state.startsWith("error") ? `<button class="small" data-download="${esc(m.name)}">下載</button>` : ""}</td></tr>`).join("");
  if (models.some((m) => m.state === "downloading")) setTimeout(() => renderModels(), 2000);
}
$("models").addEventListener("change", (e) => { if (e.target.name === "model") selectedModel = e.target.value; });
$("models").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-download]");
  if (!b) return;
  e.preventDefault();
  try { await api(`/v1/models/${encodeURIComponent(b.dataset.download)}/download`, { method: "POST" }); }
  catch (err) { msg(`下載失敗：${err.message}`, true); }
  renderModels();
});

// ---- 模板 ----

function renderTemplates() {
  $("template-select").innerHTML = templates.map((t) =>
    `<option ${t.name === current.template ? "selected" : ""}>${esc(t.name)}</option>`).join("");
  $("tpl-list").innerHTML = templates.map((t) => `
    <div class="tpl"><b>${esc(t.name)}</b>${t.builtin ? ' <span class="badge">內建</span>' : ""}
      <span class="hint">${esc(t.fields.map((f) => f.label).join("／"))}</span>
      ${t.builtin ? "" : `<button class="ghost small" data-edit-tpl="${esc(t.name)}">修改</button>
        <button class="ghost small" data-del-tpl="${esc(t.name)}">刪除</button>`}</div>`).join("");
}

function fieldRow(f = { key: "", label: "", hint: "" }) {
  return `<tr><td><input class="f-key" value="${esc(f.key)}" placeholder="代號"></td>
    <td><input class="f-label" value="${esc(f.label)}" placeholder="名稱"></td>
    <td><input class="f-hint" value="${esc(f.hint)}" placeholder="說明"></td>
    <td><button class="ghost small" data-del-row>✕</button></td></tr>`;
}

function openEditor(t) {
  editingTpl = t ? t.name : null;
  $("tpl-editor").hidden = false;
  $("tpl-name").value = t ? t.name : "";
  $("tpl-name").disabled = !!t;
  $("tpl-context").value = t ? t.context : "";
  $("tpl-fields").innerHTML = (t ? t.fields : [{ key: "", label: "", hint: "" }]).map(fieldRow).join("");
  $("tpl-glossary").value = t ? t.glossary.join("、") : "";
}

$("tpl-new").addEventListener("click", () => openEditor(null));
$("tpl-cancel").addEventListener("click", () => { $("tpl-editor").hidden = true; });
$("tpl-add-field").addEventListener("click", () => $("tpl-fields").insertAdjacentHTML("beforeend", fieldRow()));
$("tpl-fields").addEventListener("click", (e) => { if (e.target.closest("[data-del-row]")) e.target.closest("tr").remove(); });
$("tpl-list").addEventListener("click", async (e) => {
  const edit = e.target.closest("[data-edit-tpl]");
  const del = e.target.closest("[data-del-tpl]");
  if (edit) openEditor(templates.find((t) => t.name === edit.dataset.editTpl));
  if (del) {
    if (!confirm(`刪除模板「${del.dataset.delTpl}」？`)) return;
    try { await api(`/v1/templates/${encodeURIComponent(del.dataset.delTpl)}`, { method: "DELETE" }); templates = await api("/v1/templates"); renderTemplates(); }
    catch (err) { msg(err.message, true); }
  }
});
$("tpl-save").addEventListener("click", async () => {
  const body = {
    name: $("tpl-name").value.trim(),
    context: $("tpl-context").value.trim(),
    fields: [...$("tpl-fields").querySelectorAll("tr")].map((tr) => ({
      key: tr.querySelector(".f-key").value.trim(), label: tr.querySelector(".f-label").value.trim(),
      hint: tr.querySelector(".f-hint").value.trim() })),
    glossary: $("tpl-glossary").value.split(/[、,，\n]/).map((s) => s.trim()).filter(Boolean),
  };
  try {
    if (editingTpl) await api(`/v1/templates/${encodeURIComponent(editingTpl)}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    else await api("/v1/templates", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    templates = await api("/v1/templates"); renderTemplates(); $("tpl-editor").hidden = true; msg("模板已儲存");
  } catch (err) { msg(`模板有誤：${err.message}`, true); }
});

// ---- logo ----

$("logo-upload").addEventListener("click", () => $("logo-file").click());
$("logo-file").addEventListener("change", async (e) => {
  const f = e.target.files[0]; e.target.value = "";
  if (!f) return;
  const fd = new FormData(); fd.append("file", f, f.name);
  try { await api("/v1/branding/logo", { method: "PUT", body: fd }); refreshLogo(); msg("logo 已更換"); }
  catch (err) { msg(`logo 上傳失敗：${err.message}`, true); }
});
$("logo-reset").addEventListener("click", async () => {
  await api("/v1/branding/logo", { method: "DELETE" }); refreshLogo(); msg("已還原微兆 logo");
});
function refreshLogo() { const t = Date.now(); $("logo").src = `/v1/branding/logo?t=${t}`; $("logo-preview").src = `/v1/branding/logo?t=${t}`; }

// ---- 金鑰狀態與清除：有存金鑰才顯示「清除」----
// 整理服務只存一把，Gemini 與 OpenAI 相容共用位置；伺服器只把金鑰送給它所屬的服務，這裡把結果說清楚。

const SET_HINT = "已設定（留空＝不變）";
function serviceOf(inputId) {  // 與伺服器 service_of 同格式
  try { return new URL($(inputId).value.trim()).origin; } catch { return null; }
}
function showKeyState() {
  const rows = [
    ["gemini-key", "gemini-key-state", "llm", "gemini", "貼上 Gemini API 金鑰", "已設定金鑰（存在 Windows 認證管理員）。要更換才需重新貼上。"],
    ["openai-key", "openai-key-state", "llm", serviceOf("openai-url"), "", ""],
    ["asr-key", "asr-key-state", "asr", serviceOf("asr-url"), "", ""],
  ];
  for (const [inputId, stateId, slot, service, empty, ownNote] of rows) {
    const set = current[`${slot}_key_set`], owner = current[`${slot}_key_for`];
    const own = set && owner === service;
    $(inputId).placeholder = own ? SET_HINT : empty;
    $(stateId).textContent = !set ? "" : own ? ownNote
      : owner ? `已存的是 ${owner === "gemini" ? "Gemini" : owner} 的金鑰，不會送給這個服務。`
        : "已存的金鑰是舊版留下的，無法確認屬於哪個服務，不會送出；需要金鑰請重新貼上。";
  }
  document.querySelectorAll(".clear-key").forEach((b) => { b.hidden = !current[`${b.dataset.slot}_key_set`]; });
}
document.querySelectorAll(".clear-key").forEach((b) => b.addEventListener("click", async (e) => {
  e.preventDefault();
  const what = b.dataset.slot === "llm" ? "整理服務" : "轉錄服務";
  if (!confirm(`確定清除已存的${what}金鑰？會從這台電腦的 Windows 認證管理員刪除，之後要用需重新貼上。`)) return;
  try {
    const r = await api(`/v1/settings/keys/${b.dataset.slot}`, { method: "DELETE" });
    current = r;
    await load();
    if (r.config_error) msg(`${what}金鑰已清除。目前設定缺金鑰，暫時只轉錄：${r.config_error}`, true);
    else msg(`${what}金鑰已清除`);
  } catch (err) { msg(`清除失敗：${err.message}`, true); }
}));

// ---- 儲存 ----

function collect() {
  const llmType = document.querySelector("input[name=llm]:checked").value;
  let llm = null;
  if (llmType === "gemini") {
    llm = { type: "gemini", model: $("gemini-model").value.trim() || "gemini-2.5-pro" };
    if ($("gemini-key").value.trim()) llm.api_key = $("gemini-key").value.trim();
    else if (current.llm_key_for !== "gemini") throw new Error("選了 Gemini，請貼上金鑰");
  } else if (llmType === "openai") {
    llm = { type: "openai", base_url: $("openai-url").value.trim(), model: $("openai-model").value.trim() };
    if (!llm.base_url || !llm.model) throw new Error("地端服務請填位址與模型名稱");
    if ($("openai-key").value.trim()) llm.api_key = $("openai-key").value.trim();
  }
  const asrType = document.querySelector("input[name=asr]:checked").value;
  const asr = asrType === "local" ? { type: "local", model: selectedModel }
    : { type: "openai", base_url: $("asr-url").value.trim(), model: $("asr-model").value.trim() || "whisper-1" };
  if (asrType === "openai" && $("asr-key").value.trim()) asr.api_key = $("asr-key").value.trim();
  if ($("asr-intro").value.trim()) asr.intro = $("asr-intro").value.trim();
  return {
    ...current, llm, asr,
    template: $("template-select").value || current.template,
    storage_dir: $("storage-dir").value.trim(),
    keep_audio_copy: $("keep-copy").checked,
    auto_extract: $("auto-extract").checked,
    watch_dir: $("watch-dir").value.trim() || null,
    port: Number($("port").value),
    autostart: $("autostart").checked,
  };
}

$("save").addEventListener("click", async () => {
  let body;
  try { body = collect(); } catch (err) { msg(err.message, true); return; }
  try {
    const r = await api("/v1/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    current = r;
    ["gemini-key", "openai-key", "asr-key"].forEach((id) => { $(id).value = ""; });  // 金鑰已存進認證管理員，不留在畫面
    if (r.config_error) { msg(`已儲存，但設定有問題：${r.config_error}`, true); return; }
    if (WIZARD) { location.href = "/ui/index.html"; return; }
    msg("已儲存，立即生效");
    load();
  } catch (err) { msg(`儲存失敗：${err.message}`, true); }
});

// ---- 瀏覽資料夾：只有在小幫手視窗（pywebview）裡才有原生對話框；一般瀏覽器維持手動輸入 ----

function enableBrowse() {
  document.querySelectorAll(".browse").forEach((b) => { b.hidden = false; });
}
window.addEventListener("pywebviewready", enableBrowse);
if (window.pywebview && window.pywebview.api) enableBrowse();
document.querySelectorAll(".browse").forEach((b) => b.addEventListener("click", async () => {
  const input = $(b.dataset.target);
  try {
    const path = await window.pywebview.api.pick_folder(input.value.trim());
    if (path) input.value = path;
  } catch (err) { msg(`無法開啟資料夾選擇：${err}`, true); }
}));

// ---- 分類切換：完整設定頁一次只顯示一類，畫面固定不捲動（精靈模式由樣式表兩區並排）----

function showPane(id) {
  document.querySelectorAll(".settings .card").forEach((c) => c.classList.toggle("on", c.id === id));
  document.querySelectorAll("#set-nav [data-pane]").forEach((b) => b.classList.toggle("on", b.dataset.pane === id));
}
$("set-nav").addEventListener("click", (e) => { const b = e.target.closest("[data-pane]"); if (b) showPane(b.dataset.pane); });
showPane("sec-llm");

// ---- 精靈模式 ----

if (WIZARD) {
  document.body.classList.add("wizard");
  $("wizard-intro").hidden = false;
  $("page-title").textContent = "第一次設定";
  $("save").textContent = "完成，開始使用";
  $("back").hidden = true;
}

load().catch((err) => msg(`讀取設定失敗：${err.message}`, true));
