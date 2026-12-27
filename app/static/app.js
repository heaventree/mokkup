const $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
const el = (tag, props = {}, ...kids) => { const n = Object.assign(document.createElement(tag), props); n.append(...kids); return n; };
const icon = name => { const s = document.createElementNS("http://www.w3.org/2000/svg", "svg"), u = document.createElementNS(s.namespaceURI, "use"); s.setAttribute("class", "i"); s.setAttribute("aria-hidden", "true"); u.setAttribute("href", "#i-" + name); s.append(u); return s; };
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const MAX_PAGES = 12, SHORT_LIST = 7;
const state = { scenes: [], picked: new Set(), pages: [], bg: "original", upload: null, job: null, view: null, busy: false };

async function api(path, opts = {}) {
  opts.headers = { "X-Requested-With": "mockups", ...(opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json" } : {}) };
  if (opts.body && !(opts.body instanceof FormData)) opts.body = JSON.stringify(opts.body);
  const r = await fetch("/api/" + path, opts);
  if (r.status === 401 && path !== "login") { show(false); throw new Error("Please sign in."); }
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "Something went wrong.");
  return r.headers.get("content-type").includes("json") ? r.json() : r.blob();
}
function show(signedIn) { $("#login").hidden = signedIn; $("#app").hidden = !signedIn; }
const store = { get: k => { try { return localStorage.getItem(k); } catch { return null; } }, set: (k, v) => { try { localStorage.setItem(k, v); } catch { /* private window */ } } };

const THEMES = ["auto", "light", "dark"];
function setTheme(t) {
  store.set("theme", t); document.documentElement.dataset.theme = t;
  const b = $("#theme"), text = `Theme: ${t === "auto" ? "same as device" : t}`; b.replaceChildren(icon(t)); b.title = text; b.setAttribute("aria-label", text);
}
const theme = () => THEMES.includes(store.get("theme")) ? store.get("theme") : "auto";
$("#theme").onclick = () => setTheme(THEMES[(THEMES.indexOf(theme()) + 1) % 3]);
setTheme(theme());

let toastTimer;
function toast(text) { const t = $("#toast"); t.textContent = text; t.hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => t.hidden = true, 4000); }
async function copy(text, done) { try { await navigator.clipboard.writeText(text); toast(done); } catch { toast("Your browser blocked copying."); } }
/* first press asks, second press within three seconds deletes */
function deleteButton(label, action, iconOnly) {
  const face = () => iconOnly ? [icon("trash")] : [label];
  const b = el("button", { type: "button", className: iconOnly ? "icon" : "quiet", title: label }, ...face());
  b.setAttribute("aria-label", label);
  let timer;
  const calm = () => { clearTimeout(timer); b.classList.remove("armed"); b.replaceChildren(...face()); b.setAttribute("aria-label", label); };
  b.onclick = async () => {
    if (!b.classList.contains("armed")) { b.classList.add("armed"); b.textContent = "Confirm delete"; b.setAttribute("aria-label", "Confirm delete"); timer = setTimeout(calm, 3000); return; }
    clearTimeout(timer); b.disabled = true;
    try { await action(); } catch (e) { toast(e.message); }
    b.disabled = false; calm();
  };
  return b;
}
function empty(title, text, link) { return el("div", { className: "empty" }, el("h2", {}, title), el("p", {}, text), ...(link ? [link] : [])); }

$("#login").onsubmit = async e => {
  e.preventDefault(); $("#login .error").textContent = "";
  try { await api("login", { method: "POST", body: { password: e.target.password.value } }); e.target.reset(); start(); }
  catch (err) { $("#login .error").textContent = err.message; }
};
$("#logout").onclick = async () => { await api("logout", { method: "POST" }); show(false); };

function route() {
  const hash = location.hash.slice(1), view = $("#view-" + CSS.escape(hash)) ? hash : "create";
  $$("main").forEach(m => m.hidden = m.id !== "view-" + view);
  $$("nav a").forEach(a => { const on = a.hash === "#" + view; a.classList.toggle("on", on); on ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"); });
  const fail = e => toast(e.message);
  if (view === "gallery") loadGallery().catch(fail);
  if (view === "scenes" || view === "create") loadScenes().catch(fail);
  if (view === "magnific") loadLibrary(true);
  if (view === "connect") { magnificStatus().catch(fail); api("connect").then(c => { $("#c-url").value = c.url; $("#c-token").value = c.token; $("#c-mcp").value = c.mcp; }).catch(fail); }
}
window.onhashchange = route;
$("#reveal").onclick = e => { const i = $("#c-token"), hidden = i.type === "password"; i.type = hidden ? "text" : "password"; e.target.textContent = hidden ? "Hide" : "Show"; };
$$("[data-copy]").forEach(b => b.onclick = () => copy($("#" + b.dataset.copy).value, "Copied."));

/* ---------- scenes ---------- */
let poll;
const sceneName = s => s.name.replace(/^\d{5,}[_-]+/, "").replace(/[_-]+/g, " ").trim() || s.name;
const devices = s => { const d = s.screens.filter(x => x.enabled).map(x => x.kind).join(" + "); return d ? d[0].toUpperCase() + d.slice(1) : "No screens on"; };
async function loadScenes() {
  state.scenes = await api("scenes");
  const ready = state.scenes.filter(s => s.status === "ready");
  state.picked = new Set([...state.picked].filter(id => ready.some(s => s.id === id)));
  if (!state.picked.size && ready[0]) state.picked.add(ready[0].id);
  $("#pick").replaceChildren(...(ready.length ? ready.map(pickCard) : [el("p", { className: "muted" }, "No scenes yet."), el("a", { className: "button", href: "#scenes" }, "Upload a PSD")]));
  if (!$("#scenes").contains(document.activeElement)) $("#scenes").replaceChildren(...(state.scenes.length ? state.scenes.map(sceneCard) : [empty("No scenes yet", "Upload a Photoshop mockup and its screens will be found for you.")]));
  summarise(); if (state.job) renderJob();
  if (!state.view || state.view === "scene") showScene();
  clearTimeout(poll);
  if (state.scenes.some(s => s.status === "importing")) poll = setTimeout(() => loadScenes().catch(() => {}), 3000);
}
const thumb = s => el("img", { src: `/api/scenes/${s.id}/thumb`, alt: "", loading: "lazy" });
function pickCard(s) {
  const b = el("button", { type: "button", className: "pick" + (state.picked.has(s.id) ? " on" : ""), title: s.name },
    el("span", { className: "pic" }, thumb(s)), el("span", {}, el("strong", {}, sceneName(s)), el("small", {}, devices(s))));
  b.setAttribute("aria-pressed", state.picked.has(s.id));
  b.onclick = () => {
    state.picked.has(s.id) ? state.picked.delete(s.id) : state.picked.add(s.id);
    b.classList.toggle("on"); b.setAttribute("aria-pressed", state.picked.has(s.id));
    state.last = s.id; summarise(); showScene();
  };
  return b;
}
function sceneCard(s) {
  const remove = deleteButton("Delete scene", async () => { await api("scenes/" + s.id, { method: "DELETE" }); document.activeElement.blur(); await loadScenes(); });
  if (s.status !== "ready") {
    const failed = s.status === "failed";
    return el("article", { className: "scene" + (failed ? "" : " busy") }, ...(failed ? [] : [el("div", { className: "pic" })]), el("strong", {}, sceneName(s)),
      el("p", { className: failed ? "error" : "muted" }, failed ? s.error : "Reading layers. This can take a minute."), ...(failed ? [] : [el("progress")]), el("div", { className: "sceneacts" }, remove));
  }
  const patch = body => api("scenes/" + s.id, { method: "PATCH", body }).catch(e => toast(e.message));
  const name = el("input", { className: "name", value: s.name, maxLength: 80 }); name.setAttribute("aria-label", "Scene name");
  name.onchange = async () => { if (!name.value.trim()) return name.value = s.name; s.name = name.value.trim(); if (await patch({ name: s.name })) toast("Scene renamed."); };
  name.onkeydown = e => { if (e.key === "Enter") name.blur(); };
  const rows = s.screens.map((screen, i) => {
    const on = el("input", { type: "checkbox", checked: screen.enabled });
    const kind = el("select", {}, ...["desktop", "tablet", "phone"].map(k => el("option", { value: k, selected: k === screen.kind }, k[0].toUpperCase() + k.slice(1))));
    kind.setAttribute("aria-label", `Device for screen ${i + 1}`);
    on.onchange = kind.onchange = () => { s.screens[i] = { ...s.screens[i], enabled: on.checked, kind: kind.value }; patch({ screens: s.screens }); };
    return el("li", {}, el("label", { className: "inline", title: screen.name }, on, el("span", {}, `Screen ${i + 1}`), el("small", {}, screen.size.join(" × "))), kind);
  });
  const card = el("article", { className: "scene" }, el("div", { className: "pic" }, thumb(s)), name, el("ul", {}, ...rows));
  if (s.demo_background) card.append(el("small", {}, "Demo checkerboard removed. The original background is now white."));
  if (!s.background_swappable) card.append(el("small", {}, "This PSD has a fixed background."));
  const acts = el("div", { className: "sceneacts" });
  if (s.has_source) {
    const again = el("button", { type: "button", className: "quiet" }, "Read PSD again");
    again.onclick = async () => { again.disabled = true; try { await api(`scenes/${s.id}/reread`, { method: "POST" }); again.blur(); await loadScenes(); } catch (e) { again.disabled = false; toast(e.message); } };
    acts.append(again);
  }
  acts.append(remove); card.append(acts);
  return card;
}
/* XHR because fetch cannot report upload progress, and PSDs are large */
const uploadScene = (file, onprogress) => new Promise((done, fail) => {
  const x = new XMLHttpRequest(), body = new FormData(); body.append("file", file);
  x.open("POST", "/api/scenes"); x.setRequestHeader("X-Requested-With", "mockups");
  x.upload.onprogress = e => e.lengthComputable && onprogress(e.loaded / e.total);
  x.onload = () => { if (x.status < 300) return done(); let m; try { m = JSON.parse(x.responseText).detail; } catch { /* not json */ } fail(new Error(m || "Upload failed.")); };
  x.onerror = () => fail(new Error("Upload failed. Check your connection."));
  x.send(body);
});
async function uploadScenes(files) {
  const box = $("#uploading"), errors = [];
  box.hidden = false;
  for (const [n, f] of files.entries()) {
    $("#uploading p").textContent = `Uploading ${n + 1} of ${files.length}: ${f.name}`; $("#uploading progress").value = 0;
    try { await uploadScene(f, v => $("#uploading progress").value = v); await loadScenes(); } catch (err) { errors.push(`${f.name}: ${err.message}`); }
  }
  box.hidden = true;
  if (errors.length) toast(errors.join(" "));
}
$("#psd").onchange = async e => { const files = [...e.target.files]; e.target.value = ""; if (files.length) uploadScenes(files); };
const zone = $("#view-scenes"), hasFiles = e => !zone.hidden && e.dataTransfer?.types.includes("Files");
document.addEventListener("dragover", e => { if (hasFiles(e)) { e.preventDefault(); zone.classList.add("drop"); } });
document.addEventListener("dragleave", e => { if (!e.relatedTarget) zone.classList.remove("drop"); });
document.addEventListener("drop", e => { if (!hasFiles(e)) return; e.preventDefault(); zone.classList.remove("drop"); const f = [...e.dataTransfer.files].filter(x => /\.ps[db]$/i.test(x.name)); f.length ? uploadScenes(f) : toast("Only .psd and .psb files work here."); });

/* ---------- background ---------- */
const COLORS = ["#f1ede7", "#ffffff", "#111418", "#1f3d2b", "#0f2a4a", "#e9d8c4", "#d9e4ec", "#f6c9b5"];
const GRADS = [["#f6d365", "#fda085"], ["#1f4037", "#99f2c8"], ["#0f2027", "#2c5364"], ["#e0eafc", "#cfdef3"], ["#41295a", "#2f0743"], ["#fdfbfb", "#d7d2cc"]];
function swatch(box, title, paint, on, pick) {
  const b = el("button", { type: "button", title, className: on ? "on" : "" }); b.setAttribute("aria-label", title); b.style.background = paint;
  b.onclick = () => { pick(); [...box.children].forEach(x => x.classList.toggle("on", x === b)); backgroundChanged(); };
  box.append(b);
}
COLORS.forEach((c, i) => swatch($("#bg-color .swatches"), c, c, !i, () => $("#c1").value = c));
GRADS.forEach(([a, c], i) => swatch($("#bg-gradient .swatches"), `${a} to ${c}`, `linear-gradient(135deg,${a},${c})`, i === 1, () => { $("#g1").value = a; $("#g2").value = c; }));
function backgroundChanged() {
  $(".b-color").style.background = $("#c1").value;
  $(".b-gradient").style.background = `linear-gradient(135deg,${$("#g1").value},${$("#g2").value})`;
  showScene();
}
$$("#bgtabs input").forEach(b => b.onchange = () => { state.bg = b.value; $$(".opts").forEach(o => o.hidden = o.id !== "bg-" + state.bg); showScene(); });
["c1", "g1", "g2", "angle", "gstyle", "blur"].forEach(id => $("#" + id).onchange = () => {
  if (id === "c1") $$("#bg-color .swatches button").forEach(x => x.classList.remove("on"));
  if (id === "g1" || id === "g2") $$("#bg-gradient .swatches button").forEach(x => x.classList.remove("on"));
  backgroundChanged();
});
$("#angle").oninput = e => e.target.nextElementSibling.value = e.target.value + "°";
$("#blur").oninput = e => e.target.nextElementSibling.value = e.target.value;
$("#bgfile").onchange = async e => {
  const file = e.target.files[0]; if (!file) return;
  const body = new FormData(); body.append("file", file); $("#bgerr").textContent = ""; $("#bgname").textContent = "Uploading…";
  try { state.upload = (await api("backgrounds", { method: "POST", body })).id; $("#bgname").textContent = "Replace image"; showScene(); }
  catch (err) { $("#bgname").textContent = "Upload an image"; $("#bgerr").textContent = err.message; }
  e.target.value = "";
};
$("#genbg").onsubmit = async e => {
  e.preventDefault();
  const btn = e.submitter || e.target.querySelector("button"); btn.disabled = true; btn.textContent = "Generating…"; $("#bgerr").textContent = "";
  try { state.upload = (await api("magnific/background", { method: "POST", body: { prompt: $("#bgprompt").value } })).id; showScene(); }
  catch (err) { $("#bgerr").textContent = err.message; }
  btn.disabled = false; btn.textContent = "Generate";
};
function background() {
  if (state.bg === "color") return { type: "color", color: $("#c1").value };
  if (state.bg === "gradient") return { type: "gradient", color: $("#g1").value, color2: $("#g2").value, angle: +$("#angle").value, style: $("#gstyle").value };
  if (state.bg === "image") return state.upload ? { type: "image", upload_id: state.upload, blur: +$("#blur").value } : { type: "original" };
  return { type: state.bg };
}

/* ---------- stage: shows either the scene or one finished mockup ---------- */
let previewSeq = 0;
function setStage(title, meta, acts = []) { $("#stitle").replaceChildren(typeof title === "string" ? el("strong", {}, title) : title); $("#smeta").textContent = meta; $("#sacts").replaceChildren(...acts); }
function swapImage(src) {
  const img = $("#preview");
  if (img.src.startsWith("blob:") && img.src !== src) URL.revokeObjectURL(img.src);
  img.src = src; img.hidden = false;
}
async function showScene() {
  state.view = "scene"; markStrip();
  const id = state.picked.has(state.last) ? state.last : [...state.picked][0], scene = state.scenes.find(s => s.id === id), img = $("#preview");
  $("#nopreview").hidden = !!scene; $("#bgnote").hidden = !scene || scene.background_swappable !== false;
  const seq = ++previewSeq;
  if (!scene) { img.hidden = true; return setStage("", ""); }
  setStage(sceneName(scene), "Sample artwork. Your pages replace it when you generate.");
  img.classList.add("loading"); img.alt = `Scene preview: ${sceneName(scene)}`;
  try {
    const blob = await api("preview", { method: "POST", body: { scene_id: id, background: background() } });
    if (seq !== previewSeq) return;
    img.classList.toggle("checker", state.bg === "transparent"); swapImage(URL.createObjectURL(blob));
  } catch (e) { if (seq === previewSeq) toast(e.message); }
  finally { if (seq === previewSeq) img.classList.remove("loading"); }
}
function showResult(i) {
  const seq = ++previewSeq, img = $("#preview");
  state.view = i.id; markStrip(); $("#nopreview").hidden = true;
  setStage(titleInput(i, () => { $("#smeta").textContent = meta(i); renderJob(); }), meta(i), actions(i, async () => { state.job.results = state.job.results.filter(x => x.id !== i.id); renderJob(); const next = state.job.results[0]; next ? showResult(next) : showScene(); }));
  img.alt = i.title; img.classList.toggle("checker", !!i.transparent); img.classList.remove("loading"); swapImage(i.thumb);
  const full = new Image(); full.onload = () => { if (seq === previewSeq) swapImage(i.url); }; full.src = i.url;
}
const meta = i => `${i.filename}, ${i.width} × ${i.height}`;
const titleParts = i => i.title.split(/ [–-] /);
function titleInput(i, renamed) {
  const input = el("input", { className: "name", value: i.title, maxLength: 120, title: "Rename" }); input.setAttribute("aria-label", "Mockup name");
  input.onkeydown = e => { if (e.key === "Enter") input.blur(); };
  input.onchange = async () => {
    if (!input.value.trim()) return input.value = i.title;
    try { Object.assign(i, await api("images/" + i.id, { method: "PATCH", body: { title: input.value } })); input.value = i.title; await renamed(); toast("Mockup renamed."); }
    catch (e) { input.value = i.title; toast(e.message); }
  };
  return input;
}
function actions(i, removed) {
  const share = el("button", { type: "button", title: "Copy a link that works for 7 days" }, icon("link"), el("span", { className: "label" }, "Copy link"));
  share.onclick = () => copy(i.url, "Link copied. It works for 7 days."); share.setAttribute("aria-label", "Copy link");
  const open = el("a", { className: "button", href: i.url, target: "_blank", rel: "noopener", title: "Open full size" }, icon("open"), el("span", { className: "label" }, "Full size")); open.setAttribute("aria-label", "Open full size");
  return [deleteButton("Delete mockup", async () => { await api("images/" + i.id, { method: "DELETE" }); await removed(); }, true), open, share,
    el("a", { className: "button primary", href: i.url + "&download=1" }, icon("download"), "Download")];
}
async function downloadAll(list) {
  for (const i of list) { const a = el("a", { href: i.url + "&download=1", download: i.filename }); document.body.append(a); a.click(); a.remove(); await new Promise(r => setTimeout(r, 700)); }
}

/* ---------- pages ---------- */
function renderPages() {
  const shown = state.expanded ? state.pages : state.pages.slice(0, SHORT_LIST), hidden = state.pages.length - shown.length;
  $("#pages").replaceChildren(...shown.map(p => {
    const box = el("input", { type: "checkbox", checked: p.on });
    box.onchange = () => { if (box.checked && chosen().length >= MAX_PAGES) { box.checked = false; return toast(`${MAX_PAGES} pages at a time is the limit.`); } p.on = box.checked; summarise(); };
    return el("li", {}, el("label", { title: p.url }, box, el("span", {}, p.title), el("small", {}, new URL(p.url).pathname)));
  }));
  $("#pagewrap").hidden = !state.pages.length;
  $("#more").hidden = state.pages.length <= SHORT_LIST;
  $("#more").textContent = hidden ? `Show ${hidden} more` : "Show fewer";
  summarise();
}
const chosen = () => state.pages.filter(p => p.on);
const mode = () => $("#mode input:checked").value;
function summarise() {
  const pages = chosen().length, scenes = state.picked.size, all = Math.min(state.pages.length, MAX_PAGES), out = $("#summary"), go = $("#go");
  $("#pagecount").textContent = `${pages} of ${state.pages.length} selected`;
  $("#all").textContent = pages >= all ? "Clear" : state.pages.length > MAX_PAGES ? `Select first ${MAX_PAGES}` : "Select all";
  const total = pages && scenes ? (mode() === "mix" ? scenes : pages * scenes) : 0;
  if (!state.pages.length) out.textContent = "Enter a website to find its pages.";
  else if (!pages) out.textContent = "Tick at least one page.";
  else if (!scenes) out.textContent = "Pick at least one scene.";
  else out.replaceChildren(el("b", {}, plural(pages, "page")), " on ", el("b", {}, plural(scenes, "scene")));
  const site = state.pages[0] ? new URL(state.pages[0].url).hostname.replace(/^www\./, "") : "site";
  const file = `${$("#name").value || site} ${mode() === "mix" ? "" : chosen()[0]?.title || "Home"}`.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  $("#namehint").textContent = `Files are named like ${file}.${$("#format").value}`;
  go.disabled = state.busy || !total;
  go.textContent = state.busy ? "Generating…" : total ? `Generate ${plural(total, "mockup")}` : "Generate mockups";
}
$("#all").onclick = () => { const clear = $("#all").textContent === "Clear"; state.pages.forEach((p, i) => p.on = !clear && i < MAX_PAGES); if (!clear) state.expanded = true; renderPages(); };
$("#more").onclick = () => { state.expanded = !state.expanded; renderPages(); };
$("#mode").onchange = $("#name").oninput = $("#format").onchange = summarise;
$("#find").onsubmit = async e => {
  e.preventDefault();
  const btn = e.submitter || e.target.querySelector("button"); btn.disabled = true; btn.textContent = "Looking…"; $("#finderr").textContent = ""; $("#finding").hidden = false;
  try { state.pages = (await api("discover", { method: "POST", body: { url: $("#url").value } })).map((p, i) => ({ ...p, on: i < 4 })); state.expanded = false; renderPages(); store.set("site", $("#url").value); if (!state.pages.length) $("#finderr").textContent = "No pages found at that address."; }
  catch (err) { $("#finderr").textContent = err.message; }
  btn.disabled = false; btn.textContent = "Find pages"; $("#finding").hidden = true;
};

/* ---------- generate ---------- */
function markStrip() { $$("#strip .shot").forEach(b => b.classList.toggle("on", b.dataset.id === state.view)); }
function renderJob() {
  const job = state.job, running = job.status === "queued" || job.status === "running", made = job.results.length;
  $("#job").hidden = !running && !made;
  $("#ptext").textContent = running ? `${job.progress}${job.total ? `, ${job.done} of ${job.total} done` : ""}` : plural(made, "mockup") + " ready";
  $("#pbar").hidden = !running; if (job.steps) $("#pbar").value = job.step / job.steps; else $("#pbar").removeAttribute("value");
  $("#dlall").hidden = running || made < 2;
  const label = i => titleParts(i).slice(1).join(", ") || i.title;
  const scene = state.scenes.find(s => state.picked.has(s.id));
  const tiles = job.results.map(i => { const b = el("button", { type: "button", className: "shot", title: i.title }, el("img", { src: i.thumb, alt: "" }), el("span", {}, label(i))); b.dataset.id = i.id; b.onclick = () => showResult(i); return b; });
  if (scene) { const b = el("button", { type: "button", className: "shot" }, thumb(scene), el("span", {}, "Scene")); b.dataset.id = "scene"; b.onclick = showScene; tiles.unshift(b); }
  if (running) for (let n = job.done; n < job.total; n++) tiles.push(el("div", { className: "shot" }, el("i"), el("span", {}, "Waiting")));
  const left = $("#strip").scrollLeft; $("#strip").replaceChildren(...tiles); $("#strip").scrollLeft = left; markStrip();
}
let run = 0;   // "Start over" stops watching the current job
async function follow(id, live) {
  const mine = ++run;
  state.busy = live; summarise();
  try {
    let seen = 0;
    while (true) {
      const job = await api("jobs/" + id);
      if (mine !== run) return;
      state.job = job;
      const running = state.job.status === "queued" || state.job.status === "running", n = state.job.results.length;
      if (running) { state.busy = true; summarise(); }
      if (n !== seen || !running || live) renderJob();
      if (n && !seen) showResult(state.job.results[0]);
      seen = n;
      if (!running) break;
      await new Promise(r => setTimeout(r, 2000));
    }
    if (live || state.busy) $("#goerr").textContent = state.job.status === "failed" ? state.job.progress : state.job.errors.join(" ");
  } finally { if (mine === run) { state.busy = false; summarise(); } }
}
$("#go").onclick = async () => {
  $("#goerr").textContent = ""; state.busy = true; summarise();
  try {
    const pages = chosen().map(({ url, title }) => ({ url, title }));
    const job = await api("jobs", { method: "POST", body: { pages, scene_ids: [...state.picked], background: background(), mode: mode(), name: $("#name").value, width: +$("#width").value, format: $("#format").value } });
    store.set("job", job.id);
    if (matchMedia("(max-width:800px)").matches) scrollTo({ top: 0 });
    await follow(job.id, true);
  } catch (err) { $("#goerr").textContent = err.message; state.busy = false; summarise(); }
};
$("#reset").onclick = () => {
  run++; store.set("job", ""); store.set("site", "");
  Object.assign(state, { pages: [], upload: null, last: null, picked: new Set(), job: null, view: null, busy: false, expanded: false });
  ["url", "name", "bgprompt"].forEach(id => $("#" + id).value = ""); ["goerr", "finderr", "bgerr"].forEach(id => $("#" + id).textContent = "");
  $("#bgname").textContent = "Upload an image"; $("#job").hidden = true;
  const original = $('#bgtabs [value="original"]'); original.checked = true; state.bg = "original"; $$(".opts").forEach(o => o.hidden = true);
  renderPages(); loadScenes().catch(e => toast(e.message)); $(".settings").scrollTop = 0; $("#url").focus();
};
$("#dlall").onclick = () => downloadAll(state.job.results);

/* ---------- gallery ---------- */
let shown = [], at = 0;
function imageCard(i) {
  const pic = el("button", { type: "button", className: "pic" + (i.transparent ? " checker" : "") }, el("img", { src: i.thumb, alt: i.title, loading: "lazy" }));
  pic.onclick = () => openViewer(shown.indexOf(i));
  const dl = el("a", { className: "button icon quiet", href: i.url + "&download=1", title: "Download" }, icon("download")); dl.setAttribute("aria-label", `Download ${i.title}`);
  return el("figure", {}, pic, el("figcaption", { className: "cap" }, el("div", {}, el("strong", {}, i.title), el("small", {}, meta(i))), dl));
}
const day = t => new Date(t * 1000).toLocaleDateString("en-IE", { day: "numeric", month: "short", year: "numeric" });
let gallerySeq = 0;
async function loadGallery() {
  const seq = ++gallerySeq, q = $("#search").value.trim(), list = await api("images?search=" + encodeURIComponent(q));
  if (seq !== gallerySeq) return;
  shown = list;
  const batches = [];
  for (const i of list) { const key = i.job_id || day(i.created) + i.scene, last = batches.at(-1); last?.key === key ? last.items.push(i) : batches.push({ key, items: [i] }); }
  $("#gallery").replaceChildren(...(list.length ? batches.map(({ items }) => {
    const i = items[0], head = el("div", { className: "batchhead" }, el("h2", {}, i.site ? titleParts(i)[0] : "Added from Magnific"), el("small", {}, `${day(i.created)}, ${plural(items.length, "image")}`));
    if (items.length > 1) { const all = el("button", { type: "button" }, icon("download"), "Download all"); all.onclick = () => downloadAll(items); head.append(all); }
    return el("section", { className: "batch" }, head, el("div", { className: "cards" }, ...items.map(imageCard)));
  }) : [q ? empty("No matches", `Nothing in the gallery matches “${q}”.`) : empty("No mockups yet", "Everything you generate is kept here.", el("a", { className: "button primary", href: "#create" }, "Create a mockup"))]));
}
let searchTimer;
$("#search").oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => loadGallery().catch(e => toast(e.message)), 200); };
function openViewer(n) {
  at = n; const i = shown[n], img = $("#vimg"), v = $("#viewer");
  $("#vtitle").replaceChildren(titleInput(i, async () => { $("#vmeta").textContent = meta(i); await loadGallery(); })); $("#vmeta").textContent = meta(i);
  const close = el("button", { type: "button", className: "icon quiet", title: "Close" }, icon("close")); close.setAttribute("aria-label", "Close"); close.onclick = () => v.close();
  $("#vacts").replaceChildren(...actions(i, async () => { await loadGallery(); shown.length ? openViewer(Math.min(at, shown.length - 1)) : v.close(); }), close);
  img.className = i.transparent ? "checker" : ""; img.alt = i.title; img.src = i.thumb;
  const full = new Image(); full.onload = () => { if (shown[at] === i) img.src = i.url; }; full.src = i.url;
  $("#vprev").disabled = !n; $("#vnext").disabled = n === shown.length - 1;
  if (!v.open) v.showModal();
  if (![$("#vprev"), $("#vnext")].some(b => b === document.activeElement && !b.disabled)) v.focus();
}
$("#vprev").onclick = () => at > 0 && openViewer(at - 1);
$("#vnext").onclick = () => at < shown.length - 1 && openViewer(at + 1);
$("#viewer").onkeydown = e => { if (e.target.matches("input")) return; if (e.key === "ArrowLeft") $("#vprev").click(); if (e.key === "ArrowRight") $("#vnext").click(); };

/* ---------- magnific ---------- */
async function magnificStatus() {
  const { connected } = await api("magnific");
  $("#m-state").textContent = connected ? "Connected. Your Magnific mockups and backgrounds are available." : "Sign in to use your Magnific mockups and generate backgrounds.";
  $("#m-connect").textContent = connected ? "Reconnect" : "Connect Magnific";
  $("#m-connect").classList.toggle("primary", !connected);
  $("#m-disconnect").hidden = !connected;
}
$("#m-connect").onclick = async () => { try { location.href = (await api("magnific/connect", { method: "POST" })).url; } catch (e) { $("#m-state").textContent = e.message; } };
$("#m-disconnect").onclick = async () => { try { await api("magnific/disconnect", { method: "POST" }); await magnificStatus(); } catch (e) { toast(e.message); } };
let mpage = 1, mseq = 0;
async function loadLibrary(reset) {
  const seq = ++mseq;
  if (reset) { mpage = 1; $("#mlib").replaceChildren(); }
  $("#mstatus").textContent = "Loading…"; $("#mmore").disabled = true;
  try {
    const { connected } = await api("magnific");
    if (seq !== mseq) return;
    $("#mfind").hidden = !connected;
    $("#mscope").hidden = !connected;
    if (!connected) { $("#mstatus").textContent = ""; $("#mmore").hidden = true; $("#mlib").replaceChildren(empty("Magnific is not connected", "Connect it to bring your Magnific mockups into the gallery.", el("a", { className: "button primary", href: "#connect" }, "Go to Connect"))); return; }
    const items = await api(`magnific/library?scope=${$("#mscope").value}&page=${mpage}&search=${encodeURIComponent($("#msearch").value)}`);
    if (seq !== mseq) return;
    $("#mlib").append(...items.map(i => {
      const add = el("button", { type: "button" }, "Add");
      add.setAttribute("aria-label", `Add ${i.name} to gallery`);
      add.onclick = async () => { add.disabled = true; add.textContent = "Adding…";
        try { await api("magnific/import", { method: "POST", body: { id: i.id } }); add.textContent = "Added"; toast("Added to your gallery."); }
        catch (e) { add.disabled = false; add.textContent = "Add"; toast(e.message); } };
      const acts = [add];
      if (i.psd) {
        const scene = el("button", { type: "button", className: "primary" }, "Add PSD");
        scene.setAttribute("aria-label", `Add ${i.name} as an editable scene`);
        scene.onclick = async () => { scene.disabled = true; scene.textContent = "Finding…";
          try { await api("magnific/scene", { method: "POST", body: { id: i.id } }); scene.textContent = "In Scenes"; toast("Downloading the PSD. Watch it under Scenes."); }
          catch (e) { scene.disabled = false; scene.textContent = "Add PSD"; toast(e.message); } };
        acts.unshift(scene);
      }
      return el("figure", {}, el("div", { className: "pic" }, ...(i.thumb ? [el("img", { src: i.thumb, alt: "", loading: "lazy", referrerPolicy: "no-referrer" })] : [])), el("figcaption", { className: "cap" }, el("div", {}, el("strong", { title: i.name }, i.name)), ...acts));
    }));
    if (!$("#mlib").children.length) $("#mlib").append(empty("Nothing found", "Try a different search."));
    $("#mmore").hidden = items.length < 24;
    $("#mstatus").textContent = "Add PSD brings in the editable mockup as a scene. Add copies the picture to your gallery.";
  } catch (e) { if (seq === mseq) { $("#mstatus").textContent = e.message; $("#mmore").hidden = true; } }
  finally { $("#mmore").disabled = false; }
}
$("#mscope").onchange = () => loadLibrary(true);
$("#mfind").onsubmit = e => { e.preventDefault(); loadLibrary(true); };
$("#mmore").onclick = () => { mpage++; loadLibrary(false); };

async function start() {
  try { await api("connect"); } catch { return show(false); }
  show(true); summarise();
  if (!$("#url").value) $("#url").value = store.get("site") || "";
  route();
  const last = store.get("job");
  if (last && !state.job) follow(last, false).catch(() => {});
}
start();
