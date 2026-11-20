import base64
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, TypeAlias
from urllib.parse import quote

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.serialization import load_der_public_key

from releases import (
    MAX_ENVELOPE_BYTES,
    SHA256,
    Artifact,
    Release,
    SourceFiles,
    activate_release,
    publication_lock,
    read_release,
    read_signed_publication,
    store_release,
    valid_filename,
    verify_release_files,
)
from site_files import open_local_file, read_limited


ORIGIN: str = "https://robodoc.online"
KEY_ID: re.Pattern[str] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
TARGET: re.Pattern[str] = re.compile(r"win-[a-z0-9]{1,16}")
FILENAME: re.Pattern[str] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
UTC_EXPIRY: re.Pattern[str] = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,7})?(?:Z|\+00:00)"
)
SEMVER: re.Pattern[str] = re.compile(
    r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)
ENVELOPE_FIELDS: set[str] = {"key_id", "payload", "signature"}
MANIFEST_FIELDS: set[str] = {"schema_version", "program", "version", "expires_at", "artifacts"}
ARTIFACT_FIELDS: set[str] = {"target", "filename", "size_bytes", "sha256", "url"}
VerifiedManifest: TypeAlias = tuple[str, datetime, tuple[Artifact, ...]]
VersionPrecedence: TypeAlias = tuple[int, int, int, bool, tuple[tuple[int, int | str], ...]]


def utc_now() -> datetime:
    '''Return the UTC clock used to validate signed expiry times.'''
    return datetime.now(timezone.utc)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields: dict[str, object] = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Signed update JSON contains duplicate fields.")
    return fields


def _json_object(data: bytes, fields: set[str] | None = None) -> dict[str, object]:
    try:
        parsed: object = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (json.JSONDecodeError, UnicodeError, RecursionError) as error:
        raise ValueError("Expected a UTF-8 JSON object.") from error
    if not isinstance(parsed, dict) or (fields is not None and parsed.keys() != fields):
        raise ValueError("Unexpected or missing signed update fields.")
    return parsed


def _decode_base64(text: object, max_bytes: int) -> bytes:
    if not isinstance(text, str) or len(text) > ((max_bytes + 2) // 3) * 4:
        raise ValueError("Invalid or oversized Base64 in signed update data.")
    try:
        decoded: bytes = base64.b64decode(text, validate=True)
    except ValueError as error:
        raise ValueError("Invalid Base64 in signed update data.") from error
    if not 0 < len(decoded) <= max_bytes or base64.b64encode(decoded).decode("ascii") != text:
        raise ValueError("Expected standard, padded Base64 in signed update data.")
    return decoded


def _read_file(path: Path, limit: int) -> bytes:
    stream: BinaryIO
    with open_local_file(path) as stream:
        return read_limited(stream, limit)


def _version_precedence(version: str) -> VersionPrecedence:
    match: re.Match[str] | None = SEMVER.fullmatch(version) if len(version) <= 128 else None
    if match is None:
        raise ValueError("The signed version must be valid SemVer 2.0.0.")

    prerelease: str | None = match[4]
    identifiers: list[tuple[int, int | str]] = []
    for part in prerelease.split(".") if prerelease is not None else ():
        if not part.isdigit():
            identifiers.append((1, part))
            continue
        if len(part) > 1 and part.startswith("0"):
            raise ValueError("The signed version must be valid SemVer 2.0.0.")
        identifiers.append((0, int(part)))

    return int(match[1]), int(match[2]), int(match[3]), prerelease is None, tuple(identifiers)


def _expiry_time(expiry: object) -> datetime:
    if not isinstance(expiry, str) or not UTC_EXPIRY.fullmatch(expiry):
        raise ValueError("The signed expiry must be an ISO 8601 UTC timestamp.")
    return datetime.fromisoformat(expiry)


def _read_artifact(item: object, version: str) -> Artifact:
    if not isinstance(item, dict) or item.keys() != ARTIFACT_FIELDS:
        raise ValueError("Unexpected or missing signed artifact fields.")
    target: object = item["target"]
    filename: object = item["filename"]
    size: object = item["size_bytes"]
    checksum: object = item["sha256"]
    url: object = item["url"]

    if not isinstance(target, str) or not TARGET.fullmatch(target):
        raise ValueError("Invalid signed artifact target.")
    if not isinstance(filename, str) or not FILENAME.fullmatch(filename) or not valid_filename(filename):
        raise ValueError("Invalid signed artifact filename.")
    if type(size) is not int or not 1 <= size <= 1024 ** 3:
        raise ValueError("Invalid signed artifact size.")
    if not isinstance(checksum, str) or not SHA256.fullmatch(checksum.lower()):
        raise ValueError("Invalid signed SHA-256 digest.")
    expected_path: str = f"/downloads/avsp/{quote(version, safe='')}/{target}/{filename}"
    if url != expected_path and url != ORIGIN + expected_path:
        raise ValueError("The signed artifact URL does not match its versioned download path.")
    return Artifact(target, filename, size, checksum.lower())


def _read_manifest(payload: bytes) -> VerifiedManifest:
    data: dict[str, object] = _json_object(payload, MANIFEST_FIELDS)
    if type(data["schema_version"]) is not int or data["schema_version"] != 1 or data["program"] != "avsp":
        raise ValueError("Expected an AVSP manifest using schema version 1.")
    version: object = data["version"]
    if not isinstance(version, str):
        raise ValueError("The signed version must be valid SemVer 2.0.0.")
    _version_precedence(version)

    expires_at: datetime = _expiry_time(data["expires_at"])
    records: object = data["artifacts"]
    if not isinstance(records, list) or not 1 <= len(records) <= 16:
        raise ValueError("A signed manifest needs 1 to 16 artifacts.")

    artifacts: list[Artifact] = [_read_artifact(item, version) for item in records]
    if len({item.target for item in artifacts}) != len(artifacts):
        raise ValueError("The signed artifact targets must be unique.")
    return version, expires_at, tuple(sorted(artifacts, key=lambda item: item.target))


def _verify_signature(payload: bytes, signature: bytes, key_bytes: bytes) -> None:
    if len(signature) != 64:
        raise ValueError("Expected a 64-byte P-256 signature in IEEE P1363 format.")
    try:
        key = load_der_public_key(key_bytes)
    except (ValueError, UnsupportedAlgorithm) as error:
        raise ValueError("The trusted public key is invalid.") from error
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("The trusted key must be a P-256 public key in DER SPKI format.")

    r: int = int.from_bytes(signature[:32], "big")
    s: int = int.from_bytes(signature[32:], "big")
    try:
        key.verify(encode_dss_signature(r, s), payload, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as error:
        raise ValueError("The manifest signature could not be verified.") from error


def verify_envelope(envelope: bytes, trusted_keys: dict[str, object]) -> VerifiedManifest:
    '''Authenticate the exact payload bytes and validate the AVSP release contract.'''
    if len(envelope) > MAX_ENVELOPE_BYTES:
        raise ValueError("The signed update envelope exceeds its size limit.")
    outer: dict[str, object] = _json_object(envelope, ENVELOPE_FIELDS)
    key_id: object = outer["key_id"]
    if not isinstance(key_id, str) or not KEY_ID.fullmatch(key_id) or key_id not in trusted_keys:
        raise ValueError("The manifest uses an untrusted signing key.")

    payload: bytes = _decode_base64(outer["payload"], 64 * 1024)
    signature: bytes = _decode_base64(outer["signature"], 64)
    key_bytes: bytes = _decode_base64(trusted_keys[key_id], 256)
    _verify_signature(payload, signature, key_bytes)

    manifest: VerifiedManifest = _read_manifest(payload)
    if manifest[1] <= utc_now():
        raise ValueError("The signed manifest has expired.")
    return manifest


def _check_activation(root: Path, manifest: VerifiedManifest, envelope: bytes) -> None:
    active: tuple[str, bytes] | None = read_signed_publication(root)
    if active is None:
        return

    version: str = manifest[0]
    current_version: str = active[0]
    candidate: VersionPrecedence = _version_precedence(version)
    current: VersionPrecedence = _version_precedence(current_version)
    if candidate > current:
        return
    if version != current_version:
        raise ValueError(f"Cannot replace active signed AVSP {current_version} with {version}.")
    if envelope == active[1]:
        return

    outer: dict[str, object] = _json_object(active[1], ENVELOPE_FIELDS)
    previous: VerifiedManifest = _read_manifest(_decode_base64(outer["payload"], 64 * 1024))
    if previous[0] != version or previous[2] != manifest[2]:
        raise ValueError("A renewal must retain the active version and signed artifact metadata.")
    if manifest[1] <= previous[1]:
        raise ValueError("A renewal must extend the expiry of the active signed manifest.")


def _prepare_avsp_release(
    root: Path, version: str, artifacts: tuple[Artifact, ...], sources: SourceFiles,
) -> Release:
    previous: Release | None = read_release(root, "avsp", version)
    if sources:
        name: str = previous.name if previous is not None else "AVSP"
        return store_release(root, "avsp", version, name, sources, expected_artifacts=artifacts)
    if previous is None or previous.artifacts != artifacts:
        raise ValueError("The signed manifest does not match a published version. Supply the release files.")
    verify_release_files(root, previous)
    return previous


def publish_avsp_release(
    root: Path, version: str, envelope_path: Path, key_path: Path, sources: SourceFiles,
) -> Release:
    '''Publish a newer signed AVSP release or extend the active release expiry.'''
    envelope: bytes = _read_file(envelope_path, MAX_ENVELOPE_BYTES)
    keys: dict[str, object] = _json_object(_read_file(key_path, 64 * 1024))
    signed_version: str
    expires_at: datetime
    artifacts: tuple[Artifact, ...]
    signed_version, expires_at, artifacts = verify_envelope(envelope, keys)
    if signed_version != version:
        raise ValueError("The requested version does not match the signed manifest.")

    with publication_lock(root, "avsp"):
        _check_activation(root, (signed_version, expires_at, artifacts), envelope)
        release: Release = _prepare_avsp_release(root, version, artifacts, sources)
        if expires_at <= utc_now():
            raise ValueError("The signed manifest expired before activation.")
        activate_release(root, release, envelope)
        return release
