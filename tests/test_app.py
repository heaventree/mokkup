import os, tempfile

os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="test-password-123",
                  API_TOKEN="t" * 32, PUBLIC_URL="http://testserver")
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
