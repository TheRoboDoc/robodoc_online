import base64
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import quote

from click.testing import Result
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app import create_app
from signed_updates import publish_avsp_release


FIXTURES = Path(__file__).with_name("fixtures") / "avsp"
FEED = "/downloads/avsp/signed-latest.json"
UNSIGNED_FEED = "/downloads/avsp/latest.json"
SAMPLE_VERSION = "0.1.0-beta.2"


class SignedUpdatesTest(TestCase):
    '''Exercise the real AVSP publisher and exact signed feed format.'''

    def setUp(self) -> None:
        '''Create temporary storage, a fixture trust file, and a fixed clock.'''
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.storage = self.root / "releases"
        app = create_app(releases_dir=self.storage)
        app.testing = True
        self.client = app.test_client()
        self.runner = app.test_cli_runner()

        self.clock = patch("signed_updates.utc_now", return_value=datetime(2026, 11, 20, tzinfo=timezone.utc))
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)

        self.key = ec.generate_private_key(ec.SECP256R1())
        encoded = self.key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
        self.trust = self.root / "trusted-keys.json"
        self.trust.write_text(json.dumps({
            "local-test": self.base64(encoded),
            "avsp-fixture-2026": (FIXTURES / "sample-public-key.spki.base64").read_text().strip(),
        }), encoding="utf-8")

        self.artifact = self.root / "AVSP-Setup-x64-demo.exe"
        self.artifact.write_bytes(base64.b64decode((FIXTURES / "sample-artifact.base64").read_bytes()))
        self.sample = FIXTURES / "sample-signed-latest.json"

    @staticmethod
    def base64(data: bytes) -> str:
        '''Encode bytes using the signed feed format.'''
        return base64.b64encode(data).decode("ascii")

    def manifest(self, version: str, expires: str = "2026-12-31T23:59:59Z") -> dict:
        '''Build AVSP metadata using the exact fixture bytes.'''
        data = self.artifact.read_bytes()
        return {
            "schema_version": 1,
            "program": "avsp",
            "version": version,
            "expires_at": expires,
            "artifacts": [{
                "target": "win-x64",
                "filename": self.artifact.name,
                "size_bytes": len(data),
                "sha256": sha256(data).hexdigest().upper(),
                "url": f"/downloads/avsp/{quote(version, safe='')}/win-x64/{self.artifact.name}",
            }],
        }

    def sign(self, document: dict | bytes) -> Path:
        '''Sign a manifest with the temporary test key.'''
        payload = document if isinstance(document, bytes) else json.dumps(document).encode("utf-8")
        der = self.key.sign(payload, ec.ECDSA(hashes.SHA256()))
        r, s = utils.decode_dss_signature(der)
        envelope = self.root / "new-signed.json"
        envelope.write_text(json.dumps({
            "key_id": "local-test",
            "payload": self.base64(payload),
            "signature": self.base64(r.to_bytes(32, "big") + s.to_bytes(32, "big")),
        }), encoding="utf-8")
        return envelope

    def publish(self, version: str, envelope: Path, include_artifact: bool = True) -> Result:
        '''Run the production publication command against the fixture storage.'''
        args = ["publish-avsp-release", version, "--envelope", str(envelope), "--trusted-keys", str(self.trust)]
        if include_artifact:
            args.extend(["--artifact", "win-x64", str(self.artifact)])
        return self.runner.invoke(args=args)

    def assert_good_publish(self, version: str, envelope: Path, include_artifact: bool = True) -> None:
        '''Assert that a fixture publication completes successfully.'''
        result = self.publish(version, envelope, include_artifact)
        self.assertEqual(result.exit_code, 0, result.output)

    def test_avsp_fixture_served_byte_for_byte_with_matching_artifact(self) -> None:
        '''Serve the shared AVSP test vectors without rewriting the envelope.'''
        unavailable = self.client.get(FEED)
        self.assertEqual(unavailable.status_code, 404)
        self.assertTrue(unavailable.cache_control.no_store)

        self.assert_good_publish(SAMPLE_VERSION, self.sample)
        response = self.client.get(FEED, headers={"Accept-Encoding": "gzip"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/json")
        self.assertEqual(response.data, self.sample.read_bytes())
        self.assertTrue(response.cache_control.no_transform)
        self.assertNotIn("Content-Encoding", response.headers)
        self.assertEqual(self.client.get(UNSIGNED_FEED).json["version"], SAMPLE_VERSION)

        payload = json.loads(base64.b64decode(response.json["payload"]))
        item = payload["artifacts"][0]
        with self.client.get(item["url"]) as downloaded:
            self.assertEqual(downloaded.data, self.artifact.read_bytes())
            self.assertTrue(downloaded.cache_control.no_transform)
            self.assertEqual(sha256(downloaded.data).hexdigest(), item["sha256"])

    def test_expiry_can_be_renewed_without_replacing_the_binary(self) -> None:
        '''Publish a later expiry while keeping the verified binary intact.'''
        self.assert_good_publish(SAMPLE_VERSION, self.sample)
        artifact = self.storage / "avsp" / SAMPLE_VERSION / "win-x64" / self.artifact.name
        original_mtime = artifact.stat().st_mtime_ns
        envelope = self.sign(self.manifest(SAMPLE_VERSION, "2027-01-30T00:00:00.1234567+00:00"))
        self.assert_good_publish(SAMPLE_VERSION, envelope, include_artifact=False)
        self.assertEqual(self.client.get(FEED).data, envelope.read_bytes())
        self.assertEqual(artifact.stat().st_mtime_ns, original_mtime)

        wrong_name = self.manifest(SAMPLE_VERSION)
        wrong_name["artifacts"][0]["sha256"] = "0" * 64
        previous = envelope.read_bytes()
        rejected = self.publish(SAMPLE_VERSION, self.sign(wrong_name), include_artifact=False)
        self.assertNotEqual(rejected.exit_code, 0)
        self.assertEqual(self.client.get(FEED).data, previous)

    def test_rejects_bad_signatures_and_incompatible_metadata(self) -> None:
        '''Reject invalid signature material and incompatible signed fields.'''
        version = "1.2.3"
        cases = []
        good = self.manifest(version)
        duplicate = json.dumps(good).replace('"program": "avsp"', '"program": "avsp", "program": "avsp"')
        cases.append((duplicate.encode(), "duplicate fields"))

        for field, invalid, message in (
            ("expires_at", "2026-11-19T00:00:00Z", "expired"),
            ("version", "1.2.3-beta.01", "SemVer"),
            ("schema_version", True, "schema"),
        ):
            cases.append((dict(good, **{field: invalid}), message))

        for url in ("https://example.invalid/AVSP.exe", good["artifacts"][0]["url"] + "?extra=true"):
            bad_url = {**good, "artifacts": [{**good["artifacts"][0], "url": url}]}
            cases.append((bad_url, "download path"))

        for document, message in cases:
            with self.subTest(message=message):
                result = self.publish(version, self.sign(document))
                self.assertNotEqual(result.exit_code, 0)
                self.assertIn(message, result.output)
                self.assertEqual(self.client.get(FEED).status_code, 404)

        envelope = self.sign(good)
        tampered = json.loads(envelope.read_text())
        tampered["payload"] = self.base64(json.dumps(good, indent=2).encode())
        envelope.write_text(json.dumps(tampered), encoding="utf-8")
        result = self.publish(version, envelope)
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("could not be verified", result.output)

        tampered["key_id"] = "unapproved"
        envelope.write_text(json.dumps(tampered), encoding="utf-8")
        result = self.publish(version, envelope)
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("untrusted signing key", result.output)
        self.assertEqual(self.client.get(FEED).status_code, 404)

    def test_failed_publication_keeps_both_feeds_on_the_same_version(self) -> None:
        '''Preserve both live views when staging or activation fails.'''
        self.assert_good_publish(SAMPLE_VERSION, self.sample)
        previous = self.sample.read_bytes()
        version = "1.2.3+" + "build" * 15
        document = self.manifest(version)
        envelope = self.sign(document)

        original = self.artifact.read_bytes()
        self.artifact.write_bytes(b"x" * len(original))
        rejected = self.publish(version, envelope)
        self.assertNotEqual(rejected.exit_code, 0)
        self.assertIn("SHA-256", rejected.output)
        self.assertFalse((self.storage / "avsp" / version).exists())
        self.assertEqual(self.client.get(FEED).data, previous)

        self.artifact.write_bytes(original)
        with patch("releases.Path.replace", side_effect=OSError("simulated replace failure")):
            result = self.publish(version, envelope)
        self.assertNotEqual(result.exit_code, 0)
        self.assertEqual(self.client.get(FEED).data, previous)
        self.assertEqual(self.client.get(UNSIGNED_FEED).json["version"], SAMPLE_VERSION)

        self.assert_good_publish(version, envelope, include_artifact=False)
        self.assertEqual(self.client.get(FEED).data, envelope.read_bytes())
        self.assertEqual(self.client.get(UNSIGNED_FEED).json["version"], version)
        path = document["artifacts"][0]["url"]
        self.assertIn("%2B", path)
        with self.client.get(path, follow_redirects=False) as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, original)

    def test_parallel_publishers_cannot_activate_an_older_signed_release(self) -> None:
        '''Accept a late earlier build only if it activates before the newer build.'''
        early: str = "1.2.0-beta.9"
        late: str = "1.2.0-beta.10"
        earlier: Path = self.root / "earlier.json"
        earlier.write_bytes(self.sign(self.manifest(early)).read_bytes())
        later: Path = self.sign(self.manifest(late))
        sources: tuple[tuple[str, Path], ...] = (("win-x64", self.artifact),)

        with ThreadPoolExecutor(max_workers=2) as pool:
            newer = pool.submit(publish_avsp_release, self.storage, late, later, self.trust, sources)
            older = pool.submit(publish_avsp_release, self.storage, early, earlier, self.trust, sources)
            self.assertEqual(newer.result(timeout=10).version, late)
            try:
                older.result(timeout=10)
            except ValueError as error:
                self.assertIn("Cannot replace active signed AVSP", str(error))

        self.assertEqual(self.client.get(FEED).data, later.read_bytes())
        shorter: Path = self.sign(self.manifest(late, "2026-12-15T00:00:00Z"))
        result = self.publish(late, shorter, include_artifact=False)
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("must extend the expiry", result.output)

    def test_broken_active_feed_does_not_resurrect_an_unsigned_release(self) -> None:
        '''Fail closed when the active signed publication is unreadable.'''
        result = self.runner.invoke(args=[
            "publish-release", "avsp", "0.1.0-beta.1", "--name", "AVSP",
            "--artifact", "win-x64", str(self.artifact),
        ])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assert_good_publish(SAMPLE_VERSION, self.sample)
        (self.storage / "avsp" / "signed-release").write_bytes(b"0.1.0-beta.2\n{")
        with self.assertLogs(level="WARNING"):
            response = self.client.get(FEED)
        self.assertEqual(response.status_code, 503)
        self.assertTrue(response.cache_control.no_store)
        self.assertEqual(self.client.get(UNSIGNED_FEED).status_code, 404)
