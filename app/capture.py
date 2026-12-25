"""Find sample pages on a site and screenshot them at device sizes."""
import io, os, re
from urllib.parse import urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree
import httpx
import numpy as np
from PIL import Image
from playwright.sync_api import sync_playwright
from . import guard

UA = "Mozilla/5.0 (compatible; HeaventreeMockups/1.0)"
SKIP = re.compile(r"(login|log-in|signin|sign-in|register|logout|cart|basket|checkout|my-account|wp-admin|wp-json|"
                  r"feed|privacy|cookie|terms|disclaimer|sitemap|/tag/|/author/|/page/\d)", re.I)
ASSET = re.compile(r"\.(jpe?g|png|gif|webp|svg|pdf|zip|docx?|xlsx?|mp4|mp3|xml|css|js)$", re.I)
# common cookie / consent banners and chat bubbles
HIDE_CSS = """#onetrust-consent-sdk,#CybotCookiebotDialog,.cky-consent-container,.cky-overlay,#cookie-law-info-bar,
.cli-modal,#cmplz-cookiebanner-container,.cmplz-cookiebanner,.cc-window,#cookie-notice,.cookie-banner,.cookie-consent,
#cookie-banner,.qc-cmp2-container,#didomi-host,.fc-consent-root,#moove_gdpr_cookie_info_bar,#tawkchat-container,
iframe[title*="chat" i],.crisp-client,#hubspot-messages-iframe-container,#wpadminbar{display:none!important}
html,body{overflow:visible!important}::-webkit-scrollbar{display:none}"""

VIEW = {"desktop": 1440, "tablet": 820, "tablet-landscape": 1180, "phone": 390}


def normalise(url: str) -> str:
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or p.username:
        raise ValueError("Enter a normal http(s) website address.")
    return urlunsplit((p.scheme, p.netloc, p.path or "/", p.query, ""))


def _same_site(a, b):
    strip = lambda u: (urlsplit(u).hostname or "").removeprefix("www.")
    return strip(a) == strip(b)


def _client():
    return httpx.Client(proxy=guard.proxy_url(), follow_redirects=True, timeout=20,
                        headers={"User-Agent": UA}, trust_env=False)


def _sitemap_urls(client, root, limit=300):
    queue = [urljoin(root, p) for p in ("/sitemap_index.xml", "/sitemap.xml", "/wp-sitemap.xml")]
    seen, urls = set(), []
    while queue and len(seen) < 8 and len(urls) < limit:
        u = queue.pop(0)
        if u in seen or not _same_site(u, root):
            continue
        seen.add(u)
        try:
            r = client.get(u)
            if r.status_code != 200 or len(r.content) > 3_000_000 or b"<!DOCTYPE" in r.content[:500]:
                continue
            tree = ElementTree.fromstring(r.content)
        except Exception:
            continue
        locs = [e.text.strip() for e in tree.iter() if e.tag.endswith("}loc") and e.text]
        if tree.tag.endswith("sitemapindex"):
            queue = sorted(locs, key=lambda x: "page" not in x) + queue
        else:
            urls += locs
    return urls


def discover(url: str, limit: int = 30):
    """Home page first, then pages linked from it (menu order), then the sitemap."""
    url = normalise(url)
    with _client() as client:
        r = client.get(url)
        if r.status_code >= 400:
            raise ValueError(f"The site answered with error {r.status_code}.")
        home = str(r.url)
        links = re.findall(r"""<a\s[^>]*href\s*=\s*["']([^"'#]+)""", r.text[:2_000_000], re.I)
        links = [urljoin(home, h.replace("&amp;", "&")) for h in links]
        sitemap = _sitemap_urls(client, home)
    out, seen = [], set()
    for u in [home] + links + sitemap:
        p = urlsplit(u)
        if p.scheme not in ("http", "https") or not _same_site(u, home) or p.query:
            continue
        key = p.path.rstrip("/") or "/"
        if key in seen or ASSET.search(key) or (key != "/" and SKIP.search(key)):
            continue
        seen.add(key)
        title = "Home" if not out else re.sub(r"\.(html?|php|aspx?)$", "", key.rsplit("/", 1)[-1]).replace("-", " ").replace("_", " ").title() or "Home"
        out.append({"url": urlunsplit((p.scheme, p.netloc, p.path or "/", "", "")), "title": title})
        if len(out) >= limit:
            break
    return out


class Browser:
    """One headless Chromium for a whole job; all traffic goes through the guard."""

    def __enter__(self):
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(
            executable_path=os.environ.get("CHROMIUM_PATH") or None,
            proxy={"server": guard.proxy_url(), "bypass": "<-loopback>"},
            args=["--force-webrtc-ip-handling-policy=disable_non_proxied_udp", "--disable-quic",
                  "--disable-dev-shm-usage"])
        return self

    def __exit__(self, *exc):
        self._browser.close()
        self._pw.stop()

    def shot(self, url: str, kind: str, size) -> Image.Image:
        """Screenshot the first screenful of url, shaped like a screen of size (w, h)."""
        w, h = size
        if kind == "tablet" and w > h:
            kind = "tablet-landscape"
        vw = VIEW[kind]
        dpr = min(max(w / vw, 1), 3)
        full_h = round(vw * h / w)
        inset = round(full_h * 0.045) if kind == "phone" else 0    # room for the notch
        mobile = kind != "desktop"
        ctx = self._browser.new_context(
            viewport={"width": vw, "height": full_h - inset}, device_scale_factor=dpr,
            is_mobile=mobile, has_touch=mobile, reduced_motion="reduce", service_workers="block",
            accept_downloads=False,
            user_agent=("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
                        "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1") if kind == "phone" else None)
        try:
            page = ctx.new_page()
            response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            if response and response.status >= 400:
                raise ValueError(f"{url} answered with error {response.status}.")
            try:
                page.wait_for_load_state("networkidle", timeout=12000)
            except Exception:
                pass
            page.add_style_tag(content=HIDE_CSS)
            # trigger lazy images and scroll animations, then return to the top
            page.evaluate("""async()=>{for(let y=0;y<Math.min(document.body.scrollHeight,6000);y+=400){
                scrollTo(0,y);await new Promise(r=>setTimeout(r,60))}scrollTo(0,0)}""")
            page.wait_for_timeout(1500)
            img = Image.open(io.BytesIO(page.screenshot(animations="disabled"))).convert("RGB")
        finally:
            ctx.close()
        if inset:
            pad = round(inset * dpr)
            colour = tuple(int(v) for v in np.median(np.asarray(img)[:3].reshape(-1, 3), axis=0))
            canvas = Image.new("RGB", (img.width, img.height + pad), colour)
            canvas.paste(img, (0, pad))
            img = canvas
        return img
