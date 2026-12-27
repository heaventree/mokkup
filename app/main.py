import contextlib, hashlib, hmac, io, pathlib, shutil, time
from collections import deque
from fastapi import Depends, FastAPI, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from starlette.routing import Route
from pydantic import AnyHttpUrl, BaseModel
from mcp.server.auth.routes import create_auth_routes, create_protected_resource_routes
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from . import config, db, jobs, capture, render, service, magnific, oauth
from .mcp_server import mcp

config.init()
STATIC = pathlib.Path(__file__).parent / "static"
mcp_app = mcp.streamable_http_app()
Image.MAX_IMAGE_PIXELS = 60_000_000


@contextlib.asynccontextmanager
async def lifespan(_):
    jobs.start()
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="Heaventree Mockup Engine", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def _cookie_value(exp: int) -> str:
    key = config.secret_key() + config.ADMIN_PASSWORD.encode()     # new password = signed out
    return f"{exp}.{hmac.new(key, str(exp).encode(), hashlib.sha256).hexdigest()}"


def _token_ok(request: Request) -> bool:
    header = request.headers.get("authorization", "")
    return header.startswith("Bearer ") and hmac.compare_digest(header[7:].encode(), config.API_TOKEN.encode())


def _session_ok(request: Request) -> bool:
    value = request.cookies.get("session", "")
    exp = value.split(".")[0]
    return exp.isdigit() and int(exp) > time.time() and hmac.compare_digest(value.encode(), _cookie_value(int(exp)).encode())


def auth(request: Request):
    if _token_ok(request):
        return
    if not _session_ok(request):
        raise HTTPException(401, "Sign in required.")
    # cookie-authenticated writes must come from our own page
    if request.method not in ("GET", "HEAD") and request.headers.get("x-requested-with") != "mockups":
        raise HTTPException(403, "Bad request origin.")


@app.middleware("http")
async def guard_mcp_and_headers(request: Request, call_next):
    path = request.url.path
    if path == "/mcp" or path.startswith("/mcp/"):
        header = request.headers.get("authorization", "")
        if not (_token_ok(request) or (header.startswith("Bearer ") and oauth.access_ok(header[7:]))):
            hint = f'Bearer resource_metadata="{config.PUBLIC_URL}/.well-known/oauth-protected-resource/mcp"'
            return JSONResponse({"error": "Sign in required."}, 401, {"WWW-Authenticate": hint})
        if path == "/mcp":
            request.scope["path"] = "/mcp/"       # accept the address with or without the slash
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data: blob: https:; frame-ancestors 'none'"
    return response


@app.exception_handler(ValueError)
async def bad_value(_, exc):
    return JSONResponse({"detail": str(exc)}, 400)


@app.get("/health")
def health():
    return {"ok": True}


_failures: deque = deque(maxlen=50)


class Login(BaseModel):
    password: str


def _check_password(password: str):
    now = time.time()
    if len([t for t in _failures if now - t < 600]) >= 10:
        raise HTTPException(429, "Too many attempts. Wait ten minutes.")
    if not hmac.compare_digest(password.encode(), config.ADMIN_PASSWORD.encode()):
        _failures.append(now)
        raise HTTPException(401, "Wrong password.")


@app.post("/api/login")
def login(body: Login, response: Response):
    now = time.time()
    _check_password(body.password)
    response.set_cookie("session", _cookie_value(int(now) + 14 * 86400), max_age=14 * 86400, httponly=True,
                        samesite="strict", secure=config.PUBLIC_URL.startswith("https"))
    return {"ok": True}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie("session")
    return {"ok": True}


@app.get("/api/connect", dependencies=[Depends(auth)])
def connect(request: Request):
    return {"url": config.PUBLIC_URL, "token": config.API_TOKEN, "mcp": f"{config.PUBLIC_URL}/mcp"}


@app.get("/api/scenes", dependencies=[Depends(auth)])
def list_scenes():
    return db.all_("scenes")


def _save_upload(file: UploadFile, dest: pathlib.Path, max_mb: int):
    size = 0
    with open(dest, "wb") as out:
        while chunk := file.file.read(1 << 20):
            size += len(chunk)
            if size > max_mb * (1 << 20):
                out.close()
                dest.unlink()
                raise HTTPException(413, f"File is larger than {max_mb} MB.")
            out.write(chunk)


@app.post("/api/scenes", dependencies=[Depends(auth)])
def add_scene(file: UploadFile):
    name = pathlib.Path(file.filename or "scene.psd").stem[:80]
    if not (file.filename or "").lower().endswith((".psd", ".psb")):
        raise HTTPException(400, "Upload a .psd file.")
    scene = db.put("scenes", {"name": name, "status": "importing", "screens": []})
    path = config.DATA / "uploads" / f"{scene['id']}.psd"
    _save_upload(file, path, config.MAX_PSD_MB)
    with open(path, "rb") as fh:
        if fh.read(4) != b"8BPS":
            path.unlink()
            db.delete("scenes", scene["id"])
            raise HTTPException(400, "That is not a Photoshop file.")
    jobs.submit({"type": "import", "scene_id": scene["id"]})
    return scene


class SceneEdit(BaseModel):
    name: str | None = None
    screens: list[dict] | None = None


@app.patch("/api/scenes/{scene_id}", dependencies=[Depends(auth)])
def edit_scene(scene_id: str, body: SceneEdit):
    scene = db.get("scenes", scene_id)
    if not scene:
        raise HTTPException(404)
    if body.name:
        scene["name"] = body.name[:80]
    for screen, change in zip(scene["screens"], body.screens or []):
        screen["enabled"] = bool(change.get("enabled", screen["enabled"]))
        if change.get("kind") in ("desktop", "tablet", "phone"):
            screen["kind"] = change["kind"]
    return db.put("scenes", scene)


@app.delete("/api/scenes/{scene_id}", dependencies=[Depends(auth)])
def delete_scene(scene_id: str):
    scene = db.get("scenes", scene_id)
    if scene:
        db.delete("scenes", scene["id"])
        shutil.rmtree(config.DATA / "scenes" / scene["id"], ignore_errors=True)
    return {"ok": True}


@app.post("/api/scenes/{scene_id}/reread", dependencies=[Depends(auth)])
def reread_scene(scene_id: str):
    scene = db.get("scenes", scene_id)
    if not scene or not jobs.source_psd(scene["id"]).exists():
        raise HTTPException(404, "The original PSD is not stored. Upload it again.")
    db.put("scenes", {**scene, "status": "importing"})
    jobs.submit({"type": "import", "scene_id": scene["id"]})
    return {"ok": True}


@app.get("/api/scenes/{scene_id}/thumb", dependencies=[Depends(auth)])
def scene_thumb(scene_id: str):
    scene = db.get("scenes", scene_id)
    path = config.DATA / "scenes" / scene["id"] / "thumb.jpg" if scene else None
    if not path or not path.exists():
        raise HTTPException(404)
    return FileResponse(path, headers={"Cache-Control": "private, max-age=3600"})


class Preview(BaseModel):
    scene_id: str
    background: dict = {"type": "original"}


@app.post("/api/preview", dependencies=[Depends(auth)])
def preview(body: Preview):
    scene = db.get("scenes", body.scene_id)
    if not scene or scene.get("status") != "ready":
        raise HTTPException(404)
    img = render.render(scene, {}, body.background, 1100, jobs.upload_path(body.background.get("upload_id")))
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=80)
    return Response(buf.getvalue(), media_type="image/webp")


@app.post("/api/backgrounds", dependencies=[Depends(auth)])
def add_background(file: UploadFile):
    id_ = db.new_id()
    raw = config.DATA / "uploads" / f"{id_}.raw"
    _save_upload(file, raw, 30)
    try:
        img = Image.open(raw).convert("RGB")
        img.thumbnail((6000, 6000))
        img.save(config.DATA / "uploads" / f"{id_}.jpg", quality=92)
    except Exception:
        raise HTTPException(400, "That file is not a usable image.")
    finally:
        raw.unlink(missing_ok=True)
    return db.put("uploads", {"id": id_, "file": f"{id_}.jpg", "name": (file.filename or "")[:80]})


class Discover(BaseModel):
    url: str


@app.post("/api/discover", dependencies=[Depends(auth)])
def discover(body: Discover):
    try:
        return capture.discover(body.url)
    except ValueError:
        raise
    except Exception:
        raise HTTPException(400, "Could not reach that website.")


class Generate(BaseModel):
    url: str = ""
    pages: list[dict | str] | None = None
    scene_ids: list[str] | None = None
    background: dict | None = None
    mode: str = "pages"
    name: str = ""
    width: int = 2400
    format: str = "webp"
    max_pages: int = 4


@app.post("/api/jobs", dependencies=[Depends(auth)])
def create_job(body: Generate):
    return service.create_job(**body.model_dump())


@app.get("/api/jobs/{job_id}", dependencies=[Depends(auth)])
def get_job(job_id: str):
    job = db.get("jobs", job_id)
    if not job:
        raise HTTPException(404)
    job["results"] = [service.image_out(i) for i in (db.get("images", x) for x in job["images"]) if i]
    return job


@app.get("/api/images", dependencies=[Depends(auth)])
def images(search: str = "", limit: int = 100):
    return service.list_images(search, max(1, min(limit, 500)))


class Rename(BaseModel):
    title: str


@app.patch("/api/images/{image_id}", dependencies=[Depends(auth)])
def rename_image(image_id: str, body: Rename):
    return service.rename_image(image_id, body.title)


@app.delete("/api/images/{image_id}", dependencies=[Depends(auth)])
def delete_image(image_id: str):
    image = db.get("images", image_id)
    if image:
        db.delete("images", image["id"])
        for name in (f"{image['id']}.{image['format']}", f"{image['id']}.thumb.webp"):
            (config.DATA / "images" / name).unlink(missing_ok=True)
    return {"ok": True}


@app.get("/files/{image_id}")
def image_file(image_id: str, request: Request, exp: str = "", sig: str = "", thumb: int = 0, download: int = 0):
    if not (service.verify(image_id, exp, sig) or _token_ok(request) or _session_ok(request)):
        raise HTTPException(403)
    image = db.get("images", image_id)
    if not image:
        raise HTTPException(404)
    name = f"{image['id']}.thumb.webp" if thumb else f"{image['id']}.{image['format']}"
    return FileResponse(config.DATA / "images" / name, filename=service.filename(image) if download else None)


@app.get("/api/magnific", dependencies=[Depends(auth)])
def magnific_status():
    return {"connected": magnific.connected()}


@app.post("/api/magnific/connect", dependencies=[Depends(auth)])
def magnific_connect():
    return {"url": magnific.start_connect()}


@app.get("/api/magnific/callback")
def magnific_callback(code: str = "", state: str = ""):
    # reached by redirect from Magnific; protected by the one-time state value
    if not magnific.finish_connect(code, state):
        return Response("Sign-in expired. Go back and press Connect again.", 400)
    time.sleep(3)
    return RedirectResponse("/#connect", 303)


@app.post("/api/magnific/disconnect", dependencies=[Depends(auth)])
def magnific_disconnect():
    magnific.disconnect()
    return {"ok": True}


@app.get("/api/magnific/library", dependencies=[Depends(auth)])
def magnific_library(search: str = "", page: int = 1, scope: str = "mockups"):
    return magnific.library(search, page, scope)


class Creation(BaseModel):
    id: str


@app.post("/api/magnific/import", dependencies=[Depends(auth)])
def magnific_import(body: Creation):
    return service.import_from_magnific(body.id)


@app.post("/api/magnific/scene", dependencies=[Depends(auth)])
def magnific_scene(body: Creation):
    return service.scene_from_magnific(body.id)


class Prompt(BaseModel):
    prompt: str


@app.post("/api/magnific/background", dependencies=[Depends(auth)])
def magnific_make_background(body: Prompt):
    if not body.prompt.strip():
        raise ValueError("Describe the background first.")
    return service.magnific_background(body.prompt.strip())


_issuer = AnyHttpUrl(config.PUBLIC_URL)
_resource = create_protected_resource_routes(AnyHttpUrl(f"{config.PUBLIC_URL}/mcp"), [_issuer], [oauth.SCOPE],
                                             "Heaventree Mockup Engine")
app.router.routes.extend(create_auth_routes(
    oauth.Provider(), _issuer,
    client_registration_options=ClientRegistrationOptions(enabled=True, valid_scopes=[oauth.SCOPE],
                                                          default_scopes=[oauth.SCOPE]),
    revocation_options=RevocationOptions(enabled=True)))
app.router.routes.extend(_resource)
app.router.routes.append(Route("/.well-known/oauth-protected-resource", _resource[0].endpoint, methods=["GET", "OPTIONS"]))


@app.get("/oauth/consent", response_class=HTMLResponse)
def consent(req: str = ""):
    page = oauth.consent_page(req)
    return HTMLResponse(page or "This sign-in expired. Start again from your assistant.", 200 if page else 400)


@app.post("/oauth/consent")
def consent_submit(req: str = Form(""), password: str = Form("")):
    if not oauth.consent_page(req):
        return HTMLResponse("This sign-in expired. Start again from your assistant.", 400)
    try:
        _check_password(password)
    except HTTPException as exc:
        return HTMLResponse(oauth.consent_page(req, exc.detail), exc.status_code)
    return RedirectResponse(oauth.approve(req), 303)


app.mount("/mcp", mcp_app)
app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
