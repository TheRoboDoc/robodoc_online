# RoboDoc

Source for [robodoc.online](https://robodoc.online/). The site reads the Markdown files in `content/` when you open a page.

## Run locally

Use Python 3.11 or later. Run these commands from this folder.

**Windows (PowerShell)**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

**Linux**

On Debian or Ubuntu, the `python3-venv` package provides virtual environment support.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python app.py
```

Open <http://127.0.0.1:5000/>.

## Host on Windows or Linux

Run Waitress on loopback and point your HTTPS reverse proxy at port 8000. Forward the original host and path. Apply HSTS at the proxy that terminates HTTPS and keep Waitress inaccessible from the public internet. The app accepts `robodoc.online`, `www.robodoc.online`, and loopback addresses by default. Set the comma-separated `ROBODOC_TRUSTED_HOSTS` environment variable when hosting it at another address.

**Windows (PowerShell)**

```powershell
.\.venv\Scripts\waitress-serve.exe --listen=127.0.0.1:8000 --max-request-header-size=32768 --max-request-body-size=65536 app:app
```

**Linux**

```sh
.venv/bin/waitress-serve --listen=127.0.0.1:8000 --max-request-header-size=32768 --max-request-body-size=65536 app:app
```

## Add a page

`content/content.md` is the home page. To add a page, create a folder and put a UTF-8 file named `content.md` in it. Start the file with a Markdown heading. For example, `content/recipes/banana bread/content.md` is served at `/recipes/banana%20bread/`. Add more folders the same way. Pages appear in the sidebar and on their parent page automatically. Existing URLs without a final slash redirect to the corresponding page.

Put images beside `content.md` or in a subfolder and link them using relative paths. Spaces in a Markdown link target can be enclosed in angle brackets. Use a relative folder link for another page.

```markdown
![Slice of banana bread](<photos/banana bread.jpg>)

[Tomato sauce](<../tomato sauce/>)
```

Files in `content/` are public. The renderer sanitizes inline HTML and supports formatting, links, images, and standard media elements. Use regular files with portable names and keep private files outside this folder. Markdown files can be up to 2 MiB and page folders can be nested up to 64 levels. Site-wide styles, fonts, and branding live in `static/`.

## Publish a program download

Run the publishing command on the host as the account that runs the site. Use the site's Python environment and pass each build as a target and a file. The target names are yours to choose. Keep them consistent across releases so the program knows which file to fetch.

```sh
python -m flask --app app publish-release my-tool 1.2.0 --name "My Tool" --artifact win-x64 "build/win-x64/My Tool.zip" --artifact win-arm64 "build/win-arm64/My Tool.zip"
```

The Downloads page and the update feed pick up the published version immediately. Existing versions keep their URLs. Use a new version if a file or the release metadata changes. An identical publish can activate that version again.

Add a short Markdown description at `content/downloads/<program>/description.md`, using the program ID passed to the publisher. For example, AVSP uses `content/downloads/avsp/description.md`. The description appears under the program name and can be edited separately from its releases. Use absolute links or links relative to `/downloads/`.

The default storage location is `instance/releases/`. To store binaries elsewhere, set `ROBODOC_RELEASES_DIR` to an absolute path for both the web process and the publishing command. Keep release storage outside any source deployment that removes local files.

## Check for updates

Fetch `https://robodoc.online/downloads/<program>/latest.json`, replacing `<program>` with the ID passed to `publish-release`. The feed returns HTTP 404 until that program has a published release. The response has this shape.

```json
{
  "schema_version": 1,
  "program": "my-tool",
  "name": "My Tool",
  "version": "1.2.0",
  "artifacts": [
    {
      "target": "win-x64",
      "filename": "My Tool.zip",
      "size_bytes": 11,
      "sha256": "b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9",
      "url": "/downloads/my-tool/1.2.0/win-x64/My%20Tool.zip"
    }
  ]
}
```

Use the program's version rules to decide whether the offered version is newer than the installed one. Choose the artifact for the current target, resolve its URL against the feed URL, and verify the downloaded file against `size_bytes` and `sha256` before using it. The feed supports conditional requests with `If-None-Match`. Versioned downloads support HTTP range requests.

## Publish a signed AVSP update

Use AVSP's release signer on the release machine to prepare the signed envelope. Transfer that envelope and the finalized packages to the website host. Keep the signing private key on the release machine.

Create a trusted-keys JSON file on the website host from the approved release public keys. Each property name is a key ID embedded in AVSP. Each value is its standard Base64 DER SubjectPublicKeyInfo. Keep this configuration outside the public content and release directories.

```sh
python -m flask --app app publish-avsp-release 0.1.0-beta.2 --envelope staging/signed-latest.json --trusted-keys /path/to/avsp-trusted-keys.json --artifact win-x64 staging/AVSP-Setup-x64.exe
```

Pass one `--artifact TARGET FILE` per target in the manifest. The publisher verifies the signature, matches the files to the signed metadata, and switches the signed feed and the AVSP download listing together. Existing versioned URLs stay valid. Publishers serialize changes per program. Publish AVSP releases in SemVer order so older manifests cannot become active again.

To renew an expiry, sign a fresh envelope for the same version and files with a later expiry. Run the command with the new envelope and omit the artifact options. The publisher checks the existing files before switching the feed.

AVSP checks `https://robodoc.online/downloads/avsp/signed-latest.json`. It returns HTTP 404 until the first signed publication. Configure the reverse proxy to pass the signed feed and versioned AVSP downloads through over HTTPS with identity encoding and without redirects. Test keys and sample packages under `tests/fixtures/avsp/` are for local verification.

Run the routing and download checks with `python -m unittest discover -s tests` from the activated virtual environment.
