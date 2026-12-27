"""Turn a layered PSD mockup into a cached scene that renders quickly.

A scene directory holds:
  plate.png   the finished artwork exactly as Photoshop saved it (captions removed)
  matte.png   opacity of the devices and their shadows (for background swaps)
  oldbg.png   the original background, estimated as a smooth surface
  screen-N.npz per screen: mask, glare and clipped reflection layers
"""
import io, re
import numpy as np
import cv2
from PIL import Image
from psd_tools import PSDImage
from psd_tools.constants import Tag

BG_NAMES = re.compile(r"^(bg|background|backdrop|back ground|colou?r( fill.*)?)\b", re.I)


def _rgba(layer):
    img = layer.topil()
    return None if img is None else np.asarray(img.convert("RGBA"), np.float32) / 255


def _paste(arr, box, W, H, fill=0.0):
    """Place a layer array (positioned at box) on a W x H canvas, clipping edges."""
    out = np.full((H, W) + arr.shape[2:], fill, np.float32)
    x0, y0, x1, y1 = box
    X0, Y0, X1, Y1 = max(x0, 0), max(y0, 0), min(x1, W), min(y1, H)
    if X1 > X0 and Y1 > Y0:
        out[Y0:Y1, X0:X1] = arr[Y0 - y0:Y1 - y0, X0 - x0:X1 - x0]
    return out


def device_kind(name, w, h):
    n = name.lower()
    if re.search(r"phone|mobile|android|pixel|galaxy", n):
        return "phone"
    if re.search(r"ipad|tablet|tab\b", n):
        return "tablet"
    if re.search(r"mac|laptop|desktop|monitor|display|screen", n):
        return "desktop"
    return "phone" if w / h < 0.65 else "tablet" if w / h < 1.05 else "desktop"


def _inner_image(layer):
    """The placeholder artwork inside a screen smart object, flattened on white."""
    so = layer.smart_object
    if not so.is_psd():
        img = Image.open(io.BytesIO(so.data))
        img.load()
    else:
        psd = PSDImage.open(io.BytesIO(so.data))
        img = psd.topil() or psd.composite(force=True)
    bg = Image.new("RGBA", img.size, "white")
    bg.alpha_composite(img.convert("RGBA"))
    return np.asarray(bg.convert("RGB"), np.float32) / 255


def _glare(layer, box):
    """Strength of the white 'screen' gradient stored as a layer effect."""
    x0, y0, x1, y1 = box
    k = np.zeros((y1 - y0, x1 - x0), np.float32)
    for e in layer.effects:
        if type(e).__name__ != "GradientOverlay" or not e.enabled:
            continue
        raw = e.low_level if hasattr(e, "low_level") else e.value
        d = {key.decode().strip(): v for key, v in raw.items()}
        g = {key.decode().strip(): v for key, v in d["Grad"].items()}
        stops = [{key.decode().strip(): v for key, v in t.items()} for t in g["Trns"]]
        num = lambda v: float(getattr(v, "value", v))
        loc = [num(t["Lctn"]) / 4096 for t in stops]
        op = [num(t["Opct"]) / 100 for t in stops]
        ang = np.radians(num(d["Angl"]))
        scale = num(d.get("Scl", 100)) / 100
        ofs = {key.decode().strip(): num(v) for key, v in d["Ofst"].items()} if "Ofst" in d else {}
        lx0, ly0, lx1, ly1 = layer.bbox
        bw, bh = lx1 - lx0, ly1 - ly0
        cx = (lx0 + lx1) / 2 + ofs.get("Hrzn", 0) / 100 * bw
        cy = (ly0 + ly1) / 2 + ofs.get("Vrtc", 0) / 100 * bh
        dx, dy = np.cos(ang), -np.sin(ang)
        length = min(bw / max(abs(dx), 1e-6), bh / max(abs(dy), 1e-6)) * scale
        yy, xx = np.mgrid[y0:y1, x0:x1]
        t = ((xx - cx) * dx + (yy - cy) * dy) / length + 0.5
        k = (np.interp(t, loc, op) * num(d["Opct"]) / 100).astype(np.float32)
    return k


def apply_screen(content, glare, clips, slope, offset):
    """Content already warped into the screen box -> lit screen pixels."""
    c = content
    for rgb, alpha, mode in clips:
        if mode == "LINEAR_BURN":
            blended = np.clip(c + rgb - 1, 0, 1)
        elif mode == "MULTIPLY":
            blended = c * rgb
        elif mode in ("SCREEN", "LINEAR_DODGE"):
            blended = 1 - (1 - c) * (1 - rgb)
        else:
            blended = rgb
        c = c * (1 - alpha) + blended * alpha
    c = c + glare[..., None] * (1 - c)
    return np.clip(c * slope + offset, 0, 1).astype(np.float32)


def warp_into(img, quad, box):
    """Perspective-warp img onto the four screen corners, inside box."""
    x0, y0, x1, y1 = box
    q = np.float32(quad).reshape(4, 2)
    # shrink large sources first so thin text does not alias
    qw = max(np.linalg.norm(q[1] - q[0]), np.linalg.norm(q[2] - q[3]))
    qh = max(np.linalg.norm(q[3] - q[0]), np.linalg.norm(q[2] - q[1]))
    f = min(1.0, 1.4 * max(qw / img.shape[1], qh / img.shape[0]))
    if f < 1:
        img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    h, w = img.shape[:2]
    m = cv2.getPerspectiveTransform(np.float32([[0, 0], [w, 0], [w, h], [0, h]]), q - np.float32([x0, y0]))
    return np.clip(cv2.warpPerspective(img, m, (x1 - x0, y1 - y0), flags=cv2.INTER_CUBIC,
                                       borderMode=cv2.BORDER_REPLICATE), 0, 1)


def _screen(layer, W, H, plate):
    so = layer.smart_object
    if so.warp is not None:
        style = so.warp.get(b"warpStyle")
        if b"warpNone" not in bytes(getattr(style, "enum", b"warpNone")):
            return None                       # curved screens are not supported
    original = _inner_image(layer)
    h, w = original.shape[:2]
    pixels = _rgba(layer)
    empty = pixels is None or not pixels.size     # a design slot nobody has filled yet
    if max(w, h) < 500 or (empty and layer.blend_mode.name != "MULTIPLY"):
        return None                               # watch faces, small decorations
    alpha = np.zeros((H, W), np.float32) if empty else _paste(pixels[..., 3], layer.bbox, W, H)
    mask = None
    if layer.has_mask() and not layer.mask.disabled and layer.mask.topil() is not None:
        mask = _paste(np.asarray(layer.mask.topil(), np.float32) / 255, layer.mask.bbox, W, H,
                      layer.mask.background_color / 255)
        alpha *= mask

    # Some files put only lettering in the smart object and multiply it over a painted
    # white screen. There the whole placed rectangle is the screen, not just the letters.
    printed = None
    if layer.blend_mode.name == "MULTIPLY":
        area = np.zeros((H, W), np.uint8)
        cv2.fillConvexPoly(area, np.int32(np.round(np.float32(so.transform_box).reshape(4, 2))), 1)
        if area.sum() and (alpha[area > 0] > 0.5).mean() < 0.6:
            printed = cv2.dilate((alpha > 0.01).astype(np.uint8), np.ones((7, 7), np.uint8))
            alpha = area.astype(np.float32) * (1 if mask is None else mask)
            # keep off the bezel: colour layers beside the slot are masked to the frame around it
            for s in layer.parent:
                if s.kind == "solidcolorfill" and s.has_mask() and s.mask.topil() is not None:
                    frame = _paste(np.asarray(s.mask.topil(), np.float32) / 255, s.mask.bbox, W, H,
                                   s.mask.background_color / 255)
                    if frame[area > 0].mean() < 0.5:
                        alpha *= 1 - frame
    ys, xs = np.nonzero(alpha > 0.002)
    if len(ys) < 500:
        return None
    box = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)
    x0, y0, x1, y1 = box
    a = alpha[y0:y1, x0:x1]
    clips = []
    siblings = list(layer.parent)
    for c in siblings[siblings.index(layer) + 1:]:
        if not (c.clipping and c.kind == "pixel" and c.is_visible()):
            if not c.clipping:
                break
            continue
        px = _rgba(c)
        if px is None:
            continue
        full = _paste(px, c.bbox, W, H)[y0:y1, x0:x1]
        clips.append((full[..., :3], full[..., 3:] * c.opacity / 255, c.blend_mode.name))
    glare = _glare(layer, box)
    quad = [float(v) for v in so.transform_box]
    if printed is not None:
        # what lies under the lettering, with the lettering painted out
        under = (plate[y0:y1, x0:x1] * 255 + .5).astype(np.uint8)
        under = cv2.inpaint(under, printed[y0:y1, x0:x1] * 255, 5, cv2.INPAINT_TELEA)
        clips = [(under.astype(np.float32) / 255, np.ones(a.shape + (1,), np.float32), "MULTIPLY")]
        glare = np.zeros_like(a)

    # One colour-grade correction per channel: fit our render of the placeholder to Photoshop's.
    ours = apply_screen(warp_into(original, quad, box), glare, clips, 1.0, 0.0)
    target = plate[y0:y1, x0:x1]
    core = cv2.erode((a > 0.99).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    slope, offset = np.ones(3, np.float32), np.zeros(3, np.float32)
    if printed is None and core.sum() > 200:
        for ch in range(3):
            x, y = ours[..., ch][core], target[..., ch][core]
            A, wt = np.stack([x, np.ones_like(x)], 1), np.ones_like(y)
            for _ in range(6):
                coef = np.linalg.lstsq(A * wt[:, None], y * wt, rcond=None)[0]
                wt = 1 / np.sqrt(np.maximum(np.abs(A @ coef - y), 0.004))
            slope[ch] = np.clip(coef[0], 0.85, 1.1)
            offset[ch] = np.median(y - slope[ch] * x)
    name = layer.name.strip()
    return {
        "meta": {"name": name, "kind": device_kind(name, w, h), "size": [w, h],
                 "quad": quad, "box": list(box), "enabled": True},
        "data": {"alpha": a, "glare": glare, "slope": slope, "offset": offset,
                 **{f"clip{i}_rgb": c[0] for i, c in enumerate(clips)},
                 **{f"clip{i}_a": c[1] for i, c in enumerate(clips)}},
        "modes": [c[2] for c in clips],
    }


def _is_background(layer):
    node = layer
    while node is not None and node.parent is not None:
        if BG_NAMES.match(node.name.strip()) or node.kind in ("solidcolorfill", "gradientfill", "patternfill"):
            return True
        node = node.parent
    return False


def _visible(layer):
    node = layer
    while node is not None and node.parent is not None:
        if not node.visible:
            return False
        node = node.parent
    return True


def _opacity(layer):
    """How strongly a layer shows, including the groups it sits in (0 to 1)."""
    out, node = 1.0, layer
    while node is not None and node.parent is not None:
        out *= node.opacity / 255
        node = node.parent
    return out


def _background_layers(psd, screens, W, H):
    """Layers that are backdrop rather than device: fills, layers named as background, and
    large layers running off the canvas underneath the first screen."""
    layers = list(psd.descendants())
    position = {id(l): n for n, l in enumerate(layers)}
    first = min((position[id(s)] for s in screens), default=len(layers))
    found = []
    for n, l in enumerate(layers):
        if l.is_group() or not _visible(l) or l in screens:
            continue
        if _is_background(l):
            found.append(l)
            continue
        if n > first or l.kind not in ("pixel", "smartobject", "shape"):
            continue
        px = _rgba(l)
        if px is None:
            continue
        # a backdrop is solid along the picture's edges; devices and their shadows are not
        alpha = _paste(px[..., 3], l.bbox, W, H) * l.opacity / 255
        border = np.concatenate([alpha[1], alpha[-2], alpha[:, 1], alpha[:, -2]])
        if (border > 0.98).mean() > 0.3:
            found.append(l)
    return found


def _exact_background(psd, layers, W, H):
    """Render only the background layers, flattened on white like the saved preview."""
    if not layers:
        return None
    wanted = set()
    for l in layers:
        node = l
        while node is not None and node.parent is not None:
            wanted.add(id(node))
            node = node.parent
    try:
        img = psd.composite(force=True, layer_filter=lambda l: id(l) in wanted and l.visible)
    except Exception as exc:
        print(f"background layers could not be rendered: {exc}")
        return None
    rgba = np.asarray(img.convert("RGBA"), np.float32) / 255
    if rgba.shape[:2] != (H, W):
        return None
    return rgba[..., :3] * rgba[..., 3:] + (1 - rgba[..., 3:])


def _is_patterned(plate, matte):
    """True when the area around the devices is busy, such as a painted 'transparency' checkerboard."""
    small = cv2.resize(plate, (800, max(1, 800 * plate.shape[0] // plate.shape[1])), interpolation=cv2.INTER_NEAREST)
    free = cv2.resize(matte, small.shape[1::-1], interpolation=cv2.INTER_AREA) < 0.02
    free = cv2.erode(free.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
    if free.sum() < 2000:
        return False
    gray = small.mean(-1)
    detail = np.abs(gray - cv2.blur(gray, (15, 15)))
    return bool((detail[free] > 0.02).mean() > 0.12)


def _matte(psd, W, H, background=()):
    """Union of the opacity of every non-background, normally blended layer."""
    matte = np.zeros((H, W), np.float32)
    for l in psd.descendants():
        if l.is_group() or l.kind not in ("pixel", "smartobject", "shape") or not _visible(l):
            continue
        if l in background or _is_background(l) or l.clipping or l.blend_mode.name not in ("NORMAL", "MULTIPLY"):
            continue
        if l.tagged_blocks.get_data(Tag.BLEND_FILL_OPACITY, 255) == 0:
            continue
        px = _rgba(l)
        if px is None:
            continue
        a = _paste(px[..., 3], l.bbox, W, H) * l.opacity / 255
        if l.has_mask() and not l.mask.disabled and l.mask.topil() is not None:
            a *= _paste(np.asarray(l.mask.topil(), np.float32) / 255, l.mask.bbox, W, H,
                        l.mask.background_color / 255)
        matte = matte + a * (1 - matte)
    return matte


def _smooth_background(plate, matte):
    """Fit a smooth surface to the pixels no layer covers."""
    H, W = matte.shape
    small = cv2.resize(plate, (400, max(1, 400 * H // W)), interpolation=cv2.INTER_AREA)
    free = cv2.resize(matte, small.shape[1::-1], interpolation=cv2.INTER_AREA) < 0.02
    if free.sum() < 500:
        return None
    yy, xx = np.mgrid[0:small.shape[0], 0:small.shape[1]]
    u, v = xx / small.shape[1] * 2 - 1, yy / small.shape[0] * 2 - 1
    basis = np.stack([u ** i * v ** j for i in range(4) for j in range(4 - i)], -1)
    out = np.empty_like(small)
    for ch in range(3):
        coef = np.linalg.lstsq(basis[free], small[..., ch][free], rcond=None)[0]
        out[..., ch] = basis @ coef
    return cv2.resize(np.clip(out, 0.02, 1), (W, H), interpolation=cv2.INTER_LINEAR)


def _save(path, arr):
    Image.fromarray((np.clip(arr, 0, 1) * 255 + .5).astype(np.uint8)).save(path, compress_level=3)


def ingest(psd_path, out_dir):
    """Read a PSD and write the scene files. Returns scene metadata."""
    psd = PSDImage.open(psd_path)
    W, H = psd.size
    if W * H > 40_000_000:
        raise ValueError("PSD is larger than 40 megapixels.")
    preview = psd.topil()
    if preview is None:
        raise ValueError("PSD has no saved preview. Re-save it with 'Maximize compatibility'.")
    plate = np.asarray(preview.convert("RGB"), np.float32) / 255

    screens, screen_layers = [], []
    for l in psd.descendants():
        if l.kind != "smartobject" or not _visible(l):
            continue
        if l.tagged_blocks.get_data(Tag.BLEND_FILL_OPACITY, 255) == 0:
            continue
        if re.search(r"watch", l.name, re.I):
            continue
        if _opacity(l) < 0.5:                 # hidden "edit here" helpers and faint reflections
            continue
        try:
            s = _screen(l, W, H, plate)
        except Exception as exc:              # one odd layer must not lose the whole PSD
            print(f"skipped layer {l.name!r}: {exc}")
            continue
        if s:
            screens.append(s)
            screen_layers.append(l)
    if not screens:
        raise ValueError("No replaceable screens (smart objects) found in this PSD.")

    out_dir.mkdir(parents=True, exist_ok=True)
    meta = []
    for i, s in enumerate(screens):
        np.savez_compressed(out_dir / f"screen-{i}.npz",
                            **{k: v.astype(np.float16) for k, v in s["data"].items()})
        meta.append({**s["meta"], "modes": s["modes"]})

    # remove vendor captions such as "IMAGE NOT INCLUDED"
    clean = (plate * 255 + .5).astype(np.uint8)
    for t in psd.descendants():
        if t.kind == "type" and _visible(t):
            x0, y0, x1, y1 = t.bbox
            if (x1 - x0) * (y1 - y0) < 0.05 * W * H:
                hole = np.zeros((H, W), np.uint8)
                hole[max(y0 - 12, 0):y1 + 12, max(x0 - 12, 0):x1 + 12] = 255
                clean = cv2.inpaint(clean, hole, 6, cv2.INPAINT_NS)
    plate = clean.astype(np.float32) / 255
    background = _background_layers(psd, screen_layers, W, H)
    matte = _matte(psd, W, H, background)
    # a device painted into the background layer cannot be separated from it
    separable = (_matte(psd, W, H, background + screen_layers) > 0.5).mean() > 0.005
    # redrawing the background is memory-hungry, so only do it when it can be used
    exact = _exact_background(psd, background, W, H) if separable else None
    free = matte < 0.02
    if exact is not None and (free.sum() < 500 or np.median(np.abs(plate - exact)[free]) > 0.02):
        exact = None                          # our render does not match the file; do not rely on it
    oldbg = exact if exact is not None else _smooth_background(plate, matte)
    swappable = separable and oldbg is not None and (matte > 0.98).mean() < 0.9

    demo = swappable and _is_patterned(plate, matte)
    if demo:
        # a painted checkerboard is a sales illustration, not a backdrop: replace it with white
        shade = np.clip(plate / np.clip(oldbg, 0.02, 1), 0, 1) if exact is not None else np.ones_like(plate)
        t = np.clip((matte - 0.85) / 0.14, 0, 1)
        solid = (t * t * (3 - 2 * t))[..., None]
        plate = plate * solid + shade * (1 - solid)
        oldbg = np.ones_like(plate)
        clean = (plate * 255 + .5).astype(np.uint8)

    Image.fromarray(clean).save(out_dir / "plate.png", compress_level=3)
    thumb = Image.fromarray(clean)
    thumb.thumbnail((640, 640), Image.LANCZOS)
    thumb.save(out_dir / "thumb.jpg", quality=85)
    if swappable:
        _save(out_dir / "matte.png", matte)
        _save(out_dir / "oldbg.png", oldbg)
    return {"width": W, "height": H, "screens": meta, "background_swappable": bool(swappable),
            "demo_background": bool(demo)}
