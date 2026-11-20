import json
import os
import re
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import file_digest, sha256
from logging import Logger, getLogger
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from typing import BinaryIO, Iterator, TypeAlias

from filelock import FileLock, Timeout

from site_files import content_path, open_local_file, open_regular_file, portable_component, read_limited


SLUG: re.Pattern[str] = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
VERSION: re.Pattern[str] = re.compile(r"[0-9][A-Za-z0-9.+_-]{0,127}")
FILENAME: re.Pattern[str] = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()+-]{0,149}")
SHA256: re.Pattern[str] = re.compile(r"[a-f0-9]{64}")
MAX_ENVELOPE_BYTES: int = 128 * 1024
MAX_RECORD_BYTES: int = 256 * 1024
SIGNED_PUBLICATION_FILE: str = "signed-release"
SourceFiles: TypeAlias = tuple[tuple[str, Path], ...]
LOGGER: Logger = getLogger(__name__)


@dataclass(frozen=True)
class Artifact:
    '''An immutable installer or archive and its verified release metadata.'''

    target: str
    filename: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class Release:
    '''A program version and its published platform-specific files.'''

    program: str
    version: str
    name: str
    artifacts: tuple[Artifact, ...]


def valid_slug(value: str) -> bool:
    '''Check a lowercase program or target identifier.'''
    return len(value) <= 64 and SLUG.fullmatch(value) is not None and portable_component(value)


def valid_version(value: str) -> bool:
    '''Check the storage format for a release version.'''
    return VERSION.fullmatch(value) is not None and portable_component(value)


def valid_filename(value: str) -> bool:
    '''Check the portable filename format used for release artifacts.'''
    return FILENAME.fullmatch(value) is not None and portable_component(value)


def artifact_parts(release: Release, artifact: Artifact) -> tuple[str, ...]:
    '''Build the location of an artifact relative to the releases root.'''
    return release.program, release.version, artifact.target, artifact.filename


def read_release(root: Path, program: str, version: str) -> Release | None:
    '''Read a bounded release record and accept only valid artifact metadata.'''
    if not valid_slug(program) or not valid_version(version):
        return None

    try:
        stream: BinaryIO
        with open_regular_file(root, program, version, "release.json") as stream:
            data: object = json.loads(read_limited(stream, MAX_RECORD_BYTES).decode("utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("artifacts"), list):
            return None
        name: object = data.get("name")
        artifacts: tuple[Artifact, ...] = tuple(Artifact(**item) for item in data["artifacts"])
    except (OSError, ValueError, TypeError, RecursionError):
        return None

    if not isinstance(name, str) or not _valid_name(name) or not artifacts:
        return None
    if len({item.target for item in artifacts if isinstance(item.target, str)}) != len(artifacts):
        return None
    if not all(_valid_artifact(item) for item in artifacts):
        return None
    return Release(program, version, name, tuple(sorted(artifacts, key=lambda item: item.target)))


def _valid_name(name: str) -> bool:
    return 0 < len(name) <= 120 and bool(name.strip()) and name.isprintable()


def _valid_artifact(artifact: Artifact) -> bool:
    return (
        isinstance(artifact.target, str)
        and valid_slug(artifact.target)
        and isinstance(artifact.filename, str)
        and valid_filename(artifact.filename)
        and type(artifact.size_bytes) is int
        and artifact.size_bytes > 0
        and isinstance(artifact.sha256, str)
        and SHA256.fullmatch(artifact.sha256) is not None
    )


def latest_release(root: Path, program: str) -> Release | None:
    '''Find the active release using the signed publication for AVSP when present.'''
    if not valid_slug(program):
        return None

    try:
        if program == "avsp":
            publication: tuple[str, bytes] | None = read_signed_publication(root)
            if publication is not None:
                return read_release(root, program, publication[0])

        stream: BinaryIO
        with open_regular_file(root, program, "latest") as stream:
            version: str = read_limited(stream, 132).decode("utf-8").strip()
    except (OSError, ValueError):
        return None
    return read_release(root, program, version)


def release_catalog(root: Path) -> list[Release]:
    '''List active releases, skipping records that cannot be read.'''
    try:
        entries: list[Path] = list(root.iterdir())
    except OSError:
        return []

    releases: list[Release] = []
    for entry in entries:
        release: Release | None = latest_release(root, entry.name)
        if release is not None:
            releases.append(release)
    return sorted(releases, key=lambda item: (item.name.casefold(), item.program))


def verify_release_files(root: Path, release: Release) -> None:
    '''Verify the length and digest of each published file using its open handle.'''
    for artifact in release.artifacts:
        stream: BinaryIO
        with open_regular_file(root, *artifact_parts(release, artifact)) as stream:
            if os.fstat(stream.fileno()).st_size != artifact.size_bytes:
                raise ValueError(f"Published file {artifact.filename!r} has the wrong length.")
            if file_digest(stream, "sha256").hexdigest() != artifact.sha256:
                raise ValueError(f"Published file {artifact.filename!r} has the wrong SHA-256.")


def read_signed_publication(root: Path) -> tuple[str, bytes] | None:
    '''Read the active AVSP version and its exact signed envelope from one snapshot.'''
    try:
        stream: BinaryIO
        with open_regular_file(root, "avsp", SIGNED_PUBLICATION_FILE) as stream:
            header: bytes = stream.readline(130)
            envelope: bytes = read_limited(stream, MAX_ENVELOPE_BYTES)
    except FileNotFoundError:
        try:
            (root / "avsp" / SIGNED_PUBLICATION_FILE).lstat()
        except FileNotFoundError:
            return None
        raise ValueError("The active signed publication is not a readable regular file.") from None

    version: str = header.removesuffix(b"\n").decode("ascii")
    try:
        fields: object = json.loads(envelope.decode("utf-8"))
    except RecursionError as error:
        raise ValueError("The active signed publication is nested too deeply.") from error
    if not (
        header.endswith(b"\n")
        and valid_version(version)
        and isinstance(fields, dict)
        and fields.keys() == {"key_id", "payload", "signature"}
        and all(isinstance(field, str) and field for field in fields.values())
    ):
        raise ValueError("The active signed publication is invalid.")
    return version, envelope


@contextmanager
def publication_lock(root: Path, program: str) -> Iterator[None]:
    '''Serialize version creation and activation across publisher processes.'''
    if not valid_slug(program):
        raise ValueError("Use a lowercase program ID such as my-tool.")
    directory: Path | None = content_path(root, program)
    if directory is None:
        raise ValueError("The program directory must be inside release storage.")
    directory.mkdir(parents=True, exist_ok=True)
    lock: FileLock = FileLock(str(directory / ".publish.lock"), timeout=30, mode=0o600)
    try:
        with lock:
            yield
    except Timeout as error:
        raise OSError(f"Another publisher is working on {program}. Try again in a moment.") from error


def activate_release(root: Path, release: Release, envelope: bytes | None = None) -> None:
    '''Atomically activate a stored version while holding its publication lock.'''
    filename: str = SIGNED_PUBLICATION_FILE if envelope is not None else "latest"
    pointer: Path | None = content_path(root, release.program, filename)
    if pointer is None:
        raise ValueError("The release pointer must be inside release storage.")

    data: bytes = (release.version + "\n").encode("ascii")
    if envelope is not None:
        data += envelope
    with TemporaryDirectory(prefix=".publish-", dir=pointer.parent, ignore_cleanup_errors=True) as work:
        pending: Path = Path(work) / "latest"
        _write_synced(pending, data)
        _replace_pointer(pending, pointer)
        try:
            _sync_directory(pointer.parent)
        except OSError:
            LOGGER.warning("The %s release is active, but its pointer could not be flushed to disk.", release.program)


def _replace_pointer(source: Path, destination: Path) -> None:
    for attempt in range(6):
        try:
            source.replace(destination)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 5:
                raise
            # A Windows filesystem reader can temporarily block replacement of an open file.
            sleep(0.05)


def _write_synced(path: Path, data: bytes) -> None:
    stream: BinaryIO
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _sync_directory(path: Path) -> None:
    if os.name != "posix":
        return
    descriptor: int = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _copy_artifact(source: Path, destination: Path, limit: int | None) -> tuple[int, str]:
    checksum = sha256()
    size: int = 0
    with open_local_file(source) as original, destination.open("xb") as output:
        chunk: bytes
        while chunk := original.read(1024 * 1024):
            size += len(chunk)
            if limit is not None and size > limit:
                raise ValueError(f"{source.name!r} exceeds its signed length.")
            checksum.update(chunk)
            output.write(chunk)
        if size == 0:
            raise ValueError(f"{source.name!r} is empty.")
        output.flush()
        os.fsync(output.fileno())
    return size, checksum.hexdigest()


def _validate_sources(
    sources: SourceFiles, expected: tuple[Artifact, ...] | None,
) -> dict[str, Artifact]:
    if not sources:
        raise ValueError("Supply at least one artifact.")
    targets: set[str] = set()
    for target, source in sources:
        if not valid_slug(target):
            raise ValueError(f"Use a lowercase target such as win-x64 instead of {target!r}.")
        if target in targets:
            raise ValueError(f"Target {target!r} was supplied more than once.")
        if not valid_filename(source.name):
            raise ValueError(f"Use a portable filename for {source.name!r}.")
        targets.add(target)

    expected_targets: dict[str, Artifact] = {item.target: item for item in expected or ()}
    if expected is not None and (
        targets != expected_targets.keys()
        or any(expected_targets[target].filename != source.name for target, source in sources)
    ):
        raise ValueError("The staged targets or filenames differ from the signed manifest.")
    return expected_targets


def store_release(
    root: Path,
    program: str,
    version: str,
    name: str,
    sources: SourceFiles,
    expected_artifacts: tuple[Artifact, ...] | None = None,
) -> Release:
    '''Stage immutable files and metadata while holding the program publication lock.'''
    if not valid_slug(program) or not valid_version(version):
        raise ValueError("Use a portable program ID and a version starting with a digit.")
    name = name.strip()
    if not _valid_name(name):
        raise ValueError("Enter a display name of 1 to 120 printable characters.")
    expected: dict[str, Artifact] = _validate_sources(sources, expected_artifacts)
    destination: Path | None = content_path(root, program, version)
    if destination is None:
        raise ValueError("The release location must be inside release storage.")
    if destination.name != version:
        raise ValueError("The version conflicts with an existing folder that uses different capitalization.")

    with TemporaryDirectory(prefix=".publish-", dir=destination.parent) as work:
        stage: Path = Path(work) / "release"
        stage.mkdir()
        artifacts: list[Artifact] = []
        for target, source in sorted(sources):
            output: Path = stage / target
            output.mkdir()
            limit: int | None = expected[target].size_bytes if target in expected else None
            size: int
            checksum: str
            size, checksum = _copy_artifact(source, output / source.name, limit)
            artifacts.append(Artifact(target, source.name, size, checksum))
            _sync_directory(output)

        release: Release = Release(program, version, name, tuple(artifacts))
        if expected_artifacts is not None and release.artifacts != expected_artifacts:
            raise ValueError("The staged lengths or SHA-256 digests differ from the signed manifest.")

        record: dict[str, object] = {"name": name, "artifacts": [asdict(item) for item in artifacts]}
        data: bytes = (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(data) > MAX_RECORD_BYTES:
            raise ValueError("The release record exceeds its size limit.")
        _write_synced(stage / "release.json", data)
        _sync_directory(stage)

        if not destination.exists():
            stage.rename(destination)
            _sync_directory(destination.parent)
            return release

        if read_release(root, program, version) != release:
            raise ValueError(f"{program} {version} already exists with different or missing files.")
        verify_release_files(root, release)
        return release


def publish_release(root: Path, program: str, version: str, name: str, sources: SourceFiles) -> Release:
    '''Publish or reactivate an unsigned program release.'''
    with publication_lock(root, program):
        if program == "avsp" and read_signed_publication(root) is not None:
            raise ValueError("Use publish-avsp-release to publish the active AVSP release.")
        release: Release = store_release(root, program, version, name, sources)
        activate_release(root, release)
        return release
