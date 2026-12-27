"""Operations shared by the web API and the MCP server."""
import hashlib, hmac, io, re, time, unicodedata
from PIL import Image
from . import config, db, jobs, capture, render, magnific


def sign(image_id: str, ttl: int = 7 * 86400) -> str:
    exp = int(time.time()) + ttl
    mac = hmac.new(config.secret_key(), f"{image_id}.{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"exp={exp}&sig={mac}"


def verify(image_id: str, exp: str, sig: str) -> bool:
    if not exp.isdigit() or int(exp) < time.time():
        return False
    mac = hmac.new(config.secret_key(), f"{image_id}.{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(mac.encode(), sig.encode())


def filename(i):
    """A readable file name from the image title, e.g. heaventree-ie-web-design.webp"""
    text = unicodedata.normalize("NFKD", i["title"]).encode("ascii", "ignore").decode().lower()
    return f"{re.sub(r'[^a-z0-9]+', '-', text).strip('-')[:80] or 'mockup'}.{i['format']}"


def rename_image(image_id: str, title: str):
    image = db.get("images", image_id)
    title = " ".join(title.split())[:120]
    if not image or not title:
        raise ValueError("Give the image a name.")
    return image_out(db.put("images", {**image, "title": title}))


def image_out(i):
    q = sign(i["id"])
    base = f"{config.PUBLIC_URL}/files/{i['id']}"
    return {**i, "url": f"{base}?{q}", "thumb": f"{base}?{q}&thumb=1",
            "filename": filename(i)}


def list_images(search: str = "", limit: int = 100):
    found = [i for i in db.all_("images") if search.lower() in (i["title"] + i["site"] + i["scene"]).lower()]
    return [image_out(i) for i in found[:limit]]


def create_job(url="", pages=None, scene_ids=None, background=None, mode="pages", name="",
               width=2400, format="webp", max_pages=4):
    ready = [s for s in db.all_("scenes") if s.get("status") == "ready"]
    scene_ids = scene_ids or [s["id"] for s in ready[:1]]
    if not scene_ids:
        raise ValueError("Upload a PSD scene first.")
    max_pages = max(1, min(int(max_pages), config.MAX_PAGES))
    if pages:
        pages = [{"url": capture.normalise(p["url"] if isinstance(p, dict) else p),
                  "title": str((p.get("title") if isinstance(p, dict) else "") or "Page")[:80]}
                 for p in pages[:config.MAX_PAGES]]
    else:
        pages = capture.discover(url)[:max_pages]
    if not pages:
        raise ValueError("No pages found at that address.")
    if format not in ("webp", "jpg", "png"):
        raise ValueError("format must be webp, jpg or png")
    background = dict(background or {"type": "original"})
    if background.get("type") not in ("original", "color", "gradient", "image", "transparent"):
        raise ValueError("Unknown background type.")
    if background["type"] == "transparent" and format == "jpg":
        format = "png"
    host = pages[0]["url"].split("/")[2].removeprefix("www.")
    return jobs.submit({"type": "generate", "request": {
        "pages": pages, "scene_ids": scene_ids[:20], "background": background,
        "mode": "mix" if mode == "mix" else "pages", "name": (name or host)[:100],
        "width": max(800, min(int(width), 6000)), "format": format}})


def import_from_magnific(identifier: str):
    """Copy a finished mockup (or any image) from Magnific into the gallery."""
    item, data = magnific.fetch_creation(identifier)
    img = Image.open(io.BytesIO(data))
    img.load()
    fmt = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}.get(img.format)
    if not fmt:
        raise ValueError("Only JPG, PNG and WebP images can be imported.")
    image = {"id": db.new_id(), "job_id": "", "title": (item.get("name") or "Magnific mockup")[:100],
             "site": "", "scene": "Magnific", "format": fmt, "width": img.width, "height": img.height}
    (config.DATA / "images" / f"{image['id']}.{fmt}").write_bytes(data)
    img.thumbnail((640, 640), Image.LANCZOS)
    img.save(config.DATA / "images" / f"{image['id']}.thumb.webp", "WEBP", quality=82)
    return image_out(db.put("images", image))


def scene_from_magnific(identifier: str):
    """Turn a saved stock PSD into an editable scene; the download happens in the background."""
    rows = magnific.parse_items(*magnific.call("creations_get", {"creationIdentifier": identifier}))
    url = rows[0].get("url") if rows else ""
    if not magnific.is_stock_psd(url):
        raise ValueError("Only saved stock PSDs can become scenes.")
    stock_id, title = magnific.find_stock_psd(url, rows[0].get("name") or "")
    for scene in db.all_("scenes"):
        if scene.get("stock_id") == stock_id and scene.get("status") != "failed":
            raise ValueError("That PSD is already in your scenes.")
    scene = db.put("scenes", {"name": title[:80], "status": "importing", "screens": [], "stock_id": stock_id})
    jobs.submit({"type": "import", "scene_id": scene["id"]})
    return scene


def magnific_background(prompt: str):
    """Generate a backdrop with Magnific and store it as an uploaded background."""
    identifier = magnific.generate(prompt + ". Empty backdrop for product photography: no devices, no text.")
    _, data = magnific.fetch_creation(identifier)
    id_ = db.new_id()
    img = Image.open(io.BytesIO(data)).convert("RGB")
    img.thumbnail((6000, 6000))
    img.save(config.DATA / "uploads" / f"{id_}.jpg", quality=92)
    return db.put("uploads", {"id": id_, "file": f"{id_}.jpg", "name": prompt[:80]})
