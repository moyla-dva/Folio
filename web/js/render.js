import { escapeHtml, formatBytes, formatChars, formatTime, state } from "./state.js";

const JOB_LABELS = {
  queued: ["排队中", "accent"],
  running: ["运行中", "accent"],
  completed: ["已完成", ""],
  failed: ["失败", "danger"],
  cancelled: ["已取消", "warn"],
  interrupted: ["已中断", "warn"],
};

export function showToast(message) {
  const el = document.querySelector("#toast");
  if (!el) return;
  el.textContent = message;
  el.classList.add("is-visible");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.remove("is-visible"), 2400);
}

export function groupedCollections() {
  const map = new Map();
  for (const col of state.collections || []) {
    const g = (col.group_name || col.uploader || "").trim() || "未归类";
    if (!map.has(g)) map.set(g, { name: g, cols: [], totalItems: 0 });
    const bucket = map.get(g);
    bucket.cols.push(col);
    bucket.totalItems += Number(col.item_count || 0);
  }
  return [...map.values()];
}

export function renderGroupedSelectOptions(selectedId = null, includeAuto = false) {
  const groups = groupedCollections();
  const autoOpt = includeAuto ? `<option value="">自动按来源命名</option>` : "";
  return autoOpt + groups.map((grp) => `
    <optgroup label="${escapeHtml(grp.name)}">
      ${grp.cols.map((c) => {
        const sel = selectedId !== null && Number(selectedId) === Number(c.id) ? "selected" : "";
        return `<option value="${c.id}" ${sel}>${escapeHtml(c.name)}</option>`;
      }).join("")}
    </optgroup>
  `).join("");
}

export function renderRail() {
  const list = document.querySelector("#collection-list");
  const groups = groupedCollections();
  if (!state.collections.length) {
    list.innerHTML = `<div class="muted" style="padding:12px 10px">还没有合集，按 ⌘K 投入链接或新建合集</div>`;
  } else {
    list.innerHTML = groups.map((grp) => {
      const collapsed = state.collapsedGroups.has(grp.name);
      const rowsHtml = grp.cols.map((col) => {
        const active = col.id === state.activeCollectionId;
        const pinned = Boolean(col.pinned);
        const done = col.done_count || 0;
        const total = col.item_count || 0;
        const countText = done === total ? String(total) : `${done}/${total}`;
        return `
          <div class="col-row ${active ? "is-active" : ""}" data-col-id="${col.id}" data-group-name="${escapeHtml(grp.name)}" draggable="true" role="button" tabindex="0" title="${escapeHtml(col.name)}（可拖拽调序）">
            <span class="col-dot"></span>
            <span class="col-name">${escapeHtml(col.name)}</span>
            <button class="col-pin-btn ${pinned ? "is-pinned" : ""}" data-pin-col="${col.id}" type="button" title="${pinned ? "取消置顶" : "置顶到顶部"}">${pinned ? "★" : "☆"}</button>
            <span class="col-count">${countText}</span>
          </div>
        `;
      }).join("");
      return `
        <section class="col-group ${collapsed ? "is-collapsed" : ""}" data-group-box="${escapeHtml(grp.name)}">
          <button class="col-group-head" data-toggle-group="${escapeHtml(grp.name)}" type="button" title="点击折叠或展开「${escapeHtml(grp.name)}」">
            <span class="col-group-chev">▾</span>
            <span class="col-group-name">${escapeHtml(grp.name)}</span>
            <span class="col-group-count">${grp.totalItems}</span>
          </button>
          <div class="col-group-items">${rowsHtml}</div>
        </section>
      `;
    }).join("");
  }

  // Update group autocomplete datalist in collection edit modal
  const dl = document.querySelector("#col-group-options");
  if (dl) {
    dl.innerHTML = groups.map((g) => `<option value="${escapeHtml(g.name)}"></option>`).join("");
  }

  // Update collection selector inside ⌘K capture panel (grouped by author/shelf)
  const sel = document.querySelector("#cmd-capture-col");
  if (sel) {
    const prev = sel.value;
    sel.innerHTML = renderGroupedSelectOptions(prev ? Number(prev) : null, true);
    if (prev) sel.value = prev;
  }

  // Activity pill status (with proactive Tingwu expiry reminder)
  const summary = state.status?.summary || {};
  const activeJobs = summary.active_jobs || 0;
  const tingwu = state.status?.auth?.tingwu || {};
  const tingwuOk = Boolean(tingwu.valid);
  const expTs = Number(tingwu.earliest_cookie_expires_at || 0);
  const daysLeft = expTs > 0 ? Math.ceil((expTs * 1000 - Date.now()) / 86400000) : null;
  const expiringSoon = tingwuOk && daysLeft !== null && daysLeft <= 3;

  const pill = document.querySelector("#btn-open-activity");
  const dot = document.querySelector("#activity-dot");
  const text = document.querySelector("#activity-text");
  const count = document.querySelector("#activity-count");

  pill.classList.toggle("is-busy", activeJobs > 0);
  dot.classList.toggle("is-warn", (!tingwuOk || expiringSoon) && activeJobs === 0);
  if (activeJobs > 0) {
    text.textContent = `正在处理 ${activeJobs} 个任务`;
    count.textContent = "查看";
  } else if (!tingwuOk) {
    text.textContent = "听悟未连接";
    count.textContent = "去连接";
  } else if (expiringSoon) {
    text.textContent = daysLeft <= 0 ? "听悟授权已到期" : `听悟授权剩 ${daysLeft} 天`;
    count.textContent = "续期";
  } else {
    text.textContent = `${summary.done_count || 0} 篇 · ${formatChars(summary.total_chars || 0)}`;
    count.textContent = "";
  }
}

export function visibleEpisodes() {
  const q = state.filterQuery.trim().toLowerCase();
  return state.items.filter((item) => {
    if (state.filterState === "pending" && item.state === "done") return false;
    if (state.filterState === "error" && item.state !== "failed") return false;
    if (!q) return true;
    return [item.title, item.external_id, item.uploader].join(" ").toLowerCase().includes(q);
  });
}

export function renderStream() {
  const col = state.collections.find((c) => c.id === state.activeCollectionId);
  document.querySelector("#stream-col-name").textContent = col ? col.name : "选择合集";
  document.querySelector("#stream-col-meta").textContent = col
    ? `${col.done_count || 0}/${col.item_count || 0} 篇 · ${formatChars(col.total_chars || 0)}` + (col.source_url ? " · 已绑源" : "")
    : "—";
  document.querySelector("#btn-sync-col").disabled = !(col && col.source_url);
  document.querySelector("#btn-toggle-select").classList.toggle("is-active", state.selectMode);
  const sortEl = document.querySelector("#stream-sort");
  if (sortEl) {
    sortEl.disabled = !col;
    sortEl.value = col?.sort_mode || "date_asc";
  }

  const episodes = visibleEpisodes();
  const list = document.querySelector("#episode-list");
  if (!episodes.length) {
    list.innerHTML = `<div class="muted" style="padding:28px 14px;text-align:center">当前没有匹配的条目</div>`;
  } else {
    list.innerHTML = episodes.map((item, idx) => {
      const active = item.id === state.activeItemId;
      const order = item.episode_order !== null && item.episode_order !== undefined
        ? item.episode_order
        : idx + 1;
      const checked = state.selectedIds.has(item.id) ? "checked" : "";
      let dotHtml = "";
      if (["queued", "fetching_audio", "transcribing", "rendering"].includes(item.state)) {
        dotHtml = `<span class="ep-dot work" title="处理中 ${item.progress || 0}%"></span>`;
      } else if (item.state === "failed") {
        dotHtml = `<span class="ep-dot fail" title="${escapeHtml(item.error_message || "失败")}"></span>`;
      } else if (item.state !== "done") {
        dotHtml = `<span class="ep-dot warn" title="待处理"></span>`;
      }
      const metaParts = [
        item.char_count ? formatChars(item.char_count) : (item.state === "failed" ? "处理失败" : "待转录"),
        item.published_at || "",
      ].filter(Boolean);

      return `
        <button class="ep-row ${active ? "is-active" : ""}" data-ep-id="${item.id}" type="button">
          <span class="ep-num">
            ${state.selectMode ? `<input type="checkbox" data-select-id="${item.id}" ${checked} />` : String(order).padStart(2, "0")}
          </span>
          <span class="ep-body">
            <span class="ep-title">${escapeHtml(item.title)}</span>
            <span class="ep-meta">${dotHtml}<span>${escapeHtml(metaParts.join(" · "))}</span></span>
          </span>
        </button>
      `;
    }).join("");
  }

  const batchFloat = document.querySelector("#batch-float");
  batchFloat.hidden = !(state.selectMode && state.selectedIds.size > 0);
  document.querySelector("#batch-count").textContent = `已选 ${state.selectedIds.size}`;
}

function highlightText(raw, query) {
  const safe = escapeHtml(raw);
  if (!query || !query.trim()) return safe;
  const escapedQ = escapeHtml(query.trim()).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  try {
    return safe.replace(new RegExp(escapedQ, "gi"), (m) => `<mark>${m}</mark>`);
  } catch {
    return safe;
  }
}

export function renderCanvas() {
  const item = state.items.find((i) => i.id === state.activeItemId) || state.activeTranscript?.item;
  const controls = document.querySelector("#canvas-controls");
  const crumb = document.querySelector("#canvas-crumb");
  const article = document.querySelector("#article-view");

  document.querySelector("#workspace").classList.toggle("is-focus", state.focusMode);
  document.querySelector("#btn-toggle-focus").classList.toggle("is-active", state.focusMode);

  if (!item) {
    controls.hidden = true;
    crumb.textContent = "文稿画布";
    article.innerHTML = `
      <div class="canvas-empty">
        <div class="empty-glyph">¶</div>
        <h2>选择一篇文稿开始阅读</h2>
        <p>按 <kbd>⌘K</kbd> 随时检索全部文稿或粘贴新链接，或直接将本地音视频拖进窗口。</p>
      </div>
    `;
    return;
  }

  crumb.textContent = `${item.collection_name || ""} / ${item.external_id || ""}`;
  const srcLink = document.querySelector("#link-source-url");
  if (item.source_url) {
    srcLink.href = item.source_url;
    srcLink.hidden = false;
  } else {
    srcLink.hidden = true;
  }

  if (item.state !== "done" || !state.activeTranscript) {
    controls.hidden = true;
    const isBusy = ["queued", "fetching_audio", "transcribing", "rendering"].includes(item.state);
    const isFailed = item.state === "failed";
    article.innerHTML = `
      <div class="canvas-empty">
        <div class="empty-glyph">${isBusy ? "◌" : isFailed ? "!" : "♪"}</div>
        <h2>${escapeHtml(item.title)}</h2>
        <p>${
          isBusy
            ? `后台正在处理中（${item.progress || 0}%），完成后将自动呈现精读排版…`
            : isFailed
              ? `上次处理失败：${escapeHtml(item.error_message || "未知错误")}`
              : "该条目尚未生成文稿，点击下方按钮立即自动完成音频提取与转录。"
        }</p>
        ${!isBusy ? `<button class="primary-btn" id="btn-run-active-item" type="button">${isFailed ? "重新执行" : "开始提取并转录"}</button>` : ""}
      </div>
    `;
    return;
  }

  controls.hidden = false;
  const tr = state.activeTranscript;
  const hasPolished = Boolean(tr.has_polished);
  const diffTab = document.querySelector("#btn-fmt-diff");
  if (diffTab) diffTab.hidden = !hasPolished;
  if (!hasPolished && state.format === "diff") state.format = "md_clean";

  const verBtn = document.querySelector("#btn-toggle-version");
  if (verBtn) {
    verBtn.hidden = !hasPolished || state.format === "diff";
    verBtn.textContent = tr.active_version === "raw" ? "当前：原文 ⇄" : "当前：精校版 ⇄";
  }

  document.querySelectorAll("#format-switcher .seg-btn").forEach((b) => {
    b.classList.toggle("is-active", b.dataset.fmt === state.format);
  });

  const bylineParts = [
    item.uploader || "",
    item.published_at || "",
    formatChars(item.char_count || tr.char_count || 0),
    item.transcript_engine === "local_whisper" ? "本地 Whisper" : "通义听悟",
    hasPolished && tr.active_version === "polished"
      ? (tr.polished_model === "manual_edit" ? "已人工微调" : `已精校 · ${tr.polished_model}`)
      : "",
  ].filter(Boolean);

  let bodyHtml = "";
  if (state.format === "srt") {
    bodyHtml = `<pre class="article-raw">${escapeHtml(tr.content || "")}</pre>`;
  } else if (state.format === "txt_clean") {
    const blocks = (tr.content || "").split(/\n{2,}/).filter((b) => b.trim());
    bodyHtml = `<div class="article-body">${blocks.map((p) => `<p>${highlightText(p, state.highlightQuery)}</p>`).join("")}</div>`;
  } else if (state.format === "diff" && Array.isArray(tr.diffs)) {
    const diffs = state.diffOnlyChanged ? tr.diffs.filter((d) => d.changed) : tr.diffs;
    const banner = `
      <div class="diff-banner">
        <span>精校对比 · 共改动 <strong>${tr.changed_segments || 0}</strong> / ${tr.diffs.length} 段</span>
        <div class="btn-group" style="margin-top:0">
          <label class="check-row"><input id="chk-diff-only" type="checkbox" ${state.diffOnlyChanged ? "checked" : ""} /><span>只看改动段落</span></label>
          <button class="subtle-btn danger" id="btn-revert-polish" type="button">还原为原文</button>
        </div>
      </div>
    `;
    const rowsHtml = diffs.length
      ? diffs.map((d) => {
        const inner = (d.ops || []).map((op) => {
          if (op.op === "del") return `<del class="diff-del">${escapeHtml(op.text)}</del>`;
          if (op.op === "ins") return `<ins class="diff-ins">${escapeHtml(op.text)}</ins>`;
          return escapeHtml(op.text);
        }).join("");
        const playBtn = tr.audio_available
          ? `<button class="para-act-btn" data-play-time="${escapeHtml(d.start || "00:00")}" type="button">▶ ${escapeHtml(d.start || "00:00")}</button>`
          : "";
        return `
          <div class="para-unit" data-seg-idx="${d.index}">
            ${playBtn ? `<div class="para-actions">${playBtn}</div>` : ""}
            ${d.start ? `<div class="seg-meta"><span class="seg-time">${escapeHtml(d.start)}</span></div>` : ""}
            <p>${inner}</p>
          </div>
        `;
      }).join("")
      : `<div class="muted" style="padding:24px 0;text-align:center">原文与精校版完全一致，没有文字改动。</div>`;
    bodyHtml = `${banner}<div class="article-body">${rowsHtml}</div>`;
  } else {
    const segs = tr.segments || [];
    const showTimestamps = state.format === "md_timestamped";
    const uniqueSpeakers = new Set(segs.map((s) => s.speaker).filter(Boolean));
    const showSpeakers = uniqueSpeakers.size > 1;
    const canEdit = tr.active_version !== "raw" || !hasPolished;

    bodyHtml = `<div class="article-body">${segs.map((seg, idx) => {
      if (state.editingSegmentIdx === idx) {
        return `
          <div class="para-editor" data-editing-idx="${idx}">
            <textarea id="inline-seg-textarea">${escapeHtml(seg.text || "")}</textarea>
            <div class="para-editor-bar">
              <span>保存后自动同步输出 Markdown 与全文索引（⌘↵ 保存 · Esc 取消）</span>
              <div class="btn-group" style="margin-top:0">
                <button class="subtle-btn" id="btn-cancel-seg" type="button">取消</button>
                <button class="primary-btn" id="btn-save-seg" type="button">保存段落</button>
              </div>
            </div>
          </div>
        `;
      }
      const playBtn = tr.audio_available
        ? `<button class="para-act-btn" data-play-time="${escapeHtml(seg.start || "00:00")}" type="button" title="从此处回听原音频">▶ ${escapeHtml(seg.start || "00:00")}</button>`
        : "";
      const editBtn = canEdit
        ? `<button class="para-act-btn" data-edit-seg="${idx}" type="button" title="原地修改本段文字">编辑</button>`
        : "";
      const metaHtml = (showTimestamps || showSpeakers)
        ? `<div class="seg-meta">
             ${showSpeakers && seg.speaker ? `<span class="seg-speaker">${escapeHtml(seg.speaker)}</span>` : ""}
             ${showTimestamps && seg.start ? `<span class="seg-time">${escapeHtml(seg.start)}</span>` : ""}
           </div>`
        : "";
      return `
        <div class="para-unit" data-seg-idx="${idx}">
          ${(playBtn || editBtn) ? `<div class="para-actions">${playBtn}${editBtn}</div>` : ""}
          ${metaHtml}
          <p>${highlightText(seg.text || "", state.highlightQuery)}</p>
        </div>
      `;
    }).join("")}</div>`;
  }

  article.innerHTML = `
    <div class="article-kicker">${escapeHtml(item.collection_name || "")}</div>
    <h1 class="article-title">${escapeHtml(item.title)}</h1>
    <div class="article-byline">${bylineParts.map((p) => `<span>${escapeHtml(p)}</span>`).join("")}</div>
    ${bodyHtml}
  `;
}

export function renderCmdResults() {
  const container = document.querySelector("#cmd-results");
  if (!state.cmdResults.length) {
    container.innerHTML = `<div class="muted" style="padding:18px;text-align:center">没有匹配项</div>`;
    return;
  }
  container.innerHTML = state.cmdResults.map((entry, idx) => {
    const sel = idx === state.cmdSelectedIdx ? "is-selected" : "";
    return `
      <button class="cmd-item ${sel}" data-cmd-idx="${idx}" type="button">
        <div class="cmd-item-top">
          <span class="cmd-item-title">${escapeHtml(entry.title)}</span>
          ${entry.badge ? `<span class="tag">${escapeHtml(entry.badge)}</span>` : ""}
        </div>
        ${entry.subtitle ? `<div class="cmd-item-sub">${entry.subtitleHtml ? entry.subtitle : escapeHtml(entry.subtitle)}</div>` : ""}
      </button>
    `;
  }).join("");
}

function formatClock(ts) {
  if (!ts) return "--:--:--";
  const d = new Date(Number(ts) * 1000);
  if (Number.isNaN(d.getTime())) return "--:--:--";
  return d.toLocaleTimeString("zh-CN", { hour12: false });
}

function stageIndexForJob(job) {
  if (!job) return 0;
  if (job.status === "completed") return 4;
  if (job.stage === "rendering") return 3;
  if (job.stage === "transcribing" || job.stage === "polishing") return 2;
  if (job.stage === "fetching_audio") return 1;
  if ((job.progress || 0) >= 90) return 3;
  if ((job.progress || 0) >= 45) return 2;
  if ((job.progress || 0) >= 5) return 1;
  return 0;
}

export function renderActivitySheet() {
  const allJobs = state.jobs || [];
  const activeJobs = allJobs.filter((j) => j.status === "queued" || j.status === "running");
  const unresolvedFailed = allJobs.filter((j) => ["failed", "cancelled", "interrupted"].includes(j.status) && !j.resolved);
  const doneJobs = allJobs.filter((j) => j.status === "completed");

  const unresolvedItemCount = new Set(unresolvedFailed.map((j) => j.item_id).filter(Boolean)).size;
  document.querySelector("#cnt-job-all").textContent = String(allJobs.length);
  document.querySelector("#cnt-job-active").textContent = String(activeJobs.length);
  document.querySelector("#cnt-job-failed").textContent = String(unresolvedFailed.length);
  document.querySelector("#cnt-job-done").textContent = String(doneJobs.length);

  document.querySelector("#activity-summary-sub").textContent =
    `进行中 ${activeJobs.length} · 待重试 ${unresolvedItemCount} 篇 · 已完成 ${doneJobs.length}`;

  const retryAllBtn = document.querySelector("#btn-retry-all-failed");
  if (retryAllBtn) {
    retryAllBtn.hidden = unresolvedItemCount === 0;
    retryAllBtn.textContent = `一键重试失败 (${unresolvedItemCount})`;
  }

  document.querySelectorAll("#activity-filters .filter-tab").forEach((t) => {
    t.classList.toggle("is-active", t.dataset.jobFilter === state.jobFilter);
  });

  const filtered = allJobs.filter((j) => {
    if (state.jobFilter === "active") return j.status === "queued" || j.status === "running";
    if (state.jobFilter === "failed") return ["failed", "cancelled", "interrupted"].includes(j.status) && !j.resolved;
    if (state.jobFilter === "completed") return j.status === "completed";
    return true;
  });

  const list = document.querySelector("#job-list");
  if (!filtered.length) {
    list.innerHTML = `<div class="muted" style="padding:36px 16px;text-align:center">当前筛选下暂无任务</div>`;
  } else {
    list.innerHTML = filtered.map((job) => {
      const [baseLabel, baseCls] = JOB_LABELS[job.status] || [job.status, ""];
      const isResolved = Boolean(job.resolved);
      const label = isResolved ? "已补跑" : (job.status === "running" ? `运行中 ${job.progress}%` : baseLabel);
      const cls = isResolved ? "" : baseCls;
      const active = job.id === state.selectedJobId;
      const isRunning = job.status === "running" || job.status === "queued";
      const isErr = job.status === "failed" && !isResolved;

      let caption = `${formatTime(job.created_at)}`;
      if (job.collection_name) caption += ` · ${job.collection_name}`;
      if (isErr) {
        caption = job.error_message || job.last_log?.message || "执行失败，点右侧重试";
      } else if (isRunning && job.last_log?.message) {
        caption = job.last_log.message;
      }

      return `
        <div class="job-row ${active ? "is-active" : ""} ${isResolved ? "is-superseded" : ""}" data-job-id="${job.id}">
          <div class="job-row-top">
            <span class="job-title" title="${escapeHtml(job.title)}">${escapeHtml(job.title)}</span>
            <span class="tag ${cls}">${escapeHtml(label)}</span>
          </div>
          <div class="job-caption ${isErr ? "is-error" : ""}">${escapeHtml(caption)}</div>
          ${isRunning ? `<div class="job-bar"><div class="job-bar-fill" style="width:${Math.max(4, job.progress || 0)}%"></div></div>` : ""}
        </div>
      `;
    }).join("");
  }

  const pane = document.querySelector("#job-detail-pane");
  const d = state.selectedJobDetail;
  if (!d) {
    pane.innerHTML = `<div class="job-detail-empty muted">选择左侧任务查看执行阶段与日志</div>`;
    return;
  }

  const matchedSummary = allJobs.find((j) => j.id === d.id) || {};
  const isResolved = Boolean(matchedSummary.resolved);
  const [label, cls] = isResolved ? ["已补跑", ""] : (JOB_LABELS[d.status] || [d.status, ""]);
  const canCancel = d.status === "queued" || d.status === "running";
  const canRetry = ["failed", "cancelled", "interrupted"].includes(d.status) && !isResolved;
  const canOpenItem = d.item_id && (d.status === "completed" || isResolved);

  const steps = d.kind === "polish"
    ? ["入队", "分段精校", "写回文稿", "完成"]
    : ["音频下载", "听悟转写", "生成文稿", "完成"];
  const curStep = stageIndexForJob(d);

  const stepperHtml = `
    <div class="stepper">
      ${steps.map((name, idx) => {
        let sCls = "";
        let icon = String(idx + 1);
        if (d.status === "completed") {
          sCls = "is-done";
          icon = "✓";
        } else if (d.status === "failed" && idx === Math.max(0, curStep - 1)) {
          sCls = "is-fail";
          icon = "!";
        } else if (idx < curStep) {
          sCls = "is-done";
          icon = "✓";
        } else if (idx === curStep && (d.status === "running" || d.status === "queued")) {
          sCls = "is-now";
          icon = "●";
        }
        return `<div class="step-node ${sCls}"><span>${icon}</span><span>${name}</span></div>`;
      }).join("")}
    </div>
  `;

  const errCallout = d.status === "failed" && !isResolved
    ? `<div class="job-error-callout">失败原因：${escapeHtml(d.error_message || "网络超时或接口波动（已自动升级直连与重试保护，点击重试即可）")}</div>`
    : "";

  const logsHtml = (d.logs || []).length
    ? (d.logs || []).map((l) => {
      const lCls = l.level === "error" ? "is-error" : l.level === "warn" ? "is-warn" : "";
      return `
        <div class="log-entry ${lCls}">
          <span class="log-ts">${formatClock(l.created_at)}</span>
          <span class="log-msg">${escapeHtml(l.message)}</span>
        </div>
      `;
    }).join("")
    : `<div class="muted" style="padding:12px;text-align:center">暂无日志记录</div>`;

  pane.innerHTML = `
    <div class="job-detail-head">
      <div class="job-detail-title-row">
        <h3 class="job-detail-title">${escapeHtml(d.title)}</h3>
        <span class="tag ${cls}">${escapeHtml(label)}</span>
      </div>
      <div class="job-detail-meta">
        <span>${formatTime(d.created_at)} · ID ${escapeHtml(d.id)}</span>
        <div class="btn-group" style="margin-top:0">
          ${canOpenItem ? `<button class="primary-btn" data-jump-item="${d.item_id}" data-jump-col="${matchedSummary.item_collection_id || d.collection_id || ""}" type="button">阅读文稿</button>` : ""}
          ${canRetry ? `<button class="primary-btn" data-retry-job="${d.id}" type="button">重试任务</button>` : ""}
          ${canCancel ? `<button class="subtle-btn danger" data-cancel-job="${d.id}" type="button">中止任务</button>` : ""}
          <button class="subtle-btn" id="btn-copy-job-logs" type="button">复制日志</button>
        </div>
      </div>
    </div>
    ${stepperHtml}
    ${errCallout}
    <div class="log-timeline">${logsHtml}</div>
  `;
}

export function renderSettingsSheet() {
  const st = state.status;
  if (!st) return;
  const tingwu = st.auth?.tingwu || {};
  const bili = st.auth?.bilibili || {};

  const tTag = document.querySelector("#set-tingwu-tag");
  tTag.textContent = tingwu.valid ? `已连接 (${tingwu.storage || "local"})` : "未连接";
  tTag.className = `tag ${tingwu.valid ? "accent" : "warn"}`;
  document.querySelector("#set-tingwu-desc").textContent = tingwu.valid
    ? `userId=${tingwu.user_id || "--"} · ${tingwu.cookie_count || 0} 条 Cookie · 更新于 ${formatTime(tingwu.exported_at)}`
    : "点击「1. 打开登录页」登录听悟后，再点「2. 读取登录态」，或直接复用原 B-TQ 授权。";
  document.querySelector("#btn-tingwu-v1").hidden = !st.legacy_v1_tingwu_auth_present;

  const bTag = document.querySelector("#set-bili-tag");
  bTag.textContent = bili.present ? `已连接 (${bili.storage || "local"})` : "未连接";
  bTag.className = `tag ${bili.present ? "accent" : "warn"}`;
  const bDesc = document.querySelector("#set-bili-desc");
  if (bDesc) {
    bDesc.textContent = bili.present
      ? `B 站登录态已安全保存（${formatBytes(bili.size)}），可直接解析 UP 空间投稿列表与私密收藏夹。`
      : "无需装插件：打开登录页扫码登录 B 站后，点「读取登录态」即可自动保存至 Keychain。";
  }

  const llm = st.auth?.llm || {};
  const lTag = document.querySelector("#set-llm-tag");
  if (lTag) {
    lTag.textContent = llm.configured ? `已配置 (${llm.model})` : "未配置";
    lTag.className = `tag ${llm.configured ? "accent" : "warn"}`;
    document.querySelector("#set-llm-desc").textContent = llm.api_key_present
      ? `API Key 已安全保存（${llm.api_key_masked} · ${llm.storage || "local"}），点击任意文稿顶部「AI 精校」即可使用。`
      : "支持 DeepSeek / Gemini / 通义千问等任意 OpenAI 兼容接口，API Key 加密存入 macOS Keychain。";
    const urlInput = document.querySelector("#cfg-llm-url");
    const modelInput = document.querySelector("#cfg-llm-model");
    if (urlInput && !urlInput.matches(":focus")) urlInput.value = llm.base_url || "";
    if (modelInput && !modelInput.matches(":focus")) modelInput.value = llm.model || "";
  }

  document.querySelector("#cfg-output-dir").value = st.output_dir || "";
  document.querySelector("#cfg-retention").value = st.settings?.audio_retention || "keep_all";
  document.querySelector("#cfg-engine").value = st.settings?.default_engine || "tingwu";

  const env = st.environment || {};
  document.querySelector("#set-env-python").textContent = `Python ${env.python || ""}`;
  const rows = [
    ["yt-dlp SDK", env.yt_dlp_sdk],
    ["ffmpeg", env.ffmpeg],
    ["Google Chrome", env.chrome],
    ["本地 Whisper", Boolean(env.local_whisper?.available)],
  ];
  document.querySelector("#set-env-grid").innerHTML = rows.map(([name, ok]) => `
    <div class="env-item">
      <span>${escapeHtml(name)}</span>
      <span class="tag ${ok ? "accent" : "warn"}">${ok ? "就绪" : "未安装"}</span>
    </div>
  `).join("");
}
