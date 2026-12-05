"""Generate a same-origin proxy to the running Flask service."""
import os
import shutil
from pathlib import Path
from urllib.parse import urlsplit

origin = os.environ.get("FLASK_ORIGIN", "").rstrip("/")
url = urlsplit(origin)
if url.scheme != "https" or not url.hostname or url.path or url.query or url.fragment or url.username:
    raise SystemExit("Set FLASK_ORIGIN to the HTTPS origin of the deployed Flask service.")
dest = Path("netlify-public")
dest.mkdir(exist_ok=True)
shutil.copytree("static", dest / "static", dirs_exist_ok=True)
(dest / "_redirects").write_text(f"/* {origin}/:splat 200\n", encoding="utf-8")

