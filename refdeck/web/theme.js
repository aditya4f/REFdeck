(() => {
  "use strict";

  const STORAGE_KEY = "refdeck_theme_mode";
  const LEGACY_KEY = "refdeck_dark";
  const VALID_MODES = new Set(["system", "light", "dark"]);
  const THEME_COLORS = { light: "#faf8f3", dark: "#050608" };
  const mediaQuery =
    typeof window.matchMedia === "function"
      ? window.matchMedia("(prefers-color-scheme: dark)")
      : null;

  let currentMode = "system";
  const listeners = new Set();

  function readSavedMode() {
    try {
      const saved = window.localStorage.getItem(STORAGE_KEY);
      if (saved && VALID_MODES.has(saved)) {
        return saved;
      }
      const legacy = window.sessionStorage.getItem(LEGACY_KEY);
      if (legacy === "1" || legacy === "0") {
        const migrated = legacy === "1" ? "dark" : "light";
        window.localStorage.setItem(STORAGE_KEY, migrated);
        window.sessionStorage.removeItem(LEGACY_KEY);
        return migrated;
      }
    } catch (_) {}
    return "system";
  }

  function writeSavedMode(mode) {
    try {
      window.localStorage.setItem(STORAGE_KEY, mode);
    } catch (_) {}
  }

  function resolveTheme(mode) {
    if (mode === "dark" || mode === "light") {
      return mode;
    }
    return mediaQuery && mediaQuery.matches ? "dark" : "light";
  }

  function applyResolved() {
    const resolved = resolveTheme(currentMode);
    const root = document.documentElement;
    root.dataset.themeMode = currentMode;
    root.dataset.theme = resolved;
    root.style.colorScheme = resolved;
    if (document.body) {
      document.body.classList.toggle("theme-dark", resolved === "dark");
    }
    const meta = document.getElementById("theme-color-meta");
    if (meta) {
      meta.setAttribute("content", THEME_COLORS[resolved]);
    }
    const state = {
      mode: currentMode,
      resolved,
      systemDark: Boolean(mediaQuery && mediaQuery.matches),
    };
    listeners.forEach((fn) => {
      try {
        fn(state);
      } catch (_) {}
    });
    return state;
  }

  function setMode(mode) {
    currentMode = VALID_MODES.has(mode) ? mode : "system";
    writeSavedMode(currentMode);
    return applyResolved();
  }

  function cycleMode() {
    const resolved = resolveTheme(currentMode);
    if (currentMode === "system") {
      return setMode(resolved === "dark" ? "light" : "dark");
    }
    const systemTheme = mediaQuery && mediaQuery.matches ? "dark" : "light";
    if (currentMode !== systemTheme) {
      return setMode(systemTheme);
    }
    return setMode("system");
  }

  function getState() {
    return {
      mode: currentMode,
      resolved: resolveTheme(currentMode),
      systemDark: Boolean(mediaQuery && mediaQuery.matches),
    };
  }

  function subscribe(fn) {
    if (typeof fn !== "function") return () => {};
    listeners.add(fn);
    return () => listeners.delete(fn);
  }

  currentMode = readSavedMode();
  applyResolved();

  if (mediaQuery) {
    const handleMediaChange = () => {
      if (currentMode === "system") {
        applyResolved();
      } else {
        listeners.forEach((fn) => {
          try {
            fn(getState());
          } catch (_) {}
        });
      }
    };
    if (typeof mediaQuery.addEventListener === "function") {
      mediaQuery.addEventListener("change", handleMediaChange);
    } else if (typeof mediaQuery.addListener === "function") {
      mediaQuery.addListener(handleMediaChange);
    }
  }

  window.addEventListener("DOMContentLoaded", () => {
    applyResolved();
  });

  window.REFdeckTheme = {
    getState,
    setMode,
    cycleMode,
    subscribe,
  };
})();
