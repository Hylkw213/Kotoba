/**
 * Enforces the M7 isolation rule: `apps/web/src/**` may import from
 * `mobile/` nowhere except the single guarded dynamic `import()` in
 * `src/main.tsx`. This repo tests its conventions with a test like this
 * rather than adding an eslint boundary rule -- see other `*.test.ts`
 * files that assert repo-wide invariants rather than one component's
 * behavior.
 *
 * This is a plain source-text scan, not a real module resolver: it reads
 * each file's text and regex-matches import specifiers rather than
 * executing anything. That's deliberate -- `mobile/sw.ts` references
 * service-worker-only globals (`self.skipWaiting`, `caches`, ...) that
 * don't exist under jsdom, so actually importing any `mobile/` module
 * transitively from here would risk crashing for reasons that have
 * nothing to do with the boundary this test checks. A regex scan also
 * can't be fooled by conditional imports the way a "did it throw"
 * dynamic-import probe could be.
 */

import { readFileSync, readdirSync, statSync } from "node:fs";
import { dirname, join, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const here = dirname(fileURLToPath(import.meta.url));
const webRoot = resolve(here, ".."); // apps/web
const srcRoot = resolve(webRoot, "src");
const mobileRoot = resolve(webRoot, "mobile");

interface ImportRef {
  specifier: string;
  dynamic: boolean;
}

function findSourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    const st = statSync(full);
    if (st.isDirectory()) {
      out.push(...findSourceFiles(full));
    } else if (/\.(ts|tsx)$/.test(name)) {
      out.push(full);
    }
  }
  return out;
}

// Matches `import ... from "x"`, `import "x"`, `export ... from "x"`
// (including `export type`/`import type`) as one group, and
// `import("x")` as a second, separately-tagged group -- the dynamic
// form is the only one ever allowed to reach into `mobile/`.
const STATIC_IMPORT_RE = /(?:^|\n)\s*(?:import|export)\s+(?:type\s+)?(?:[^'";]+?\s+from\s+)?["']([^"']+)["']/g;
const DYNAMIC_IMPORT_RE = /import\(\s*["']([^"']+)["']\s*\)/g;

function findImports(source: string): ImportRef[] {
  const refs: ImportRef[] = [];
  for (const re of [STATIC_IMPORT_RE, DYNAMIC_IMPORT_RE]) {
    re.lastIndex = 0;
    let m: RegExpExecArray | null;
    while ((m = re.exec(source))) refs.push({ specifier: m[1], dynamic: re === DYNAMIC_IMPORT_RE });
  }
  return refs;
}

function resolvesIntoMobile(fromFile: string, specifier: string): boolean {
  if (!specifier.startsWith(".")) return false; // only relative imports can reach mobile/
  const target = resolve(dirname(fromFile), specifier);
  return target === mobileRoot || target.startsWith(mobileRoot + sep);
}

describe("mobile/ isolation boundary", () => {
  it("apps/web/src/** never imports from mobile/, except one guarded dynamic import in main.tsx", () => {
    const violations: string[] = [];
    for (const file of findSourceFiles(srcRoot)) {
      const source = readFileSync(file, "utf8");
      const rel = relative(webRoot, file);
      for (const ref of findImports(source)) {
        if (!resolvesIntoMobile(file, ref.specifier)) continue;
        const isTheOneAllowedImport = rel === join("src", "main.tsx") && ref.dynamic;
        if (!isTheOneAllowedImport) {
          violations.push(`${rel}: ${ref.dynamic ? "dynamic import(...)" : "static import"} of "${ref.specifier}"`);
        }
      }
    }
    expect(violations).toEqual([]);
  });

  it("main.tsx does in fact import mobile/entry.ts, as its one guarded touchpoint", () => {
    const mainPath = join(srcRoot, "main.tsx");
    const source = readFileSync(mainPath, "utf8");
    const mobileDynamicImports = findImports(source).filter(
      (ref) => ref.dynamic && resolvesIntoMobile(mainPath, ref.specifier),
    );
    // Exactly one: this guards against the FIRST test passing vacuously
    // if the touchpoint were ever deleted outright (zero imports from
    // mobile/ is also zero violations).
    expect(mobileDynamicImports.length).toBe(1);
  });
});
