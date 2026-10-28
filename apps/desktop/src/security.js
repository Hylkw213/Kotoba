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

function splashFileUrl(splashPath) {
  return pathToFileURL(splashPath).href;
}

// onBeforeSendHeaders listener that stamps the bearer token on every request
// to the app origin (fetch, EventSource, <audio>/MediaSource).
function authHeaderListener(token) {
  return (details, callback) => {
    callback({ requestHeaders: { ...details.requestHeaders, Authorization: `Bearer ${token}` } });
  };
}

module.exports = { newToken, isSafeExternalUrl, isOwnNavigation, splashFileUrl, authHeaderListener };
