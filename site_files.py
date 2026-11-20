import os
import re
from pathlib import Path
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_IFMT, S_ISREG
from typing import BinaryIO


WINDOWS_DEVICE: re.Pattern[str] = re.compile(r"(?:CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³])", re.IGNORECASE)
_NOFOLLOW_OPEN: bool = os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW")


def portable_component(value: str) -> bool:
    '''Check that a name is a portable, non-hidden file or directory component.'''
    return (
        bool(value)
        and not value.startswith(".")
        and not value.endswith((".", " "))
        and all(char not in '/\\:<>"|?*' and ord(char) >= 32 and ord(char) != 127 for char in value)
        and WINDOWS_DEVICE.fullmatch(value.split(".", 1)[0].rstrip()) is None
    )


def content_path(root: Path, *parts: str) -> Path | None:
    '''Resolve a path below a configured root without accepting symlinks or aliases.'''
    if not all(portable_component(part) for part in parts):
        return None

    candidate: Path = root.joinpath(*parts)
    try:
        resolved: Path = candidate.resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved if resolved == candidate else None


def open_regular_file(root: Path, *parts: str) -> BinaryIO:
    '''Open a regular file beneath the root and return the checked file handle.'''
    if not parts or not all(portable_component(part) for part in parts):
        raise FileNotFoundError("Invalid file path.")
    if _NOFOLLOW_OPEN:
        return _open_relative_file(root, parts)
    return _open_checked_path(root, parts)


def open_local_file(path: Path) -> BinaryIO:
    '''Open an operator-supplied regular file without blocking on a pipe.'''
    flags: int = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    return _regular_stream(os.open(path, flags))


def has_file_type(path: Path, expected_type: int) -> bool:
    '''Check the file type without following links or Windows reparse points.'''
    try:
        details: os.stat_result = path.lstat()
    except OSError:
        return False
    return (
        S_IFMT(details.st_mode) == expected_type
        and not getattr(details, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT
    )


def _open_relative_file(root: Path, parts: tuple[str, ...]) -> BinaryIO:
    directory_flags: int = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory: int = os.open(root, directory_flags)
    try:
        for part in parts[:-1]:
            child: int = os.open(part, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        descriptor: int = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
    return _regular_stream(descriptor)


def _regular_stream(descriptor: int) -> BinaryIO:
    try:
        if not S_ISREG(os.fstat(descriptor).st_mode):
            raise FileNotFoundError("Expected a regular file.")
        return os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise


def _open_checked_path(root: Path, parts: tuple[str, ...]) -> BinaryIO:
    path: Path | None = content_path(root, *parts)
    if path is None:
        raise FileNotFoundError("File is outside the configured root.")
    before: os.stat_result = path.lstat()
    if not S_ISREG(before.st_mode) or getattr(before, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
        raise FileNotFoundError("Expected a regular file.")

    stream: BinaryIO = path.open("rb")
    try:
        if not os.path.samestat(before, os.fstat(stream.fileno())) or content_path(root, *parts) != path:
            raise FileNotFoundError("File changed while it was opening.")
        if not os.path.samestat(before, path.lstat()):
            raise FileNotFoundError("File changed while it was opening.")
        return stream
    except BaseException:
        stream.close()
        raise


def read_limited(stream: BinaryIO, limit: int) -> bytes:
    '''Read an entire file while enforcing a bound on the bytes read.'''
    data: bytes = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("File exceeds its size limit.")
    return data
