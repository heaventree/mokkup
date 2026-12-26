# Heaventree Mockup Engine

Puts screenshots of a live website into layered PSD device mockups.

- Upload PSDs whose screens are smart objects; each becomes a reusable scene.
- Enter a site address; sample pages are found and captured at desktop, tablet and phone sizes.
- Keep the original background or use a colour, gradient, image, Magnific-generated image or transparency.
- Pull results into WordPress (`wordpress/heaventree-mockups`), or drive everything over MCP (`/mcp/`).

## Deploy (Dokploy, Docker Compose)

Set `ADMIN_PASSWORD` (10+ characters), `API_TOKEN` (24+ random characters) and `PUBLIC_URL`,
route the domain to service `mokkup` port 8000. Data lives in the `mokkup-data` volume.

## Connect

- **WordPress:** zip `wordpress/heaventree-mockups`, install it, then Settings > Heaventree Mockups.
- **MCP:** add `<PUBLIC_URL>/mcp` as a custom connector and approve with the app password.
  Tools that only take a header can send `Authorization: Bearer <API_TOKEN>`.
- **Magnific:** Connect tab > Connect Magnific.

## Limits

- Curved screens and watch faces are left as designed.
- Pages behind a login cannot be captured.
- One job runs at a time.

## Develop

    pip install -r requirements.txt pytest && playwright install chromium
    python -m pytest
