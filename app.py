from pathlib import Path

from flask import Flask

from routes import register_routes


def create_app(content_dir: Path | None = None) -> Flask:
    app = Flask(__name__, static_url_path="/_site")
    app.config["CONTENT_DIR"] = (content_dir or Path(app.root_path) / "content").resolve()
    register_routes(app)
    return app


app = create_app()

if __name__ == "__main__":
    app.run()
