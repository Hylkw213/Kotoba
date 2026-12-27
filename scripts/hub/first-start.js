// On first-start.<name>.localhost only (first-start.mjs), before the app's own
// scripts: the desktop app's side of a first start (`window.kotobaDesktop`:
// setup and the folder picker), and a bar to start over or make setup fail.
// In a shadow root, like bar.js.
(() => {
  const name = location.hostname.split(".")[1];
  const at = (p) => `/__hub/first-start/${p}`;
  const post = async (p) => {
    const r = await fetch(at(p), { method: "POST" });
    if (!r.ok) throw new Error((await r.json()).error);
  };
  const listeners = new Set();
  let inSetup = null; // null: not heard yet
  let last = null;

  const stream = new EventSource(at("events"));
  const first = new Promise((resolve) => {
    stream.onmessage = (e) => {
      const { setup, status } = JSON.parse(e.data);
      last = status;
      // Setup is done: the desktop app reloads the page now.
      if (!setup && inSetup) { stream.close(); location.reload(); return; }
      if (!setup) stream.close();
      inSetup = setup;
      resolve();
      if (setup) for (const cb of listeners) cb(status);
      showSetup();
    };
  });

  window.kotobaDesktop = {
    pickFolder,
    setup: {
      get: () => first.then(() => last),
      onStatus: (cb) => { listeners.add(cb); return () => listeners.delete(cb); },
      action: (id, payload) => {
        if (id === "copy") void navigator.clipboard.writeText(payload);
        else if (id === "retry") void post("reopen");
        else if (id === "quit") closed.showModal();
      },
    },
  };

  const host = document.createElement("div");
  const root = host.attachShadow({ mode: "open" });
  root.innerHTML = `<link rel="stylesheet" href="/__hub/hub.css"><style>
    .bar{position:fixed;left:10px;bottom:calc(10px + var(--library-player-h, 0px));z-index:2147483647;display:flex;align-items:center;gap:6px;
      padding:6px 8px 6px 12px;background:var(--panel);color:var(--text);border:1px solid var(--line-strong);border-radius:var(--r);box-shadow:0 2px 10px #0006}
    .bar,dialog{font:13.5px/1.5 system-ui,sans-serif}
    .setup{display:flex;gap:6px}
    select{font:inherit;font-size:12px;padding:4px 6px;border-radius:var(--r);border:1px solid var(--line-strong);background:var(--raise);color:var(--text)}
    form{padding:18px 20px;width:26rem;max-width:90vw;display:grid;gap:8px}
    h2{font-size:15px;margin:0} p{margin:0 0 6px;color:var(--dim)}
    form button{justify-content:space-between;padding:11px 12px}
    form .muted{color:var(--dim);font-size:12px}
    form .end{justify-content:center}
    .folders{display:grid;gap:8px}
  </style>
  <div class="bar" role="group" aria-label="Worktree hub: first start"><b>First start</b>
    <button class="small" data-do="over" title="As a new user again: nothing installed, no library, no settings">Start over</button>
    <button class="small" data-do="update" title="As someone with books, whose update needs new packages">As an update</button>
    <span class="setup" hidden>
      <button class="small" data-do="reopen" title="Close Kotoba halfway and open it again">Close and reopen</button>
      <button class="small" data-do="skip">Finish setup now</button>
      <select aria-label="Make setup fail"><option value="">Make setup fail…</option><option value="network">No internet</option><option value="disk">The disk is full</option><option value="permission">No permission to write</option><option value="other">Something else</option></select>
    </span>
    <a class="back"></a>
  </div>
  <dialog class="picker" aria-labelledby="pt"><form method="dialog"><h2 id="pt">Choose a folder</h2><p>In the app, your system's own folder picker opens here.</p><div class="folders"></div><button class="end" value="">Cancel</button></form></dialog>
  <dialog class="closed" aria-labelledby="ct"><form method="dialog"><h2 id="ct">Kotoba has closed</h2><p>In the app, the window is gone now.</p><button class="primary end">Open Kotoba again</button></form></dialog>`;
  const $ = (s) => root.querySelector(s);
  const closed = $(".closed"), picker = $(".picker");
  const back = $(".back");
  back.textContent = `Back to ${name}`;
  back.title = "This worktree's own app, with its library";
  back.href = `//${name}.localhost:${location.port}/`;

  // The app's own shortcuts and dialogs behind don't get these keys.
  host.addEventListener("keydown", (e) => e.stopPropagation());
  closed.addEventListener("close", async () => { await post("reopen"); location.reload(); });

  async function pickFolder() {
    const list = await (await fetch(at("folders"))).json();
    $(".folders").replaceChildren(...list.map((f) => {
      const b = document.createElement("button");
      b.value = f.path;
      b.title = f.path;
      const note = document.createElement("span");
      note.className = "muted";
      note.textContent = f.note;
      b.append(f.label, note);
      return b;
    }));
    picker.returnValue = "";
    picker.showModal();
    return new Promise((resolve) => picker.addEventListener("close", () => resolve(picker.returnValue || null), { once: true }));
  }

  function showSetup() {
    const running = inSetup && last?.phase === "progress";
    $(".setup").hidden = !running;
  }
  const oops = (e) => console.warn("[hub]", e.message); // setup had just ended
  root.addEventListener("click", (e) => {
    const what = e.target.closest("[data-do]")?.dataset.do;
    if (what === "over") location.href = "/__hub/first-start";
    else if (what === "update") location.href = "/__hub/first-start?update";
    else if (what === "skip") post("skip").catch(oops);
    else if (what === "reopen") post("reopen").then(() => location.reload(), oops);
  });
  $("select").addEventListener("change", (e) => {
    if (e.target.value) post(`fail/${e.target.value}`).catch(oops);
    e.target.value = "";
  });

  const mount = () => document.body.appendChild(host);
  if (document.body) mount(); else addEventListener("DOMContentLoaded", mount);
})();
