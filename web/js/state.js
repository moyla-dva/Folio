function loadCollapsedGroups() {
  try {
    const raw = localStorage.getItem("folio.collapsedGroups");
    const parsed = raw ? JSON.parse(raw) : [];
    return new Set(Array.isArray(parsed) ? parsed : []);
  } catch {
    return new Set();
  }
}

export function saveCollapsedGroups() {
  try {
    localStorage.setItem("folio.collapsedGroups", JSON.stringify([...state.collapsedGroups]));
  } catch {}
}

export const state = {
  status: null,
  collections: [],
  collapsedGroups: loadCollapsedGroups(),
  activeCollectionId: null,
  items: [],
  activeItemId: null,
  activeTranscript: null,
  format: "md_clean",
  transcriptVersion: "auto",
  diffOnlyChanged: false,
  editingSegmentIdx: null,
  highlightQuery: "",
  filterState: "all",
  filterQuery: "",
  selectMode: false,
  selectedIds: new Set(),
  focusMode: false,
  jobs: [],
  jobFilter: "all",
  selectedJobId: null,
  selectedJobDetail: null,
  cmdOpen: false,
  cmdSelectedIdx: 0,
  cmdResults: [],
  editingCollectionId: null,
};

export function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#039;",
  }[c]));
}

export function formatChars(n) {
  const v = Number(n || 0);
  if (!v) return "";
  if (v >= 10000) return `${(v / 10000).toFixed(1)} 万字`;
  return `${v.toLocaleString("zh-CN")} 字`;
}

export function formatBytes(bytes) {
  const v = Number(bytes || 0);
  if (v < 1024) return `${v} B`;
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
  if (v < 1024 * 1024 * 1024) return `${(v / 1024 / 1024).toFixed(1)} MB`;
  return `${(v / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

export function formatTime(ts) {
  if (!ts) return "—";
  const d = typeof ts === "number" ? new Date(ts * 1000) : new Date(ts);
  if (Number.isNaN(d.getTime())) return String(ts);
  return d.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

export function looksLikeBiliUploader(text) {
  const v = (text || "").trim();
  if (!v) return false;
  if (/^\d{5,15}$/.test(v)) return true;
  if (/^https?:\/\/space\.bilibili\.com\/\d+(\/video|\/lists|\/favlist)?\/?(\?.*)?$/i.test(v)) {
    return !/(fid=|season_id=|series_id=|collectiondetail|seriesdetail)/i.test(v);
  }
  return false;
}

export function looksLikeMediaSource(text) {
  const v = (text || "").trim();
  if (!v) return false;
  if (looksLikeBiliUploader(v)) return false;
  return /^https?:\/\/.*(bilibili\.com|b23\.tv|youtube\.com|youtu\.be|xiaoyuzhoufm\.com)/i.test(v);
}
