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

Run Waitress on the host and point your HTTPS reverse proxy at port 8000. Configure the proxy to pass requests to the app as they come in, including the path.

**Windows (PowerShell)**

```powershell
.\.venv\Scripts\waitress-serve.exe --listen=127.0.0.1:8000 app:app
```

**Linux**

```sh
.venv/bin/waitress-serve --listen=127.0.0.1:8000 app:app
```

## Add a page

`content/content.md` is the home page. To add a page, create a folder and put a UTF-8 file named `content.md` in it. Start the file with a Markdown heading. For example, `content/recipes/banana bread/content.md` is served at `/recipes/banana%20bread/`. Add more folders the same way. Pages appear in the sidebar and on their parent page automatically. Existing URLs without a final slash redirect to the corresponding page.

Put images beside `content.md` or in a subfolder and link them using relative paths. Spaces in a Markdown link target can be enclosed in angle brackets. Use a relative folder link for another page.

```markdown
![Slice of banana bread](<photos/banana bread.jpg>)

[Tomato sauce](<../tomato sauce/>)
```

Files in `content/` are public. The Markdown is intended for site authors and can contain inline HTML. Keep private files outside that folder. Site-wide styles, fonts, and branding live in `static/`.

Run the content routing checks with `python -m unittest discover -s tests` from the activated virtual environment.
