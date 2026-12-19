(() => {
  "use strict";

  const statusPill = document.getElementById("status-pill");
  const statusText = document.getElementById("status-text");
  const themeToggle = document.getElementById("theme-toggle");
  const tabUploads = document.getElementById("tab-uploads");
  const tabSettings = document.getElementById("tab-settings");
  const panelUploads = document.getElementById("panel-uploads");
  const panelConfig = document.getElementById("panel-config");

  const authCard = document.getElementById("auth-card");
  const tokenForm = document.getElementById("token-form");
  const tokenInput = document.getElementById("token-input");
  const folderHighlight = document.getElementById("folder-highlight");
  const projectDirEl = document.getElementById("project-dir");
  const projectSubtitle = document.getElementById("project-subtitle");
  const limitsInfo = document.getElementById("limits-info");
  const themeModeButtons = Array.from(document.querySelectorAll(".theme-mode-btn"));
  const themeModeNote = document.getElementById("theme-mode-note");

  const dropZone = document.getElementById("drop-zone");
  const uploadGroupRow = document.getElementById("upload-group-row");
  const uploadGroupInput = document.getElementById("upload-group-input");
  const groupDatalist = document.getElementById("group-datalist");
  const fileInput = document.getElementById("file-input");
  const cameraInput = document.getElementById("camera-input");
  const queueCard = document.getElementById("queue-card");
  const queueList = document.getElementById("queue-list");
  const clearQueueBtn = document.getElementById("clear-queue-btn");
  const feedbackBox = document.getElementById("feedback-box");

  const refCount = document.getElementById("ref-count");
  const copyAllBtn = document.getElementById("copy-all-btn");
  const searchInput = document.getElementById("search-input");
  const groupFilter = document.getElementById("group-filter");
  const sortSelect = document.getElementById("sort-select");
  const emptyState = document.getElementById("empty-state");
  const referenceList = document.getElementById("reference-list");

  const toggleButtons = Array.from(document.querySelectorAll(".toggle-pill"));
  const limitsForm = document.getElementById("limits-form");
  const inputStorageDir = document.getElementById("input-storage-dir");
  const inputMaxMb = document.getElementById("input-max-mb");
  const inputMaxFiles = document.getElementById("input-max-files");
  const resetConfigBtn = document.getElementById("reset-config-btn");
  const configFeedback = document.getElementById("config-feedback");
  const actionGitignoreBtn = document.getElementById("action-gitignore-btn");
  const actionCleanBtn = document.getElementById("action-clean-btn");
  const cmdList = document.getElementById("cmd-list");

  const previewModal = document.getElementById("preview-modal");
  const previewBackdrop = document.getElementById("preview-backdrop");
  const previewClose = document.getElementById("preview-close");
  const previewTitle = document.getElementById("preview-title");
  const previewMeta = document.getElementById("preview-meta");
  const previewBody = document.getElementById("preview-body");

  const IMAGE_PREVIEW_FORMATS = new Set(["PNG", "JPEG", "WEBP", "GIF", "BMP", "SVG"]);
  const TEXT_PREVIEW_FORMATS = new Set(["TXT", "MD"]);

  let sessionToken = "";
  let sessionActive = false;
  let cachedRefs = [];
  let cachedGroups = [];
  let sessionMeta = null;
  let editingKey = null;
  let editingMode = null; // "rename" | "move"
  let cleanConfirmPending = false;
  let searchTimer = null;
  let previewObjectUrl = null;
  let queueSeq = 0;
  let activeUploads = 0;
  const uploadQueue = [];

  const TOKEN_STORAGE_KEY = "refdeck_token_" + (window.location.port || "default");

  function storeSessionToken(tok) {
    try {
      if (tok) {
        window.sessionStorage.setItem(TOKEN_STORAGE_KEY, tok);
      } else {
        window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
      }
    } catch (_) {}
  }

  function extractInitialToken() {
    const searchParams = new URLSearchParams(window.location.search);
    const queryToken = searchParams.get("token");
    if (queryToken) {
      storeSessionToken(queryToken);
      try {
        window.history.replaceState(null, "", "/#token=" + encodeURIComponent(queryToken));
      } catch (_) {
        // Ignore history restrictions.
      }
      return queryToken;
    }

    const hashRaw = window.location.hash.startsWith("#")
      ? window.location.hash.slice(1)
      : window.location.hash;
    const hashToken = new URLSearchParams(hashRaw).get("token") || "";
    if (hashToken) {
      storeSessionToken(hashToken);
      return hashToken;
    }

    try {
      return window.sessionStorage.getItem(TOKEN_STORAGE_KEY) || "";
    } catch (_) {
      return "";
    }
  }

  function renderThemeIcon(mode, resolved) {
    const svg = themeToggle.querySelector("svg");
    if (!svg) return;
    svg.textContent = "";
    const ns = "http://www.w3.org/2000/svg";
    if (mode === "system") {
      const rect = document.createElementNS(ns, "rect");
      rect.setAttribute("x", "3");
      rect.setAttribute("y", "4");
      rect.setAttribute("width", "18");
      rect.setAttribute("height", "12");
      rect.setAttribute("rx", "2");
      const stand = document.createElementNS(ns, "path");
      stand.setAttribute("d", "M8 20h8M12 16v4");
      svg.appendChild(rect);
      svg.appendChild(stand);
    } else if (resolved === "dark") {
      const moon = document.createElementNS(ns, "path");
      moon.setAttribute("d", "M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z");
      svg.appendChild(moon);
    } else {
      const sun = document.createElementNS(ns, "circle");
      sun.setAttribute("cx", "12");
      sun.setAttribute("cy", "12");
      sun.setAttribute("r", "4");
      const rays = document.createElementNS(ns, "path");
      rays.setAttribute(
        "d",
        "M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"
      );
      svg.appendChild(sun);
      svg.appendChild(rays);
    }
  }

  function syncThemeUI(state) {
    const info = state || (window.REFdeckTheme ? window.REFdeckTheme.getState() : { mode: "system", resolved: "light" });
    const resolvedLabel = info.resolved === "dark" ? "Dark" : "Light";
    const label =
      info.mode === "system"
        ? "Theme: System (" + resolvedLabel + ")"
        : "Theme: " + (info.mode === "dark" ? "Dark" : "Light");
    themeToggle.title = label;
    themeToggle.setAttribute("aria-label", label);
    renderThemeIcon(info.mode, info.resolved);

    if (themeModeNote) {
      themeModeNote.textContent =
        info.mode === "system"
          ? "Following device/browser preference (" + resolvedLabel + ")."
          : "Manual " + info.mode + " mode saved across sessions.";
    }
    for (const btn of themeModeButtons) {
      const active = btn.dataset.themeMode === info.mode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    }
  }

  function switchTab(tabName) {
    const showUploads = tabName === "uploads";
    panelUploads.classList.toggle("hidden", !showUploads);
    panelConfig.classList.toggle("hidden", showUploads);
    tabUploads.classList.toggle("active", showUploads);
    tabSettings.classList.toggle("active", !showUploads);
    tabUploads.setAttribute("aria-selected", showUploads ? "true" : "false");
    tabSettings.setAttribute("aria-selected", showUploads ? "false" : "true");
  }

  function setStatus(text, state) {
    statusText.textContent = text;
    statusPill.className = "pill pill-green status-pill";
    if (state === "error") {
      statusPill.classList.add("status-error");
      sessionActive = false;
    } else if (state === "connecting") {
      statusPill.classList.add("status-connecting");
      sessionActive = false;
    } else {
      sessionActive = true;
    }
  }

  function showBanner(el, message, level) {
    el.textContent = message;
    el.className = "feedback feedback-" + level;
  }

  function hideBanner(el) {
    el.textContent = "";
    el.className = "feedback hidden";
  }

  function formatBytes(bytes) {
    if (typeof bytes !== "number" || bytes < 0) return "0 B";
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return Math.round(bytes / 1024) + " KB";
    return (bytes / (1024 * 1024)).toFixed(1) + " MB";
  }

  function formatDate(ts) {
    if (!ts) return "";
    const d = new Date(ts * 1000);
    if (Number.isNaN(d.getTime())) return "";
    return d.toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function splitFilename(name) {
    const dotIdx = name.lastIndexOf(".");
    if (dotIdx <= 0) return { stem: name, ext: "" };
    return { stem: name.slice(0, dotIdx), ext: name.slice(dotIdx) };
  }

  function handleUnauthorized() {
    storeSessionToken("");
    setStatus("Auth required", "error");
    authCard.classList.remove("hidden");
    if (projectDirEl) {
      projectDirEl.textContent = "";
      projectDirEl.classList.add("hidden");
    }
  }

  async function apiRequest(path, options) {
    const opts = Object.assign({}, options || {});
    opts.headers = Object.assign({ "X-REFdeck-Token": sessionToken }, opts.headers || {});
    opts.credentials = "same-origin";

    let response;
    try {
      response = await fetch(path, opts);
    } catch (_) {
      setStatus("Disconnected", "error");
      renderReferences(cachedRefs);
      throw new Error("REFdeck server session is offline.");
    }

    let data = null;
    try {
      data = await response.json();
    } catch (_) {
      data = null;
    }

    if (response.status === 401) {
      handleUnauthorized();
    }

    if (!response.ok) {
      const msg = (data && data.detail) || "Request failed (" + response.status + ").";
      const err = new Error(msg);
      err.status = response.status;
      throw err;
    }
    return data;
  }

  async function copyText(text, button, fallbackBanner) {
    if (!text) {
      showBanner(fallbackBanner || feedbackBox, "Nothing to copy yet.", "warning");
      return;
    }
    let copied = false;
    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(text);
        copied = true;
      } catch (_) {
        copied = false;
      }
    }
    if (!copied) {
      const textarea = document.createElement("textarea");
      textarea.value = text;
      textarea.setAttribute("readonly", "");
      textarea.style.position = "fixed";
      textarea.style.opacity = "0";
      document.body.appendChild(textarea);
      textarea.select();
      try {
        copied = document.execCommand("copy");
      } catch (_) {
        copied = false;
      }
      document.body.removeChild(textarea);
    }

    if (copied && button) {
      const original = button.textContent;
      button.textContent = "Copied!";
      button.classList.add("copied-pop");
      setTimeout(() => {
        button.textContent = original;
        button.classList.remove("copied-pop");
      }, 1100);
    } else if (!copied) {
      showBanner(
        fallbackBanner || feedbackBox,
        "Clipboard unavailable. Copy manually:\n" + text,
        "warning"
      );
    }
  }

  function syncGroupControls(groups) {
    cachedGroups = (groups || []).slice();
    groupDatalist.textContent = "";
    for (const grp of cachedGroups) {
      const opt = document.createElement("option");
      opt.value = grp;
      groupDatalist.appendChild(opt);
    }

    const prev = groupFilter.value;
    groupFilter.textContent = "";
    const optAll = document.createElement("option");
    optAll.value = "__all__";
    optAll.textContent = "All groups";
    groupFilter.appendChild(optAll);

    const optRoot = document.createElement("option");
    optRoot.value = "";
    optRoot.textContent = "default";
    groupFilter.appendChild(optRoot);

    for (const grp of cachedGroups) {
      const opt = document.createElement("option");
      opt.value = grp;
      opt.textContent = grp;
      groupFilter.appendChild(opt);
    }

    if (prev === "__all__" || prev === "" || cachedGroups.includes(prev)) {
      groupFilter.value = prev;
    } else {
      groupFilter.value = "__all__";
    }
  }

  function closePreview() {
    previewModal.classList.add("hidden");
    previewBody.textContent = "";
    if (previewObjectUrl) {
      URL.revokeObjectURL(previewObjectUrl);
      previewObjectUrl = null;
    }
  }

  async function openPreview(item) {
    if (!sessionActive) return;
    closePreview();
    previewTitle.textContent = item.ref_key || item.name;
    previewMeta.textContent =
      (item.format || "FILE") +
      " · " +
      formatBytes(item.size_bytes) +
      (item.modified_at ? " · " + formatDate(item.modified_at) : "");
    previewBody.textContent = "Loading preview...";
    previewModal.classList.remove("hidden");

    const refKey = item.ref_key || item.name;
    const isText = TEXT_PREVIEW_FORMATS.has(item.format);
    const url =
      "/api/references/content?ref=" +
      encodeURIComponent(refKey) +
      (isText ? "&max_bytes=262144" : "");

    try {
      const resp = await fetch(url, {
        headers: { "X-REFdeck-Token": sessionToken },
        credentials: "same-origin",
      });
      if (!resp.ok) {
        let msg = "Unable to load preview.";
        try {
          const data = await resp.json();
          if (data && data.detail) msg = data.detail;
        } catch (_) {}
        previewBody.textContent = msg;
        return;
      }

      previewBody.textContent = "";
      if (IMAGE_PREVIEW_FORMATS.has(item.format)) {
        const blob = await resp.blob();
        previewObjectUrl = URL.createObjectURL(blob);
        const img = document.createElement("img");
        img.className = "preview-img";
        img.src = previewObjectUrl;
        img.alt = item.name;
        previewBody.appendChild(img);
      } else if (isText) {
        const text = await resp.text();
        const pre = document.createElement("pre");
        pre.className = "preview-text";
        pre.textContent = text;
        previewBody.appendChild(pre);
        if (resp.headers.get("X-REFdeck-Truncated") === "1") {
          const note = document.createElement("p");
          note.className = "muted-copy";
          note.textContent = "Preview truncated at 256 KB.";
          previewBody.appendChild(note);
        }
      } else {
        const blob = await resp.blob();
        previewObjectUrl = URL.createObjectURL(blob);
        const info = document.createElement("p");
        info.className = "muted-copy";
        info.textContent = "PDF document ready for local viewing or download.";
        const dl = document.createElement("a");
        dl.className = "neo-btn pill-yellow";
        dl.href = previewObjectUrl;
        dl.download = item.name;
        dl.textContent = "Open / Download PDF";
        previewBody.appendChild(info);
        previewBody.appendChild(dl);
      }
    } catch (_) {
      previewBody.textContent = "Preview unavailable while offline.";
    }
  }

  function buildReferenceItem(item, index) {
    const key = item.ref_key || item.name;
    const li = document.createElement("li");
    li.className = "reference-item";
    li.style.animationDelay = Math.min(index, 8) * 20 + "ms";

    const mainRow = document.createElement("div");
    mainRow.className = "ref-main-row";

    const info = document.createElement("div");
    info.className = "ref-info";

    const nameBtn = document.createElement("button");
    nameBtn.type = "button";
    nameBtn.className = "ref-name-btn";
    nameBtn.textContent = item.name;
    nameBtn.title = "Preview " + item.name;
    nameBtn.addEventListener("click", () => openPreview(item));
    info.appendChild(nameBtn);

    if (item.group) {
      const grpBadge = document.createElement("span");
      grpBadge.className = "pill pill-purple ref-badge";
      grpBadge.textContent = item.group + "/";
      info.appendChild(grpBadge);
    }

    if (item.format) {
      const fmtBadge = document.createElement("span");
      fmtBadge.className = "pill pill-blue ref-badge";
      fmtBadge.textContent = item.format;
      info.appendChild(fmtBadge);
    }

    const sizeBadge = document.createElement("span");
    sizeBadge.className = "pill pill-amber ref-badge";
    sizeBadge.textContent = formatBytes(item.size_bytes);
    info.appendChild(sizeBadge);

    if (item.modified_at) {
      const dateEl = document.createElement("span");
      dateEl.className = "ref-meta-date";
      dateEl.textContent = formatDate(item.modified_at);
      info.appendChild(dateEl);
    }

    mainRow.appendChild(info);
    li.appendChild(mainRow);

    const actionsBar = document.createElement("div");
    actionsBar.className = "ref-actions-bar";

    const copyStrip = document.createElement("div");
    copyStrip.className = "copy-strip";
    const copyLabel = document.createElement("span");
    copyLabel.className = "copy-label";
    copyLabel.textContent = "Copy:";
    copyStrip.appendChild(copyLabel);

    const copyAbs = document.createElement("button");
    copyAbs.type = "button";
    copyAbs.className = "neo-btn pill-white btn-xs";
    copyAbs.textContent = "Abs";
    copyAbs.title = "Copy absolute path";
    copyAbs.addEventListener("click", () => copyText(item.path, copyAbs, feedbackBox));

    const copyRel = document.createElement("button");
    copyRel.type = "button";
    copyRel.className = "neo-btn pill-white btn-xs";
    copyRel.textContent = "Rel";
    copyRel.title = "Copy project-relative path";
    copyRel.addEventListener("click", () => copyText(item.relative_path, copyRel, feedbackBox));

    const copyMd = document.createElement("button");
    copyMd.type = "button";
    copyMd.className = "neo-btn pill-white btn-xs";
    copyMd.textContent = "MD";
    copyMd.title = "Copy Markdown link";
    copyMd.addEventListener("click", () =>
      copyText(item.markdown || item.relative_path, copyMd, feedbackBox)
    );

    copyStrip.appendChild(copyAbs);
    copyStrip.appendChild(copyRel);
    copyStrip.appendChild(copyMd);

    const controls = document.createElement("div");
    controls.className = "ref-controls";

    const prevBtn = document.createElement("button");
    prevBtn.type = "button";
    prevBtn.className = "neo-btn pill-green btn-xs";
    prevBtn.textContent = "Preview";
    prevBtn.disabled = !sessionActive;
    prevBtn.addEventListener("click", () => openPreview(item));

    const renameBtn = document.createElement("button");
    renameBtn.type = "button";
    renameBtn.className = "neo-btn pill-blue btn-xs";
    renameBtn.textContent = "Rename";
    renameBtn.disabled = !sessionActive;
    renameBtn.addEventListener("click", () => {
      if (editingKey === key && editingMode === "rename") {
        editingKey = null;
        editingMode = null;
      } else {
        editingKey = key;
        editingMode = "rename";
      }
      renderReferences(cachedRefs);
    });

    const moveBtn = document.createElement("button");
    moveBtn.type = "button";
    moveBtn.className = "neo-btn pill-purple btn-xs";
    moveBtn.textContent = "Move";
    moveBtn.disabled = !sessionActive;
    moveBtn.addEventListener("click", () => {
      if (editingKey === key && editingMode === "move") {
        editingKey = null;
        editingMode = null;
      } else {
        editingKey = key;
        editingMode = "move";
      }
      renderReferences(cachedRefs);
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "neo-btn pill-pink btn-xs";
    delBtn.textContent = "Delete";
    delBtn.disabled = !sessionActive;
    delBtn.addEventListener("click", () => deleteReference(key, delBtn));

    controls.appendChild(prevBtn);
    controls.appendChild(renameBtn);
    controls.appendChild(moveBtn);
    controls.appendChild(delBtn);

    actionsBar.appendChild(copyStrip);
    actionsBar.appendChild(controls);
    li.appendChild(actionsBar);

    if (editingKey === key && editingMode === "rename" && sessionActive) {
      const parts = splitFilename(item.name);
      const form = document.createElement("form");
      form.className = "inline-edit-form";

      const inputGroup = document.createElement("div");
      inputGroup.className = "rename-input-group";

      const input = document.createElement("input");
      input.type = "text";
      input.className = "rename-input";
      input.value = parts.stem;
      input.maxLength = 100;
      input.autocomplete = "off";
      input.spellcheck = false;

      const extBadge = document.createElement("span");
      extBadge.className = "rename-ext";
      extBadge.textContent = parts.ext;

      inputGroup.appendChild(input);
      inputGroup.appendChild(extBadge);

      const saveBtn = document.createElement("button");
      saveBtn.type = "submit";
      saveBtn.className = "neo-btn pill-green btn-sm";
      saveBtn.textContent = "Save";

      const cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "neo-btn pill-white btn-sm";
      cancelBtn.textContent = "Cancel";
      cancelBtn.addEventListener("click", () => {
        editingKey = null;
        editingMode = null;
        renderReferences(cachedRefs);
      });

      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const val = input.value.trim();
        if (!val) {
          showBanner(feedbackBox, "Filename cannot be empty.", "error");
          return;
        }
        saveBtn.disabled = true;
        cancelBtn.disabled = true;
        await renameReference(key, val, parts.ext);
      });

      form.appendChild(inputGroup);
      form.appendChild(saveBtn);
      form.appendChild(cancelBtn);
      li.appendChild(form);
      queueMicrotask(() => {
        input.focus();
        input.select();
      });
    } else if (editingKey === key && editingMode === "move" && sessionActive) {
      const form = document.createElement("form");
      form.className = "inline-edit-form";

      const input = document.createElement("input");
      input.type = "text";
      input.className = "neo-input input-sm";
      input.style.flex = "1 1 180px";
      input.setAttribute("list", "group-datalist");
      input.value = item.group || "";
      input.placeholder = "Target group (leave empty for default)";
      input.maxLength = 48;

      const moveSaveBtn = document.createElement("button");
      moveSaveBtn.type = "submit";
      moveSaveBtn.className = "neo-btn pill-purple btn-sm";
      moveSaveBtn.textContent = "Move";

      const cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "neo-btn pill-white btn-sm";
      cancelBtn.textContent = "Cancel";
      cancelBtn.addEventListener("click", () => {
        editingKey = null;
        editingMode = null;
        renderReferences(cachedRefs);
      });

      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        moveSaveBtn.disabled = true;
        cancelBtn.disabled = true;
        await moveReference(key, input.value.trim());
      });

      form.appendChild(input);
      form.appendChild(moveSaveBtn);
      form.appendChild(cancelBtn);
      li.appendChild(form);
      queueMicrotask(() => input.focus());
    }

    return li;
  }

  function renderReferences(items) {
    cachedRefs = items.slice();
    if (
      editingKey &&
      !cachedRefs.some((item) => (item.ref_key || item.name) === editingKey)
    ) {
      editingKey = null;
      editingMode = null;
    }

    const count = items.length;
    const totalBytes = items.reduce((acc, item) => acc + (item.size_bytes || 0), 0);

    refCount.textContent = String(count);
    copyAllBtn.classList.toggle("hidden", count === 0);

    if (sessionMeta) {
      setStatus("Connected · " + formatBytes(totalBytes), "connected");
    }

    referenceList.textContent = "";
    if (count === 0) {
      emptyState.classList.remove("hidden");
      return;
    }

    emptyState.classList.add("hidden");
    items.forEach((item, idx) => {
      referenceList.appendChild(buildReferenceItem(item, idx));
    });
  }

  async function renameReference(oldKey, newStemOrName, ext) {
    if (!sessionActive) return;
    const targetInput =
      ext && newStemOrName.toLowerCase().endsWith(ext.toLowerCase())
        ? newStemOrName
        : newStemOrName + ext;

    try {
      const data = await apiRequest("/api/references/rename", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ old_name: oldKey, new_name: targetInput }),
      });
      editingKey = null;
      editingMode = null;
      const renamed = data.renamed || {};
      showBanner(
        feedbackBox,
        "Renamed " + oldKey + " -> " + (renamed.path || renamed.ref_key || targetInput),
        "success"
      );
      await refreshReferences();
    } catch (err) {
      showBanner(feedbackBox, err.message || "Failed to rename file.", "error");
      if (err.status === 404) {
        editingKey = null;
        editingMode = null;
        await refreshReferences();
      } else {
        renderReferences(cachedRefs);
      }
    }
  }

  async function moveReference(refKey, targetGroup) {
    if (!sessionActive) return;
    try {
      const data = await apiRequest("/api/references/move", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ref_key: refKey, group: targetGroup }),
      });
      editingKey = null;
      editingMode = null;
      const moved = data.moved || {};
      showBanner(
        feedbackBox,
        "Moved -> " + (moved.relative_path || moved.ref_key),
        "success"
      );
      await refreshReferences();
    } catch (err) {
      showBanner(feedbackBox, err.message || "Failed to move file.", "error");
      renderReferences(cachedRefs);
    }
  }

  async function deleteReference(refKey, button) {
    if (!sessionActive) return;
    button.disabled = true;
    try {
      await apiRequest("/api/references/" + encodeURIComponent(refKey), {
        method: "DELETE",
      });
      if (editingKey === refKey) {
        editingKey = null;
        editingMode = null;
      }
      showBanner(feedbackBox, "Deleted " + refKey, "success");
    } catch (err) {
      if (err.status === 404) {
        showBanner(feedbackBox, refKey + " was already removed.", "warning");
      } else {
        showBanner(feedbackBox, err.message || "Failed to delete file.", "error");
      }
    } finally {
      await refreshReferences();
    }
  }

  async function refreshReferences() {
    if (!sessionToken) return;
    const params = new URLSearchParams();
    const grp = groupFilter.value;
    if (grp !== "__all__") {
      params.set("group", grp);
    }
    const q = searchInput.value.trim();
    if (q) {
      params.set("q", q);
    }
    params.set("sort", sortSelect.value || "newest");

    try {
      const data = await apiRequest("/api/references?" + params.toString());
      if (Array.isArray(data.groups)) {
        syncGroupControls(data.groups);
      }
      renderReferences(data.references || []);
    } catch (err) {
      if (err.status !== 401) {
        setStatus("Disconnected", "error");
        showBanner(feedbackBox, err.message || "Unable to load references.", "error");
        renderReferences(cachedRefs);
      }
    }
  }

  function renderQueue() {
    if (uploadQueue.length === 0) {
      queueCard.classList.add("hidden");
      queueList.textContent = "";
      return;
    }

    queueCard.classList.remove("hidden");
    queueList.textContent = "";

    for (const item of uploadQueue) {
      const li = document.createElement("li");
      li.className = "queue-item";

      const topRow = document.createElement("div");
      topRow.className = "queue-top-row";

      const info = document.createElement("div");
      info.className = "ref-info";
      const title = document.createElement("span");
      title.className = "cmd-code";
      title.textContent = item.file.name || "pasted.png";
      const badge = document.createElement("span");
      badge.className =
        "pill ref-badge " +
        (item.status === "done"
          ? "pill-green"
          : item.status === "error"
          ? "pill-pink"
          : item.status === "duplicate" || item.status === "cancelled"
          ? "pill-amber"
          : "pill-yellow");
      badge.textContent =
        item.status === "uploading"
          ? item.percent + "%"
          : item.status;
      info.appendChild(title);
      info.appendChild(badge);

      const btns = document.createElement("div");
      btns.className = "inline-actions";
      if (item.status === "queued" || item.status === "uploading") {
        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "neo-btn pill-white btn-xs";
        cancelBtn.textContent = "Cancel";
        cancelBtn.addEventListener("click", () => {
          item.cancelled = true;
          if (item.xhr) {
            item.xhr.abort();
          } else {
            item.status = "cancelled";
            item.detail = "Cancelled before upload.";
            renderQueue();
          }
        });
        btns.appendChild(cancelBtn);
      } else if (item.status === "error" || item.status === "cancelled") {
        const retryBtn = document.createElement("button");
        retryBtn.type = "button";
        retryBtn.className = "neo-btn pill-yellow btn-xs";
        retryBtn.textContent = "Retry";
        retryBtn.addEventListener("click", () => {
          item.cancelled = false;
          item.status = "queued";
          item.percent = 0;
          item.detail = "";
          renderQueue();
          pumpUploadQueue();
        });
        btns.appendChild(retryBtn);
      }

      topRow.appendChild(info);
      topRow.appendChild(btns);
      li.appendChild(topRow);

      if (item.status === "uploading" || item.status === "queued") {
        const track = document.createElement("div");
        track.className = "progress-track";
        const bar = document.createElement("div");
        bar.className = "progress-bar";
        bar.style.width = item.percent + "%";
        track.appendChild(bar);
        li.appendChild(track);
      }

      if (item.detail) {
        const note = document.createElement("span");
        note.className = "cmd-desc";
        note.textContent = item.detail;
        li.appendChild(note);
      }

      queueList.appendChild(li);
    }
  }

  function startQueueItem(item) {
    // Reject oversized files before sending: the server stops reading large bodies
    // early, so browsers often report a reset instead of the real 413 message.
    const maxBytes = sessionMeta && sessionMeta.max_file_size_bytes;
    if (typeof maxBytes === "number" && maxBytes > 0 && item.file.size > maxBytes) {
      item.status = "error";
      item.percent = 0;
      item.detail =
        "File exceeds maximum allowed size of " + Math.round(maxBytes / (1024 * 1024)) + " MB.";
      showBanner(feedbackBox, (item.file.name || "Upload") + ": " + item.detail, "error");
      renderQueue();
      return;
    }
    activeUploads += 1;
    item.status = "uploading";
    item.percent = 0;
    item.detail = "";
    renderQueue();

    const formData = new FormData();
    formData.append("files", item.file, item.file.name || "pasted.png");

    const params = new URLSearchParams();
    if (item.group) {
      params.set("group", item.group);
    }
    const endpoint = "/api/upload" + (params.toString() ? "?" + params.toString() : "");

    const xhr = new XMLHttpRequest();
    item.xhr = xhr;
    xhr.open("POST", endpoint, true);
    xhr.setRequestHeader("X-REFdeck-Token", sessionToken);

    xhr.upload.onprogress = (event) => {
      if (!event.lengthComputable || event.total <= 0) return;
      item.percent = Math.min(100, Math.round((event.loaded / event.total) * 100));
      renderQueue();
    };

    const finishItem = () => {
      item.xhr = null;
      activeUploads = Math.max(0, activeUploads - 1);
      if (activeUploads === 0) {
        try {
          fileInput.value = "";
          cameraInput.value = "";
        } catch (_) {}
      }
      renderQueue();
      pumpUploadQueue();
    };

    xhr.onload = async () => {
      let payload = null;
      try {
        payload = JSON.parse(xhr.responseText);
      } catch (_) {
        payload = null;
      }

      if (xhr.status === 401) {
        handleUnauthorized();
      }

      if (xhr.status >= 200 && xhr.status < 300 && payload) {
        const uploaded = payload.uploaded || [];
        const dupes = payload.duplicates || [];
        const errors = payload.errors || [];

        if (dupes.length > 0 && uploaded.length === 0) {
          item.status = "duplicate";
          item.percent = 100;
          item.detail = "Duplicate of " + (dupes[0].existing.relative_path || dupes[0].existing.name);
          showBanner(feedbackBox, item.detail, "warning");
        } else if (uploaded.length > 0) {
          item.status = "done";
          item.percent = 100;
          item.detail = "Saved " + uploaded.map((u) => u.relative_path || u.name).join(", ");
          if (errors.length > 0) {
            item.detail += " (skipped " + errors.length + ")";
            showBanner(feedbackBox, item.detail + ": " + errors[0].error, "warning");
          } else {
            showBanner(feedbackBox, item.detail, "success");
          }
          await refreshReferences();
        } else if (errors.length > 0) {
          item.status = "error";
          item.detail = errors[0].error;
          showBanner(feedbackBox, (item.file.name || "Upload") + ": " + item.detail, "error");
        } else {
          item.status = "error";
          item.detail = "Unexpected empty server response.";
          showBanner(feedbackBox, item.detail, "error");
        }
      } else {
        item.status = "error";
        item.detail =
          (payload && payload.errors && payload.errors[0] && payload.errors[0].error) ||
          (payload && payload.detail) ||
          "Upload failed (" + xhr.status + ").";
        showBanner(feedbackBox, (item.file.name || "Upload") + ": " + item.detail, "error");
      }
      finishItem();
    };

    xhr.onerror = () => {
      item.status = "error";
      item.detail = "Connection lost during upload.";
      showBanner(feedbackBox, (item.file.name || "Upload") + ": " + item.detail, "error");
      finishItem();
    };

    xhr.onabort = () => {
      item.status = "cancelled";
      item.detail = "Cancelled by user.";
      finishItem();
    };

    xhr.send(formData);
  }

  function pumpUploadQueue() {
    while (activeUploads < 2) {
      const next = uploadQueue.find((it) => it.status === "queued" && !it.cancelled);
      if (!next) break;
      startQueueItem(next);
    }
  }

  function enqueueFiles(fileList) {
    const files = Array.from(fileList || []);
    if (files.length === 0) return;

    if (!sessionToken) {
      authCard.classList.remove("hidden");
      showBanner(feedbackBox, "Session token is required before uploading.", "error");
      return;
    }

    hideBanner(feedbackBox);
    const chosenGroup = uploadGroupInput.value.trim();
    for (const file of files) {
      queueSeq += 1;
      uploadQueue.push({
        id: queueSeq,
        file,
        group: chosenGroup,
        status: "queued",
        percent: 0,
        detail: "",
        cancelled: false,
        xhr: null,
      });
    }
    renderQueue();
    pumpUploadQueue();
  }

  function applySettingsToUI(settings) {
    if (!settings) return;
    for (const btn of toggleButtons) {
      const key = btn.dataset.setting;
      if (!key || typeof settings[key] !== "boolean") continue;
      const enabled = settings[key];
      btn.textContent = enabled ? "ON" : "OFF";
      btn.classList.toggle("pill-green", enabled);
      btn.classList.toggle("pill-white", !enabled);
    }
    if (typeof settings.storage_dir === "string") {
      inputStorageDir.value = settings.storage_dir;
    }
    if (typeof settings.max_file_size_mb === "number") {
      inputMaxMb.value = String(settings.max_file_size_mb);
    }
    if (typeof settings.max_files_per_request === "number") {
      inputMaxFiles.value = String(settings.max_files_per_request);
    }
    updateLimitsSummary(settings);
    renderCommandsList();
  }

  function updateLimitsSummary(settings) {
    if (!sessionMeta) return;
    const maxMb =
      settings && typeof settings.max_file_size_mb === "number"
        ? settings.max_file_size_mb
        : Math.round(sessionMeta.max_file_size_bytes / (1024 * 1024));
    const renameOn =
      settings && typeof settings.rename_enabled === "boolean"
        ? settings.rename_enabled
        : sessionMeta.rename_enabled;
    const dupOn =
      settings && typeof settings.detect_duplicates === "boolean"
        ? settings.detect_duplicates
        : sessionMeta.detect_duplicates;
    limitsInfo.textContent =
      "Up to " +
      maxMb +
      " MB · Rename: " +
      (renameOn ? "ON" : "OFF") +
      (dupOn ? " · Dedup: ON" : "");
  }

  function renderCommandsList() {
    cmdList.textContent = "";
    const entries =
      sessionMeta && Array.isArray(sessionMeta.commands) && sessionMeta.commands.length > 0
        ? sessionMeta.commands
        : [
            { command: "refdeck", description: "Launch local upload server", aliases: [] },
            { command: "refdeck status", description: "Show project and server status", aliases: [] },
            { command: "refdeck doctor", description: "Run diagnostics", aliases: [] },
            { command: "rdrename ON", description: "Toggle smart naming ON/OFF", aliases: [] },
          ];

    for (const entry of entries) {
      const li = document.createElement("li");
      li.className = "cmd-item";

      const meta = document.createElement("div");
      meta.className = "cmd-meta";

      const codeEl = document.createElement("span");
      codeEl.className = "cmd-code";
      const aliasText =
        entry.aliases && entry.aliases.length > 0
          ? " (aliases: " + entry.aliases.join(", ") + ")"
          : "";
      codeEl.textContent = entry.command + aliasText;

      const descEl = document.createElement("span");
      descEl.className = "cmd-desc";
      descEl.textContent = entry.description || "";

      meta.appendChild(codeEl);
      meta.appendChild(descEl);

      const copyBtn = document.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "neo-btn pill-white btn-sm";
      copyBtn.textContent = "Copy";
      copyBtn.addEventListener("click", () => copyText(entry.command, copyBtn, configFeedback));

      li.appendChild(meta);
      li.appendChild(copyBtn);
      cmdList.appendChild(li);
    }
  }

  async function saveConfigUpdates(updates, successMsg) {
    try {
      const data = await apiRequest("/api/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(updates),
      });
      if (sessionMeta && data && typeof data.max_file_size_bytes === "number") {
        sessionMeta.max_file_size_bytes = data.max_file_size_bytes;
      }
      if (sessionMeta && data && typeof data.max_files_per_request === "number") {
        sessionMeta.max_files_per_request = data.max_files_per_request;
      }
      applySettingsToUI(data.settings);
      if (data && data.restart_required) {
        showBanner(
          configFeedback,
          (successMsg || "Settings updated.") +
            " Storage folder change applies after restarting REFdeck; this session still saves into " +
            (data.active_storage_dir || "the current folder") +
            "/.",
          "warning"
        );
      } else {
        showBanner(configFeedback, successMsg || "Settings updated.", "success");
      }
    } catch (err) {
      showBanner(configFeedback, err.message || "Failed to update settings.", "error");
    }
  }

  async function connectSession() {
    if (!sessionToken) {
      setStatus("Token missing", "error");
      authCard.classList.remove("hidden");
      return;
    }

    setStatus("Connecting", "connecting");
    try {
      const session = await apiRequest("/api/session");
      sessionMeta = session;
      sessionActive = true;
      authCard.classList.add("hidden");
      if (session.project_name) {
        projectSubtitle.textContent = session.project_name;
      }
      if (projectDirEl) {
        if (session.project_dir) {
          projectDirEl.textContent = "dir: " + session.project_dir;
          projectDirEl.classList.remove("hidden");
        } else {
          projectDirEl.textContent = "";
          projectDirEl.classList.add("hidden");
        }
      }
      if (session.storage_dir_name) {
        folderHighlight.textContent = session.storage_dir_name + "/";
      }
      if (session.accept_mime_types) {
        fileInput.setAttribute("accept", session.accept_mime_types);
      }
      if (Array.isArray(session.groups)) {
        syncGroupControls(session.groups);
      }
      applySettingsToUI(session.settings || { rename_enabled: session.rename_enabled });
      await refreshReferences();
    } catch (err) {
      if (err.status === 401) {
        showBanner(feedbackBox, "Invalid or expired session token.", "error");
      } else {
        setStatus("Disconnected", "error");
        showBanner(feedbackBox, "Unable to connect to REFdeck server.", "error");
      }
    }
  }

  themeToggle.addEventListener("click", () => {
    if (window.REFdeckTheme) {
      syncThemeUI(window.REFdeckTheme.cycleMode());
    }
  });

  for (const btn of themeModeButtons) {
    btn.addEventListener("click", () => {
      if (window.REFdeckTheme && btn.dataset.themeMode) {
        syncThemeUI(window.REFdeckTheme.setMode(btn.dataset.themeMode));
      }
    });
  }

  if (window.REFdeckTheme) {
    syncThemeUI(window.REFdeckTheme.getState());
    window.REFdeckTheme.subscribe(syncThemeUI);
  }

  tabUploads.addEventListener("click", () => switchTab("uploads"));
  tabSettings.addEventListener("click", () => switchTab("settings"));

  copyAllBtn.addEventListener("click", () => {
    const all = cachedRefs.map((r) => r.path || r.relative_path).join("\n");
    copyText(all, copyAllBtn, feedbackBox);
  });

  clearQueueBtn.addEventListener("click", () => {
    for (let i = uploadQueue.length - 1; i >= 0; i -= 1) {
      if (uploadQueue[i].status !== "queued" && uploadQueue[i].status !== "uploading") {
        uploadQueue.splice(i, 1);
      }
    }
    renderQueue();
  });

  searchInput.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(refreshReferences, 180);
  });
  groupFilter.addEventListener("change", refreshReferences);
  sortSelect.addEventListener("change", refreshReferences);

  previewClose.addEventListener("click", closePreview);
  previewBackdrop.addEventListener("click", closePreview);
  window.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !previewModal.classList.contains("hidden")) {
      closePreview();
    }
  });

  window.addEventListener("paste", (event) => {
    if (!event.clipboardData || !event.clipboardData.files) return;
    if (document.activeElement && document.activeElement.tagName === "INPUT") return;
    const files = Array.from(event.clipboardData.files).filter((f) =>
      (f.type || "").startsWith("image/")
    );
    if (files.length > 0) {
      event.preventDefault();
      enqueueFiles(files);
    }
  });

  tokenForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const entered = tokenInput.value.trim();
    if (!entered) return;
    sessionToken = entered;
    storeSessionToken(sessionToken);
    tokenInput.value = "";
    try {
      window.history.replaceState(null, "", "/#token=" + encodeURIComponent(sessionToken));
    } catch (_) {}
    hideBanner(feedbackBox);
    await connectSession();
  });

  fileInput.addEventListener("click", () => {
    fileInput.value = "";
  });

  cameraInput.addEventListener("click", () => {
    cameraInput.value = "";
  });

  fileInput.addEventListener("change", () => {
    if (fileInput.files && fileInput.files.length > 0) {
      enqueueFiles(fileInput.files);
    }
  });

  cameraInput.addEventListener("change", () => {
    if (cameraInput.files && cameraInput.files.length > 0) {
      enqueueFiles(cameraInput.files);
    }
  });

  dropZone.addEventListener("click", (event) => {
    if (
      event.target === fileInput ||
      event.target === cameraInput ||
      event.target.closest("label") ||
      event.target.closest("#upload-group-row")
    ) {
      return;
    }
    fileInput.click();
  });

  dropZone.addEventListener("keydown", (event) => {
    if (event.target === uploadGroupInput) return;
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      fileInput.click();
    }
  });

  dropZone.addEventListener("dragover", (event) => {
    event.preventDefault();
    dropZone.classList.add("drag-active");
  });

  dropZone.addEventListener("dragleave", () => {
    dropZone.classList.remove("drag-active");
  });

  dropZone.addEventListener("drop", (event) => {
    event.preventDefault();
    dropZone.classList.remove("drag-active");
    if (event.dataTransfer && event.dataTransfer.files) {
      enqueueFiles(event.dataTransfer.files);
    }
  });

  for (const btn of toggleButtons) {
    btn.addEventListener("click", async () => {
      const key = btn.dataset.setting;
      if (!key) return;
      const nextVal = btn.textContent.trim() !== "ON";
      await saveConfigUpdates(
        { [key]: nextVal },
        key + " set to " + (nextVal ? "ON" : "OFF") + "."
      );
    });
  }

  limitsForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const storageDir = inputStorageDir.value.trim();
    const maxMb = parseInt(inputMaxMb.value, 10);
    const maxFiles = parseInt(inputMaxFiles.value, 10);
    await saveConfigUpdates(
      {
        storage_dir: storageDir,
        max_file_size_mb: maxMb,
        max_files_per_request: maxFiles,
      },
      "Settings saved (" + storageDir + "/, " + maxMb + " MB max, " + maxFiles + " files/batch)."
    );
  });

  resetConfigBtn.addEventListener("click", async () => {
    await saveConfigUpdates({ reset: true }, "Settings reset to defaults.");
  });

  actionGitignoreBtn.addEventListener("click", async () => {
    try {
      const data = await apiRequest("/api/actions/gitignore", { method: "POST" });
      const agent = data.agent_ignore || null;
      const warnings = [data.warning, agent && agent.warning].filter(Boolean);
      if (warnings.length) {
        showBanner(configFeedback, warnings.join(" "), "warning");
      } else {
        let message = ".gitignore status: " + data.status;
        if (agent) {
          message += "; .ignore (agent file search) status: " + agent.status;
        }
        showBanner(configFeedback, message + ".", "success");
      }
    } catch (err) {
      showBanner(configFeedback, err.message || "Unable to update .gitignore.", "error");
    }
  });

  actionCleanBtn.addEventListener("click", async () => {
    if (!cleanConfirmPending) {
      cleanConfirmPending = true;
      actionCleanBtn.textContent = "Confirm Clear All?";
      setTimeout(() => {
        if (cleanConfirmPending) {
          cleanConfirmPending = false;
          actionCleanBtn.textContent = "Clear All References";
        }
      }, 4000);
      return;
    }
    cleanConfirmPending = false;
    actionCleanBtn.textContent = "Clear All References";
    try {
      const data = await apiRequest("/api/actions/clean", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confirm: true }),
      });
      showBanner(
        configFeedback,
        "Deleted " + data.deleted_count + " reference file(s).",
        "success"
      );
      await refreshReferences();
    } catch (err) {
      showBanner(configFeedback, err.message || "Failed to clean references.", "error");
    }
  });

  sessionToken = extractInitialToken();
  connectSession();
})();
