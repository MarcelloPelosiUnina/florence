"""Server locale per il viewer Firenze 3D (solo libreria standard).

Serve la cartella web/ su una porta libera, con i tipi MIME corretti e intestazioni di cache
sensate, e apre il browser.

    python serve.py                 # porta libera a partire da 8000, apre il browser
    python serve.py --port 8137     # porta fissa
    python serve.py --no-browser    # non aprire il browser
    python serve.py --data data-synthetic   # apre il viewer con ?data=data-synthetic
"""
from __future__ import annotations

import argparse
import errno
import http.server
import mimetypes
import os
import socket
import socketserver
import sys
import threading
import webbrowser
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "web"

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".bin": "application/octet-stream",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".wasm": "application/wasm",
    ".md": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}
for ext, typ in MIME.items():
    mimetypes.add_type(typ.split(";")[0], ext)


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, **MIME}

    def end_headers(self) -> None:
        path = self.path.split("?", 1)[0].lower()
        if path.startswith("/vendor/"):
            # librerie versionate: si possono tenere a lungo
            self.send_header("Cache-Control", "public, max-age=604800")
        elif "/data" in path and path.rsplit(".", 1)[-1] in ("bin", "jpg", "jpeg", "png", "webp"):
            # dati pesanti: cache ma con riconvalida (cambiano quando la pipeline riparte)
            self.send_header("Cache-Control", "public, max-age=0, must-revalidate")
        else:
            # codice e manifest: sempre aggiornati durante lo sviluppo
            self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def log_message(self, fmt: str, *args) -> None:  # più sobrio del default
        if len(args) >= 2 and str(args[1])[:1] in ("4", "5"):
            sys.stderr.write("  %s %s\n" % (args[1], self.path))


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def free_port(start: int, host: str) -> int:
    for port in range(start, start + 200):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    raise SystemExit("nessuna porta libera trovata")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=0, help="porta (0 = la prima libera da 8000)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--data", default="", help="cartella dati dentro web/ (default: data)")
    a = ap.parse_args()

    if not (ROOT / "index.html").exists():
        raise SystemExit(f"non trovo {ROOT / 'index.html'}")
    port = a.port or free_port(8000, a.host)
    handler = partial(Handler, directory=str(ROOT))
    try:
        httpd = Server((a.host, port), handler)
    except OSError as e:
        if e.errno in (errno.EADDRINUSE, 10048):
            raise SystemExit(f"la porta {port} è già in uso")
        raise
    url = f"http://{a.host}:{port}/"
    if a.data:
        url += f"?data={a.data}"
    if not (ROOT / (a.data or "data") / "manifest.json").exists():
        print(f"attenzione: manca web/{a.data or 'data'}/manifest.json "
              "(per provare il viewer: node web/tools/make_synthetic.mjs, poi --data data-synthetic)")
    print(f"Firenze 3D: {url}   (Ctrl+C per fermare)")
    sys.stdout.flush()
    if not a.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    os.chdir(ROOT)
    main()
