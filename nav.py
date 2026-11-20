from dataclasses import dataclass
from pathlib import Path


@dataclass
class Page:
    path: tuple[str, ...]
    children: list["Page"]

    @property
    def name(self) -> str:
        return page_name(self.path)


def page_name(path: tuple[str, ...]) -> str:
    if not path:
        return "Home"
    name = path[-1]
    return name[:1].upper() + name[1:]


def content_path(root: Path, *parts: str) -> Path | None:
    if any(not part or part.startswith(".") or any(char in part for char in "\\:\0") for part in parts):
        return None

    candidate = root.joinpath(*parts)
    try:
        # Only publish files physically inside the content directory, including on Windows.
        resolved = candidate.resolve()
        if resolved == candidate:
            return resolved
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def build_nav(root: Path, parent: tuple[str, ...] = ()) -> list[Page]:
    folder = root.joinpath(*parent)
    if not folder.is_dir():
        return []

    pages = []
    for entry in sorted(folder.iterdir(), key=lambda item: (item.name.casefold(), item.name)):
        path = (*parent, entry.name)
        if not entry.is_dir() or content_path(root, *path) is None:
            continue

        children = build_nav(root, path)
        source = content_path(root, *path, "content.md")
        if source and source.is_file():
            pages.append(Page(path, children))
        else:
            pages.extend(children)
    return pages
