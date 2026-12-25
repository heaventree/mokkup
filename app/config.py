import os, pathlib, secrets

DATA = pathlib.Path(os.environ.get("DATA_DIR", "/data"))
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
API_TOKEN = os.environ.get("API_TOKEN", "")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "http://localhost:8000").rstrip("/")
ALLOW_PRIVATE = os.environ.get("ALLOW_PRIVATE_URLS") == "1"   # tests only
MAX_PSD_MB = int(os.environ.get("MAX_PSD_MB", "400"))
MAX_PAGES = 12


def init():
    if len(ADMIN_PASSWORD) < 10 or len(API_TOKEN) < 24:
        raise SystemExit("Set ADMIN_PASSWORD (10+ chars) and API_TOKEN (24+ chars).")
    for sub in ("scenes", "jobs", "images", "uploads"):
        (DATA / sub).mkdir(parents=True, exist_ok=True)


def secret_key() -> bytes:
    path = DATA / ".secret"
    if not path.exists():
        path.write_bytes(secrets.token_bytes(32))
        path.chmod(0o600)
    return path.read_bytes()
