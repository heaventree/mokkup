"""Combine a cached scene, screenshots and a background into a finished image."""
import numpy as np
import cv2
from PIL import Image, ImageColor, ImageOps, ImageFilter
from . import config
from .scenes import apply_screen, warp_into


def _load(path, width, mode="RGB"):
    img = Image.open(path).convert(mode)
    if width and img.width > width:
        img = img.resize((width, round(img.height * width / img.width)), Image.LANCZOS)
    return np.asarray(img, np.float32) / 255


def _color(value, fallback):
    try:
        return np.float32(ImageColor.getrgb(str(value))[:3]) / 255
    except ValueError:
        return np.float32(ImageColor.getrgb(fallback)) / 255


def make_background(spec, W, H, upload_path=None):
    kind = spec.get("type")
    if kind == "color":
        return np.broadcast_to(_color(spec.get("color"), "#f1ede7"), (H, W, 3)).copy()
    if kind == "gradient":
        c1, c2 = _color(spec.get("color"), "#f6d365"), _color(spec.get("color2"), "#fda085")
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        if spec.get("style") == "radial":
            t = np.hypot((xx - W / 2) / W, (yy - H / 2) / H) / 0.7071
        else:
            a = np.radians(float(spec.get("angle", 135)))
            dx, dy = np.sin(a), -np.cos(a)
            t = ((xx - W / 2) * dx + (yy - H / 2) * dy) / (abs(dx) * W + abs(dy) * H) + 0.5
        t = np.clip(t, 0, 1)[..., None]
        noise = np.random.default_rng(0).uniform(-.5, .5, (H, W, 1)).astype(np.float32) / 255
        return np.clip(c1 * (1 - t) + c2 * t + noise, 0, 1)        # dither prevents banding
    if kind == "image" and upload_path:
        img = ImageOps.fit(Image.open(upload_path).convert("RGB"), (W, H), Image.LANCZOS)
        blur = min(max(float(spec.get("blur", 0)), 0), 100)
        if blur:
            img = img.filter(ImageFilter.GaussianBlur(blur * W / 2000))
        return np.asarray(img, np.float32) / 255
    return None


def render(scene, shots, background=None, width=None, upload_path=None):
    """shots: {screen index: PIL image}. Returns a PIL image (RGB, or RGBA if transparent)."""
    folder = config.DATA / "scenes" / scene["id"]
    W0, H0 = scene["width"], scene["height"]
    width = min(width or W0, W0)
    f = width / W0
    plate = _load(folder / "plate.png", width)
    H, W = plate.shape[:2]

    for i, meta in enumerate(scene["screens"]):
        shot = shots.get(i)
        if shot is None or not meta.get("enabled", True):
            continue
        data = np.load(folder / f"screen-{i}.npz")
        x0, y0, x1, y1 = [int(round(v * f)) for v in meta["box"]]
        x1, y1 = min(x1, W), min(y1, H)
        size = (x1 - x0, y1 - y0)

        def fit(a):
            a = a.astype(np.float32)
            out = cv2.resize(a, size, interpolation=cv2.INTER_AREA) if f < 1 else a
            return out[..., None] if a.ndim == 3 and out.ndim == 2 else out

        clips = [(fit(data[f"clip{n}_rgb"]), fit(data[f"clip{n}_a"]), mode)
                 for n, mode in enumerate(meta["modes"])]
        content = warp_into(np.asarray(shot.convert("RGB"), np.float32) / 255,
                            [v * f for v in meta["quad"]], (x0, y0, x1, y1))
        lit = apply_screen(content, fit(data["glare"]), clips,
                           data["slope"].astype(np.float32), data["offset"].astype(np.float32))
        alpha = fit(data["alpha"])[..., None]
        plate[y0:y1, x0:x1] = plate[y0:y1, x0:x1] * (1 - alpha) + lit * alpha

    spec = background or {"type": "original"}
    if spec.get("type", "original") == "original" or not scene.get("background_swappable"):
        return _pil(plate)

    matte = _load(folder / "matte.png", width, "L")
    oldbg = _load(folder / "oldbg.png", width)
    # how much each pixel darkens or lifts the original background (shadows, light beams)
    shade = np.clip(plate / np.clip(oldbg, 0.02, 1), 0, 1.2)
    t = np.clip((matte - 0.85) / 0.14, 0, 1)
    solid = (t * t * (3 - 2 * t))[..., None]

    if spec.get("type") == "transparent":
        dark = np.clip(1 - shade.mean(-1, keepdims=True), 0, 1) * (1 - solid)
        alpha = np.clip(solid + dark, 0, 1)
        rgb = np.where(alpha > 0, plate * solid / np.maximum(alpha, 1e-4), 0)
        return _pil(np.concatenate([rgb, alpha], -1))

    bg = make_background(spec, W, H, upload_path)
    if bg is None:
        return _pil(plate)
    return _pil(plate * solid + np.clip(bg * shade, 0, 1) * (1 - solid))


def _pil(arr):
    return Image.fromarray((np.clip(arr, 0, 1) * 255 + .5).astype(np.uint8))
