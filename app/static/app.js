const $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
const el = (tag, props = {}, ...kids) => { const n = Object.assign(document.createElement(tag), props); n.append(...kids); return n; };
const state = { scenes: [], picked: new Set(), pages: [], bg: "original", upload: null };

async function api(path, opts = {}) {
  opts.headers = { "X-Requested-With": "mockups", ...(opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json" } : {}) };
  if (opts.body && !(opts.body instanceof FormData)) opts.body = JSON.stringify(opts.body);
  const r = await fetch("/api/" + path, opts);
  if (r.status === 401 && path !== "login") { show(false); throw new Error("Please sign in."); }
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "Something went wrong.");
  return r.headers.get("content-type").includes("json") ? r.json() : r.blob();
}
function show(signedIn) { $("#login").hidden = signedIn; $("#app").hidden = !signedIn; }

$("#login").onsubmit = async e => {
  e.preventDefault();
  try { await api("login", { method: "POST", body: { password: e.target.password.value } }); e.target.reset(); start(); }
  catch (err) { $("#login .error").textContent = err.message; }
};
$("#logout").onclick = async () => { await api("logout", { method: "POST" }); show(false); };

function route() {
  const view = location.hash.slice(1) || "create";
  $$("main").forEach(m => m.hidden = m.id !== "view-" + view);
  $$("nav a").forEach(a => a.classList.toggle("on", a.hash === "#" + view));
  if (view === "gallery") loadGallery();
  if (view === "scenes" || view === "create") loadScenes();
  if (view === "magnific") loadLibrary(true);
  if (view === "connect") magnificStatus();
  if (view === "connect") api("connect").then(c => { $("#c-url").value = c.url; $("#c-token").value = c.token; $("#c-mcp").value = c.mcp; });
}
window.onhashchange = route;
$("#reveal").onclick = () => { const i = $("#c-token"); i.type = i.type === "password" ? "text" : "password"; };

/* ---------- scenes ---------- */
let poll;
async function loadScenes() {
  state.scenes = await api("scenes");
  const ready = state.scenes.filter(s => s.status === "ready");
  state.picked = new Set([...state.picked].filter(id => ready.some(s => s.id === id)));
  if (!state.picked.size && ready[0]) state.picked.add(ready[0].id);
  $("#pick").replaceChildren(...(ready.length ? ready.map(pickCard) : [el("p", { className: "muted" }, "No scenes yet. "), el("a", { href: "#scenes" }, "Upload a PSD")]));
  $("#scenes").replaceChildren(...state.scenes.map(sceneCard));
  refreshPreview();
  clearTimeout(poll);
  if (state.scenes.some(s => s.status === "importing")) poll = setTimeout(loadScenes, 3000);
}
const thumb = s => el("img", { src: `/api/scenes/${s.id}/thumb`, alt: s.name, loading: "lazy" });
function pickCard(s) {
  const b = el("button", { type: "button", className: "tile" + (state.picked.has(s.id) ? " on" : ""), title: s.name }, thumb(s), el("span", {}, s.name));
  b.onclick = () => { state.picked.has(s.id) ? state.picked.delete(s.id) : state.picked.add(s.id); b.classList.toggle("on"); state.last = s.id; refreshPreview(); };
  return b;
}
function sceneCard(s) {
  const card = el("article", { className: "card scene" });
  if (s.status !== "ready") card.append(el("strong", {}, s.name), el("p", { className: s.status === "failed" ? "error" : "muted" }, s.status === "failed" ? s.error : "Reading layers…"));
  else {
    const rows = s.screens.map((screen, i) => {
      const on = el("input", { type: "checkbox", checked: screen.enabled });
      const kind = el("select", {}, ...["desktop", "tablet", "phone"].map(k => el("option", { value: k, selected: k === screen.kind }, k)));
      const save = () => { s.screens[i] = { ...screen, enabled: on.checked, kind: kind.value }; api("scenes/" + s.id, { method: "PATCH", body: { screens: s.screens } }); };
      on.onchange = kind.onchange = save;
      return el("li", {}, el("label", { className: "inline" }, on, screen.name), kind);
    });
    card.append(thumb(s), el("strong", {}, s.name), el("ul", {}, ...rows));
    if (!s.background_swappable) card.append(el("p", { className: "muted" }, "Background cannot be separated in this PSD."));
  }
  const del = el("button", { className: "ghost danger" }, "Delete");
  del.onclick = async () => { if (confirm(`Delete scene "${s.name}"?`)) { await api("scenes/" + s.id, { method: "DELETE" }); loadScenes(); } };
  card.append(del);
  return card;
}
$("#psd").onchange = async e => {
  const files = [...e.target.files];
  for (const [n, f] of files.entries()) {
    $("#uploading").textContent = `Uploading ${n + 1} of ${files.length}: ${f.name}`;
    const body = new FormData(); body.append("file", f);
    try { await api("scenes", { method: "POST", body }); loadScenes(); } catch (err) { alert(`${f.name}: ${err.message}`); }
  }
  $("#uploading").textContent = ""; e.target.value = "";
};

/* ---------- background ---------- */
const COLORS = ["#f1ede7", "#ffffff", "#111418", "#1f3d2b", "#0f2a4a", "#e9d8c4", "#d9e4ec", "#f6c9b5"];
const GRADS = [["#f6d365", "#fda085"], ["#1f4037", "#99f2c8"], ["#0f2027", "#2c5364"], ["#e0eafc", "#cfdef3"], ["#41295a", "#2f0743"], ["#fdfbfb", "#d7d2cc"]];
$("#bg-color .swatches").append(...COLORS.map(c => { const b = el("button", { type: "button", title: c }); b.style.background = c; b.onclick = () => { $("#c1").value = c; refreshPreview(); }; return b; }));
$("#bg-gradient .swatches").append(...GRADS.map(([a, c]) => { const b = el("button", { type: "button", title: `${a} to ${c}` }); b.style.background = `linear-gradient(135deg,${a},${c})`; b.onclick = () => { $("#g1").value = a; $("#g2").value = c; refreshPreview(); }; return b; }));
$$("#bgtabs button").forEach(b => b.onclick = () => {
  state.bg = b.dataset.bg;
  $$("#bgtabs button").forEach(x => x.classList.toggle("on", x === b));
  $$(".opts").forEach(o => o.hidden = o.id !== "bg-" + state.bg);
  refreshPreview();
});
["c1", "g1", "g2", "angle", "gstyle", "blur"].forEach(id => $("#" + id).onchange = () => refreshPreview());
$("#bgfile").onchange = async e => {
  if (!e.target.files[0]) return;
  const body = new FormData(); body.append("file", e.target.files[0]);
  try { state.upload = (await api("backgrounds", { method: "POST", body })).id; refreshPreview(); } catch (err) { alert(err.message); }
};
function background() {
  if (state.bg === "color") return { type: "color", color: $("#c1").value };
  if (state.bg === "gradient") return { type: "gradient", color: $("#g1").value, color2: $("#g2").value, angle: +$("#angle").value, style: $("#gstyle").value };
  if (state.bg === "image") return state.upload ? { type: "image", upload_id: state.upload, blur: +$("#blur").value } : { type: "original" };
  return { type: state.bg };
}
let previewSeq = 0;
async function refreshPreview() {
  const id = state.picked.has(state.last) ? state.last : [...state.picked][0];
  $("#preview").hidden = !id; $("#nopreview").hidden = !!id;
  if (!id) return;
  const seq = ++previewSeq;
  $("#preview").classList.add("loading");
  try {
    const blob = await api("preview", { method: "POST", body: { scene_id: id, background: background() } });
    if (seq !== previewSeq) return;
    URL.revokeObjectURL($("#preview").src); $("#preview").src = URL.createObjectURL(blob);
  } finally { if (seq === previewSeq) $("#preview").classList.remove("loading"); }
}
$("#preview").src = "";

/* ---------- pages + generate ---------- */
function renderPages() {
  $("#pages").replaceChildren(...state.pages.map(p => {
    const box = el("input", { type: "checkbox", checked: p.on });
    box.onchange = () => p.on = box.checked;
    return el("li", {}, el("label", { className: "inline" }, box, el("span", {}, p.title), el("small", {}, new URL(p.url).pathname)));
  }));
  $("#modewrap").hidden = !state.pages.length;
}
$("#find").onsubmit = async e => {
  e.preventDefault();
  const btn = e.submitter; btn.disabled = true; btn.textContent = "Looking…"; $("#goerr").textContent = "";
  try { state.pages = (await api("discover", { method: "POST", body: { url: $("#url").value } })).map((p, i) => ({ ...p, on: i < 4 })); renderPages(); }
  catch (err) { $("#goerr").textContent = err.message; }
  btn.disabled = false; btn.textContent = "Find pages";
};
$("#go").onclick = async () => {
  $("#goerr").textContent = "";
  const pages = state.pages.filter(p => p.on).map(({ url, title }) => ({ url, title }));
  if (!pages.length) return $("#goerr").textContent = "Step 1: find pages and tick at least one.";
  if (!state.picked.size) return $("#goerr").textContent = "Step 2: pick at least one scene.";
  $("#go").disabled = true;
  try {
    let job = await api("jobs", { method: "POST", body: { pages, scene_ids: [...state.picked], background: background(), mode: $("#mode").value, name: $("#name").value, width: +$("#width").value, format: $("#format").value } });
    $("#progress").hidden = false; $("#results").replaceChildren();
    while (true) {
      job = await api("jobs/" + job.id);
      $("#ptext").textContent = `${job.progress} (${job.done}/${job.total || "?"})`;
      $("#pbar").value = job.total ? job.done / job.total : 0;
      $("#results").replaceChildren(...job.results.map(imageCard));
      if (job.status === "done" || job.status === "failed") break;
      await new Promise(r => setTimeout(r, 2000));
    }
    if (job.errors.length) $("#goerr").textContent = job.errors.join(" · ");
    if (job.status === "failed") $("#goerr").textContent = job.progress;
  } catch (err) { $("#goerr").textContent = err.message; }
  $("#go").disabled = false;
};

/* ---------- gallery ---------- */
function imageCard(i) {
  const del = el("button", { className: "ghost danger" }, "Delete");
  const card = el("figure", { className: "card" },
    el("a", { href: i.url, target: "_blank" }, el("img", { src: i.thumb, alt: i.title, loading: "lazy" })),
    el("figcaption", {}, el("strong", {}, i.title), el("small", {}, `${i.scene} · ${i.width}×${i.height} ${i.format}`)),
    el("div", { className: "row" }, el("a", { className: "button", href: i.url + "&download=1" }, "Download"), del));
  del.onclick = async () => { if (confirm("Delete this image?")) { await api("images/" + i.id, { method: "DELETE" }); card.remove(); } };
  return card;
}
async function loadGallery() {
  const list = await api("images?search=" + encodeURIComponent($("#search").value));
  $("#gallery").replaceChildren(...(list.length ? list.map(imageCard) : [el("p", { className: "muted" }, "No mockups yet.")]));
}
$("#search").oninput = () => loadGallery();

/* ---------- magnific ---------- */
async function magnificStatus() {
  const { connected } = await api("magnific");
  $("#m-state").textContent = connected ? "Connected." : "Sign in to use your Magnific mockups and generate backgrounds.";
  $("#m-connect").textContent = connected ? "Reconnect" : "Connect Magnific";
  $("#m-disconnect").hidden = !connected;
}
$("#m-connect").onclick = async () => { try { location.href = (await api("magnific/connect", { method: "POST" })).url; } catch (e) { $("#m-state").textContent = e.message; } };
$("#m-disconnect").onclick = async () => { await api("magnific/disconnect", { method: "POST" }); magnificStatus(); };
let mpage = 1;
async function loadLibrary(reset) {
  if (reset) { mpage = 1; $("#mlib").replaceChildren(); }
  $("#mstatus").textContent = "Loading…";
  try {
    const items = await api(`magnific/library?page=${mpage}&search=${encodeURIComponent($("#msearch").value)}`);
    $("#mlib").append(...items.map(i => {
      const add = el("button", { type: "button" }, "Add to gallery");
      add.onclick = async () => { add.disabled = true; add.textContent = "Adding…";
        try { await api("magnific/import", { method: "POST", body: { id: i.id } }); add.textContent = "Added"; }
        catch (e) { add.disabled = false; add.textContent = "Add to gallery"; alert(e.message); } };
      return el("figure", { className: "card" }, el("img", { src: i.thumb || "", alt: i.name, loading: "lazy", referrerPolicy: "no-referrer" }), el("small", {}, i.name), add);
    }));
    $("#mmore").hidden = items.length < 24;
    $("#mstatus").textContent = "Make mockups in Magnific, then add them to your gallery here.";
  } catch (e) { $("#mstatus").textContent = e.message; $("#mmore").hidden = true; }
}
$("#mfind").onsubmit = e => { e.preventDefault(); loadLibrary(true); };
$("#mmore").onclick = () => { mpage++; loadLibrary(false); };
$("#genbg").onsubmit = async e => {
  e.preventDefault();
  const btn = e.submitter; btn.disabled = true; btn.textContent = "Generating…"; $("#goerr").textContent = "";
  try { state.upload = (await api("magnific/background", { method: "POST", body: { prompt: $("#bgprompt").value } })).id; refreshPreview(); }
  catch (err) { $("#goerr").textContent = err.message; }
  btn.disabled = false; btn.textContent = "Generate with Magnific";
};

function start() { api("connect").then(() => { show(true); route(); }).catch(() => show(false)); }
start();
