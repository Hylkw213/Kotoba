"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { createTheme, BACKGROUND } = require("../src/theme");

function setup(settings = {}) {
  const nativeTheme = { themeSource: "system", shouldUseDarkColors: false };
  const theme = createTheme({
    nativeTheme,
    readSettings: () => settings,
    writeSettings: (patch) => Object.assign(settings, patch),
  });
  return { nativeTheme, settings, theme };
}

test("follows the system until a theme is chosen, also with a bad saved value", () => {
  for (const saved of [{}, { theme: "purple" }, { theme: 3 }]) {
    const { nativeTheme, theme } = setup(saved);
    theme.apply();
    assert.equal(nativeTheme.themeSource, "system");
    assert.equal(theme.get(), "system");
  }
});

test("a choice applies at once and is there at the next start", () => {
  const { nativeTheme, settings, theme } = setup({ computeDevice: "cpu" });
  assert.equal(theme.set("dark"), "dark");
  assert.equal(nativeTheme.themeSource, "dark");
  assert.deepEqual(settings, { computeDevice: "cpu", theme: "dark" });

  const next = setup(settings);
  next.theme.apply();
  assert.equal(next.nativeTheme.themeSource, "dark");
});

test("refuses anything else from the page", () => {
  const { nativeTheme, settings, theme } = setup();
  for (const bad of ["", "purple", null, undefined, {}]) assert.throws(() => theme.set(bad), /bad choice/);
  assert.equal(nativeTheme.themeSource, "system");
  assert.deepEqual(settings, {});
});

test("window backgrounds match the pages they stand in for", () => {
  const { nativeTheme, theme } = setup();
  assert.equal(theme.background("app"), BACKGROUND.app.light);
  nativeTheme.shouldUseDarkColors = true;
  assert.equal(theme.background("splash"), BACKGROUND.splash.dark);

  const css = fs.readFileSync(path.join(__dirname, "../../web/src/ui/tokens.css"), "utf8");
  const bgs = [...css.matchAll(/^\s+--bg: (#\w+);/gm)].map((m) => m[1]);
  assert.deepEqual(bgs.slice(0, 2), [BACKGROUND.app.light, BACKGROUND.app.dark]);
  const splash = fs.readFileSync(path.join(__dirname, "../splash.html"), "utf8");
  const splashBgs = [...splash.matchAll(/--bg: (#\w+);/g)].map((m) => m[1]);
  assert.deepEqual(splashBgs, [BACKGROUND.splash.dark, BACKGROUND.splash.light]);
});
