from dataclasses import dataclass
from pathlib import Path
from stat import S_IFDIR, S_IFREG

from site_files import content_path, has_file_type


MAX_PAGE_DEPTH: int = 64


@dataclass
class Page:
    '''A Markdown page and the pages listed directly below it.'''

    path: tuple[str, ...]
    children: list["Page"]

    @property
    def name(self) -> str:
        '''Return the visible name of the page.'''
        return page_name(self.path)


def page_name(path: tuple[str, ...]) -> str:
    '''Turn the final folder name into a display label.'''
    if not path:
        return "Home"
    name: str = path[-1]
    return name[:1].upper() + name[1:]


def build_nav(root: Path, parent: tuple[str, ...] = ()) -> list[Page]:
    '''Discover reachable pages and skip folders that are being removed or are unreadable.'''
    if len(parent) >= MAX_PAGE_DEPTH:
        return []
    folder: Path | None = content_path(root, *parent)
    if folder is None:
        return []

    try:
        entries: list[Path] = sorted(folder.iterdir(), key=lambda item: (item.name.casefold(), item.name))
    except OSError:
        return []

    pages: list[Page] = []
    for entry in entries:
        path: tuple[str, ...] = (*parent, entry.name)
        if not has_file_type(entry, S_IFDIR) or content_path(root, *path) is None:
            continue
        children: list[Page] = build_nav(root, path)
        source: Path | None = content_path(root, *path, "content.md")
        if source is not None and has_file_type(source, S_IFREG):
            pages.append(Page(path, children))
        else:
            pages.extend(children)
    return pages
