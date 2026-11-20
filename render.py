from pathlib import Path

import markdown
from markupsafe import Markup


def render_markdown(filepath: Path) -> Markup:
    source = filepath.read_text(encoding="utf-8-sig")
    return Markup(markdown.markdown(source, extensions=["extra", "sane_lists", "toc"]))
