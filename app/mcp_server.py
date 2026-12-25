"""MCP tools so an assistant can create portfolio mockups and fetch them."""
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from . import db, service, capture

mcp = FastMCP(
    "heaventree-mockups", stateless_http=True, json_response=True, streamable_http_path="/",
    # every request needs the bearer token, so the browser-origin allow list is not needed
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    instructions="Create device mockups of a website. list_scenes, then create_mockups, then poll get_job "
                 "until status is done; image URLs are signed and can be uploaded to WordPress by URL.")


@mcp.tool()
def list_scenes() -> list[dict]:
    """Mockup scenes (uploaded PSDs) that can be used."""
    return [{"id": s["id"], "name": s["name"], "devices": [x["kind"] for x in s.get("screens", [])],
             "custom_backgrounds": s.get("background_swappable", False)}
            for s in db.all_("scenes") if s.get("status") == "ready"]


@mcp.tool()
def discover_pages(url: str) -> list[dict]:
    """List sample pages of a website that could be screenshotted."""
    return capture.discover(url)


@mcp.tool()
def create_mockups(url: str, pages: list[str] | None = None, scene_ids: list[str] | None = None,
                   background: dict | None = None, mode: str = "pages", name: str = "",
                   max_pages: int = 4, format: str = "webp", width: int = 2400) -> dict:
    """Start generating mockups. Without `pages`, up to max_pages are picked from the site.

    background: {"type":"original"} | {"type":"color","color":"#112233"} |
    {"type":"gradient","color":"#112233","color2":"#445566","angle":135} | {"type":"transparent"}.
    mode: "pages" = one image per page; "mix" = one image per scene with a different page per device.
    """
    job = service.create_job(url, pages, scene_ids, background, mode, name, width, format, max_pages)
    return {"job_id": job["id"], "pages": [p["url"] for p in job["request"]["pages"]]}


@mcp.tool()
def get_job(job_id: str) -> dict:
    """Progress of a job; includes image URLs once they exist."""
    job = db.get("jobs", job_id)
    if not job:
        raise ValueError("Unknown job.")
    images = [service.image_out(i) for i in (db.get("images", x) for x in job["images"]) if i]
    return {"status": job["status"], "progress": job["progress"], "done": job["done"], "total": job["total"],
            "errors": job["errors"], "images": images}


@mcp.tool()
def list_images(search: str = "", limit: int = 30) -> list[dict]:
    """Finished mockups, newest first, optionally filtered by site or title."""
    return service.list_images(search, max(1, min(limit, 100)))


@mcp.tool()
def import_from_magnific(creation_id: str) -> dict:
    """Copy a mockup made in Magnific (by its creation identifier) into the gallery."""
    return service.import_from_magnific(creation_id)
