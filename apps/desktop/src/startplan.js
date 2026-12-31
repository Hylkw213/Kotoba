// What a start runs on, and what it leaves for later (ADR 0058): Kotoba is a
// reader first, then a voice on the CPU, then one on the graphics card. So a
// start never waits for a card's runtime, nor for the voice's: it opens the
// books with what is there, or with the small runtime for reading.
//
// No electron import; everything is injected, for `node --test`.
"use strict";

/**
 * @param {{
 *   wanted: string,
 *   blocked?: boolean,
 *   ready: (flavor: string) => boolean,
 *   modelsReady: boolean,
 *   forced?: boolean,
 *   reload?: boolean,
 *   platform?: string,
 * }} start
 * `wanted`: the flavor this computer and Settings ask for (src/gpu.js).
 * `blocked`: the card needs something of the user first.
 * `forced`: KOTOBA_FLAVOR, which gets exactly that flavor.
 * `reload`: the api starts over when its source changes (`just dev-app`), and
 * would then wait again for what is there already.
 * @returns {{ flavor: string, cardLater: boolean, needRuntime: boolean, needModels: boolean, behindWindow: boolean }}
 * `cardLater`: the CPU does the work until the card's runtime is there.
 * `behindWindow`: what is needed comes while the window is in use. Not on
 * Windows, where the engine starts before the api (ADR 0037).
 */
function planStart({ wanted, blocked = false, ready, modelsReady, forced = false, reload = false, platform = process.platform }) {
  const win = platform === "win32";
  const cardLater = !win && !forced && wanted !== "cpu" && (blocked || !ready(wanted));
  const flavor = cardLater ? "cpu" : wanted;
  const needRuntime = !ready(flavor);
  const needModels = !modelsReady;
  return { flavor, cardLater, needRuntime, needModels, behindWindow: !win && !reload && (needRuntime || needModels) };
}

module.exports = { planStart };
