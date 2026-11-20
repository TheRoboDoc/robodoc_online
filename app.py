from os import environ
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

from flask import Flask, Response, abort, request

from download_routes import register_downloads
from routes import register_routes


DEFAULT_HOSTS: str = "robodoc.online,www.robodoc.online,localhost,127.0.0.1,[::1]"
CONTENT_SECURITY_POLICY: str = (
    "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
    "style-src 'self'; font-src 'self'; img-src 'self' https:; media-src 'self' https:; manifest-src 'self'"
)


def _hostname(authority: str) -> str | None:
    try:
        parsed: SplitResult = urlsplit(f"//{authority}")
    except ValueError:
        return None
    if parsed.username is not None or parsed.path or parsed.query or parsed.fragment:
        return None
    return parsed.hostname


def create_app(content_dir: Path | None = None, releases_dir: Path | None = None) -> Flask:
    '''Create the site with resolved storage roots and conservative request defaults.'''
    app: Flask = Flask(__name__, static_folder=None)
    host_config: str = environ.get("ROBODOC_TRUSTED_HOSTS", DEFAULT_HOSTS)
    hosts: set[str] = set()
    for value in host_config.split(","):
        if not value.strip():
            continue
        host: str | None = _hostname(value.strip())
        if host is None:
            raise ValueError("ROBODOC_TRUSTED_HOSTS must contain hostnames.")
        hosts.add(host)
    if not hosts:
        raise ValueError("ROBODOC_TRUSTED_HOSTS must contain at least one hostname.")

    default_releases: Path = Path(environ.get("ROBODOC_RELEASES_DIR") or Path(app.instance_path) / "releases")
    app.config.update(
        CONTENT_DIR=(content_dir or Path(app.root_path) / "content").resolve(),
        RELEASES_DIR=(releases_dir or default_releases).resolve(),
        MAX_CONTENT_LENGTH=65_536,
    )
    app.url_map.merge_slashes = False

    @app.before_request
    def validate_request() -> None:
        '''Check the host and reject request bodies on this read-only site.'''
        if _hostname(request.host) not in hosts:
            abort(400)
        if request.content_length not in (None, 0) or request.headers.get("Transfer-Encoding"):
            abort(413)

    @app.after_request
    def add_security_headers(response: Response) -> Response:
        '''Apply browser protections to normal and error responses.'''
        response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        if request.is_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    register_downloads(app)
    register_routes(app)
    return app


app: Flask = create_app()

if __name__ == "__main__":
    app.run()
