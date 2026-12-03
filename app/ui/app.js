// 主畫面。原生 JS，所有資料經本機 API。
// 來自紀錄的文字一律經 esc() 再放進畫面，避免錄音內容被當成 HTML 執行。
"use strict";

const $ = (id) => document.getElementById(id);
const state = { records: [], selected: null, checked: new Set(), editing: null, llm: null };

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function api(path, opts = {}) {
  const resp = await fetch(path, opts);
  const isJson = (resp.headers.get("content-type") || "").includes("json");
  const body = isJson ? await resp.json() : await resp.text();
  if (!resp.ok) throw new Error((body && body.detail) || (body && body.error && body.error.message) || `HTTP ${resp.status}`);
  return body;
}

const STATUS = {
  queued: ["處理中", ""], ok: ["完成", "ok"], extract_skipped: ["未整理", ""],
  transcribe_failed: ["轉錄失敗", "bad"], extract_failed: ["整理失敗", "bad"],
};
const badge = (status) => { const [t, c] = STATUS[status] || [status, ""]; return `<span class="badge ${c}">${t}</span>`; };
const fmtTime = (iso) => (iso || "").replace("T", " ").slice(5, 16);
const labelOf = (rec, key) => (rec.labels && rec.labels[key]) || key;

// ---- 狀態列 ----

async function refreshStatus() {
  try {
    const s = await api("/v1/status");
    if (s.first_run) { location.href = "/ui/settings.html?wizard=1"; return; }  // 第一次啟動走精靈
    state.llm = s.llm;  // 重新整理鈕要知道有沒有整理後端
    const asrOk = (s.asr_state || "").startsWith("已載入");
    const asrBad = (s.asr_state || "").includes("失敗") || s.asr_state === "無法啟動";
    $("status").innerHTML =
      `<span class="dot ${asrOk ? "ok" : asrBad ? "bad" : ""}"></span>轉錄：${esc(s.asr_state)}` +
      `<span class="dot ${s.llm ? "ok" : ""}"></span>整理：${s.llm ? esc(s.llm) : "未設定（只轉錄）"}` +
      (s.queue ? `　排隊 ${s.queue} 段` : "");
    const banner = $("banner");
    if (s.config_error) { banner.hidden = false; banner.textContent = `設定有問題：${s.config_error}`; }
    else banner.hidden = true;
  } catch (e) {
    $("status").textContent = `無法連線本機服務：${e.message}`;
  }
}

// ---- 紀錄清單 ----

function snippet(rec) {
  const r = rec.result;
  if (r.status === "queued") return "處理中…";
  const edits = rec.edits || {};
  const first = Object.entries(r.fields || {}).find(([k, v]) => v.text || edits[k]);
  if (first) return edits[first[0]] ? edits[first[0]].text : first[1].text;  // 有人工修正就顯示修正後的
  return (r.transcript && r.transcript.text) || r.error || "";
}

function renderList() {
  const ul = $("records");
  if (!state.records.length) { ul.innerHTML = '<li class="empty">還沒有紀錄</li>'; return; }
  ul.innerHTML = state.records.map((rec) => `
    <li data-id="${esc(rec.id)}" class="${rec.id === state.selected ? "sel" : ""}">
      <input type="checkbox" data-check="${esc(rec.id)}" ${state.checked.has(rec.id) ? "checked" : ""} title="勾選以整理或匯出 CSV">
      <div class="meta"><div class="time">${esc(fmtTime(rec.created_at))}　${badge(rec.result.status)}</div>
      <div class="snip">${esc(snippet(rec))}</div></div>
    </li>`).join("");
  syncCheckedButtons();
}

function syncCheckedButtons() {
  $("export-csv").disabled = state.checked.size === 0;
  $("extract-checked").disabled = state.checked.size === 0;
}

// ---- 重跑 ----
// busy＝本次執行正在排隊或處理中；寫著 queued 但 busy 為 false 是上次程式中斷留下的，可以重跑。

const hasTranscript = (rec) => !!(rec.result.transcript && String(rec.result.transcript.text || "").trim());
const canReextract = (rec) => !rec.busy && hasTranscript(rec);
const hasCopy = (rec) => !!(rec.audio && rec.audio.copy);
const editCount = (rec) => Object.keys(rec.edits || {}).length;

async function rerun(rec, path, what) {
  const n = editCount(rec);
  if (n && !confirm(`這筆有 ${n} 欄人工修正，${what}會清掉，要繼續嗎？`)) return;
  try {
    const updated = await api(`/v1/cases/${rec.id}/${path}`, { method: "POST" });
    Object.assign(rec, updated);
    state.editing = null;
    renderDetail(rec); renderList();
  } catch (e) { alert(`無法${what}：${e.message}`); }
}

$("extract-checked").addEventListener("click", async () => {
  const picked = state.records.filter((r) => state.checked.has(r.id));
  if (!state.llm) { alert("還沒有設定整理方式，請先到「設定」選擇整理後端。"); return; }
  const ok = picked.filter(canReextract);
  let skipped = picked.length - ok.length;
  if (!ok.length) { alert(`勾選的 ${picked.length} 筆都不能整理（沒有逐字稿，或正在處理中）。`); return; }
  const edited = ok.filter((r) => editCount(r) > 0).length;
  if (edited && !confirm(`其中 ${edited} 筆有人工修正，重新整理會清掉，要繼續嗎？`)) return;
  let sent = 0;
  for (const rec of ok) {
    try { await api(`/v1/cases/${rec.id}/reextract`, { method: "POST" }); sent++; }
    catch { skipped++; }  // 送出前一刻才開始處理等情況：伺服器回 409，算略過
  }
  flash(`已送出 ${sent} 筆重新整理` + (skipped ? `，略過 ${skipped} 筆（沒有逐字稿或正在處理中）` : ""));
  await refreshList();
});

async function refreshList() {
  try {
    state.records = await api("/v1/cases?limit=100");
    for (const id of [...state.checked]) if (!state.records.some((r) => r.id === id)) state.checked.delete(id);
    renderList();
    if (state.selected && !state.editing) {
      const rec = state.records.find((r) => r.id === state.selected);
      if (rec) renderDetail(rec); else { state.selected = null; $("detail").innerHTML = '<div class="placeholder">選一筆紀錄來看逐字稿與整理結果</div>'; }
    }
  } catch (e) { /* 狀態列會顯示連線問題 */ }
}

$("records").addEventListener("click", (ev) => {
  const check = ev.target.closest("[data-check]");
  if (check) {
    const id = check.dataset.check;
    check.checked ? state.checked.add(id) : state.checked.delete(id);
    syncCheckedButtons();
    return;
  }
  const li = ev.target.closest("li[data-id]");
  if (!li) return;
  state.selected = li.dataset.id;
  state.editing = null;
  renderList();
  renderDetail(state.records.find((r) => r.id === state.selected));
});

$("export-csv").addEventListener("click", () => {
  const ids = state.records.filter((r) => state.checked.has(r.id)).map((r) => r.id);  // 依畫面順序
  if (ids.length) download(`/v1/export.csv?ids=${encodeURIComponent(ids.join(","))}`);
});

function download(url) {
  const a = document.createElement("a");
  a.href = url; a.download = ""; document.body.appendChild(a); a.click(); a.remove();
}

// ---- 點原句播放：從原句所在段落開頭播，播到段落結尾自動停 ----
// 播放器放在頁面層級、只有一個：詳情區塊每次重新整理都會重畫，放裡面會被砍掉、播到一半中斷。
// webm（瀏覽器錄的）讀不到總長度，所以不做依總長度的進度條；跳轉本身可行。

const player = new Audio();
player.preload = "auto";
let playing = null;  // { id, key, end }

function playButton(rec, key, value) {
  if (!value.span || !(rec.audio && rec.audio.copy)) return "";  // 沒有區間或沒有錄音副本就不顯示
  const on = playing && playing.id === rec.id && playing.key === key;
  return ` <button class="ghost small play" data-play="${esc(key)}" title="從原句所在段落播放">${on ? "■ 停止" : "▶ 聽原句"}</button>`;
}

function stopPlaying() {
  player.pause();
  if (!playing) return;
  playing = null;
  const rec = state.records.find((r) => r.id === state.selected);
  if (rec && !state.editing) renderDetail(rec);
}
player.addEventListener("timeupdate", () => { if (playing && player.currentTime >= playing.end) stopPlaying(); });
player.addEventListener("ended", stopPlaying);

async function playQuote(rec, key) {
  if (playing && playing.id === rec.id && playing.key === key) { stopPlaying(); return; }
  const [start, end] = rec.result.fields[key].span;
  const src = new URL(`/v1/cases/${rec.id}/audio`, location.href).href;
  try {
    if (player.src !== src) {
      player.src = src;
      await new Promise((ok, bad) => { player.onloadedmetadata = ok; player.onerror = () => bad(new Error("錄音檔讀取失敗")); });
    }
    player.currentTime = start;
    playing = { id: rec.id, key, end };
    renderDetail(rec);
    await player.play();
  } catch (e) { playing = null; renderDetail(rec); flash(`無法播放：${e.message}`); }
}

// ---- 詳細內容 ----

function fieldHtml(rec, key, value) {
  const r = rec.result;
  const edit = (rec.edits || {})[key];
  const label = esc(labelOf(rec, key));
  if (state.editing === key) {
    return `<div class="field"><div class="f-head"><span class="label">${label}</span></div>
      <textarea id="edit-box" rows="2">${esc(edit ? edit.text : value.text)}</textarea>
      <div class="f-edit-actions"><button class="primary small" data-save="${esc(key)}">儲存</button>
      <button class="small" data-cancel>取消</button></div></div>`;
  }
  // 被清空／未提及的欄位也能人工補（整理不保證每欄都抓得到；安裝說明常見問題已承諾「可以按修正自己補上」）
  const empty = r.dropped.includes(key) ? "dropped" : r.missing.includes(key) ? "missing" : null;
  if (empty && edit) {
    return `<div class="field"><div class="f-head"><span class="label">${label}</span>
        <span class="badge edited">人工補上</span><span class="spacer"></span>
        <button class="ghost small" data-edit="${esc(key)}">修正</button></div>
      <div class="f-text">${esc(edit.text)}</div>
      <div class="f-orig">原始整理：${empty === "dropped" ? "被清空（原句在逐字稿裡找不到）" : "未提及"}（${esc(fmtTime(edit.at))} 補上）</div></div>`;
  }
  if (empty === "dropped") {
    return `<div class="field dropped"><div class="f-head"><span class="label">${label}</span><span class="badge bad">被清空</span>
        <span class="spacer"></span><button class="ghost small" data-edit="${esc(key)}">補上</button></div>
      <div class="f-note">模型給的原句在逐字稿裡找不到，已清空（不採用沒有出處的內容）</div></div>`;
  }
  if (empty === "missing") {
    return `<div class="field missing"><div class="f-head"><span class="label">${label}</span><span class="badge">未提及</span>
        <span class="spacer"></span><button class="ghost small" data-edit="${esc(key)}">補上</button></div>
      <div class="f-note">錄音裡沒有講到，或整理沒抓到；可以按「補上」自己填</div></div>`;
  }
  const text = edit ? edit.text : value.text;
  return `<div class="field"><div class="f-head"><span class="label">${label}</span>
      ${edit ? '<span class="badge edited">已人工修正</span>' : ""}<span class="spacer"></span>
      <button class="ghost small" data-edit="${esc(key)}">修正</button></div>
    <div class="f-text">${esc(text)}</div>
    <div class="f-quote">原句：「${esc(value.quote)}」${playButton(rec, key, value)}</div>
    ${edit ? `<div class="f-orig">原始整理：${esc(value.text)}（${esc(fmtTime(edit.at))} 修正）</div>` : ""}</div>`;
}

function renderDetail(rec) {
  if (!rec) return;
  const r = rec.result;
  const t = r.transcript;
  const fields = Object.entries(r.fields || {});
  $("detail").innerHTML = `
    <div class="print-only print-head"><img src="/v1/branding/logo" alt="logo"><span>語音紀錄　${esc(rec.id)}</span></div>
    <div class="d-head"><h1>${esc(fmtTime(rec.created_at))} 的紀錄</h1>${badge(r.status)}</div>
    <div class="d-sub">模板：${esc(r.template)}${t ? `　轉錄 ${esc(t.seconds)} 秒（${esc(t.backend)}）` : ""}${r.llm_backend ? `　整理：${esc(r.llm_backend)}` : ""}</div>
    ${r.error ? `<div class="d-error">${esc(r.error)}</div>` : ""}
    ${r.status === "queued" ? (rec.busy ? '<div class="processing">處理中，完成後自動顯示…</div>'
      : `<div class="processing">上次處理被中斷（程式關閉時還沒做完）${hasCopy(rec) || hasTranscript(rec) ? "，可以用下方按鈕再跑一次" : "，這筆沒有保存錄音副本，請重新丟一次錄音"}</div>`) : ""}
    <div class="actions">
      <button class="small" data-copy-all ${fields.length || t ? "" : "disabled"}>複製全部</button>
      <button class="small" data-export="md">匯出 Markdown</button>
      <button class="small" data-export="json">匯出 JSON</button>
      <button class="small" data-print>列印／存成 PDF</button>
      ${hasTranscript(rec) ? `<button class="small" data-reextract ${canReextract(rec) && state.llm ? "" : "disabled"}
        title="${state.llm ? "沿用逐字稿，用目前的整理方式重新整理" : "還沒有設定整理方式"}">重新整理</button>` : ""}
      ${hasCopy(rec) ? `<button class="small" data-retranscribe ${rec.busy ? "disabled" : ""}
        title="用目前的轉錄模型從錄音重新轉錄">重新轉錄</button>` : ""}
      <button class="ghost small" data-delete>刪除這筆</button>
    </div>
    ${fields.map(([k, v]) => fieldHtml(rec, k, v)).join("")}
    ${t ? `<div class="divider"></div><div class="f-head"><h2>逐字稿</h2><span class="spacer"></span>
      <button class="ghost small" data-copy-transcript>複製</button></div>
      <div class="transcript">${esc(t.text) || '<span class="f-note">（空白）</span>'}</div>` : ""}`;
  if (state.editing) { const box = $("edit-box"); if (box) { box.focus(); box.select(); } }
}

function plainText(rec) {
  const r = rec.result;
  const lines = Object.entries(r.fields || {}).map(([k, v]) => {
    const label = labelOf(rec, k);
    const e = (rec.edits || {})[k];
    if (!e && r.dropped.includes(k)) return `${label}：（被清空）`;
    if (!e && r.missing.includes(k)) return `${label}：（未提及）`;
    return `${label}：${e ? e.text : v.text}${e ? "（已人工修正）" : ""}`;
  });
  if (r.transcript) lines.push("", "逐字稿：", r.transcript.text);
  return lines.join("\n");
}

async function copy(text) {
  try { await navigator.clipboard.writeText(text); flash("已複製"); }
  catch { flash("複製失敗，請手動選取"); }
}

function flash(msg) { const h = $("rec-hint"); h.textContent = msg; setTimeout(() => { if (h.textContent === msg) h.textContent = ""; }, 2000); }

$("detail").addEventListener("click", async (ev) => {
  const rec = state.records.find((r) => r.id === state.selected);
  if (!rec) return;
  const b = ev.target.closest("button");
  if (!b) return;
  if (b.dataset.play) playQuote(rec, b.dataset.play);
  else if (b.dataset.edit) { state.editing = b.dataset.edit; renderDetail(rec); }
  else if (b.hasAttribute("data-cancel")) { state.editing = null; renderDetail(rec); }
  else if (b.dataset.save) {
    try {
      const updated = await api(`/v1/cases/${rec.id}/fields/${encodeURIComponent(b.dataset.save)}`, {
        method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: $("edit-box").value }) });
      Object.assign(rec, updated); state.editing = null; renderDetail(rec); renderList();
    } catch (e) { alert(`儲存失敗：${e.message}`); }
  }
  else if (b.hasAttribute("data-reextract")) rerun(rec, "reextract", "重新整理");
  else if (b.hasAttribute("data-retranscribe")) rerun(rec, "retranscribe", "重新轉錄");
  else if (b.hasAttribute("data-copy-all")) copy(plainText(rec));
  else if (b.hasAttribute("data-copy-transcript")) copy(rec.result.transcript.text);
  else if (b.dataset.export) download(`/v1/cases/${rec.id}/export?format=${b.dataset.export}`);
  else if (b.hasAttribute("data-print")) window.print();  // 網頁內建列印，對話框可選「另存為 PDF」
  else if (b.hasAttribute("data-delete")) {
    if (!confirm("確定刪除這筆紀錄？錄音副本也會一起刪除，無法復原。")) return;
    try { await api(`/v1/cases/${rec.id}`, { method: "DELETE" }); state.selected = null; state.checked.delete(rec.id); await refreshList();
      $("detail").innerHTML = '<div class="placeholder">選一筆紀錄來看逐字稿與整理結果</div>'; }
    catch (e) { alert(`刪除失敗：${e.message}`); }
  }
});

// ---- 拖放與選檔 ----

async function uploadFiles(files) {
  for (const f of files) {
    const fd = new FormData();
    fd.append("file", f, f.name);
    try {
      const r = await api("/v1/cases", { method: "POST", body: fd });
      state.selected = r.id;
      flash(`已送出：${f.name}`);
    } catch (e) { alert(`${f.name} 送出失敗：${e.message}`); }
  }
  await refreshList();
}

const drop = $("drop");
drop.addEventListener("click", () => $("file").click());
drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") $("file").click(); });
$("file").addEventListener("change", (e) => { uploadFiles([...e.target.files]); e.target.value = ""; });
["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", (e) => uploadFiles([...e.dataTransfer.files]));
window.addEventListener("dragover", (e) => e.preventDefault());  // 拖到框外不要讓瀏覽器直接開檔
window.addEventListener("drop", (e) => e.preventDefault());

// ---- 錄音（用網頁的麥克風功能，產生 webm）----

const MAX_RECORD_SECONDS = 600;
const rec = { recorder: null, chunks: [], started: 0, timer: null, stream: null };

function canRecord() {
  return !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
}

function stamp() {
  const d = new Date(), p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
}

function setRecordUi(recording) {
  const b = $("record");
  b.classList.toggle("recording", recording);
  if (!recording) { b.textContent = "● 錄音"; return; }
  const secs = Math.floor((Date.now() - rec.started) / 1000);
  const mm = String(Math.floor(secs / 60)).padStart(2, "0"), ss = String(secs % 60).padStart(2, "0");
  b.textContent = `■ 停止（${mm}:${ss}）`;
  if (secs >= MAX_RECORD_SECONDS) stopRecording();
}

async function startRecording() {
  try {
    rec.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (e) {
    const why = e.name === "NotAllowedError" ? "麥克風權限被拒絕，請到 Windows「設定 → 隱私權 → 麥克風」允許後再試"
      : e.name === "NotFoundError" ? "找不到麥克風，請確認已接上" : `${e.name}: ${e.message}`;
    $("rec-hint").textContent = `無法錄音：${why}`;
    return;
  }
  const type = MediaRecorder.isTypeSupported("audio/webm;codecs=opus") ? "audio/webm;codecs=opus" : "";
  rec.recorder = new MediaRecorder(rec.stream, type ? { mimeType: type } : undefined);
  rec.chunks = [];
  rec.recorder.ondataavailable = (ev) => { if (ev.data && ev.data.size) rec.chunks.push(ev.data); };
  rec.recorder.onstop = () => {
    rec.stream.getTracks().forEach((t) => t.stop());
    clearInterval(rec.timer);
    setRecordUi(false);
    const blob = new Blob(rec.chunks, { type: "audio/webm" });
    if (!blob.size) { $("rec-hint").textContent = "沒有錄到聲音"; return; }
    uploadFiles([new File([blob], `錄音_${stamp()}.webm`, { type: "audio/webm" })]);
  };
  rec.recorder.start(1000);
  rec.started = Date.now();
  rec.timer = setInterval(() => setRecordUi(true), 500);
  setRecordUi(true);
  $("rec-hint").textContent = "錄音中，講完按停止";
}

function stopRecording() {
  if (rec.recorder && rec.recorder.state !== "inactive") rec.recorder.stop();
}

if (canRecord()) {
  $("record").hidden = false;
  $("record").addEventListener("click", () => {
    if (rec.recorder && rec.recorder.state === "recording") stopRecording(); else startRecording();
  });
}

$("open-settings").addEventListener("click", () => { location.href = "/ui/settings.html"; });

// 網址 #紀錄編號 直接選中那一筆
if (location.hash.length > 1) state.selected = decodeURIComponent(location.hash.slice(1));

// ---- 輪詢：有處理中的紀錄時每 2 秒更新，否則每 6 秒 ----

async function tick() {
  await Promise.all([refreshStatus(), refreshList()]);
  const busy = state.records.some((r) => r.busy);  // 中斷留下的 queued 不算，免得永遠 2 秒輪詢
  setTimeout(tick, busy ? 2000 : 6000);
}
tick();
