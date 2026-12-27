"""Connection to the Magnific MCP server (OAuth sign-in, no API key).

The signed-in tokens are kept in DATA_DIR/magnific.json, readable only by the app.
"""
import asyncio, concurrent.futures, json, os, queue, re, threading, time
from urllib.parse import parse_qs, urlsplit
import httpx
from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamablehttp_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthMetadata, OAuthToken
from . import config, db

SERVER = os.environ.get("MAGNIFIC_MCP_URL", "https://mcp.magnific.com")
_state_lock = threading.Lock()
_pending = None            # {"state": str, "code": Queue}


def _read():
    try:
        return json.loads((config.DATA / "magnific.json").read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _write(**changes):
    with _state_lock:
        data = {**_read(), **changes}
        path = config.DATA / "magnific.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh)


class _Storage:
    async def get_tokens(self):
        t = _read().get("tokens")
        return OAuthToken.model_validate(t) if t else None

    async def set_tokens(self, tokens):
        _write(tokens=tokens.model_dump(mode="json"),
               expires_at=time.time() + tokens.expires_in - 30 if tokens.expires_in else None)

    async def get_client_info(self):
        c = _read().get("client")
        return OAuthClientInformationFull.model_validate(c) if c else None

    async def set_client_info(self, info):
        _write(client=info.model_dump(mode="json"))


class _Provider(OAuthClientProvider):
    """Also restores token expiry and server metadata, so refresh works after a restart."""

    async def _initialize(self):
        await super()._initialize()
        saved = _read()
        self.context.token_expiry_time = saved.get("expires_at")
        if saved.get("metadata"):
            self.context.oauth_metadata = OAuthMetadata.model_validate(saved["metadata"])


def _provider(on_redirect, on_callback):
    meta = OAuthClientMetadata(
        client_name="Heaventree Mockup Engine", redirect_uris=[f"{config.PUBLIC_URL}/api/magnific/callback"],
        grant_types=["authorization_code", "refresh_token"], response_types=["code"],
        token_endpoint_auth_method="none")
    return _Provider(SERVER, meta, _Storage(), on_redirect, on_callback)


async def _need_sign_in(*_):
    raise RuntimeError("Magnific needs you to sign in again (Connect tab).")


async def _session(provider, work):
    async with streamablehttp_client(SERVER, auth=provider) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await work(session)
    if provider.context.oauth_metadata:
        _write(metadata=provider.context.oauth_metadata.model_dump(mode="json", exclude_none=True))
    return result


def connected():
    return bool(_read().get("tokens"))


def disconnect():
    (config.DATA / "magnific.json").unlink(missing_ok=True)


def start_connect() -> str:
    """Begin sign-in in the background and return the address the user must visit."""
    global _pending
    disconnect()
    url_future: concurrent.futures.Future = concurrent.futures.Future()
    pending = _pending = {"state": None, "code": queue.Queue()}

    async def on_redirect(url):
        pending["state"] = parse_qs(urlsplit(url).query).get("state", [None])[0]
        url_future.set_result(url)

    async def on_callback():
        return await asyncio.to_thread(pending["code"].get, True, 300)

    def run():
        try:
            asyncio.run(_session(_provider(on_redirect, on_callback), lambda s: s.list_tools()))
        except BaseException as exc:
            print(f"magnific sign-in failed: {exc!r}")
            if not url_future.done():
                url_future.set_exception(RuntimeError("Magnific did not accept the connection request."))

    threading.Thread(target=run, daemon=True).start()
    try:
        return url_future.result(30)
    except Exception as exc:
        raise ValueError(str(exc) or "Magnific did not answer.")


def finish_connect(code: str, state: str) -> bool:
    global _pending
    if not _pending or not code or state != _pending["state"]:
        return False
    _pending["code"].put((code, state))
    _pending = None
    return True


def call(tool: str, args: dict):
    if not connected():
        raise ValueError("Connect Magnific first (Connect tab).")

    async def work(session):
        return await session.call_tool(tool, args)

    try:
        result = asyncio.run(_session(_provider(_need_sign_in, _need_sign_in), work))
    except BaseException as exc:
        print(f"magnific {tool} failed: {exc!r}")
        raise ValueError("Magnific call failed. If it keeps happening, reconnect on the Connect tab.")
    text = "\n".join(c.text for c in result.content if getattr(c, "text", None))
    if result.isError:
        raise ValueError(f"Magnific: {text[:250]}")
    return result.structuredContent, text


def parse_items(structured, text):
    """Magnific answers as JSON or as an indented 'key: value' listing; accept both."""
    for source in (structured, _json(text)):
        if isinstance(source, dict):
            rows = source.get("items") or source.get("creations") or ([source] if "identifier" in source else [])
            if rows:
                return rows
    rows = []
    for block in re.split(r"(?m)^(?=\s*(?:- )?identifier:)", text):
        fields = {}
        for key, value in re.findall(r"(?m)^\s*(?:- )?(identifier|name|url|previewUrl|thumbnailUrl):\s*(.+?)\s*$", block):
            fields.setdefault(key, value.strip('"'))
        if "identifier" in fields:
            rows.append(fields)
    return rows


def _json(text):
    try:
        return json.loads(text)
    except ValueError:
        return None


def is_stock_psd(url) -> bool:
    """A saved stock PSD is listed with its preview picture, filed under a PSD folder."""
    parts = urlsplit(url or "")
    return parts.path.startswith(("/free-psd/", "/premium-psd/"))


def _file_name(url: str) -> str:
    return urlsplit(url).path.rsplit("/", 1)[-1]


def find_stock_psd(url: str, title: str = ""):
    """The stock item behind a saved preview. Returns (stock id, title)."""
    name = _file_name(url)
    words = re.sub(r"_[\d-]+\.\w+$", "", name).replace("-", " ")[:100]
    queries = dict.fromkeys(q for q in (title.strip()[:100], words) if q)
    for query, page in ((q, p) for q in queries for p in (1, 2, 3)):
        structured, text = call("stock_search", {"query": query, "content_type": "psd", "page": page})
        data = structured if isinstance(structured, dict) else _json(text)
        for item in (data or {}).get("items", []):
            if _file_name(item.get("previewUrl", "")) == name:
                return int(item["id"]), str(item.get("title") or words)
    raise ValueError("Could not find the original PSD in Magnific stock. Download it there and upload it under Scenes.")


def stock_source(stock_id: int, path, limit: int):
    """Download the layered original (a ZIP) of a stock PSD to path."""
    structured, text = call("stock_download", {"id": stock_id, "type": "psd", "format": "source"})
    data = structured if isinstance(structured, dict) else _json(text)
    url = (data or {}).get("downloadUrl", "")
    if urlsplit(url).scheme != "https":
        raise ValueError("Magnific did not give a download link for that PSD.")
    size = 0
    with httpx.Client(timeout=120, follow_redirects=True) as client, client.stream("GET", url) as r:
        if r.status_code != 200:
            raise ValueError(f"Magnific's download failed ({r.status_code}).")
        with open(path, "wb") as out:
            for chunk in r.iter_bytes(1 << 20):
                size += len(chunk)
                if size > limit:
                    raise ValueError("That PSD is too large.")
                out.write(chunk)


def mockups_folder():
    """The person's Magnific project called "Mockups", if there is one."""
    structured, text = call("folders_list", {"depth": 3})
    data = structured if isinstance(structured, dict) else _json(text)
    if isinstance(data, dict):
        rows, queue_ = [], list(data.get("items", []))
        while queue_:
            node = queue_.pop(0)
            rows.append((node.get("reference"), str(node.get("name", ""))))
            queue_ += node.get("children") or []
    else:                                     # Magnific answers this one as indented text
        rows = re.findall(r"reference: (\S+)[ \t]*\n[ \t]*name: ([^\n]+)", text or "")
    for reference, name in rows:
        if name.strip().strip('"').lower() in ("mockups", "mockup"):
            return reference
    return None


def library(query: str = "", page: int = 1, scope: str = "mockups"):
    args = {"fileType": "image", "perPage": 24, "page": max(page, 1), "full": True}
    if query:
        args["query"] = query[:100]
    folder = mockups_folder() if scope == "mockups" else None
    if folder:
        args.update({"from": "project-root", "reference": folder})
    return [{"id": r["identifier"], "name": r.get("name") or r["identifier"],
             "thumb": r.get("thumbnailUrl") or r.get("previewUrl"),
             "psd": is_stock_psd(r.get("url"))}
            for r in parse_items(*call("creations_search", args))]


def _download(url: str) -> bytes:
    host = urlsplit(url).hostname or ""
    if urlsplit(url).scheme != "https":
        raise ValueError("Magnific returned an unexpected address.")
    with httpx.Client(timeout=60, follow_redirects=True) as client, client.stream("GET", url) as r:
        r.raise_for_status()
        data = bytearray()
        for chunk in r.iter_bytes():
            data += chunk
            if len(data) > 60_000_000:
                raise ValueError(f"File from {host} is too large.")
    return bytes(data)


def fetch_creation(identifier: str):
    rows = parse_items(*call("creations_get", {"creationIdentifier": identifier}))
    if not rows or not rows[0].get("url"):
        raise ValueError("Magnific has no file for that item yet.")
    return rows[0], _download(rows[0]["url"])


def generate(prompt: str, aspect: str = "4:3") -> str:
    """Make one image (uses Magnific credits). Returns the creation identifier once finished."""
    structured, text = call("images_generate", {"prompt": prompt[:1500], "aspectRatio": aspect, "count": 1})
    match = re.search(r'identifier"?\s*[:=]\s*"?([A-Za-z0-9_-]{6,})', json.dumps(structured) if structured else text)
    if not match:
        raise ValueError(f"Magnific did not start the image: {text[:200]}")
    identifier = match.group(1)
    for _ in range(8):
        structured, text = call("creations_wait", {"creationIdentifiers": [identifier], "timeoutSeconds": 45})
        blob = (json.dumps(structured) if structured else text).lower()
        if re.search(r'status"?\s*:\s*"?(failed|error)', blob):
            raise ValueError("Magnific could not make that image.")
        if not re.search(r'status"?\s*:\s*"?(pending|processing|in_progress|queued|running)', blob):
            return identifier
    raise ValueError("Magnific is taking too long. The image will appear in your Magnific library.")
