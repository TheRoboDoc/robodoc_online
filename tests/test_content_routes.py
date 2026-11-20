from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from urllib.parse import urljoin

from app import create_app


class ContentRoutesTest(TestCase):
    '''Exercise Markdown pages and files through the public Flask routes.'''

    def setUp(self) -> None:
        '''Create an isolated content tree that can be edited during each test.'''
        workdir = TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        self.root = Path(workdir.name)
        app = create_app(self.root)
        app.testing = True
        self.client = app.test_client()
        self.write("content.md", "# Home")

    def write(self, name: str, text: str) -> None:
        '''Write a UTF-8 fixture within the content tree.'''
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_pages_discovered_after_startup_with_nested_navigation(self) -> None:
        '''Find new pages and show the correct breadcrumbs without a restart.'''
        self.assertNotIn(b"/recipes/", self.client.get("/").data)
        self.write("recipes/content.md", "# Recipes")
        self.write("recipes/banana bread/content.md", "# Banana Bread")
        self.write("recipes/banana bread/notes/variations/content.md", "# Variations")

        self.assertIn(b'href="/recipes/"', self.client.get("/").data)
        recipe_index = self.client.get("/recipes/")
        self.assertIn(b'href="/recipes/banana%20bread/"', recipe_index.data)

        response = self.client.get("/recipes/banana%20bread/notes/variations/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'<span aria-current="page">Variations</span>', response.data)
        self.assertIn(b'href="/recipes/banana%20bread/"', response.data)
        self.assertEqual(self.client.get("/recipes/banana%20bread/notes/").status_code, 404)

    def test_relative_markdown_assets_and_downloads(self) -> None:
        '''Keep relative links working after the canonical page redirect.'''
        self.write(
            "recipes/banana bread/content.md",
            "# Banana Bread\n\n![A photo](<photos/my loaf.png>)\n\n[Notes](notes.zip)",
        )
        self.write("recipes/banana bread/photos/my loaf.png", "image bytes")
        self.write("recipes/banana bread/notes.zip", "download bytes")

        redirect = self.client.get("/recipes/banana%20bread?from=links")
        self.assertEqual(redirect.status_code, 308)
        self.assertEqual(redirect.location, "/recipes/banana%20bread/?from=links")
        self.assertEqual(self.client.get("/recipes/banana%20bread/content.md").location, "/recipes/banana%20bread/")

        page = self.client.get(redirect.location)
        self.assertIn(b'src="photos/my loaf.png"', page.data)
        with self.client.get(urljoin(redirect.location, "photos/my%20loaf.png")) as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, "image/png")
            self.assertEqual(response.data, b"image bytes")

        with self.client.get(urljoin(redirect.location, "notes.zip")) as response:
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.headers["Content-Disposition"].startswith("attachment;"))
            self.assertEqual(response.data, b"download bytes")

    def test_hidden_content_is_not_published(self) -> None:
        '''Keep hidden drafts out of the navigation and public routes.'''
        self.write(".draft/content.md", "# Draft")
        self.assertNotIn(b".draft", self.client.get("/").data)
        self.assertEqual(self.client.get("/.draft/").status_code, 404)

    def test_site_assets_and_markdown_pages_can_share_the_old_static_prefix(self) -> None:
        '''Keep both legacy asset links and normal Markdown routes working.'''
        self.write("static/content.md", "# Static Page")
        self.write("static/child/content.md", "# Child")
        self.assertEqual(self.client.get("/static/child/").status_code, 200)
        with self.client.get("/static/img/favicon.ico") as response:
            self.assertEqual(response.status_code, 200)
        with self.client.get("/_site/css/style.css") as response:
            self.assertEqual(response.status_code, 200)

    def test_request_and_browser_security_defaults(self) -> None:
        '''Check host, body, and browser policies on the public site.'''
        self.assertEqual(self.client.get("/", base_url="https://untrusted.invalid").status_code, 400)
        self.assertEqual(self.client.get("/", base_url="http://[::1]").status_code, 200)
        self.assertEqual(self.client.get("/", data=b"Unexpected request body").status_code, 413)

        response = self.client.get("/", base_url="https://robodoc.online")
        self.assertEqual(response.status_code, 200)
        self.assertIn("default-src 'none'", response.headers["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("max-age=", response.headers["Strict-Transport-Security"])

    def test_markdown_sanitizer_preserves_ordinary_markup(self) -> None:
        '''Keep formatting, images, and heading IDs while dropping active HTML.'''
        self.write(
            "content.md",
            "# Home\n\n**Formatted text**\n\n"
            '<img src="/photo.png" alt="Photo" onload="">\n\n'
            '<script type="application/json">{"sample": "inert"}</script>\n\n'
            '<a href="javascript:">Unsupported URL</a>\n',
        )
        page: bytes = self.client.get("/").data
        self.assertIn(b'<h1 id="home">Home</h1>', page)
        self.assertIn(b"<strong>Formatted text</strong>", page)
        self.assertIn(b'src="/photo.png"', page)
        self.assertNotIn(b"onload=", page)
        self.assertNotIn(b"<script", page)
        self.assertNotIn(b"javascript:", page)

    def test_invalid_content_and_linked_assets_are_unavailable(self) -> None:
        '''Keep other pages responsive when content is invalid or points outside its folder.'''
        self.write("invalid/content.md", "# Invalid")
        (self.root / "invalid" / "content.md").write_bytes(b"\xff")
        with self.assertLogs("render", level="WARNING"):
            self.assertEqual(self.client.get("/invalid/").status_code, 404)
        self.assertEqual(self.client.get("/").status_code, 200)

        hidden: Path = self.root / ".private.txt"
        hidden.write_text("Private fixture", encoding="utf-8")
        try:
            (self.root / "linked.txt").symlink_to(hidden)
        except OSError:
            self.skipTest("This account cannot create symlinks.")
        self.assertEqual(self.client.get("/linked.txt").status_code, 404)
