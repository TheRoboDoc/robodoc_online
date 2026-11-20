from pathlib import Path
from stat import S_IFREG
from urllib.parse import quote_from_bytes

from flask import Flask, Response, abort, make_response, redirect, render_template, request, url_for
from markupsafe import Markup

from file_responses import serve_file
from nav import MAX_PAGE_DEPTH, Page, build_nav, page_name
from releases import Release, release_catalog
from render import render_markdown
from site_files import content_path, has_file_type


INLINE_ASSETS: dict[str, str] = {
    ".apng": "image/apng",
    ".avif": "image/avif",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".mp3": "audio/mpeg",
    ".mp4": "video/mp4",
    ".ogg": "audio/ogg",
    ".wav": "audio/wav",
    ".webm": "video/webm",
}
STATIC_ASSETS: dict[str, str] = {
    **INLINE_ASSETS,
    ".css": "text/css",
    ".json": "application/json",
    ".otf": "font/otf",
    ".ttf": "font/ttf",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}


def page_url(path: tuple[str, ...]) -> str:
    '''Build the canonical route for a Markdown page.'''
    return url_for("serve_page", path="/".join(path) + "/" if path else "")


def redirect_to_page(path: tuple[str, ...]) -> Response:
    '''Redirect to the canonical page while preserving its query string.'''
    location: str = page_url(path)
    if request.query_string:
        query: str = quote_from_bytes(request.query_string, safe="!$&'()*+,-./:;=?@_~%[]")
        location += "?" + query
    return redirect(location, code=308)


def serve_asset(root: Path, parts: tuple[str, ...], media_types: dict[str, str] = INLINE_ASSETS) -> Response:
    '''Serve an asset inline only when its media type is safe for this use.'''
    mimetype: str | None = media_types.get(Path(parts[-1]).suffix.lower())
    response: Response = serve_file(root, parts, mimetype or "application/octet-stream", attachment=mimetype is None)
    if mimetype == "image/svg+xml":
        response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    return response


def navigation_trail(nav: list[Page], path: tuple[str, ...]) -> tuple[list[Page], list[Page]]:
    '''Find the visible breadcrumbs and child pages for a content route.'''
    children: list[Page] = nav
    breadcrumbs: list[Page] = []
    for depth in range(1, len(path) + 1):
        ancestor: tuple[str, ...] = path[:depth]
        page: Page | None = next((item for item in children if item.path == ancestor), None)
        if page is None:
            continue
        breadcrumbs.append(page)
        children = page.children
    return breadcrumbs, children


def register_routes(app: Flask) -> None:
    '''Register the content pages, protected site assets, and lightweight error page.'''
    root: Path = app.config["CONTENT_DIR"]
    static_root: Path = Path(app.root_path).resolve() / "static"
    app.jinja_env.globals["page_url"] = page_url

    @app.get("/_site/<path:filename>", endpoint="static")
    def serve_static(filename: str) -> Response:
        '''Serve the bundled stylesheet, fonts, and artwork.'''
        parts: tuple[str, ...] = tuple(filename.split("/"))
        return serve_asset(static_root, parts, STATIC_ASSETS)

    @app.get("/", defaults={"path": ""})
    @app.get("/<path:path>", strict_slashes=False)
    def serve_page(path: str) -> Response:
        '''Render the requested Markdown page or serve its adjacent asset.'''
        parts: tuple[str, ...] = tuple(path.removesuffix("/").split("/")) if path else ()
        if len(parts) > MAX_PAGE_DEPTH:
            abort(404)

        target: Path | None = content_path(root, *parts)
        if target is None:
            abort(404)
        if parts and has_file_type(target, S_IFREG) and not path.endswith("/"):
            if parts[-1].casefold() == "content.md":
                return redirect_to_page(target.parent.relative_to(root).parts)
            return serve_asset(root, parts)

        source: Path | None = content_path(root, *parts, "content.md")
        if source is None or not has_file_type(source, S_IFREG):
            if len(parts) > 1 and parts[0] == "static" and not path.endswith("/"):
                return serve_static("/".join(parts[1:]))
            abort(404)

        actual_path: tuple[str, ...] = source.parent.relative_to(root).parts
        if parts and (not path.endswith("/") or parts != actual_path):
            return redirect_to_page(actual_path)

        content: Markup | None = render_markdown(root, *parts, "content.md")
        if content is None:
            abort(404)
        nav: list[Page] = build_nav(root)
        breadcrumbs: list[Page]
        children: list[Page]
        breadcrumbs, children = navigation_trail(nav, parts)

        releases: list[Release] | None = release_catalog(app.config["RELEASES_DIR"]) if parts == ("downloads",) else None
        descriptions: dict[str, Markup] = {}
        for release in releases or ():
            description: Markup | None = render_markdown(root, "downloads", release.program, "description.md")
            if description is not None:
                descriptions[release.program] = description

        response: Response = make_response(render_template(
            "page.html",
            title=page_name(parts),
            content=content,
            nav=nav,
            current=parts,
            breadcrumbs=breadcrumbs,
            children=children,
            releases=releases,
            descriptions=descriptions,
        ))
        if releases is not None:
            response.cache_control.no_cache = True
        return response

    @app.errorhandler(404)
    def not_found(error: Exception) -> tuple[str, int]:
        '''Show the site's error page without scanning the content tree.'''
        return render_template("404.html", title="Page not found", current=None, nav=[]), 404
