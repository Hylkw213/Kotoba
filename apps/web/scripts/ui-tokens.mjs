// Writes the phone's copy of the design tokens, from the one source
// (src/ui/tokens.css): colours, spaces and radii. A web test fails when the
// phone's file is out of date.
//   npm run ui:tokens
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const SOURCE = join(HERE, "../src/ui/tokens.css");
export const PHONE_FILE = join(HERE, "../../mobile/lib/theme/tokens.dart");

const camel = (name) => name.replace(/-+(\w)/g, (_, c) => c.toUpperCase());

/** `#rrggbb` or `rgba(…)` as a Dart colour; null for anything else. */
function dartColor(value) {
  const hex = /^#([0-9a-f]{6})$/i.exec(value);
  if (hex) return `Color(0xFF${hex[1].toUpperCase()})`;
  const rgba = /^rgba\((\d+), (\d+), (\d+), ([\d.]+)\)$/.exec(value);
  if (!rgba) return null;
  const byte = (n) => Math.round(Number(n)).toString(16).padStart(2, "0").toUpperCase();
  return `Color(0x${byte(rgba[4] * 255)}${byte(rgba[1])}${byte(rgba[2])}${byte(rgba[3])})`;
}

export function phoneTokens() {
  const css = readFileSync(SOURCE, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const [light, dark] = css.split("@media (prefers-color-scheme: dark)");
  const vars = (text) => [...text.matchAll(/--([\w-]+):\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]);
  const colors = (pairs) => pairs.map(([n, v]) => [camel(n), dartColor(v)]).filter(([, v]) => v);
  const lightColors = colors(vars(light));
  const darkByName = new Map(colors(vars(dark)));
  const scale = (prefix) =>
    vars(light)
      .filter(([n, v]) => n.startsWith(prefix) && v.endsWith("px"))
      .map(([n, v]) => [n.slice(prefix.length), parseFloat(v)]);
  const block = (doc, name, lines) =>
    `${doc}\nabstract final class ${name} {\n${lines.map((l) => `  static const ${l};`).join("\n")}\n}\n`;
  return [
    "// Generated from apps/web/src/ui/tokens.css: don't edit. Change it there and\n// run `npm run ui:tokens` in apps/web (docs/design-system.md).\nimport 'dart:ui' show Color;\n",
    block("/// The colours in the light theme.", "LightTokens", lightColors.map(([n, v]) => `${n} = ${v}`)),
    block("/// The colours in the dark theme.", "DarkTokens", lightColors.map(([n, v]) => `${n} = ${darkByName.get(n) ?? v}`)),
    block("/// Gaps, padding and margins.", "Space", scale("space-").map(([n, v]) => `double s${n} = ${v}`)),
    block("/// Corners.", "Radii", scale("radius-").map(([n, v]) => `double ${n} = ${v}`)),
  ].join("\n");
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  writeFileSync(PHONE_FILE, phoneTokens());
  console.log("wrote apps/mobile/lib/theme/tokens.dart");
}
