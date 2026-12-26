// Pure helpers for the per-launch token and for which URLs the app may open
// or navigate to (ADR 0029). Kept free of electron imports so they are
// unit-testable.
"use strict";

const crypto = require("node:crypto");
const { pathToFileURL } = require("node:url");

function newToken(randomBytes = crypto.randomBytes) {
  return randomBytes(32).toString("hex");
}

// Only web links may be handed to the system browser; file:, javascript:,
// custom protocol handlers etc. are denied.
function isSafeExternalUrl(url) {
  try {
    const { protocol } = new URL(url);
    return protocol === "http:" || protocol === "https:";
  } catch {
    return false;
  }
}

// In-window navigation is allowed to the app itself and to the splash page
// only (not any file://).
function isOwnNavigation(url, { appUrl, splashFileUrl }) {
  return url === appUrl || url.startsWith(`${appUrl}/`) || url === splashFileUrl || url.startsWith(`${splashFileUrl}#`) || url.startsWith(`${splashFileUrl}?`);
}

// True for a page of the app origin (kotoba://app[/...]). Compares parts,
// not `.origin`: WHATWG URL gives non-special schemes the origin "null".
function isAppUrl(url, appUrl = "kotoba://app") {
  try {
    const u = new URL(url);
    const a = new URL(appUrl);
    return u.protocol === a.protocol && u.host === a.host;
  } catch {
    return false;
  }
}

function splashFileUrl(splashPath) {
  return pathToFileURL(splashPath).href;
}

function isDevServerUrl(url, devServer) {
  try {
    const u = new URL(url);
    const d = new URL(devServer);
    return (u.protocol === "http:" || u.protocol === "ws:") && u.host === d.host;
  } catch {
    return false;
  }
}

// Which URLs the app window's renderer may request at all (ADR 0030):
// its own kotoba://app origin, in-memory blob:/data: URLs (audio via
// MediaSource, generated downloads) and DevTools. Everything else -- any
// http(s), file:, ws: -- is cancelled in session.webRequest.onBeforeRequest.
// Dev mode with a Vite server passes `devServer` (its origin) to also allow
// http:/ws: to exactly that origin (HMR websocket, direct asset fetches).
/**
 * @param {string} url
 * @param {string} [appUrl]
 * @param {{ devServer?: string }} [options]
 */
function isAllowedRendererRequest(url, appUrl = "kotoba://app", { devServer } = {}) {
  if (devServer && isDevServerUrl(url, devServer)) return true;
  return url === appUrl || url.startsWith(`${appUrl}/`) || url.startsWith("blob:") || url.startsWith("data:") || url.startsWith("devtools://") || url.startsWith("chrome-devtools://");
}

module.exports = { newToken, isSafeExternalUrl, isOwnNavigation, isAppUrl, splashFileUrl, isAllowedRendererRequest };
