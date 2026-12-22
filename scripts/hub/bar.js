// The worktree switcher the hub adds to every worktree's page (see the
// Vite wrapper config in hub.mjs). A small pill in the bottom-left corner,
// in a shadow root so the app's styles and this one can't touch each other.
(() => {
  if (window.__kotobaHub) return;
  window.__kotobaHub = true;
  const host = document.createElement("div");
  host.style.cssText = "position:fixed;left:10px;bottom:10px;z-index:2147483647";
  const root = host.attachShadow({ mode: "open" });
  root.innerHTML = `<style>
    :host{all:initial}
    *{box-sizing:border-box;font:12px/1.35 system-ui,sans-serif}
    .pill{display:flex;align-items:center;gap:6px;background:#1d1f24ee;color:#e8e8e8;border:1px solid #3a3d45;
      border-radius:999px;padding:4px 10px 4px 8px;cursor:pointer;box-shadow:0 2px 10px #0006;user-select:none}
    .pill:hover{border-color:#6a7}
    .dot{width:8px;height:8px;border-radius:50%;background:#4c9}
    .name{font-weight:600}
    .x{opacity:.5;margin-left:4px;padding:0 2px}.x:hover{opacity:1}
    .menu{position:absolute;bottom:34px;left:0;min-width:300px;max-height:70vh;overflow:auto;background:#1d1f24;color:#e8e8e8;
      border:1px solid #3a3d45;border-radius:10px;padding:6px;box-shadow:0 6px 24px #0008;display:none}
    .menu.open{display:block}
    a.row{display:flex;gap:8px;align-items:center;padding:6px 8px;border-radius:6px;color:inherit;text-decoration:none}
    a.row:hover{background:#2c2f36}
    .row .s{width:8px;height:8px;border-radius:50%;flex:none;background:#555}
    .row .s.running{background:#4c9}.row .s.starting{background:#db5}.row .s.failed{background:#e55}
    .row .t{flex:1;min-width:0}
    .row .sub{color:#999;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:260px}
    .row.me{background:#263a30}
    .foot{border-top:1px solid #333;margin-top:4px;padding:6px 8px 2px}
    .foot a{color:#8bf;text-decoration:none}
  </style>
  <div class="menu"></div>
  <div class="pill" title="Kotoba worktree hub: click to switch worktree"><span class="dot"></span><span class="name"></span><span class="x" title="Hide until reload">×</span></div>`;
  const pill = root.querySelector(".pill");
  const menu = root.querySelector(".menu");
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

  // The worktree's name in front of the tab title, kept there when the app
  // changes the title.
  const me = location.hostname.split(".")[0];
  const prefix = `[${me}] `;
  const fixTitle = () => { if (!document.title.startsWith(prefix)) document.title = prefix + document.title; };
  fixTitle();
  new MutationObserver(fixTitle).observe(document.head, { subtree: true, childList: true, characterData: true });

  async function load() {
    const data = await (await fetch("/__hub/worktrees")).json();
    root.querySelector(".name").textContent = data.me;
    const me = data.list.find((w) => w.name === data.me);
    pill.title = `${me?.branch || me?.head || ""}${me?.session?.title ? " — " + me.session.title : ""}\nClick to switch worktree`;
    menu.innerHTML = data.list.map((w) => `
      <a class="row ${w.name === data.me ? "me" : ""}" href="${esc(w.url)}">
        <span class="s ${esc(w.status)}"></span>
        <span class="t"><b>${esc(w.name)}</b> <span style="color:#999">${esc(w.branch || w.head)}</span>
          <div class="sub">${esc(w.session?.title || w.pr?.title || w.lastCommit || "")}</div></span>
      </a>`).join("") + `<div class="foot"><a href="${esc(data.hub)}">Open the hub →</a></div>`;
  }
  pill.addEventListener("click", (e) => {
    if (e.target.classList.contains("x")) { host.remove(); return; }
    const open = menu.classList.toggle("open");
    if (open) load();
  });
  document.addEventListener("click", (e) => { if (!e.composedPath().includes(host)) menu.classList.remove("open"); });
  root.querySelector(".name").textContent = me;
  const mount = () => { document.body.appendChild(host); };
  if (document.body) mount(); else addEventListener("DOMContentLoaded", mount);
})();
