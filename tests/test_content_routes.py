from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from urllib.parse import urljoin

from app import create_app


class ContentRoutesTest(TestCase):
    def setUp(self):
        workdir = TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        self.root = Path(workdir.name)
        app = create_app(self.root)
        app.testing = True
        self.client = app.test_client()
        self.write("content.md", "# Home")

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_pages_discovered_after_startup_with_nested_navigation(self):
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

    def test_relative_markdown_assets_and_downloads(self):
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

    def test_hidden_content_is_not_published(self):
        self.write(".draft/content.md", "# Draft")
        self.assertNotIn(b".draft", self.client.get("/").data)
        self.assertEqual(self.client.get("/.draft/").status_code, 404)

    def test_site_assets_and_markdown_pages_can_share_the_old_static_prefix(self):
        self.write("static/content.md", "# Static Page")
        self.write("static/child/content.md", "# Child")
        self.assertEqual(self.client.get("/static/child/").status_code, 200)
        with self.client.get("/static/img/favicon.ico") as response:
            self.assertEqual(response.status_code, 200)
        with self.client.get("/_site/css/style.css") as response:
            self.assertEqual(response.status_code, 200)
