"""One background worker: PSD imports and mockup generation run one at a time."""
import queue, shutil, threading, traceback, zipfile
from PIL import Image
from . import config, db, scenes, render, capture, magnific

_q: "queue.Queue[str]" = queue.Queue()


def submit(doc):
    doc.update(status="queued", progress="Waiting", done=0, total=0, images=[], errors=[])
    db.put("jobs", doc)
    _q.put(doc["id"])
    return doc


def _update(job, **kw):
    job.update(kw)
    db.put("jobs", job)


def source_psd(scene_id):
    return config.DATA / "scenes" / scene_id / "source.psd"


def extract_psd(archive, target, limit):
    """Write the largest PSD inside a stock ZIP to target."""
    with zipfile.ZipFile(archive) as z:
        found = [i for i in z.infolist()
                 if i.filename.lower().endswith((".psd", ".psb")) and not i.filename.startswith("__MACOSX")]
        if not found:
            raise ValueError("The download has no PSD in it.")
        member = max(found, key=lambda i: i.file_size)
        if member.file_size > limit:
            raise ValueError("That PSD is too large.")
        with z.open(member) as src, open(target, "wb") as out:
            shutil.copyfileobj(src, out, 1 << 20)


def _fetch_stock(scene, target):
    limit = config.MAX_PSD_MB * 1024 * 1024
    archive = target.with_suffix(".zip")
    try:
        magnific.stock_source(scene["stock_id"], archive, limit)
        extract_psd(archive, target, limit)
    finally:
        archive.unlink(missing_ok=True)


def _import_scene(job):
    scene = db.get("scenes", job["scene_id"])
    upload = config.DATA / "uploads" / f"{scene['id']}.psd"
    kept = source_psd(scene["id"])
    psd = upload if upload.exists() else kept
    try:
        if scene.get("stock_id") and not psd.exists() and not kept.exists():
            _update(job, progress="Downloading from Magnific", total=1)
            psd = upload
            _fetch_stock(scene, upload)
        _update(job, progress="Reading layers", total=1)
        info = scenes.ingest(psd, config.DATA / "scenes" / scene["id"])
        if psd == upload:
            upload.replace(kept)
        db.put("scenes", {**scene, **info, "status": "ready", "has_source": True})
        _update(job, done=1)
    except Exception as exc:
        db.put("scenes", {**scene, "status": "failed", "error": str(exc)[:300]})
        if not kept.exists():
            shutil.rmtree(config.DATA / "scenes" / scene["id"], ignore_errors=True)
        raise
    finally:
        upload.unlink(missing_ok=True)


def upload_path(upload_id):
    doc = db.get("uploads", upload_id) if upload_id else None
    return config.DATA / "uploads" / doc["file"] if doc else None


def plan(req, scene_docs):
    """Work out which page goes on which screen. Returns [(scene, {screen: page})]."""
    pages, out = req["pages"], []
    for scene in scene_docs:
        active = [i for i, s in enumerate(scene["screens"]) if s.get("enabled", True)]
        if req.get("mode") == "mix":
            # one image per scene, a different page on each device, biggest screen first
            area = lambda i: (lambda b: (b[2] - b[0]) * (b[3] - b[1]))(scene["screens"][i]["box"])
            order = sorted(active, key=area, reverse=True)
            out.append((scene, {i: pages[n % len(pages)] for n, i in enumerate(order)}))
        else:
            out += [(scene, {i: page for i in active}) for page in pages]
    return out


def _generate(job):
    req = job["request"]
    scene_docs = [s for s in (db.get("scenes", i) for i in req["scene_ids"]) if s and s.get("status") == "ready"]
    if not scene_docs:
        raise ValueError("No ready scenes selected.")
    combos = plan(req, scene_docs)
    _update(job, total=len(combos))
    ext = {"jpg": "JPEG", "png": "PNG", "webp": "WEBP"}[req["format"]]
    cache = {}
    steps = len({(p["url"], sc["screens"][i]["kind"], tuple(sc["screens"][i]["size"]))
                 for sc, a in combos for i, p in a.items()}) + len(combos)
    _update(job, steps=steps, step=0)
    with capture.Browser() as browser:
        for scene, assignment in combos:
            try:
                shots = {}
                for i, page in assignment.items():
                    s = scene["screens"][i]
                    key = (page["url"], s["kind"], tuple(s["size"]))
                    if key not in cache:
                        _update(job, progress=f"Capturing {page['title']} ({s['kind']})")
                        cache[key] = browser.shot(page["url"], s["kind"], s["size"])
                        _update(job, step=job["step"] + 1)
                    shots[i] = cache[key]
                _update(job, progress=f"Rendering {scene['name']}")
                img = render.render(scene, shots, req["background"], req["width"],
                                    upload_path(req["background"].get("upload_id")))
                if img.mode == "RGBA" and ext == "JPEG":
                    img = img.convert("RGB")
                page = next(iter(assignment.values()))
                title = " - ".join(x for x in (
                    req["name"], page["title"] if req.get("mode") != "mix" else "",
                    scene["name"] if len(scene_docs) > 1 else "") if x)
                image = {"id": db.new_id(), "job_id": job["id"], "title": title, "site": req["pages"][0]["url"],
                         "scene": scene["name"], "format": req["format"], "width": img.width,
                         "height": img.height, "transparent": img.mode == "RGBA"}
                path = config.DATA / "images" / f"{image['id']}.{req['format']}"
                img.save(path, ext, quality=92)
                thumb = img.copy()
                thumb.thumbnail((640, 640), Image.LANCZOS)
                thumb.save(config.DATA / "images" / f"{image['id']}.thumb.webp", "WEBP", quality=82)
                db.put("images", image)
                job["images"].append(image["id"])
            except Exception as exc:
                traceback.print_exc()
                job["errors"].append(f"{scene['name']}: {str(exc).splitlines()[0][:200]}")
            _update(job, done=job["done"] + 1, step=job["step"] + 1)
    if not job["images"]:
        raise ValueError(job["errors"][0] if job["errors"] else "Nothing was generated.")


def _run():
    while True:
        job = db.get("jobs", _q.get())
        if not job:
            continue
        try:
            _update(job, status="running")
            (_import_scene if job["type"] == "import" else _generate)(job)
            _update(job, status="done", progress="Finished")
        except Exception as exc:
            traceback.print_exc()
            _update(job, status="failed", progress=str(exc).splitlines()[0][:300])


def start():
    for job in db.all_("jobs"):
        if job["status"] in ("queued", "running"):
            _update(job, status="failed", progress="Interrupted by a restart. Run it again.")
    for scene in db.all_("scenes"):
        if scene.get("status") == "importing":
            db.put("scenes", {**scene, "status": "failed", "error": "Interrupted by a restart. Upload again."})
    threading.Thread(target=_run, daemon=True, name="worker").start()
