from pathlib import Path

from flask import Flask, abort, redirect, render_template, request, send_file, url_for

from nav import build_nav, content_path, page_name
from render import render_markdown


INLINE_ASSETS = {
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


def page_url(path: tuple[str, ...]) -> str:
    return url_for("serve_page", path="/".join(path) + "/" if path else "")


def redirect_to_page(path: tuple[str, ...]):
    location = page_url(path)
    if request.query_string:
        location += "?" + request.query_string.decode("latin-1")
    return redirect(location, code=308)


def serve_asset(target: Path):
    mimetype = INLINE_ASSETS.get(target.suffix.lower())
    response = send_file(target, mimetype=mimetype or "application/octet-stream", as_attachment=mimetype is None)
    response.headers["X-Content-Type-Options"] = "nosniff"
    if mimetype == "image/svg+xml":
        response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    return response


def register_routes(app: Flask) -> None:
    root = app.config["CONTENT_DIR"]
    app.jinja_env.globals["page_url"] = page_url

    @app.route("/", defaults={"path": ""})
    @app.route("/<path:path>", strict_slashes=False, merge_slashes=False)
    def serve_page(path: str):
        parts = tuple(path.removesuffix("/").split("/")) if path else ()
        target = content_path(root, *parts)
        if target is None:
            abort(404)

        if target.is_file() and not path.endswith("/"):
            if parts[-1].casefold() == "content.md":
                return redirect_to_page(target.parent.relative_to(root).parts)
            return serve_asset(target)

        source = content_path(root, *parts, "content.md")
        if source is None or not source.is_file():
            # Keep existing links to bundled site assets working.
            if len(parts) > 1 and parts[0] == "static" and not path.endswith("/"):
                return app.send_static_file("/".join(parts[1:]))
            abort(404)

        actual_path = source.parent.relative_to(root).parts
        if parts and (not path.endswith("/") or parts != actual_path):
            return redirect_to_page(actual_path)

        nav = build_nav(root)
        children = nav
        breadcrumbs = []
        for depth in range(1, len(parts) + 1):
            ancestor = parts[:depth]
            page = next((page for page in children if page.path == ancestor), None)
            if page:
                breadcrumbs.append(page)
                children = page.children

        return render_template(
            "page.html",
            title=page_name(parts),
            content=render_markdown(source),
            nav=nav,
            current=parts,
            breadcrumbs=breadcrumbs,
            children=children,
        )

    @app.errorhandler(404)
    def not_found(error):
        return render_template("404.html", title="Page not found", current=None, nav=build_nav(root)), 404
