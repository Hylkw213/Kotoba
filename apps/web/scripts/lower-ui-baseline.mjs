// Lowers src/ui/atomic-baseline.json to what the files hold now. It never
// raises a number or adds a file: a raw control that should be a part from
// src/ui/ must not be waved through (docs/ui-atomic-design.md).
//   npm run ui:baseline
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const SRC = new URL("../src/", import.meta.url).pathname;
const FILE = join(SRC, "ui/atomic-baseline.json");
const COUNTED = {
  button: /<button\b/g,
  input: /<input\b/g,
  select: /<select\b/g,
  svg: /<svg\b/g,
  menu: /role="menu"/g,
  dialog: /role="dialog"/g,
};

const baseline = JSON.parse(readFileSync(FILE, "utf8"));
const next = {};
for (const [file, counts] of Object.entries(baseline)) {
  let text;
  try {
    text = readFileSync(join(SRC, file), "utf8");
  } catch {
    continue; // gone
  }
  const kept = {};
  for (const [k, max] of Object.entries(counts)) {
    const have = text.match(COUNTED[k])?.length ?? 0;
    if (Math.min(have, max) > 0) kept[k] = Math.min(have, max);
  }
  if (Object.keys(kept).length) next[file] = kept;
}
writeFileSync(FILE, JSON.stringify(next, null, 2) + "\n");
const before = Object.values(baseline).flatMap(Object.values).reduce((a, b) => a + b, 0);
const after = Object.values(next).flatMap(Object.values).reduce((a, b) => a + b, 0);
console.log(`raw controls outside ui/: ${before} -> ${after}`);

