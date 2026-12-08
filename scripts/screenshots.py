"""Takes the README screenshots against a running api on 127.0.0.1:8000.

Run through scripts/screenshots.sh, which starts that api with a library of
public-domain books. Writes {reader,listen,library}-{light,dark}.png to the
directory given as the only argument.
"""

import json
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8000/"
OUT = sys.argv[1]


def docs() -> list[dict]:
    body = json.load(urllib.request.urlopen(BASE + "api/docs"))
    return body if isinstance(body, list) else next(v for v in body.values() if isinstance(v, list))


with sync_playwright() as p:
    browser = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.goto(BASE)
    page.get_by_role("button", name="Rescan folder").click()
    page.close()
    for _ in range(300):  # until every book is extracted
        found = docs()
        if len(found) >= 6 and all(d["status"] == "ready" for d in found):
            break
        time.sleep(2)
    else:
        sys.exit("books did not finish extracting")

    for scheme in ("light", "dark"):
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme=scheme)
        page.goto(BASE)
        page.wait_for_timeout(2000)
        page.get_by_text("Alice's Adventures", exact=False).first.click()
        page.wait_for_timeout(2000)
        page.get_by_role("button", name="Play", exact=True).click()
        page.wait_for_selector(".current-word", timeout=180_000)
        page.wait_for_timeout(2500)
        page.screenshot(path=f"{OUT}/reader-{scheme}.png")
        page.locator(".listen-mode-tab").first.click()
        page.wait_for_timeout(1500)
        page.screenshot(path=f"{OUT}/listen-{scheme}.png")
        page.keyboard.press("Space")  # pause
        page.get_by_role("button", name="Close document").click()
        page.wait_for_timeout(500)
        page.get_by_role("button", name="All books").click()
        page.wait_for_timeout(2500)
        page.screenshot(path=f"{OUT}/library-{scheme}.png")
        page.close()
    browser.close()
print("screenshots written to", OUT)
