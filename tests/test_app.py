import os, tempfile

os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="test-password-123",
                  API_TOKEN="t" * 32, PUBLIC_URL="http://localhost")
os.environ.pop("ALLOW_PRIVATE_URLS", None)

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import capture, config, guard, magnific, render, service
from app.main import app

AUTH = {"Authorization": "Bearer " + "t" * 32}


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_api_needs_sign_in(client):
    for path in ("/api/scenes", "/api/images", "/api/connect", "/api/magnific"):
        assert client.get(path).status_code == 401
    assert client.post("/mcp/", json={}).status_code == 401
    assert client.get("/files/abc").status_code == 403


def test_login_and_origin_check(client):
    assert client.post("/api/login", json={"password": "nope"}).status_code == 401
    assert client.post("/api/login", json={"password": "test-password-123"}).status_code == 200
    assert client.get("/api/scenes").status_code == 200
    assert client.post("/api/discover", json={"url": "x"}).status_code == 403   # no X-Requested-With
    client.cookies.clear()


def test_signed_image_links():
    query = dict(p.split("=") for p in service.sign("abc").split("&"))
    assert service.verify("abc", query["exp"], query["sig"])
    assert not service.verify("abd", query["exp"], query["sig"])
    assert not service.verify("abc", "1", query["sig"])


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://localhost/", "http://10.0.0.1/",
                                 "http://169.254.169.254/latest", "http://[::1]/", "http://[::ffff:127.0.0.1]/"])
def test_private_addresses_are_refused(url):
    with httpx.Client(proxy=guard.proxy_url(), trust_env=False) as c:
        assert c.get(url).status_code == 403


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com", "http://user:pw@example.com"])
def test_bad_urls(url):
    with pytest.raises(ValueError):
        capture.normalise(url)


def test_mcp_lists_tools(client):
    headers = {**AUTH, "Accept": "application/json, text/event-stream"}
    r = client.post("/mcp/", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {t["name"] for t in r.json()["result"]["tools"]}
    assert {"create_mockups", "get_job", "list_images", "import_from_magnific"} <= names


def test_backgrounds():
    g = render.make_background({"type": "gradient", "color": "#000000", "color2": "#ffffff", "angle": 90}, 100, 20)
    assert g[10, 0].mean() < 0.05 and g[10, -1].mean() > 0.95
    c = render.make_background({"type": "color", "color": "not-a-colour"}, 4, 4)
    assert c.shape == (4, 4, 3)


def test_magnific_listing_parser():
    text = 'items[2]:\n  - identifier: aaa111\n    name: "One"\n    thumbnailUrl: https://x/1.jpg\n  - identifier: bbb222\n    name: Two\n'
    rows = magnific.parse_items(None, text)
    assert [r["identifier"] for r in rows] == ["aaa111", "bbb222"]
    assert rows[0]["thumbnailUrl"] == "https://x/1.jpg"


def test_magnific_full_listing_keeps_the_file_address():
    text = ('items[1]:\n  - identifier: ccc333\n    status: completed\n    url: "https://x/full.png?token=a"\n'
            '    thumbnailUrl: "https://x/t.png"\n    webUrl: "https://x/page"\n')
    assert magnific.parse_items(None, text)[0]["url"] == "https://x/full.png?token=a"


def test_connector_sign_in(client):
    import base64, hashlib, secrets
    from urllib.parse import parse_qs, urlsplit

    first = client.post("/mcp", json={})
    assert first.status_code == 401 and "resource_metadata" in first.headers["www-authenticate"]
    for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
        assert client.get(path).json()["resource"] == "http://localhost/mcp"
    meta = client.get("/.well-known/oauth-authorization-server").json()
    assert meta["registration_endpoint"] == "http://localhost/register"

    callback = "https://claude.ai/api/mcp/auth_callback"
    reg = client.post("/register", json={"redirect_uris": [callback], "token_endpoint_auth_method": "none",
                                         "grant_types": ["authorization_code", "refresh_token"],
                                         "response_types": ["code"], "client_name": "<b>x</b>"}).json()
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    start = client.get("/authorize", follow_redirects=False, params={
        "client_id": reg["client_id"], "response_type": "code", "redirect_uri": callback,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": "s1"})
    req = parse_qs(urlsplit(start.headers["location"]).query)["req"][0]
    assert "<b>x</b>" not in client.get("/oauth/consent", params={"req": req}).text
    assert client.post("/oauth/consent", data={"req": req, "password": "wrong"}).status_code == 401
    done = client.post("/oauth/consent", data={"req": req, "password": "test-password-123"}, follow_redirects=False)
    answer = parse_qs(urlsplit(done.headers["location"]).query)
    assert done.headers["location"].startswith(callback) and answer["state"] == ["s1"]

    grant = {"grant_type": "authorization_code", "code": answer["code"][0], "client_id": reg["client_id"],
             "redirect_uri": callback}
    assert client.post("/token", data={**grant, "code_verifier": "x" * 50}).status_code == 400
    tokens = client.post("/token", data={**grant, "code_verifier": verifier}).json()
    assert client.post("/token", data={**grant, "code_verifier": verifier}).status_code == 400   # one use only

    def tools(token):
        return client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                           headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"})

    assert tools(tokens["access_token"]).status_code == 200
    assert tools(tokens["refresh_token"]).status_code == 401
    assert client.get("/api/connect", headers={"Authorization": f"Bearer {tokens['access_token']}"}).status_code == 401
    again = client.post("/token", data={"grant_type": "refresh_token", "client_id": reg["client_id"],
                                        "refresh_token": tokens["refresh_token"]}).json()
    assert tools(again["access_token"]).status_code == 200
    assert tools(tokens["access_token"]).status_code == 401


def test_painted_checkerboard_is_treated_as_background():
    from psd_tools import PSDImage
    from app import scenes

    W, H = 800, 600
    yy, xx = np.mgrid[0:H, 0:W]
    squares = np.where((xx // 20 + yy // 20) % 2, 215, 255).astype(np.uint8)[:, W // 2:]
    psd = PSDImage.new("RGB", (W, H))
    psd.create_pixel_layer(Image.new("RGBA", (W, H), "white"), name="Layer 1")
    psd.create_pixel_layer(Image.fromarray(squares).convert("RGBA"), name="Layer 2", left=W // 2, top=0)
    device = psd.create_pixel_layer(Image.new("RGBA", (300, 200), (30, 30, 30, 255)), name="Laptop", left=250, top=200)

    background = scenes._background_layers(psd, [device], W, H)
    assert [l.name for l in background] == ["Layer 1", "Layer 2"]
    exact = scenes._exact_background(psd, background, W, H)
    matte = scenes._matte(psd, W, H, background)
    assert matte[300, 400] == 1 and matte[50, 700] == 0
    assert scenes._is_patterned(exact, matte)
    assert not scenes._is_patterned(np.ones((H, W, 3), np.float32), matte)


def test_file_names_come_from_the_title():
    assert service.filename({"title": "heaventree.ie - Web Design", "format": "webp"}) == "heaventree-ie-web-design.webp"
    assert service.filename({"title": "???", "format": "png"}) == "mockup.png"


def test_saved_stock_psd_is_matched_and_unpacked(tmp_path, monkeypatch):
    from app import jobs, magnific
    import zipfile

    url = "https://img.magnific.com/premium-psd/laptop-mock-up-black-room_110893-1668.jpg"
    assert magnific.is_stock_psd(url)
    assert not magnific.is_stock_psd("https://img.magnific.com/premium-vector/a_1-2.jpg")

    def fake_call(tool, args):
        assert args["query"] == "laptop mock up black room"
        return {"items": [{"id": 1, "previewUrl": "https://x/free-psd/other_1-2.jpg"},
                          {"id": 5141137, "title": "Laptop", "previewUrl": url}]}, ""
    monkeypatch.setattr(magnific, "call", fake_call)
    assert magnific.find_stock_psd(url) == (5141137, "Laptop")

    archive = tmp_path / "a.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("license.txt", "x")
        z.writestr("../evil/small.psd", "1")
        z.writestr("mockup/big.psd", "12345")
    jobs.extract_psd(archive, tmp_path / "out.psd", 100)
    assert (tmp_path / "out.psd").read_text() == "12345"


def test_library_reads_the_mockups_folder(monkeypatch):
    from app import magnific

    seen = []

    def fake_call(tool, args):
        if tool == "folders_list":
            return {"items": [{"name": "Personal", "reference": "p", "children": [{"name": "MOCKUPS", "reference": "m"}]}]}, ""
        seen.append(args)
        return {"items": [{"identifier": "a", "url": "https://img.magnific.com/free-psd/a_1-2.jpg"}]}, ""
    monkeypatch.setattr(magnific, "call", fake_call)
    assert magnific.library()[0]["psd"]
    assert seen[-1]["from"] == "project-root" and seen[-1]["reference"] == "m"
    magnific.library(scope="all")
    assert "reference" not in seen[-1]
    text = "items[2]:\n  - reference: p\n    name: Personal\n  - reference: t\n    name: MOCKUPS\n    type: project\n"
    monkeypatch.setattr(magnific, "call", lambda tool, args: (None, text))
    assert magnific.mockups_folder() == "t"
