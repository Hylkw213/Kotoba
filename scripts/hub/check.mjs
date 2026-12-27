// `scripts/hub/hub check`: opens a running worktree's app in a hidden browser,
// visits every page, settings category and book, and says which ones crash:
// the "Something went wrong" screen, an empty window, an uncaught error, or
// the api answering 5xx. The pages come from the app itself, so a new one is
// visited without being added here.
//
// It leaves the worktree's data as it was: nothing the app writes reaches the api.

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createRequire } from "node:module";

const WIDE = { width: 1300, height: 850 };
const NARROW = { width: 640, height: 850 };
const CHROMES = ["/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome-stable", "/usr/bin/google-chrome"];
const TIMEOUT = 15_000;
/** What the app tells the api when a book opens. Answered here: passed on, it
 * would stop the audio of someone listening in this worktree. */
const SIGNALS = /^\/api\/(docs\/[^/]+\/(read-next|synthesis\/pause)|desktop\/now-playing)$/;

/** Playwright comes from the worktree's apps/web, where it is a dev dependency. */
async function launch(root) {
  let chromium;
  try {
    ({ chromium } = createRequire(path.join(root, "apps/web/package.json"))("@playwright/test"));
  } catch {
    throw new Error("Playwright isn't installed: run `npm ci` in apps/web");
  }
  const own = fs.existsSync(chromium.executablePath()) ? undefined : CHROMES.find((p) => fs.existsSync(p));
  if (!own && !fs.existsSync(chromium.executablePath())) {
    throw new Error("no Chromium found: install it, or run `npx playwright install chromium` in apps/web");
  }
  return chromium.launch({ executablePath: own });
}

/** Returns `{ visited, crashes: [{ step, problems, screenshot }] }`.
 * `prepare(page)` runs before the app loads. */
export async function check(url, { root, log = () => {}, prepare } = {}) {
  const browser = await launch(root);
  const shots = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-check-"));
  const crashes = [];
  let visited = 0;
  try {
    const page = await browser.newPage({ viewport: WIDE });
    page.setDefaultTimeout(TIMEOUT);
    let problems = [];
    page.on("pageerror", (e) => problems.push(`uncaught: ${e.message}`));
    page.on("console", (m) => {
      if (m.type() === "error" && m.text().startsWith("[unhandledrejection]")) problems.push(m.text());
    });
    page.on("response", (r) => {
      if (r.status() >= 500 && new URL(r.url()).pathname.startsWith("/api/")) {
        problems.push(`${r.status()} from ${r.request().method()} ${new URL(r.url()).pathname}`);
      }
    });
    // Opening a book saves its position, which would put it under Continue. The
    // app gets the book as it is instead. Any other write is refused, and named
    // as a problem: the steps here shouldn't cause one.
    await page.route((u) => u.pathname.startsWith("/api/"), async (route) => {
      const req = route.request();
      if (req.method() === "GET") return route.fallback();
      const { pathname } = new URL(req.url());
      const doc = pathname.match(/^\/api\/docs\/[^/]+(?=\/position$)/);
      if (doc) return route.fulfill({ response: await page.request.get(new URL(doc[0], url).href) });
      if (SIGNALS.test(pathname)) return route.fulfill({ status: 204 });
      problems.push(`wrote to the api: ${req.method()} ${pathname}`);
      return route.abort();
    });
    await prepare?.(page);

    const home = async () => {
      // Through about:blank: from a book, only the hash would change.
      await page.goto("about:blank");
      await page.goto(url);
      // The app remembers the page it was on: after a crash there, every step
      // would open it again.
      await page.evaluate(() => localStorage.clear());
      await page.reload();
      await page.locator(".nav-item, .error-boundary, vite-error-overlay").first().waitFor();
    };
    const settle = () => page.waitForTimeout(500);

    const step = async (name, go) => {
      visited++;
      problems = [];
      try {
        await go();
      } catch (e) {
        problems.push(e.message.split("\n")[0]);
      }
      await settle();
      const seen = await page.evaluate(() => ({
        crash: document.querySelector(".error-boundary-message")?.textContent ?? null,
        overlay: document.querySelector("vite-error-overlay")?.shadowRoot?.querySelector(".message")?.textContent ?? null,
        empty: !document.getElementById("root")?.childElementCount,
      }));
      if (seen.crash != null) problems.unshift(`crash screen: ${seen.crash}`);
      else if (seen.overlay != null) problems.unshift(`doesn't compile: ${seen.overlay}`);
      else if (seen.empty) problems.unshift("the window is empty");
      if (problems.length === 0) {
        log(`ok     ${name}`);
        return true;
      }
      const screenshot = path.join(shots, `${crashes.length + 1}.png`);
      await page.screenshot({ path: screenshot });
      const found = [...new Set(problems)];
      crashes.push({ step: name, problems: found, screenshot });
      log(`FAILED ${name}\n${found.map((p) => `         ${p}`).join("\n")}\n         ${screenshot}`);
      // Start afresh, so the next step is judged on its own.
      await home().catch(() => {});
      return false;
    };

    // Nothing else can be visited when the app itself doesn't open.
    if (!(await step("the app opens", home))) return { visited, crashes };

    const navItems = await page.locator(".nav-item[data-action]").evaluateAll((els) => els.map((el) => el.dataset.action));
    const pages = navItems.filter((a) => a !== "settings" && a !== "phone");
    const nav = (action) => page.locator(`.nav-item[data-action="${action}"]`).click();

    for (const action of pages) await step(`page: ${action}`, () => nav(action));

    await step("settings", async () => {
      await nav("settings");
      await page.locator(".settings-nav-item").first().waitFor();
    });
    const categories = await page.locator(".settings-nav-item").allTextContents();
    for (const [i, label] of categories.entries()) {
      await step(`settings: ${label}`, async () => {
        // A crash in the one before it closed the dialog.
        if ((await page.locator(".settings-nav-item").count()) === 0) await nav("settings");
        await page.locator(".settings-nav-item").nth(i).click();
      });
    }
    await home();

    // A book's menu, and the dialogs it opens. Nothing in them is confirmed.
    const openMenu = async () => {
      await nav("library");
      await page.locator(".library-item:not(.continue-row-item)").first().click({ button: "right" });
      await page.locator(".library-item-menu-dropdown").waitFor();
    };
    await step("a book's menu", openMenu);
    for (const action of ["edit-details", "learning", "add-to-collection"]) {
      await home();
      await step(`a book's menu: ${action}`, async () => {
        await openMenu();
        const item = page.locator(`.library-item-menu-dropdown [data-action="${action}"]`);
        if ((await item.count()) === 0) return;
        await item.click();
        await page.locator('[role="dialog"], .error-boundary').first().waitFor();
      });
    }

    const docs = await (await page.request.get(new URL("/api/docs", url).href)).json();
    for (const doc of docs.filter((d) => d.status === "ready")) {
      await step(`book: ${doc.title}`, async () => {
        await page.goto("about:blank");
        await page.goto(new URL(`/#/doc/${doc.id}`, url).href);
        await page.locator(".reader, .error-boundary").first().waitFor();
        await page.waitForTimeout(1000); // its text comes after the page
      });
    }

    await page.setViewportSize(NARROW);
    await home();
    for (const action of pages) await step(`narrow window: ${action}`, () => nav(action));
    return { visited, crashes };
  } finally {
    await browser.close();
    if (crashes.length === 0) fs.rmSync(shots, { recursive: true, force: true });
  }
}
