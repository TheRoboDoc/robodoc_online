from logging import Logger, getLogger
from pathlib import Path
from typing import BinaryIO

import markdown
import nh3
from markupsafe import Markup

from site_files import open_regular_file, read_limited


MAX_MARKDOWN_BYTES: int = 2 * 1024 * 1024
LOGGER: Logger = getLogger(__name__)
TAGS: set[str] = set(nh3.ALLOWED_TAGS) | {
    "audio", "details", "figcaption", "figure", "kbd", "samp", "source", "summary", "video",
}
ATTRIBUTES: dict[str, set[str]] = {
    **{name: set(values) for name, values in nh3.ALLOWED_ATTRIBUTES.items()},
    "*": {"class", "id", "title"},
    "audio": {"controls", "preload", "src"},
    "source": {"src", "type"},
    "video": {"controls", "height", "poster", "preload", "src", "width"},
    "td": {"align", "colspan", "rowspan"},
    "th": {"align", "colspan", "rowspan", "scope"},
}


def render_markdown(root: Path, *parts: str) -> Markup | None:
    '''Read and sanitize a Markdown page or description for display.'''
    try:
        stream: BinaryIO
        with open_regular_file(root, *parts) as stream:
            source: str = read_limited(stream, MAX_MARKDOWN_BYTES).decode("utf-8-sig")
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, ValueError) as error:
        LOGGER.warning("Cannot read Markdown file %r (%s).", parts, type(error).__name__)
        return None

    try:
        html: str = markdown.markdown(
            source,
            extensions=["extra", "sane_lists", "toc"],
            extension_configs={"tables": {"use_align_attribute": True}},
        )
    except RecursionError:
        LOGGER.warning("Markdown file %r is nested too deeply.", parts)
        return None

    clean: str = nh3.clean(
        html,
        tags=TAGS,
        attributes=ATTRIBUTES,
        url_schemes={"http", "https", "mailto", "tel"},
    )
    return Markup(clean)
