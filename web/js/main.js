import { apiDelete, apiGet, apiPatch, apiPost, subscribeEvents } from "./api.js";
import {
  groupedCollections,
  renderActivitySheet,
  renderCanvas,
  renderCmdResults,
  renderGroupedSelectOptions,
  renderRail,
  renderSettingsSheet,
  renderStream,
  showToast,
  visibleEpisodes,
} from "./render.js";
import { escapeHtml, looksLikeBiliUploader, looksLikeMediaSource, saveCollapsedGroups, state } from "./state.js";

// ---------- Core Data Loading ----------
async function refreshAll() {
  const [st, cols] = await Promise.all([apiGet("/api/status"), apiGet("/api/collections")]);
  state.status = st;
  state.collections = cols.collections || [];

  if (!state.activeCollectionId && state.collections.length) {
    state.activeCollectionId = state.collections[0].id;
  }
  renderRail();
  renderSettingsSheet();

  if (state.activeCollectionId) {
    await loadCollection(state.activeCollectionId, { autoSelectFirst: !state.activeItemId });
  } else {
    renderStream();
    renderCanvas();
  }
}

async function loadCollection(collectionId, { autoSelectFirst = true } = {}) {
  state.activeCollectionId = collectionId;
  const data = await apiGet(`/api/items?collection_id=${collectionId}`);
  state.items = data.items || [];
  renderRail();
  renderStream();

  if (autoSelectFirst && state.items.length) {
    const firstDone = state.items.find((i) => i.state === "done") || state.items[0];
    await selectEpisode(firstDone.id);
  } else if (state.activeItemId) {
    const stillHere = state.items.find((i) => i.id === state.activeItemId);
    if (stillHere) await selectEpisode(stillHere.id, { preserveScroll: true });
    else {
      state.activeItemId = null;
      state.activeTranscript = null;
      renderCanvas();
    }
  } else {
    renderCanvas();
  }
}

async function selectEpisode(itemId, { preserveScroll = false, highlight = "" } = {}) {
  const switchedItem = state.activeItemId !== itemId;
  state.activeItemId = itemId;
  state.highlightQuery = highlight;
  if (switchedItem) {
    state.editingSegmentIdx = null;
    state.transcriptVersion = "auto";
    closeAudioPlayer();
  }
  renderStream();

  const item = state.items.find((i) => i.id === itemId);
  if (!item || item.state !== "done") {
    state.activeTranscript = null;
    renderCanvas();
    return;
  }

  try {
    const url = `/api/items/${itemId}/transcript?format=${encodeURIComponent(state.format)}&version=${encodeURIComponent(state.transcriptVersion)}`;
    const tr = await apiGet(url);
    state.activeTranscript = tr;
    renderCanvas();
    const scroller = document.querySelector("#canvas-scroll");
    if (!preserveScroll && scroller) {
      if (highlight) {
        const mark = scroller.querySelector("mark");
        if (mark) mark.scrollIntoView({ behavior: "smooth", block: "center" });
        else scroller.scrollTop = 0;
      } else {
        scroller.scrollTop = 0;
      }
    }
  } catch (err) {
    state.activeTranscript = null;
    renderCanvas();
    showToast(err.message);
  }
}

// ---------- Floating Audio Mini-Player (Click Timestamp to Listen) ----------
const audioEl = document.querySelector("#audio-el");
const audioDock = document.querySelector("#audio-dock");
const audioRange = document.querySelector("#audio-range");
const audioTimeEl = document.querySelector("#audio-time");
const audioToggleBtn = document.querySelector("#btn-audio-toggle");
const audioSpeedBtn = document.querySelector("#btn-audio-speed");
const AUDIO_SPEEDS = [1.0, 1.25, 1.5, 2.0];
let audioSpeedIdx = 0;
let loadedAudioItemId = null;

function parseTimestampSec(raw) {
  if (!raw) return 0;
  const parts = String(raw).trim().split(":").map((p) => Number(p));
  if (parts.some((n) => Number.isNaN(n))) return 0;
  if (parts.length === 2) return parts[0] * 60 + parts[1];
  if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
  return 0;
}

function fmtAudioTime(sec) {
  const s = Math.max(0, Math.floor(Number(sec || 0)));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
}

function closeAudioPlayer() {
  if (!audioEl) return;
  audioEl.pause();
  audioEl.removeAttribute("src");
  audioEl.load();
  loadedAudioItemId = null;
  if (audioDock) audioDock.hidden = true;
}

function playItemAtTimestamp(itemId, timestampStr) {
  if (!audioEl || !audioDock) return;
  const targetSec = parseTimestampSec(timestampStr);
  audioDock.hidden = false;

  const seekAndPlay = () => {
    try {
      audioEl.currentTime = Math.max(0, targetSec);
    } catch {}
    audioEl.playbackRate = AUDIO_SPEEDS[audioSpeedIdx];
    audioEl.play().catch(() => {});
  };

  if (loadedAudioItemId !== itemId) {
    loadedAudioItemId = itemId;
    audioEl.src = `/api/items/${itemId}/audio`;
    audioEl.addEventListener("loadedmetadata", seekAndPlay, { once: true });
    audioEl.load();
  } else {
    seekAndPlay();
  }
}

if (audioEl) {
  audioEl.addEventListener("play", () => { audioToggleBtn.textContent = "⏸"; });
  audioEl.addEventListener("pause", () => { audioToggleBtn.textContent = "▶"; });
  audioEl.addEventListener("timeupdate", () => {
    const dur = audioEl.duration || 0;
    const cur = audioEl.currentTime || 0;
    if (dur > 0 && !audioRange.matches(":active")) {
      audioRange.max = String(dur);
      audioRange.value = String(cur);
    }
    audioTimeEl.textContent = `${fmtAudioTime(cur)} / ${fmtAudioTime(dur)}`;
  });
  audioToggleBtn.addEventListener("click", () => {
    if (audioEl.paused) audioEl.play().catch(() => {});
    else audioEl.pause();
  });
  document.querySelector("#btn-audio-back").addEventListener("click", () => {
    audioEl.currentTime = Math.max(0, (audioEl.currentTime || 0) - 5);
  });
  document.querySelector("#btn-audio-fwd").addEventListener("click", () => {
    audioEl.currentTime = Math.min(audioEl.duration || 0, (audioEl.currentTime || 0) + 5);
  });
  audioRange.addEventListener("input", () => {
    audioEl.currentTime = Number(audioRange.value || 0);
  });
  audioSpeedBtn.addEventListener("click", () => {
    audioSpeedIdx = (audioSpeedIdx + 1) % AUDIO_SPEEDS.length;
    audioEl.playbackRate = AUDIO_SPEEDS[audioSpeedIdx];
    audioSpeedBtn.textContent = `${AUDIO_SPEEDS[audioSpeedIdx]}x`;
  });
  document.querySelector("#btn-audio-close").addEventListener("click", closeAudioPlayer);
}

// ---------- Sheet Helpers ----------
function toggleSheet(name, open) {
  document.querySelector(`#${name}-backdrop`).hidden = !open;
  document.querySelector(`#${name}-sheet`).hidden = !open;
}

function closeAllOverlays() {
  closeCmdPalette();
  hideContextMenu();
  for (const name of ["activity", "settings", "col", "export", "item", "move"]) {
    toggleSheet(name, false);
  }
}

// ---------- Safe Context Menu (Items & Collections) ----------
const ctxMenu = document.querySelector("#ctx-menu");
let ctxHandlers = [];

function hideContextMenu() {
  if (ctxMenu) ctxMenu.hidden = true;
  ctxHandlers = [];
}

function showContextMenu(x, y, entries) {
  ctxHandlers = entries;
  ctxMenu.innerHTML = entries.map((entry, idx) => {
    if (entry.sep) return `<div class="ctx-sep"></div>`;
    const cls = entry.danger ? "ctx-item danger" : "ctx-item";
    return `<button class="${cls}" data-ctx-idx="${idx}" type="button" ${entry.disabled ? "disabled" : ""}>${entry.label}</button>`;
  }).join("");
  ctxMenu.hidden = false;
  const rect = ctxMenu.getBoundingClientRect();
  const clampedX = Math.min(x, window.innerWidth - rect.width - 10);
  const clampedY = Math.min(y, window.innerHeight - rect.height - 10);
  ctxMenu.style.left = `${Math.max(8, clampedX)}px`;
  ctxMenu.style.top = `${Math.max(8, clampedY)}px`;
}

ctxMenu.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-ctx-idx]");
  if (!btn || btn.disabled) return;
  const entry = ctxHandlers[Number(btn.dataset.ctxIdx)];
  hideContextMenu();
  if (entry?.action) await entry.action();
});

document.addEventListener("click", (e) => {
  if (!ctxMenu.hidden && !e.target.closest("#ctx-menu")) hideContextMenu();
});

let editingItemId = null;
let movingItemIds = [];

function openItemEditSheet(item) {
  editingItemId = item.id;
  document.querySelector("#item-title-input").value = item.title || "";
  document.querySelector("#item-order-input").value = item.episode_order || "";
  toggleSheet("item", true);
  requestAnimationFrame(() => document.querySelector("#item-title-input").focus());
}

function openMoveSheet(itemIds, label = "") {
  movingItemIds = itemIds;
  document.querySelector("#move-sheet-title").textContent = label || `移动 ${itemIds.length} 个条目到合集`;
  const sel = document.querySelector("#move-target-select");
  sel.innerHTML = renderGroupedSelectOptions(state.activeCollectionId, false);
  toggleSheet("move", true);
}

async function deleteItemWithConfirm(item) {
  if (!window.confirm(`确定要从声笺中删除「${item.title}」吗？\n（仅移除声笺记录与 v2 产物，不会触碰原 B-TQ 文件）`)) return;
  try {
    await apiDelete(`/api/items/${item.id}`);
    if (state.activeItemId === item.id) {
      state.activeItemId = null;
      state.activeTranscript = null;
    }
    showToast("条目已删除");
    await refreshAll();
  } catch (err) {
    showToast(err.message);
  }
}

async function deleteCollectionWithConfirm(col) {
  if (!window.confirm(`确定要删除合集「${col.name}」及其索引记录吗？\n（原 B-TQ 文件不受影响）`)) return;
  try {
    await apiDelete(`/api/collections/${col.id}`);
    if (state.activeCollectionId === col.id) {
      state.activeCollectionId = null;
      state.activeItemId = null;
      state.activeTranscript = null;
    }
    toggleSheet("col", false);
    showToast("合集已删除");
    await refreshAll();
  } catch (err) {
    showToast(err.message);
  }
}

// ---------- ⌘K Command, Full-Text Search & Capture Palette ----------
function defaultCommands() {
  return [
    { kind: "cmd", id: "upload", title: "导入本地音视频文件", subtitle: "选择 .m4a / .mp3 / .wav / .mp4 并入队转录", badge: "本地" },
    { kind: "cmd", id: "new_col", title: "新建合集", subtitle: "创建空白合集或绑定 B 站收藏夹 / UP 来源", badge: "合集" },
    { kind: "cmd", id: "export", title: "无截断导出当前合集", subtitle: "支持按篇拆分 .md / .txt 或合并单文件", badge: "导出" },
    { kind: "cmd", id: "activity", title: "打开后台任务与日志", subtitle: "查看下载/转录进度、中止或重试失败项", badge: "任务" },
    { kind: "cmd", id: "output", title: "在 Finder 中打开输出文稿目录", subtitle: state.status?.output_dir || "", badge: "目录" },
    { kind: "cmd", id: "settings", title: "打开系统与连接设置", subtitle: "听悟连接、B 站 Cookie、缓存策略与环境自检", badge: "设置" },
  ];
}

function openCmdPalette() {
  state.cmdOpen = true;
  document.querySelector("#cmd-backdrop").hidden = false;
  document.querySelector("#cmd-palette").hidden = false;
  const input = document.querySelector("#cmd-input");
  input.value = "";
  document.querySelector("#cmd-capture").hidden = true;
  document.querySelector("#cmd-uploader").hidden = true;
  document.querySelector("#cmd-mode-icon").textContent = "⌕";
  state.cmdResults = defaultCommands();
  state.cmdSelectedIdx = 0;
  renderCmdResults();
  requestAnimationFrame(() => input.focus());
}

function closeCmdPalette() {
  state.cmdOpen = false;
  document.querySelector("#cmd-backdrop").hidden = true;
  document.querySelector("#cmd-palette").hidden = true;
}

let cmdSearchTimer = null;
let cmdUploaderGroups = [];
let cmdUploaderName = "";

async function loadUploaderGroupsInCmd(rawQuery) {
  const titleEl = document.querySelector("#cmd-up-title");
  const subEl = document.querySelector("#cmd-up-sub");
  const listEl = document.querySelector("#cmd-up-groups");
  titleEl.textContent = "正在读取 UP 主官方分组…";
  subEl.textContent = "收藏夹 / 合集 / 系列";
  listEl.innerHTML = `<div class="muted" style="padding:14px;text-align:center">正在拉取 B 站官方分组…</div>`;
  cmdUploaderGroups = [];
  cmdUploaderName = "";
  try {
    const data = await apiGet(`/api/bilibili/uploader?q=${encodeURIComponent(rawQuery)}`);
    cmdUploaderGroups = data.groups || [];
    cmdUploaderName = data.uploader || "";
    titleEl.textContent = `${data.uploader || rawQuery} · ${cmdUploaderGroups.length} 个官方分组`;
    subEl.textContent = "勾选想导入或补齐的分组";
    if (!cmdUploaderGroups.length) {
      listEl.innerHTML = `<div class="muted" style="padding:14px;text-align:center">未发现公开收藏夹或合集分组</div>`;
      return;
    }
    listEl.innerHTML = cmdUploaderGroups.map((g, idx) => {
      const done = g.local_done_count || 0;
      const total = g.count || 0;
      let statusTag = `<span class="tag">新分组</span>`;
      if (g.local_collection_id) {
        if (done >= total) statusTag = `<span class="tag accent">已完整 ${done}/${total}</span>`;
        else statusTag = `<span class="tag warn">可补 ${total - done} 集 (${done}/${total})</span>`;
      }
      return `
        <label class="up-group-row">
          <input type="checkbox" data-up-idx="${idx}" />
          <span class="tag">${escapeHtml(g.kind_label || "分组")}</span>
          <span class="up-group-title" title="${escapeHtml(g.title)}">${escapeHtml(g.title)}</span>
          <span class="up-group-meta">${total} 集</span>
          ${statusTag}
        </label>
      `;
    }).join("");
  } catch (err) {
    titleEl.textContent = "读取 UP 分组失败";
    listEl.innerHTML = `<div class="muted" style="padding:14px;color:var(--danger)">${escapeHtml(err.message)}</div>`;
  }
}

document.querySelector("#btn-cmd-up-import").addEventListener("click", async () => {
  const checked = Array.from(document.querySelectorAll("#cmd-up-groups input[data-up-idx]:checked"))
    .map((el) => cmdUploaderGroups[Number(el.dataset.upIdx)])
    .filter(Boolean);
  if (!checked.length) return showToast("请先勾选至少一个分组");

  const btn = document.querySelector("#btn-cmd-up-import");
  const autoRun = document.querySelector("#cmd-up-autorun").checked;
  const engine = state.status?.settings?.default_engine || "tingwu";
  btn.disabled = true;
  btn.textContent = `导入中 (0/${checked.length})…`;

  let totalNew = 0;
  let totalSkipped = 0;
  let lastColId = null;
  try {
    for (let i = 0; i < checked.length; i += 1) {
      const grp = checked[i];
      btn.textContent = `导入中 (${i + 1}/${checked.length})…`;
      const res = await apiPost("/api/capture/url", {
        url: grp.source_url,
        source_type: grp.source_type,
        collection_id: grp.local_collection_id || null,
        collection_name: grp.local_collection_id ? null : grp.title,
        group_name: cmdUploaderName || null,
        auto_run: autoRun,
        engine,
      });
      totalNew += res.new_count || 0;
      totalSkipped += res.already_done_elsewhere || 0;
      lastColId = res.collection?.id || lastColId;
    }
    closeCmdPalette();
    showToast(
      `已导入 ${checked.length} 个分组：新增 ${totalNew} 条` +
      (totalSkipped ? `（自动跳过其他合集已转录 ${totalSkipped} 条）` : ""),
    );
    await refreshAll();
    if (lastColId) await loadCollection(lastColId);
  } catch (err) {
    showToast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "导入选中分组";
  }
});

document.querySelector("#cmd-input").addEventListener("input", (e) => {
  const val = e.target.value.trim();
  const isUploader = looksLikeBiliUploader(val);
  const isUrl = looksLikeMediaSource(val);
  document.querySelector("#cmd-uploader").hidden = !isUploader;
  document.querySelector("#cmd-capture").hidden = !isUrl;
  document.querySelector("#cmd-mode-icon").textContent = (isUploader || isUrl) ? "↓" : "⌕";

  if (isUploader) {
    state.cmdResults = [];
    document.querySelector("#cmd-results").innerHTML = "";
    clearTimeout(cmdSearchTimer);
    cmdSearchTimer = setTimeout(() => loadUploaderGroupsInCmd(val), 240);
    return;
  }

  if (isUrl) {
    state.cmdResults = [];
    document.querySelector("#cmd-results").innerHTML = "";
    return;
  }

  if (!val) {
    state.cmdResults = defaultCommands();
    state.cmdSelectedIdx = 0;
    renderCmdResults();
    return;
  }

  clearTimeout(cmdSearchTimer);
  cmdSearchTimer = setTimeout(async () => {
    try {
      const data = await apiGet(`/api/search?q=${encodeURIComponent(val)}&limit=25`);
      state.cmdResults = (data.results || []).map((r) => ({
        kind: "search",
        itemId: r.item_id,
        collectionId: r.collection_id,
        query: val,
        title: r.title,
        subtitle: r.snippet || "",
        subtitleHtml: true,
        badge: r.collection_name,
      }));
      state.cmdSelectedIdx = 0;
      renderCmdResults();
    } catch {}
  }, 120);
});

async function runCmdCapture() {
  const url = document.querySelector("#cmd-input").value.trim();
  if (!url) return;
  const btn = document.querySelector("#btn-cmd-capture-go");
  btn.disabled = true;
  btn.textContent = "解析中…";
  try {
    const colIdRaw = document.querySelector("#cmd-capture-col").value;
    const res = await apiPost("/api/capture/url", {
      url,
      source_type: "auto",
      collection_id: colIdRaw ? Number(colIdRaw) : null,
      collection_name: document.querySelector("#cmd-capture-new-col").value.trim() || null,
      auto_run: document.querySelector("#cmd-capture-autorun").checked,
      engine: document.querySelector("#cmd-capture-engine").value,
    });
    closeCmdPalette();
    showToast(`解析 ${res.resolved_count} 条（新增 ${res.new_count}），入队 ${res.queued_jobs} 个任务`);
    await refreshAll();
    if (res.collection?.id) await loadCollection(res.collection.id);
  } catch (err) {
    showToast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "开始采集";
  }
}

async function executeCmdEntry(entry) {
  if (!entry) return;
  closeCmdPalette();
  if (entry.kind === "search") {
    if (state.activeCollectionId !== entry.collectionId) {
      await loadCollection(entry.collectionId, { autoSelectFirst: false });
    }
    await selectEpisode(entry.itemId, { highlight: entry.query });
    return;
  }
  if (entry.id === "upload") document.querySelector("#hidden-file-input").click();
  else if (entry.id === "new_col") openColSheet(null);
  else if (entry.id === "export") toggleSheet("export", true);
  else if (entry.id === "activity") openActivitySheet();
  else if (entry.id === "settings") { renderSettingsSheet(); toggleSheet("settings", true); }
  else if (entry.id === "output") apiPost("/api/system/open", { target: "output" }).catch(() => {});
}

document.querySelector("#btn-cmd-capture-go").addEventListener("click", runCmdCapture);
document.querySelector("#cmd-results").addEventListener("click", (e) => {
  const row = e.target.closest("[data-cmd-idx]");
  if (row) executeCmdEntry(state.cmdResults[Number(row.dataset.cmdIdx)]);
});
document.querySelector("#cmd-backdrop").addEventListener("click", closeCmdPalette);
document.querySelector("#btn-open-cmd").addEventListener("click", openCmdPalette);

// ---------- Local File Upload & Full-Window Drag/Drop ----------
async function uploadLocalFiles(files) {
  if (!files?.length) return;
  const col = state.collections.find((c) => c.id === state.activeCollectionId);
  let count = 0;
  let lastColId = state.activeCollectionId;
  for (const file of files) {
    const fd = new FormData();
    fd.append("file", file);
    if (col) fd.append("collection_id", String(col.id));
    fd.append("auto_run", "true");
    fd.append("engine", state.status?.settings?.default_engine || "tingwu");
    try {
      const resp = await fetch("/api/capture/upload", { method: "POST", body: fd });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || "导入失败");
      count += 1;
      lastColId = data.collection?.id || lastColId;
    } catch (err) {
      showToast(`${file.name}：${err.message}`);
    }
  }
  if (count) {
    showToast(`已导入 ${count} 个本地文件并加入转录队列`);
    await refreshAll();
    if (lastColId) await loadCollection(lastColId);
  }
}

document.querySelector("#btn-import-local").addEventListener("click", () => {
  document.querySelector("#hidden-file-input").click();
});
document.querySelector("#hidden-file-input").addEventListener("change", (e) => {
  uploadLocalFiles(e.target.files);
  e.target.value = "";
});

let dragDepth = 0;
window.addEventListener("dragenter", (e) => {
  if (!e.dataTransfer?.types?.includes("Files")) return;
  dragDepth += 1;
  const col = state.collections.find((c) => c.id === state.activeCollectionId);
  document.querySelector("#drop-target-title").textContent = col
    ? `松手导入到「${col.name}」`
    : "松手导入到「本地导入」";
  document.querySelector("#drop-overlay").hidden = false;
});
window.addEventListener("dragover", (e) => {
  if (e.dataTransfer?.types?.includes("Files")) e.preventDefault();
});
window.addEventListener("dragleave", () => {
  dragDepth = Math.max(0, dragDepth - 1);
  if (dragDepth === 0) document.querySelector("#drop-overlay").hidden = true;
});
window.addEventListener("drop", (e) => {
  e.preventDefault();
  dragDepth = 0;
  document.querySelector("#drop-overlay").hidden = true;
  if (e.dataTransfer?.files?.length) uploadLocalFiles(e.dataTransfer.files);
});

// ---------- Rail & Stream Interactions ----------
async function toggleCollectionPin(col) {
  const nextPinned = !Boolean(col.pinned);
  try {
    await apiPatch(`/api/collections/${col.id}`, { pinned: nextPinned });
    showToast(nextPinned ? `已置顶「${col.name}」` : `已取消置顶「${col.name}」`);
    await refreshAll();
  } catch (err) {
    showToast(err.message);
  }
}

const colListEl = document.querySelector("#collection-list");

colListEl.addEventListener("click", (e) => {
  const toggleHead = e.target.closest("[data-toggle-group]");
  if (toggleHead) {
    const gname = toggleHead.dataset.toggleGroup;
    if (state.collapsedGroups.has(gname)) state.collapsedGroups.delete(gname);
    else state.collapsedGroups.add(gname);
    saveCollapsedGroups();
    renderRail();
    return;
  }

  const pinBtn = e.target.closest("[data-pin-col]");
  if (pinBtn) {
    e.stopPropagation();
    const col = state.collections.find((c) => c.id === Number(pinBtn.dataset.pinCol));
    if (col) toggleCollectionPin(col);
    return;
  }

  const row = e.target.closest("[data-col-id]");
  if (!row) return;
  state.selectMode = false;
  state.selectedIds.clear();
  state.filterQuery = "";
  document.querySelector("#stream-search").value = "";
  loadCollection(Number(row.dataset.colId));
});

colListEl.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" && e.key !== " ") return;
  const row = e.target.closest("[data-col-id]");
  if (!row) return;
  e.preventDefault();
  loadCollection(Number(row.dataset.colId));
});

// Drag & Drop reordering within a group or across groups
let dragColId = null;
let dragSourceGroup = "";

function clearColDropIndicators() {
  colListEl.querySelectorAll(".drop-before, .drop-after, .is-drop-target").forEach((el) => {
    el.classList.remove("drop-before", "drop-after", "is-drop-target");
  });
}

colListEl.addEventListener("dragstart", (e) => {
  const row = e.target.closest("[data-col-id]");
  if (!row) return;
  dragColId = Number(row.dataset.colId);
  dragSourceGroup = row.dataset.groupName || "";
  row.classList.add("is-dragging");
  e.dataTransfer.effectAllowed = "move";
  e.dataTransfer.setData("text/x-folio-col", String(dragColId));
});

colListEl.addEventListener("dragend", () => {
  dragColId = null;
  dragSourceGroup = "";
  colListEl.querySelectorAll(".is-dragging").forEach((el) => el.classList.remove("is-dragging"));
  clearColDropIndicators();
});

colListEl.addEventListener("dragover", (e) => {
  if (!dragColId) return;
  const row = e.target.closest("[data-col-id]");
  const head = e.target.closest("[data-toggle-group]");
  if (!row && !head) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = "move";
  clearColDropIndicators();
  if (row && Number(row.dataset.colId) !== dragColId) {
    const rect = row.getBoundingClientRect();
    const isBefore = e.clientY < rect.top + rect.height / 2;
    row.classList.add(isBefore ? "drop-before" : "drop-after");
  } else if (head) {
    head.classList.add("is-drop-target");
  }
});

colListEl.addEventListener("drop", async (e) => {
  if (!dragColId) return;
  const row = e.target.closest("[data-col-id]");
  const head = e.target.closest("[data-toggle-group]");
  if (!row && !head) return;
  e.preventDefault();
  e.stopPropagation();

  const movedId = dragColId;
  const srcGroup = dragSourceGroup;
  const targetGroup = row ? (row.dataset.groupName || "") : (head.dataset.toggleGroup || "");
  const isBefore = row ? row.classList.contains("drop-before") : false;
  const targetColId = row ? Number(row.dataset.colId) : null;
  clearColDropIndicators();
  if (targetColId === movedId && targetGroup === srcGroup) return;

  const grp = groupedCollections().find((g) => g.name === targetGroup);
  const ids = (grp ? grp.cols.map((c) => c.id) : []).filter((id) => id !== movedId);
  if (targetColId !== null) {
    const idx = ids.indexOf(targetColId);
    if (idx >= 0) ids.splice(isBefore ? idx : idx + 1, 0, movedId);
    else ids.push(movedId);
  } else {
    ids.unshift(movedId);
  }

  try {
    state.collapsedGroups.delete(targetGroup);
    saveCollapsedGroups();
    const res = await apiPost("/api/collections/reorder", { ordered_ids: ids, group_name: targetGroup });
    state.collections = res.collections || state.collections;
    renderRail();
    if (targetGroup !== srcGroup) showToast(`已移至「${targetGroup}」`);
  } catch (err) {
    showToast(err.message);
  }
});

document.querySelector("#episode-list").addEventListener("click", (e) => {
  const cb = e.target.closest("input[data-select-id]");
  if (cb) {
    e.stopPropagation();
    const id = Number(cb.dataset.selectId);
    if (cb.checked) state.selectedIds.add(id);
    else state.selectedIds.delete(id);
    renderStream();
    return;
  }
  const row = e.target.closest("[data-ep-id]");
  if (!row) return;
  const id = Number(row.dataset.epId);
  if (state.selectMode) {
    if (state.selectedIds.has(id)) state.selectedIds.delete(id);
    else state.selectedIds.add(id);
    renderStream();
    return;
  }
  selectEpisode(id);
});

document.querySelector("#stream-search").addEventListener("input", (e) => {
  state.filterQuery = e.target.value;
  renderStream();
});

document.querySelector("#stream-filters").addEventListener("click", (e) => {
  const tab = e.target.closest(".filter-tab");
  if (!tab) return;
  state.filterState = tab.dataset.state;
  document.querySelectorAll("#stream-filters .filter-tab").forEach((t) => t.classList.toggle("is-active", t === tab));
  renderStream();
});

document.querySelector("#btn-toggle-select").addEventListener("click", () => {
  state.selectMode = !state.selectMode;
  if (!state.selectMode) state.selectedIds.clear();
  renderStream();
});

async function runBatch(force = false) {
  const ids = [...state.selectedIds];
  if (!ids.length) return;
  try {
    const res = await apiPost("/api/items/run", {
      item_ids: ids,
      engine: state.status?.settings?.default_engine || "tingwu",
      force,
    });
    showToast(`已入队 ${res.queued_count} 个任务`);
    state.selectMode = false;
    state.selectedIds.clear();
    await refreshAll();
  } catch (err) {
    showToast(err.message);
  }
}

document.querySelector("#collection-list").addEventListener("contextmenu", (e) => {
  const row = e.target.closest("[data-col-id]");
  if (!row) return;
  e.preventDefault();
  const col = state.collections.find((c) => c.id === Number(row.dataset.colId));
  if (!col) return;
  showContextMenu(e.clientX, e.clientY, [
    { label: col.pinned ? "取消置顶" : "★ 置顶到分组顶部", action: () => toggleCollectionPin(col) },
    { label: "编辑合集与分组 / 来源", action: () => openColSheet(col) },
    { sep: true },
    {
      label: "检查来源更新",
      disabled: !col.source_url,
      action: async () => {
        showToast("正在检查来源更新…");
        try {
          const res = await apiPost(`/api/collections/${col.id}/sync?auto_run=false`);
          showToast(`同步完成：共 ${res.resolved_count} 条，新增 ${res.new_count} 条`);
          await refreshAll();
        } catch (err) { showToast(err.message); }
      },
    },
    {
      label: "无截断导出合集",
      action: async () => {
        state.activeCollectionId = col.id;
        toggleSheet("export", true);
      },
    },
    { label: "打开输出目录", action: () => apiPost("/api/system/open", { target: "collection", collection_id: col.id }) },
    { sep: true },
    { label: "删除合集…", danger: true, action: () => deleteCollectionWithConfirm(col) },
  ]);
});

document.querySelector("#episode-list").addEventListener("contextmenu", (e) => {
  const row = e.target.closest("[data-ep-id]");
  if (!row) return;
  e.preventDefault();
  const item = state.items.find((i) => i.id === Number(row.dataset.epId));
  if (!item) return;
  showContextMenu(e.clientX, e.clientY, [
    { label: "编辑标题 / 序号", action: () => openItemEditSheet(item) },
    { label: "移动到其他合集…", action: () => openMoveSheet([item.id], `移动「${item.title.slice(0, 18)}」`) },
    {
      label: item.state === "done" ? "强制重新转录" : "执行提取与转录",
      action: async () => {
        try {
          await apiPost("/api/items/run", {
            item_ids: [item.id],
            engine: state.status?.settings?.default_engine || "tingwu",
            force: item.state === "done",
          });
          showToast("已加入后台执行队列");
          await refreshAll();
        } catch (err) { showToast(err.message); }
      },
    },
    { sep: true },
    {
      label: "打开输出 Markdown",
      disabled: !item.output_md_path,
      action: () => apiPost("/api/system/open", { target: "item_md", item_id: item.id }),
    },
    {
      label: "在 Finder 中定位音频",
      disabled: !item.audio_path || Boolean(item.audio_pruned),
      action: () => apiPost("/api/system/open", { target: "item_audio", item_id: item.id, reveal: true }),
    },
    { sep: true },
    { label: "删除条目…", danger: true, action: () => deleteItemWithConfirm(item) },
  ]);
});

document.querySelector("#btn-batch-run").addEventListener("click", () => runBatch(false));
document.querySelector("#btn-batch-move").addEventListener("click", () => {
  const ids = [...state.selectedIds];
  if (ids.length) openMoveSheet(ids);
});
document.querySelector("#btn-batch-force").addEventListener("click", () => runBatch(true));
document.querySelector("#btn-batch-clear").addEventListener("click", () => {
  state.selectMode = false;
  state.selectedIds.clear();
  renderStream();
});
document.querySelector("#btn-batch-prune").addEventListener("click", async () => {
  const ids = [...state.selectedIds];
  if (!ids.length) return;
  try {
    const res = await apiPost("/api/items/prune-audio", { item_ids: ids });
    showToast(`已瘦身 ${res.pruned_count} 条（释放 ${(res.freed_bytes / 1024 / 1024).toFixed(1)} MB）`);
    state.selectMode = false;
    state.selectedIds.clear();
    await refreshAll();
  } catch (err) {
    showToast(err.message);
  }
});

document.querySelector("#stream-sort").addEventListener("change", async (e) => {
  if (!state.activeCollectionId) return;
  const sort_mode = e.target.value;
  try {
    await apiPatch(`/api/collections/${state.activeCollectionId}`, { sort_mode });
    const col = state.collections.find((c) => c.id === state.activeCollectionId);
    if (col) col.sort_mode = sort_mode;
    await loadCollection(state.activeCollectionId, { autoSelectFirst: false });
  } catch (err) {
    showToast(err.message);
  }
});

document.querySelector("#btn-sync-col").addEventListener("click", async () => {
  if (!state.activeCollectionId) return;
  showToast("正在检查来源更新…");
  try {
    const res = await apiPost(`/api/collections/${state.activeCollectionId}/sync?auto_run=false`);
    showToast(`同步完成：共 ${res.resolved_count} 条，新增 ${res.new_count} 条`);
    await refreshAll();
  } catch (err) {
    showToast(err.message);
  }
});

document.querySelector("#btn-open-col-dir").addEventListener("click", () => {
  if (state.activeCollectionId) apiPost("/api/system/open", { target: "collection", collection_id: state.activeCollectionId });
});

// ---------- Canvas Controls (Focus, Format, Tactile Copy, Run) ----------
document.querySelector("#btn-toggle-focus").addEventListener("click", () => {
  state.focusMode = !state.focusMode;
  renderCanvas();
});

document.querySelector("#format-switcher").addEventListener("click", (e) => {
  const btn = e.target.closest(".seg-btn");
  if (!btn || !state.activeItemId) return;
  state.format = btn.dataset.fmt;
  selectEpisode(state.activeItemId, { preserveScroll: true, highlight: state.highlightQuery });
});

document.querySelector("#btn-copy-article").addEventListener("click", async () => {
  const text = state.activeTranscript?.content || "";
  if (!text) return;
  const btn = document.querySelector("#btn-copy-article");
  const label = btn.querySelector(".copy-label");
  try {
    if (window.webkit?.messageHandlers?.btqCopy) {
      window.webkit.messageHandlers.btqCopy.postMessage(text);
    } else if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    btn.classList.add("is-copied");
    label.textContent = "✓ 已复制";
    clearTimeout(btn._t);
    btn._t = setTimeout(() => {
      btn.classList.remove("is-copied");
      label.textContent = "复制全文";
    }, 1800);
  } catch (err) {
    showToast(`复制失败：${err.message || err}`);
  }
});

document.querySelector("#btn-toggle-version").addEventListener("click", () => {
  if (!state.activeItemId) return;
  state.transcriptVersion = state.activeTranscript?.active_version === "raw" ? "polished" : "raw";
  state.editingSegmentIdx = null;
  selectEpisode(state.activeItemId, { preserveScroll: true, highlight: state.highlightQuery });
});

async function runAiPolishActiveItem() {
  if (!state.activeItemId) return;
  if (!state.status?.auth?.llm?.configured) {
    showToast("请先在设置中填写 AI 精校模型与 API Key");
    renderSettingsSheet();
    toggleSheet("settings", true);
    return;
  }
  try {
    await apiPost(`/api/items/${state.activeItemId}/polish`);
    showToast("AI 无损精校已启动，完成后可在「对比」查看红绿改动");
    await refreshAll();
  } catch (err) {
    showToast(err.message);
  }
}

document.querySelector("#btn-ai-polish").addEventListener("click", runAiPolishActiveItem);

document.querySelector("#btn-canvas-more").addEventListener("click", (e) => {
  e.stopPropagation();
  const item = state.items.find((i) => i.id === state.activeItemId);
  if (!item) return;
  if (!ctxMenu.hidden) {
    hideContextMenu();
    return;
  }
  const hasPolished = Boolean(state.activeTranscript?.has_polished);
  const rect = e.currentTarget.getBoundingClientRect();
  showContextMenu(rect.right - 160, rect.bottom + 6, [
    {
      label: "打开输出 Markdown",
      disabled: !item.output_md_path,
      action: () => apiPost("/api/system/open", { target: "item_md", item_id: item.id }),
    },
    {
      label: "打开原视频网页 ↗",
      disabled: !item.source_url,
      action: () => window.open(item.source_url, "_blank", "noopener"),
    },
    { sep: true },
    {
      label: hasPolished ? "重新执行 AI 精校" : "执行 AI 无损精校",
      action: runAiPolishActiveItem,
    },
  ]);
});

async function saveInlineSegment(segIdx) {
  const ta = document.querySelector("#inline-seg-textarea");
  if (!ta || !state.activeItemId) return;
  const text = ta.value.trim();
  if (!text) return showToast("段落内容不能为空");
  try {
    await apiPatch(`/api/items/${state.activeItemId}/segments/${segIdx}`, { text });
    state.editingSegmentIdx = null;
    state.transcriptVersion = "polished";
    showToast("段落已保存，输出 Markdown 与全文索引已同步更新");
    await selectEpisode(state.activeItemId, { preserveScroll: true, highlight: state.highlightQuery });
  } catch (err) {
    showToast(err.message);
  }
}

document.querySelector("#article-view").addEventListener("click", async (e) => {
  if (e.target.closest("#btn-run-active-item") && state.activeItemId) {
    try {
      await apiPost("/api/items/run", {
        item_ids: [state.activeItemId],
        engine: state.status?.settings?.default_engine || "tingwu",
      });
      showToast("已加入后台执行队列");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
    return;
  }

  const playBtn = e.target.closest("[data-play-time]");
  if (playBtn && state.activeItemId) {
    playItemAtTimestamp(state.activeItemId, playBtn.dataset.playTime);
    return;
  }

  const editBtn = e.target.closest("[data-edit-seg]");
  if (editBtn) {
    state.editingSegmentIdx = Number(editBtn.dataset.editSeg);
    renderCanvas();
    const ta = document.querySelector("#inline-seg-textarea");
    if (ta) {
      ta.focus();
      ta.setSelectionRange(ta.value.length, ta.value.length);
    }
    return;
  }

  if (e.target.closest("#btn-cancel-seg")) {
    state.editingSegmentIdx = null;
    renderCanvas();
    return;
  }

  if (e.target.closest("#btn-save-seg") && state.editingSegmentIdx !== null) {
    await saveInlineSegment(state.editingSegmentIdx);
    return;
  }

  if (e.target.closest("#btn-revert-polish") && state.activeItemId) {
    if (!window.confirm("确定要放弃精校与修改，还原为原始听悟转录文稿吗？")) return;
    try {
      await apiDelete(`/api/items/${state.activeItemId}/polish`);
      state.format = "md_clean";
      state.transcriptVersion = "auto";
      showToast("已还原为原始转录");
      await selectEpisode(state.activeItemId, { preserveScroll: true });
    } catch (err) {
      showToast(err.message);
    }
  }
});

document.querySelector("#article-view").addEventListener("change", (e) => {
  if (e.target.id === "chk-diff-only") {
    state.diffOnlyChanged = e.target.checked;
    renderCanvas();
  }
});

document.querySelector("#article-view").addEventListener("dblclick", (e) => {
  const unit = e.target.closest(".para-unit[data-seg-idx]");
  if (!unit || state.format === "diff" || state.editingSegmentIdx !== null) return;
  if (state.activeTranscript?.has_polished && state.activeTranscript?.active_version === "raw") return;
  state.editingSegmentIdx = Number(unit.dataset.segIdx);
  renderCanvas();
  document.querySelector("#inline-seg-textarea")?.focus();
});

document.querySelector("#article-view").addEventListener("keydown", async (e) => {
  if (e.target.id !== "inline-seg-textarea") return;
  if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && state.editingSegmentIdx !== null) {
    e.preventDefault();
    await saveInlineSegment(state.editingSegmentIdx);
  } else if (e.key === "Escape") {
    e.preventDefault();
    state.editingSegmentIdx = null;
    renderCanvas();
  }
});

// ---------- Sheets: Activity, Settings, Collection, Export ----------
async function refreshJobs() {
  const data = await apiGet("/api/jobs");
  state.jobs = data.jobs || [];
  if (!state.selectedJobId && state.jobs.length) state.selectedJobId = state.jobs[0].id;
  if (state.selectedJobId) {
    try {
      const detail = await apiGet(`/api/jobs/${state.selectedJobId}`);
      state.selectedJobDetail = detail.job;
    } catch {
      state.selectedJobDetail = null;
    }
  }
  renderActivitySheet();
}

async function openActivitySheet() {
  toggleSheet("activity", true);
  await refreshJobs();
}

document.querySelector("#btn-open-activity").addEventListener("click", openActivitySheet);
document.querySelector("#btn-open-settings").addEventListener("click", () => {
  renderSettingsSheet();
  toggleSheet("settings", true);
});
document.querySelector("#btn-export-col").addEventListener("click", () => toggleSheet("export", true));

function openColSheet(col = null) {
  state.editingCollectionId = col ? col.id : null;
  document.querySelector("#col-sheet-title").textContent = col ? "编辑合集与分组设置" : "新建合集";
  document.querySelector("#col-name-input").value = col?.name || "";
  document.querySelector("#col-group-input").value = col?.group_name && col.group_name !== "未归类" ? col.group_name : "";
  document.querySelector("#col-pinned-input").checked = Boolean(col?.pinned);
  document.querySelector("#col-url-input").value = col?.source_url || "";
  document.querySelector("#col-type-input").value = col?.source_type || "manual";
  document.querySelector("#col-speaker-mode-input").value = col?.speaker_mode || "single";
  document.querySelector("#col-glossary-input").value = col?.glossary_hints || "";
  document.querySelector("#btn-col-delete").hidden = !col;
  toggleSheet("col", true);
}

document.querySelector("#btn-col-delete").addEventListener("click", () => {
  const col = state.collections.find((c) => c.id === state.editingCollectionId);
  if (col) deleteCollectionWithConfirm(col);
});

document.querySelector("#item-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!editingItemId) return;
  const orderVal = document.querySelector("#item-order-input").value.trim();
  try {
    await apiPatch(`/api/items/${editingItemId}`, {
      title: document.querySelector("#item-title-input").value.trim(),
      episode_order: orderVal ? Number(orderVal) : null,
    });
    toggleSheet("item", false);
    showToast("条目已更新");
    await refreshAll();
  } catch (err) {
    showToast(err.message);
  }
});

document.querySelector("#move-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const targetId = Number(document.querySelector("#move-target-select").value);
  if (!movingItemIds.length || !targetId) return;
  try {
    const res = await apiPost("/api/items/move", {
      item_ids: movingItemIds,
      target_collection_id: targetId,
    });
    toggleSheet("move", false);
    state.selectMode = false;
    state.selectedIds.clear();
    showToast(`已移动 ${res.moved} 个条目`);
    await refreshAll();
  } catch (err) {
    showToast(err.message);
  }
});

document.querySelector("#btn-new-collection").addEventListener("click", () => openColSheet(null));
document.querySelector("#btn-edit-collection").addEventListener("click", () => {
  const col = state.collections.find((c) => c.id === state.activeCollectionId);
  if (col) openColSheet(col);
});

document.addEventListener("click", (e) => {
  const closeBtn = e.target.closest("[data-close-sheet]");
  if (closeBtn) toggleSheet(closeBtn.dataset.closeSheet, false);
});
for (const name of ["activity", "settings", "col", "export", "item", "move"]) {
  document.querySelector(`#${name}-backdrop`).addEventListener("click", () => toggleSheet(name, false));
}

document.querySelector("#col-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const payload = {
    name: document.querySelector("#col-name-input").value.trim(),
    group_name: document.querySelector("#col-group-input").value.trim(),
    pinned: document.querySelector("#col-pinned-input").checked,
    source_url: document.querySelector("#col-url-input").value.trim(),
    source_type: document.querySelector("#col-type-input").value,
    speaker_mode: document.querySelector("#col-speaker-mode-input").value,
    glossary_hints: document.querySelector("#col-glossary-input").value.trim(),
  };
  try {
    if (state.editingCollectionId) {
      await apiPatch(`/api/collections/${state.editingCollectionId}`, payload);
      showToast("合集已更新");
    } else {
      const res = await apiPost("/api/collections", payload);
      state.activeCollectionId = res.collection?.id;
      showToast("合集已创建");
    }
    toggleSheet("col", false);
    await refreshAll();
  } catch (err) {
    showToast(err.message);
  }
});

document.querySelector("#export-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const res = await apiPost("/api/export", {
      collection_id: state.activeCollectionId,
      item_ids: state.selectedIds.size ? [...state.selectedIds] : null,
      mode: document.querySelector("#export-mode").value,
      include_frontmatter: document.querySelector("#export-frontmatter").checked,
      include_timestamps: document.querySelector("#export-timestamps").checked,
      include_speakers: document.querySelector("#export-speakers").checked,
      merge_speakers: document.querySelector("#export-merge").checked,
    });
    toggleSheet("export", false);
    showToast(`已完整导出 ${res.item_count} 篇（${res.total_chars.toLocaleString()} 字）`);
    await apiPost("/api/system/open", { target: "output" });
  } catch (err) {
    showToast(err.message);
  }
});

document.querySelector("#activity-filters").addEventListener("click", (e) => {
  const tab = e.target.closest("[data-job-filter]");
  if (!tab) return;
  state.jobFilter = tab.dataset.jobFilter;
  renderActivitySheet();
});

document.querySelector("#btn-retry-all-failed").addEventListener("click", async () => {
  try {
    const res = await apiPost("/api/jobs/retry-failed");
    showToast(res.queued_count ? `已重新入队 ${res.queued_count} 个失败条目` : "没有需要重试的失败条目");
    await refreshAll();
    await refreshJobs();
  } catch (err) {
    showToast(err.message);
  }
});

document.querySelector("#btn-clear-jobs").addEventListener("click", async () => {
  const res = await apiDelete("/api/jobs/finished");
  showToast(`已清理 ${res.removed} 条已结束任务`);
  state.selectedJobId = null;
  state.selectedJobDetail = null;
  await refreshJobs();
});

document.querySelector("#job-list").addEventListener("click", async (e) => {
  const row = e.target.closest("[data-job-id]");
  if (row) {
    state.selectedJobId = row.dataset.jobId;
    await refreshJobs();
  }
});

document.querySelector("#job-detail-pane").addEventListener("click", async (e) => {
  const cancelBtn = e.target.closest("[data-cancel-job]");
  if (cancelBtn) {
    await apiPost(`/api/jobs/${cancelBtn.dataset.cancelJob}/cancel`);
    showToast("已发送中止指令");
    return refreshJobs();
  }
  const retryBtn = e.target.closest("[data-retry-job]");
  if (retryBtn) {
    try {
      await apiPost(`/api/jobs/${retryBtn.dataset.retryJob}/retry`);
      showToast("已重新入队");
      await refreshAll();
      return refreshJobs();
    } catch (err) {
      return showToast(err.message);
    }
  }
  const jumpBtn = e.target.closest("[data-jump-item]");
  if (jumpBtn) {
    const itemId = Number(jumpBtn.dataset.jumpItem);
    const colId = Number(jumpBtn.dataset.jumpCol);
    toggleSheet("activity", false);
    if (colId && state.activeCollectionId !== colId) {
      await loadCollection(colId, { autoSelectFirst: false });
    }
    await selectEpisode(itemId);
    return;
  }
  if (e.target.closest("#btn-copy-job-logs") && state.selectedJobDetail) {
    const text = (state.selectedJobDetail.logs || []).map((l) => l.message).join("\n");
    if (window.webkit?.messageHandlers?.btqCopy) window.webkit.messageHandlers.btqCopy.postMessage(text);
    else if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text);
    showToast("已复制日志");
  }
});

// Settings actions
document.querySelector("#btn-tingwu-open").addEventListener("click", async () => {
  try { await apiPost("/api/auth/tingwu/open"); showToast("已打开听悟登录窗口"); }
  catch (err) { showToast(err.message); }
});
document.querySelector("#btn-tingwu-export").addEventListener("click", async () => {
  try { await apiPost("/api/auth/tingwu/export"); showToast("听悟授权已保存"); await refreshAll(); }
  catch (err) { showToast(err.message); }
});
document.querySelector("#btn-tingwu-check").addEventListener("click", async () => {
  try { await apiPost("/api/auth/tingwu/check"); showToast("听悟连接有效"); await refreshAll(); }
  catch (err) { showToast(err.message); }
});
document.querySelector("#btn-tingwu-v1").addEventListener("click", async () => {
  try { await apiPost("/api/auth/tingwu/import-v1"); showToast("已复用原 B-TQ 听悟授权"); await refreshAll(); }
  catch (err) { showToast(err.message); }
});
document.querySelector("#btn-tingwu-clear").addEventListener("click", async () => {
  await apiDelete("/api/auth/tingwu"); showToast("已断开听悟连接"); await refreshAll();
});
document.querySelector("#btn-bili-open").addEventListener("click", async () => {
  try {
    await apiPost("/api/auth/bilibili/open");
    showToast("已打开 B 站登录窗口，扫码登录后点「2. 读取登录态」");
  } catch (err) { showToast(err.message); }
});
document.querySelector("#btn-bili-export").addEventListener("click", async () => {
  try {
    const res = await apiPost("/api/auth/bilibili/export");
    showToast(`B 站登录态已保存${res.uname ? `（${res.uname}）` : ""}`);
    await refreshAll();
  } catch (err) { showToast(err.message); }
});
document.querySelector("#btn-bili-check").addEventListener("click", async () => {
  try {
    const res = await apiPost("/api/auth/bilibili/check");
    showToast(`B 站连接有效${res.uname ? `：${res.uname}` : ""}`);
    await refreshAll();
  } catch (err) { showToast(err.message); }
});
document.querySelector("#btn-bili-save").addEventListener("click", async () => {
  try {
    await apiPost("/api/auth/bilibili", { content: document.querySelector("#bili-cookie-input").value });
    document.querySelector("#bili-cookie-input").value = "";
    showToast("B 站 Cookie 已保存");
    await refreshAll();
  } catch (err) { showToast(err.message); }
});
document.querySelector("#btn-bili-clear").addEventListener("click", async () => {
  await apiDelete("/api/auth/bilibili"); showToast("已断开 B 站连接"); await refreshAll();
});
// LLM Polish Model Settings & Presets
const LLM_PRESETS = {
  deepseek: { url: "https://api.deepseek.com/v1", model: "deepseek-chat" },
  gemini: { url: "https://generativelanguage.googleapis.com/v1beta/openai", model: "gemini-2.5-flash" },
  qwen: { url: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen-plus" },
};
document.querySelector("#llm-presets").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-preset]");
  if (!btn) return;
  const preset = LLM_PRESETS[btn.dataset.preset];
  if (!preset) return;
  document.querySelector("#cfg-llm-url").value = preset.url;
  document.querySelector("#cfg-llm-model").value = preset.model;
  showToast(`已填入 ${btn.textContent} 默认接口，填写 API Key 后保存即可`);
});
document.querySelector("#llm-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const payload = {
      llm_base_url: document.querySelector("#cfg-llm-url").value.trim(),
      llm_model: document.querySelector("#cfg-llm-model").value.trim(),
    };
    const keyVal = document.querySelector("#cfg-llm-key").value.trim();
    if (keyVal) payload.llm_api_key = keyVal;
    await apiPatch("/api/settings", payload);
    document.querySelector("#cfg-llm-key").value = "";
    showToast("AI 精校模型配置已安全保存");
    await refreshAll();
  } catch (err) {
    showToast(err.message);
  }
});
document.querySelector("#btn-llm-test").addEventListener("click", async () => {
  showToast("正在测试模型连通性…");
  try {
    const res = await apiPost("/api/llm/test", {
      base_url: document.querySelector("#cfg-llm-url").value.trim() || null,
      model: document.querySelector("#cfg-llm-model").value.trim() || null,
      api_key: document.querySelector("#cfg-llm-key").value.trim() || null,
    });
    showToast(`模型连通成功：${res.model}（回复：${res.reply || "OK"}）`);
  } catch (err) {
    showToast(err.message);
  }
});
document.querySelector("#btn-llm-clear").addEventListener("click", async () => {
  await apiDelete("/api/auth/llm");
  showToast("已清除保存的 API Key");
  await refreshAll();
});

document.querySelector("#settings-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await apiPatch("/api/settings", {
      output_dir: document.querySelector("#cfg-output-dir").value.trim(),
      audio_retention: document.querySelector("#cfg-retention").value,
      default_engine: document.querySelector("#cfg-engine").value,
    });
    showToast("设置已保存");
    await refreshAll();
  } catch (err) { showToast(err.message); }
});
document.querySelector("#btn-open-output").addEventListener("click", () => apiPost("/api/system/open", { target: "output" }));
document.querySelector("#btn-open-runtime").addEventListener("click", () => apiPost("/api/system/open", { target: "runtime" }));
document.querySelector("#btn-import-v1").addEventListener("click", async () => {
  showToast("正在只读导入原 B-TQ 资料库…");
  try {
    const res = await apiPost("/api/v1/import");
    showToast(`导入完成：${res.collections_count} 合集 / ${res.transcripts_parsed} 篇文稿`);
    await refreshAll();
  } catch (err) { showToast(err.message); }
});

// ---------- Global Keyboard Navigation ----------
document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    state.cmdOpen ? closeCmdPalette() : openCmdPalette();
    return;
  }
  if ((e.metaKey || e.ctrlKey) && e.key === "\\") {
    e.preventDefault();
    state.focusMode = !state.focusMode;
    renderCanvas();
    return;
  }
  if (e.key === "Escape") {
    closeAllOverlays();
    return;
  }

  if (state.cmdOpen) {
    const val = document.querySelector("#cmd-input").value.trim();
    if (e.key === "Enter" && looksLikeMediaSource(val)) {
      e.preventDefault();
      runCmdCapture();
      return;
    }
    if (e.key === "ArrowDown" && state.cmdResults.length) {
      e.preventDefault();
      state.cmdSelectedIdx = (state.cmdSelectedIdx + 1) % state.cmdResults.length;
      renderCmdResults();
    } else if (e.key === "ArrowUp" && state.cmdResults.length) {
      e.preventDefault();
      state.cmdSelectedIdx = (state.cmdSelectedIdx - 1 + state.cmdResults.length) % state.cmdResults.length;
      renderCmdResults();
    } else if (e.key === "Enter" && state.cmdResults[state.cmdSelectedIdx]) {
      e.preventDefault();
      executeCmdEntry(state.cmdResults[state.cmdSelectedIdx]);
    }
    return;
  }

  // Up / Down episode navigation when not typing in an input
  const tag = document.activeElement?.tagName;
  if (["INPUT", "TEXTAREA", "SELECT"].includes(tag)) return;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    const eps = visibleEpisodes();
    if (!eps.length) return;
    e.preventDefault();
    const cur = eps.findIndex((i) => i.id === state.activeItemId);
    const nextIdx = e.key === "ArrowDown"
      ? (cur < 0 ? 0 : Math.min(eps.length - 1, cur + 1))
      : (cur < 0 ? 0 : Math.max(0, cur - 1));
    selectEpisode(eps[nextIdx].id);
    const rowEl = document.querySelector(`[data-ep-id="${eps[nextIdx].id}"]`);
    rowEl?.scrollIntoView({ block: "nearest" });
  }
});

// ---------- SSE Realtime ----------
subscribeEvents({
  onEvent(type) {
    refreshAll();
    if (!document.querySelector("#activity-sheet").hidden && (type === "jobs_changed" || type === "job_log")) {
      refreshJobs();
    }
  },
});

refreshAll();
