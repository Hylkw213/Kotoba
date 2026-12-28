// Settings -> General -> "Theme": light or dark regardless of the system. Kept in
// settings.json as `theme` and applied through Electron's
// `nativeTheme.themeSource`, which every window's `prefers-color-scheme`
// follows (the app, the splash), also while they are open.
//
// No electron import; nativeTheme is injected.
"use strict";

const CHOICES = ["system", "light", "dark"];

// What a window shows before its page has painted: the page's own
// background (--bg in apps/web/src/ui/tokens.css and in splash.html).
const BACKGROUND = {
  app: { light: "#ffffff", dark: "#1e1e1e" },
  splash: { light: "#ffffff", dark: "#1e1e1e" },
};

function createTheme({ nativeTheme, readSettings, writeSettings }) {
  const get = () => {
    const { theme } = readSettings();
    return CHOICES.includes(theme) ? theme : "system";
  };
  return {
    get,
    // Before the first window is created, so nothing opens in the wrong one.
    apply() {
      nativeTheme.themeSource = get();
    },
    set(choice) {
      if (!CHOICES.includes(choice)) throw new Error("bad choice");
      writeSettings({ theme: choice });
      nativeTheme.themeSource = choice;
      return choice;
    },
    background: (kind) => BACKGROUND[kind][nativeTheme.shouldUseDarkColors ? "dark" : "light"],
  };
}

module.exports = { createTheme, CHOICES, BACKGROUND };
