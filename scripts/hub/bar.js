// The worktree switcher the hub adds to every worktree's page (see the
// Vite wrapper config in hub.mjs): a small button in the bottom-left corner
// that opens a list of the worktrees, grouped like the hub's own list. In a
// shadow root, so the app's styles and this one can't touch each other.
(() => {
  if (window.__kotobaHub) return;
  window.__kotobaHub = true;
  const me = location.hostname.split(".")[0];

  // The worktree's name in front of the tab title, kept there when the app
  // changes the title.
  const prefix = `[${me}] `;
  const fixTitle = () => { if (!document.title.startsWith(prefix)) document.title = prefix + document.title; };
  fixTitle();
  new MutationObserver(fixTitle).observe(document.head, { subtree: true, childList: true, characterData: true });

  const host = document.createElement("div");
  host.style.cssText = "position:fixed;left:10px;bottom:calc(10px + var(--library-player-h, 0px) + var(--phone-bar-h, 0px));z-index:2147483647";
  const root = host.attachShadow({ mode: "open" });
  root.innerHTML = `<style>
    :host{all:initial}
    *{box-sizing:border-box;font:12.5px/1.35 system-ui,sans-serif}
    .bar{display:flex;align-items:center;background:#1d1f24f2;color:#e8e8e8;border:1px solid #3a3d45;border-radius:999px;box-shadow:0 2px 10px #0006}
    button{all:unset;cursor:pointer;display:inline-flex;align-items:center;gap:7px}
    button:focus-visible{outline:2px solid #8fb9ff;outline-offset:2px;border-radius:999px}
    .pill{padding:5px 8px 5px 10px}
    .pill:hover .name{color:#fff}
    .dot{width:8px;height:8px;border-radius:50%;background:#66c79a}
    .name{font-weight:650}
    .count{font-size:11px;background:#1d2b45;color:#b9d3ff;border-radius:999px;padding:1px 6px}
    .phone{padding:5px 9px;border-left:1px solid #3a3d45;color:#c4c7cd}
    .phone:hover{color:#fff}
    .phone .dot{background:#5b5f68}.phone .dot.running{background:#66c79a}.phone .dot.starting{background:#e3b65a}.phone .dot.failed{background:#ec7c7c}
    .x{width:24px;height:24px;justify-content:center;border-radius:50%;color:#aaa;margin-right:2px}
    .x:hover{color:#fff;background:#2c2f36}
    .menu{position:absolute;bottom:38px;left:0;width:330px;max-height:70vh;overflow:auto;background:#1d1f24;color:#e8e8e8;
      border:1px solid #3a3d45;border-radius:10px;padding:6px;box-shadow:0 8px 28px #0009;display:none}
    .menu.open{display:block}
    h2{font-size:11.5px;font-weight:650;color:#b0b0b0;margin:8px 8px 2px}
    a.row{display:flex;gap:9px;align-items:start;padding:6px 8px;border-radius:7px;color:inherit;text-decoration:none}
    a.row:hover,a.row:focus-visible{background:#2c2f36;outline:none}
    .s{width:7px;height:7px;border-radius:50%;flex:none;background:#555;margin-top:5px}
    .s.running{background:#66c79a}.s.starting{background:#e3b65a}.s.failed{background:#ec7c7c}
    .t{flex:1;min-width:0}
    .t b{font-weight:650}
    .sub{color:#b0b0b0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    a.row.me{background:#263a30}
    .foot{border-top:1px solid #333;margin-top:6px;padding:8px 8px 4px}
    .foot a{display:block;padding:3px 0;color:#8fb9ff;text-decoration:none}
  </style>
  <div class="menu" id="menu" role="menu" aria-label="Kotoba worktrees"></div>
  <div class="bar">
    <button class="pill" aria-haspopup="true" aria-expanded="false" aria-controls="menu" title="Switch worktree"><span class="dot"></span><span class="name"></span><span class="count" hidden></span></button>
    <button class="phone"><span class="dot"></span>Phone</button>
    <button class="x" aria-label="Hide the worktree switcher until reload" title="Hide until reload"><svg width="10" height="10" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="m4 4 8 8M12 4l-8 8"/></svg></button>
  </div>`;
  const pill = root.querySelector(".pill");
  const menu = root.querySelector(".menu");
  root.querySelector(".name").textContent = me;
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
  const GROUPS = [["pinned", "Dev and main"], ["you", "Waiting on you"], ["agent", "Back with the agent"], ["working", "Agents working now"], ["good", "Looks good"], ["open", "Work not landed"]];

  async function load() {
    const data = await (await fetch("/__hub/worktrees")).json();
    const mine = data.list.find((w) => w.name === data.me);
    const waiting = data.list.filter((w) => w.move === "you" && w.name !== data.me).length;
    const count = root.querySelector(".count");
    count.hidden = !waiting;
    count.textContent = waiting;
    count.title = `${waiting} other worktree${waiting === 1 ? "" : "s"} waiting on you`;
    pill.title = `${mine?.brief?.title || ""}\nSwitch worktree`.trim();
    const rowHtml = (w) => `<a class="row ${w.name === data.me ? "me" : ""}" role="menuitem" href="${esc(w.url)}">
        <span class="s ${esc(w.status)}"></span>
        <span class="t"><b>${esc(w.name)}</b><div class="sub">${esc(w.move === "pinned" ? (w.branch === "dev" ? "everything landed" : "latest main from GitHub") : w.brief?.title || w.pr?.title || w.session?.title || "no brief")}</div></span></a>`;
    // Landed and empty worktrees are left out, except the one you're in.
    const pin = (w) => (w.branch === "dev" ? 0 : 1);
    menu.innerHTML = GROUPS.map(([k, t]) => {
      const items = data.list.filter((w) => w.move === k || (k === "open" && ["done", "empty"].includes(w.move) && w.name === data.me)).sort((a, b) => pin(a) - pin(b));
      return items.length ? `<h2>${t}</h2>${items.map(rowHtml).join("")}` : "";
    }).join("") + `<div class="foot"><a href="${esc(data.hub)}#${esc(data.me)}" role="menuitem">Open the hub: brief, changes, verdict</a><a href="/?crash" role="menuitem" title="Crashes this app on purpose; Reload there brings it back">Show the crash screen</a><a href="/?bad-scan" role="menuitem" title="Adds a book full of cut words, in place of the last one; open it from Uploads">Add a bad scan</a><a href="//first-start.${esc(location.host)}/__hub/first-start" role="menuitem" title="This app as a new user meets it; your library here stays as it is">Show the first start</a></div>`;
  }
  // Its phone app: one click opens it (and starts it), in one tab per
  // worktree. The dot says whether it runs.
  const phoneBtn = root.querySelector(".phone");
  let phoneStatus = "stopped";
  window.name ||= `kotoba-desktop-${me}`; // the phone page's Open desktop comes back to this tab
  phoneBtn.addEventListener("click", () => {
    const w = window.open("", `kotoba-phone-${me}`);
    let there = false;
    try { there = w.location.pathname === "/__hub/phone"; } catch { /* elsewhere now */ }
    if (!there) w.location = "/__hub/phone#start";
    w.focus();
  });
  async function phoneState() {
    if (document.hidden) return;
    try {
      const s = (await (await fetch("/__hub/phone/state")).json()).phone;
      phoneStatus = s.status;
      phoneBtn.title = phoneStatus === "running" ? `Phone app running${s.connected ? ", connected" : s.reach === false ? ", out of reach" : ""}: open it` : phoneStatus === "starting" ? "Phone app starting: open it" : "Start this worktree's phone app, paired with this desktop app";
    } catch { phoneStatus = "stopped"; }
    phoneBtn.querySelector(".dot").className = `dot ${phoneStatus}`;
  }
  phoneState();
  setInterval(phoneState, 4000);
  document.addEventListener("visibilitychange", phoneState);

  const setOpen = (open) => {
    menu.classList.toggle("open", open);
    pill.setAttribute("aria-expanded", String(open));
    if (open) load().then(() => (root.querySelector("a.row.me") || root.querySelector("a.row"))?.focus());
  };
  pill.addEventListener("click", () => setOpen(!menu.classList.contains("open")));
  root.querySelector(".x").addEventListener("click", () => host.remove());
  menu.addEventListener("keydown", (e) => {
    const items = [...root.querySelectorAll("[role=menuitem]")];
    const i = items.indexOf(root.activeElement);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); items[(i + (e.key === "ArrowDown" ? 1 : items.length - 1)) % items.length]?.focus(); }
  });
  root.addEventListener("keydown", (e) => { if (e.key === "Escape" && menu.classList.contains("open")) { setOpen(false); pill.focus(); } });
  document.addEventListener("click", (e) => { if (!e.composedPath().includes(host)) setOpen(false); });
  load().catch(() => {});

  // /?bad-scan: adds a book whose text is a bad scan, as an ordinary upload,
  // to see what Kotoba says about it when it is added and when it is opened.
  // A new book each time (the last one goes to the Trash), so what was
  // dismissed is there again.
  const BAD_SCAN = "bad-scan-test.txt";
  function badScanText() {
    const words = ("Mr Utterson the lawyer was a man of a rugged countenance that was never lighted by a smile, cold, scanty "
      + "and embarrassed in discourse, backward in sentiment, lean, long, dusty, dreary and yet somehow lovable. At friendly "
      + "meetings, and when the wine was to his taste, something eminently human beaconed from his eye.").split(" ");
    // Each word is cut in two in some paragraphs and whole in most, as in a real one.
    return Array.from({ length: 15 }, (_, p) =>
      words.map((w, i) => (/^[a-z]{5,}/.test(w) && (i + p) % 5 === 0 ? `${w.slice(0, 3)} ${w.slice(3)}` : w)).join(" ")).join("\n\n");
  }
  async function addBadScan() {
    const ok = (r) => { if (!r.ok) throw new Error(`${r.status} ${r.url}`); return r; };
    for (const d of await ok(await fetch("/api/docs")).json()) {
      if (d.filename === BAD_SCAN) ok(await fetch(`/api/docs/${d.id}`, { method: "DELETE" }));
    }
    const form = new FormData();
    form.append("file", new File([badScanText()], BAD_SCAN, { type: "text/plain" }));
    ok(await fetch("/api/docs", { method: "POST", body: form }));
  }
  if (new URLSearchParams(location.search).has("bad-scan")) {
    history.replaceState(null, "", "/"); // a reload doesn't add another
    // The page has to be listening by the time the book is read, or it misses it.
    const begin = () => setTimeout(() => addBadScan().catch((e) => alert(`Couldn't add the bad scan: ${e.message}`)), 1500);
    if (document.readyState === "complete") begin(); else addEventListener("load", begin);
  }

  const mount = () => document.body.appendChild(host);
  if (document.body) mount(); else addEventListener("DOMContentLoaded", mount);
})();
