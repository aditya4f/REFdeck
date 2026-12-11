(() => {
  "use strict";

  const statusPill = document.getElementById("status-pill");
  const statusText = document.getElementById("status-text");
  const themeToggle = document.getElementById("theme-toggle");
  const vaultPill = document.getElementById("vault-pill");
  const vaultLabel = document.getElementById("vault-label");
  const projectSubtitle = document.getElementById("project-subtitle");
  const authCard = document.getElementById("auth-card");
  const tokenForm = document.getElementById("token-form");
  const tokenInput = document.getElementById("token-input");
  const dropZone = document.getElementById("drop-zone");
  const fileInput = document.getElementById("file-input");
  const limitsInfo = document.getElementById("limits-info");
  const progressWrap = document.getElementById("progress-wrap");
  const progressLabel = document.getElementById("progress-label");
  const progressPercent = document.getElementById("progress-percent");
  const progressBar = document.getElementById("progress-bar");
  const feedbackBox = document.getElementById("feedback-box");
  const recentCard = document.getElementById("recent-card");
  const recentList = document.getElementById("recent-list");
  const recentViewAll = document.getElementById("recent-view-all");
  const refCount = document.getElementById("ref-count");
  const uploadTabCount = document.getElementById("upload-tab-count");
  const navFilesCount = document.getElementById("nav-files-count");
  const emptyState = document.getElementById("empty-state");
  const referenceList = document.getElementById("reference-list");
  const refreshBtn = document.getElementById("refresh-btn");
  const copyAllBtn = document.getElementById("copy-all-btn");
  const copyAllHomeBtn = document.getElementById("copy-all-home-btn");
  const pasteBtn = document.getElementById("paste-btn");
  const gotoFilesBtn = document.getElementById("goto-files-btn");
  const gotoConfigBtn = document.getElementById("goto-config-btn");

  const panelUpload = document.getElementById("panel-upload");
  const panelFiles = document.getElementById("panel-files");
  const panelConfig = document.getElementById("panel-config");
  const navUpload = document.getElementById("nav-upload");
  const navFiles = document.getElementById("nav-files");
  const navPick = document.getElementById("nav-pick");
  const navCopyLatest = document.getElementById("nav-copy-latest");
  const navConfig = document.getElementById("nav-config");

  const toggleButtons = Array.from(document.querySelectorAll(".toggle-pill"));
  const limitsForm = document.getElementById("limits-form");
  const inputMaxMb = document.getElementById("input-max-mb");
  const inputMaxFiles = document.getElementById("input-max-files");
  const resetConfigBtn = document.getElementById("reset-config-btn");
  const configFeedback = document.getElementById("config-feedback");
  const actionGitignoreBtn = document.getElementById("action-gitignore-btn");
  const actionCleanBtn = document.getElementById("action-clean-btn");
  const cmdList = document.getElementById("cmd-list");

  let sessionToken = "";
  let uploadInFlight = false;
  let cachedRefs = [];
  let sessionMeta = null;
  let cleanConfirmPending = false;

  function extractInitialToken() {
    const searchParams = new URLSearchParams(window.location.search);
    const queryToken = searchParams.get("token");
    if (queryToken) {
      try {
        window.history.replaceState(
          null,
          "",
          "/#token=" + encodeURIComponent(queryToken)
        );
      } catch (_) {
        // Ignore history restrictions.
      }
      return queryToken;
    }

    const hashRaw = window.location.hash.startsWith("#")
      ? window.location.hash.slice(1)
      : window.location.hash;
    const hashParams = new URLSearchParams(hashRaw);
    return hashParams.get("token") || "";
  }

  function applyTheme(dark) {
    document.body.classList.toggle("theme-dark", dark);
  }

  function switchTab(tabName) {
    const tabs = {
      upload: [panelUpload, navUpload],
      files: [panelFiles, navFiles],
      config: [panelConfig, navConfig],
    };
    for (const [key, pair] of Object.entries(tabs)) {
      const active = key === tabName;
      pair[0].classList.toggle("hidden", !active);
      pair[1].classList.toggle("active", active);
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function setStatus(text, state) {
    statusText.textContent = text;
    statusPill.className = "pill pill-green status-pill";
    if (state === "error") {
      statusPill.classList.add("status-error");
    } else if (state === "connecting") {
      statusPill.classList.add("status-connecting");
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

  function authHeaders() {
    return { "X-REFdeck-Token": sessionToken };
  }

  async function apiRequest(path, options) {
    const opts = Object.assign({}, options || {});
    opts.headers = Object.assign({}, authHeaders(), opts.headers || {});
    opts.credentials = "same-origin";

    const response = await fetch(path, opts);
    let data = null;
    try {
      data = await response.json();
    } catch (_) {
      data = null;
    }

    if (response.status === 401) {
      setStatus("Auth required", "error");
      authCard.classList.remove("hidden");
    }

    if (!response.ok) {
      const msg = (data && data.detail) || "Request failed (" + response.status + ").";
      const err = new Error(msg);
      err.status = response.status;
      err.data = data;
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
      }, 1300);
    } else if (!copied) {
      showBanner(
        fallbackBanner || feedbackBox,
        "Clipboard unavailable. Copy manually:\n" + text,
        "warning"
      );
    }
  }

  function buildReferenceItem(item, index) {
    const li = document.createElement("li");
    li.className = "reference-item";
    li.style.animationDelay = Math.min(index, 8) * 30 + "ms";

    const info = document.createElement("div");
    info.className = "ref-info";

    const nameEl = document.createElement("span");
    nameEl.className = "ref-name";
    nameEl.textContent = item.name;

    const sizeEl = document.createElement("span");
    sizeEl.className = "pill pill-amber ref-size";
    sizeEl.textContent = formatBytes(item.size_bytes);

    info.appendChild(nameEl);
    info.appendChild(sizeEl);

    const controls = document.createElement("div");
    controls.className = "ref-controls";

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "neo-btn pill-white btn-sm";
    copyBtn.textContent = "Copy";
    copyBtn.addEventListener("click", () => {
      copyText(item.path || item.relative_path, copyBtn, feedbackBox);
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "neo-btn pill-pink btn-sm";
    delBtn.textContent = "Delete";
    delBtn.addEventListener("click", () => {
      deleteReference(item.name, delBtn);
    });

    controls.appendChild(copyBtn);
    controls.appendChild(delBtn);

    li.appendChild(info);
    li.appendChild(controls);
    return li;
  }

  function renderReferences(items) {
    cachedRefs = items.slice();
    const count = items.length;
    const totalBytes = items.reduce((acc, item) => acc + (item.size_bytes || 0), 0);

    refCount.textContent = String(count);
    uploadTabCount.textContent = String(count);
    navFilesCount.textContent = String(count);
    vaultLabel.textContent =
      (sessionMeta && sessionMeta.storage_dir_name ? sessionMeta.storage_dir_name + "/" : "refds/") +
      (count > 0 ? " (" + count + ")" : "");

    if (sessionMeta) {
      setStatus("Connected · " + formatBytes(totalBytes), "connected");
    }

    referenceList.textContent = "";
    recentList.textContent = "";

    if (count === 0) {
      emptyState.classList.remove("hidden");
      recentCard.classList.add("hidden");
      return;
    }

    emptyState.classList.add("hidden");
    recentCard.classList.remove("hidden");

    items.forEach((item, idx) => {
      referenceList.appendChild(buildReferenceItem(item, idx));
    });

    const recentSlice = items.slice(-2).reverse();
    recentSlice.forEach((item, idx) => {
      recentList.appendChild(buildReferenceItem(item, idx));
    });
  }

  async function deleteReference(filename, button) {
    button.disabled = true;
    try {
      await apiRequest("/api/references/" + encodeURIComponent(filename), {
        method: "DELETE",
      });
      showBanner(feedbackBox, "Deleted " + filename, "success");
    } catch (err) {
      if (err.status === 404) {
        showBanner(feedbackBox, filename + " was already removed.", "warning");
      } else {
        showBanner(feedbackBox, err.message || "Failed to delete file.", "error");
      }
    } finally {
      await refreshReferences();
    }
  }

  async function refreshReferences() {
    if (!sessionToken) return;
    try {
      const data = await apiRequest("/api/references");
      renderReferences(data.references || []);
    } catch (err) {
      if (err.status !== 401) {
        showBanner(feedbackBox, err.message || "Unable to load uploaded references.", "error");
      }
    }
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
    if (typeof settings.max_file_size_mb === "number") {
      inputMaxMb.value = String(settings.max_file_size_mb);
    }
    if (typeof settings.max_files_per_request === "number") {
      inputMaxFiles.value = String(settings.max_files_per_request);
    }
    updateLimitsSummary(settings);
    renderCommandCheatSheet(settings);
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
    limitsInfo.textContent =
      "Up to " +
      maxMb +
      " MB per image \u00b7 Smart rename: " +
      (renameOn ? "ON" : "OFF") +
      ".";
  }

  function renderCommandCheatSheet(settings) {
    cmdList.textContent = "";
    const port = (sessionMeta && sessionMeta.port) || 8765;
    const nextRename = settings && settings.rename_enabled ? "OFF" : "ON";
    const commands = [
      {
        cmd: "rdrename " + nextRename,
        desc: "Toggle smart rename (" + (settings && settings.rename_enabled ? "currently ON" : "currently OFF") + ")",
      },
      {
        cmd: "rdlist --paths",
        desc: "Print absolute paths of all saved references",
      },
      {
        cmd: "rdclip",
        desc: "Copy the newest reference path to clipboard",
      },
      {
        cmd: "rdclean --all",
        desc: "Remove all REFdeck-managed files in refds/",
      },
      {
        cmd: "rdconfig",
        desc: "View or change persistent REFdeck settings",
      },
      {
        cmd: "ssh -L " + port + ":127.0.0.1:" + port + " user@remote-host",
        desc: "Forward this session port over SSH",
      },
    ];

    for (const entry of commands) {
      const li = document.createElement("li");
      li.className = "cmd-item";

      const meta = document.createElement("div");
      meta.className = "cmd-meta";

      const codeEl = document.createElement("span");
      codeEl.className = "cmd-code";
      codeEl.textContent = entry.cmd;

      const descEl = document.createElement("span");
      descEl.className = "cmd-desc";
      descEl.textContent = entry.desc;

      meta.appendChild(codeEl);
      meta.appendChild(descEl);

      const copyBtn = document.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "neo-btn pill-white btn-sm";
      copyBtn.textContent = "Copy";
      copyBtn.addEventListener("click", () => {
        copyText(entry.cmd, copyBtn, configFeedback);
      });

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
      applySettingsToUI(data.settings);
      showBanner(configFeedback, successMsg || "Settings updated.", "success");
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

    setStatus("Connecting…", "connecting");
    try {
      const session = await apiRequest("/api/session");
      sessionMeta = session;
      authCard.classList.add("hidden");
      if (session.project_name) {
        projectSubtitle.textContent = "Project: " + session.project_name;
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

  function uploadFiles(fileList) {
    const files = Array.from(fileList || []);
    if (files.length === 0) return;

    if (!sessionToken) {
      authCard.classList.remove("hidden");
      showBanner(feedbackBox, "Session token is required before uploading.", "error");
      return;
    }

    if (uploadInFlight) {
      showBanner(feedbackBox, "An upload is already in progress. Please wait.", "warning");
      return;
    }

    uploadInFlight = true;
    hideBanner(feedbackBox);
    progressWrap.classList.remove("hidden");
    progressBar.style.width = "0%";
    progressPercent.textContent = "0%";
    progressLabel.textContent =
      "Uploading " + files.length + (files.length === 1 ? " image…" : " images…");

    const formData = new FormData();
    for (const file of files) {
      formData.append("files", file, file.name || "pasted.png");
    }

    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/upload", true);
    xhr.setRequestHeader("X-REFdeck-Token", sessionToken);

    xhr.upload.onprogress = (event) => {
      if (!event.lengthComputable || event.total <= 0) return;
      const pct = Math.min(100, Math.round((event.loaded / event.total) * 100));
      progressBar.style.width = pct + "%";
      progressPercent.textContent = pct + "%";
    };

    xhr.onload = async () => {
      uploadInFlight = false;
      fileInput.value = "";
      progressBar.style.width = "100%";
      progressPercent.textContent = "100%";

      let payload = null;
      try {
        payload = JSON.parse(xhr.responseText);
      } catch (_) {
        payload = null;
      }

      if (xhr.status === 401) {
        setStatus("Auth required", "error");
        authCard.classList.remove("hidden");
      }

      if (xhr.status >= 200 && xhr.status < 300 && payload) {
        const uploaded = payload.uploaded || [];
        const errors = payload.errors || [];
        const lines = [];
        const folder =
          (sessionMeta && sessionMeta.storage_dir_name ? sessionMeta.storage_dir_name : "refds") + "/";
        if (uploaded.length > 0) {
          lines.push(
            "Saved " +
              uploaded.map((item) => item.name).join(", ") +
              " into " +
              folder
          );
        }
        for (const err of errors) {
          lines.push("Skipped " + err.original_name + ": " + err.error);
        }
        showBanner(
          feedbackBox,
          lines.join("\n"),
          errors.length > 0 ? "warning" : "success"
        );
        await refreshReferences();
      } else {
        const errLines = [];
        if (payload && Array.isArray(payload.errors) && payload.errors.length > 0) {
          for (const err of payload.errors) {
            errLines.push(err.original_name + ": " + err.error);
          }
        } else if (payload && payload.detail) {
          errLines.push(payload.detail);
        } else {
          errLines.push("Upload failed (" + xhr.status + ").");
        }
        showBanner(feedbackBox, errLines.join("\n"), "error");
      }

      setTimeout(() => {
        if (!uploadInFlight) {
          progressWrap.classList.add("hidden");
        }
      }, 700);
    };

    xhr.onerror = () => {
      uploadInFlight = false;
      fileInput.value = "";
      progressWrap.classList.add("hidden");
      showBanner(feedbackBox, "Network error while uploading. Is REFdeck still running?", "error");
    };

    xhr.onabort = () => {
      uploadInFlight = false;
      fileInput.value = "";
      progressWrap.classList.add("hidden");
      showBanner(feedbackBox, "Upload aborted.", "warning");
    };

    xhr.send(formData);
  }

  async function pasteImageFromClipboard() {
    if (navigator.clipboard && navigator.clipboard.read) {
      try {
        const clipItems = await navigator.clipboard.read();
        const extracted = [];
        for (const clipItem of clipItems) {
          for (const mime of clipItem.types) {
            if (mime.startsWith("image/")) {
              const blob = await clipItem.getType(mime);
              const ext = mime.split("/")[1] || "png";
              extracted.push(new File([blob], "pasted." + ext, { type: mime }));
            }
          }
        }
        if (extracted.length > 0) {
          uploadFiles(extracted);
          return;
        }
        showBanner(feedbackBox, "No image found in clipboard. Copy an image first or use Ctrl+V.", "warning");
        return;
      } catch (_) {
        // Permission denied or unsupported in mobile HTTP context; fall through.
      }
    }
    showBanner(
      feedbackBox,
      "Press Ctrl+V directly on this page or tap 'Choose Images' to pick from your gallery.",
      "warning"
    );
  }

  // Event wiring
  themeToggle.addEventListener("click", () => {
    const nextDark = !document.body.classList.contains("theme-dark");
    applyTheme(nextDark);
    try {
      window.sessionStorage.setItem("refdeck_dark", nextDark ? "1" : "0");
    } catch (_) {
      // Ignore.
    }
  });

  try {
    if (window.sessionStorage.getItem("refdeck_dark") === "1") {
      applyTheme(true);
    }
  } catch (_) {
    // Ignore.
  }

  navUpload.addEventListener("click", () => switchTab("upload"));
  navFiles.addEventListener("click", () => switchTab("files"));
  navConfig.addEventListener("click", () => switchTab("config"));
  vaultPill.addEventListener("click", () => switchTab("files"));
  gotoFilesBtn.addEventListener("click", () => switchTab("files"));
  recentViewAll.addEventListener("click", () => switchTab("files"));
  gotoConfigBtn.addEventListener("click", () => switchTab("config"));

  navPick.addEventListener("click", () => fileInput.click());
  navCopyLatest.addEventListener("click", () => {
    if (cachedRefs.length === 0) {
      showBanner(feedbackBox, "No uploaded files to copy yet.", "warning");
      switchTab("upload");
      return;
    }
    const latest = cachedRefs[cachedRefs.length - 1];
    copyText(latest.path || latest.relative_path, null, feedbackBox);
    showBanner(feedbackBox, "Copied latest path:\n" + (latest.path || latest.relative_path), "success");
    switchTab("upload");
  });

  copyAllBtn.addEventListener("click", () => {
    const all = cachedRefs.map((r) => r.path || r.relative_path).join("\n");
    copyText(all, copyAllBtn, feedbackBox);
  });

  copyAllHomeBtn.addEventListener("click", () => {
    const all = cachedRefs.map((r) => r.path || r.relative_path).join("\n");
    copyText(all, copyAllHomeBtn, feedbackBox);
  });

  pasteBtn.addEventListener("click", pasteImageFromClipboard);

  window.addEventListener("paste", (event) => {
    if (!event.clipboardData || !event.clipboardData.files) return;
    const imgs = Array.from(event.clipboardData.files).filter((f) =>
      (f.type || "").startsWith("image/")
    );
    if (imgs.length > 0) {
      event.preventDefault();
      uploadFiles(imgs);
    }
  });

  tokenForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const entered = tokenInput.value.trim();
    if (!entered) return;
    sessionToken = entered;
    tokenInput.value = "";
    try {
      window.history.replaceState(null, "", "/#token=" + encodeURIComponent(sessionToken));
    } catch (_) {
      // Ignore.
    }
    hideBanner(feedbackBox);
    await connectSession();
  });

  fileInput.addEventListener("change", () => {
    if (fileInput.files && fileInput.files.length > 0) {
      uploadFiles(fileInput.files);
    }
  });

  dropZone.addEventListener("click", (event) => {
    if (event.target === fileInput || event.target.closest("label")) return;
    fileInput.click();
  });

  dropZone.addEventListener("keydown", (event) => {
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
      uploadFiles(event.dataTransfer.files);
    }
  });

  refreshBtn.addEventListener("click", refreshReferences);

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
    const maxMb = parseInt(inputMaxMb.value, 10);
    const maxFiles = parseInt(inputMaxFiles.value, 10);
    await saveConfigUpdates(
      { max_file_size_mb: maxMb, max_files_per_request: maxFiles },
      "Limits saved (" + maxMb + " MB max, " + maxFiles + " files/batch)."
    );
  });

  resetConfigBtn.addEventListener("click", async () => {
    await saveConfigUpdates({ reset: true }, "Settings reset to defaults.");
  });

  actionGitignoreBtn.addEventListener("click", async () => {
    try {
      const data = await apiRequest("/api/actions/gitignore", { method: "POST" });
      if (data.warning) {
        showBanner(configFeedback, data.warning, "warning");
      } else {
        showBanner(configFeedback, ".gitignore status: " + data.status, "success");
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
          actionCleanBtn.textContent = "Clear All refds/";
        }
      }, 4000);
      return;
    }
    cleanConfirmPending = false;
    actionCleanBtn.textContent = "Clear All refds/";
    try {
      const data = await apiRequest("/api/actions/clean", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confirm: true }),
      });
      showBanner(
        configFeedback,
        "Deleted " + data.deleted_count + " reference file(s) from refds/.",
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
