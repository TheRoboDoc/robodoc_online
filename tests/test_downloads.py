from hashlib import sha256
from pathlib import Path
from subprocess import CompletedProcess, run
from sys import executable
from tempfile import TemporaryDirectory
from unittest import TestCase

from click.testing import Result

from app import create_app
from releases import publication_lock


class DownloadRoutesTest(TestCase):
    '''Exercise the download catalog, versioned files, and unsigned feed.'''

    def setUp(self) -> None:
        '''Create isolated content and release roots for the test app.'''
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.releases = self.root / "releases"
        content = self.content = self.root / "content"
        (content / "downloads").mkdir(parents=True)
        (content / "content.md").write_text("# Home", encoding="utf-8")
        (content / "downloads" / "content.md").write_text("# Downloads", encoding="utf-8")
        app = create_app(content, self.releases)
        app.testing = True
        self.client = app.test_client()
        self.runner = app.test_cli_runner()
        self.feed = "/downloads/my-tool/latest.json"
        self.package = self.root / "My Tool.zip"

    def publish(self, version: str, data: bytes, *extra_args: str) -> Result:
        '''Publish a fixture through the same command used on the host.'''
        self.package.write_bytes(data)
        return self.runner.invoke(args=[
            "publish-release", "my-tool", version, "--name", "My Tool",
            "--artifact", "win-x64", str(self.package), *extra_args,
        ])

    def test_catalog_feed_and_resumable_downloads(self) -> None:
        '''Check catalog links, cache behavior, HEAD, and range requests.'''
        response = self.client.get(self.feed)
        self.assertEqual(response.status_code, 404)
        self.assertTrue(response.is_json)
        self.assertIn(b"No releases are available yet.", self.client.get("/downloads/").data)

        package_bytes = b"test installer data"
        arm_package = self.root / "arm64" / self.package.name
        arm_package.parent.mkdir()
        arm_package.write_bytes(b"arm64 build")
        result = self.publish("1.2.0", package_bytes, "--artifact", "win-arm64", str(arm_package))
        self.assertEqual(result.exit_code, 0, result.output)
        response = self.client.get(self.feed)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.cache_control.no_cache)
        manifest = response.get_json()
        arm_artifact = manifest["artifacts"].pop(0)
        self.assertEqual(arm_artifact["target"], "win-arm64")
        with self.client.get(arm_artifact["url"]) as download:
            self.assertEqual(download.data, b"arm64 build")
        path = "/downloads/my-tool/1.2.0/win-x64/My%20Tool.zip"
        checksum = sha256(package_bytes).hexdigest()
        self.assertEqual(manifest, {
            "schema_version": 1,
            "program": "my-tool",
            "name": "My Tool",
            "version": "1.2.0",
            "artifacts": [{
                "target": "win-x64",
                "filename": "My Tool.zip",
                "size_bytes": len(package_bytes),
                "sha256": checksum,
                "url": path,
            }],
        })
        self.assertEqual(self.client.get(self.feed, headers={"If-None-Match": response.headers["ETag"]}).status_code, 304)
        catalog = self.client.get("/downloads/")
        self.assertTrue(catalog.cache_control.no_cache)
        self.assertIn(path.encode(), catalog.data)

        with self.client.get(path) as download:
            self.assertEqual(download.data, package_bytes)
            self.assertEqual(download.get_etag()[0], checksum)
            self.assertTrue(download.cache_control.immutable)
            self.assertTrue(download.headers["Content-Disposition"].startswith("attachment;"))

        with self.client.get(path, headers={"Range": "bytes=5-13"}) as partial:
            self.assertEqual(partial.status_code, 206)
            self.assertEqual(partial.data, package_bytes[5:14])

        with self.client.head(path) as head:
            self.assertEqual(head.content_length, len(package_bytes))
            self.assertEqual(head.data, b"")

    def test_new_release_keeps_old_urls_and_rejects_replacement(self) -> None:
        '''Retain immutable downloads after advancing the active version.'''
        first = self.publish("1.0.0", b"first")
        self.assertEqual(first.exit_code, 0, first.output)
        original = self.client.get(self.feed)
        old_path = original.json["artifacts"][0]["url"]

        second = self.publish("1.1.0", b"second")
        self.assertEqual(second.exit_code, 0, second.output)
        current = self.client.get(self.feed, headers={"If-None-Match": original.headers["ETag"]})
        self.assertEqual(current.status_code, 200)
        self.assertEqual(current.json["version"], "1.1.0")
        with self.client.get(old_path) as download:
            self.assertEqual(download.data, b"first")

        replacement = self.publish("1.0.0", b"changed")
        self.assertNotEqual(replacement.exit_code, 0)
        self.assertIn("already exists", replacement.output)
        self.assertEqual(self.client.get(self.feed).json["version"], "1.1.0")

        retry = self.publish("1.1.0", b"second")
        self.assertEqual(retry.exit_code, 0, retry.output)

    def test_download_description_is_rendered_from_content(self) -> None:
        '''Keep Markdown descriptions editable outside the release records.'''
        result = self.publish("1.0.0", b"first")
        self.assertEqual(result.exit_code, 0, result.output)

        description = self.content / "downloads" / "my-tool" / "description.md"
        description.parent.mkdir()
        description.write_text("A tool for **Windows**.", encoding="utf-8")

        catalog = self.client.get("/downloads/").data
        self.assertIn(b'<div class="prose download-description"><p>A tool for <strong>Windows</strong>.</p></div>', catalog)
        self.assertNotIn(b"href=\"/downloads/my-tool/\"", catalog)
        self.assertNotIn("description", self.client.get(self.feed).json)

    def test_failed_publish_leaves_previous_release_and_private_files_unlisted(self) -> None:
        '''Keep the active release and expose only files in a valid record.'''
        result = self.publish("1.0.0", b"first")
        self.assertEqual(result.exit_code, 0, result.output)
        empty = self.root / "Empty.zip"
        empty.touch()
        failed = self.publish("1.1.0", b"second", "--artifact", "win-arm64", str(empty))
        self.assertNotEqual(failed.exit_code, 0)
        self.assertEqual(self.client.get(self.feed).json["version"], "1.0.0")

        extra = self.releases / "my-tool" / "1.0.0" / "win-x64" / "unlisted.zip"
        extra.write_bytes(b"unlisted")
        self.assertEqual(self.client.get("/downloads/my-tool/1.0.0/win-x64/unlisted.zip").status_code, 404)

    def test_publication_lock_blocks_an_independent_process(self) -> None:
        '''Hold one program's publication lock across process boundaries.'''
        lock_path: Path = self.releases / "my-tool" / ".publish.lock"
        probe: str = (
            "from sys import argv\n"
            "from filelock import FileLock, Timeout\n"
            "try:\n"
            "    with FileLock(argv[1], timeout=0):\n"
            "        print('acquired')\n"
            "except Timeout:\n"
            "    print('busy')\n"
        )
        with publication_lock(self.releases, "my-tool"):
            blocked: CompletedProcess[str] = run(
                [executable, "-c", probe, str(lock_path)], capture_output=True, text=True, timeout=10, check=True,
            )
            self.assertEqual(blocked.stdout.strip(), "busy")
        unlocked: CompletedProcess[str] = run(
            [executable, "-c", probe, str(lock_path)], capture_output=True, text=True, timeout=10, check=True,
        )
        self.assertEqual(unlocked.stdout.strip(), "acquired")
