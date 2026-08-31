#!/usr/bin/env python3
"""Live Markdown preview server for the electricity-rates report.

Renders the repository's Markdown documents to styled HTML and serves them
(along with any images they reference) over HTTP. The report is re-rendered on
every request, and the browser auto-reloads when a source file changes, so
contributors can preview edits without a build step.
"""

from __future__ import annotations

import argparse
import html
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

import markdown

REPO_ROOT = Path(__file__).resolve().parent.parent

MD_EXTENSIONS = [
    "extra",          # tables, fenced code, footnotes, etc.
    "sane_lists",
    "toc",
    "admonition",
]

PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
    line-height: 1.6;
    color: #1f2328;
    background: #ffffff;
    margin: 0;
  }}
  .wrap {{ max-width: 900px; margin: 0 auto; padding: 48px 24px 96px; }}
  h1, h2, h3 {{ line-height: 1.25; margin-top: 1.6em; }}
  h1 {{ font-size: 2rem; border-bottom: 1px solid #d0d7de; padding-bottom: .3em; }}
  h2 {{ font-size: 1.5rem; border-bottom: 1px solid #d0d7de; padding-bottom: .3em; }}
  table {{ border-collapse: collapse; width: 100%; margin: 1.2em 0; font-size: .95rem; }}
  th, td {{ border: 1px solid #d0d7de; padding: 6px 13px; text-align: left; }}
  th {{ background: #f6f8fa; }}
  tr:nth-child(even) td {{ background: #f6f8fa; }}
  img {{ max-width: 100%; height: auto; border-radius: 6px; box-shadow: 0 1px 4px rgba(0,0,0,.12); }}
  a {{ color: #0969da; }}
  code {{ background: rgba(175,184,193,.2); padding: .2em .4em; border-radius: 6px; font-size: .9em; }}
  blockquote {{ border-left: .25em solid #d0d7de; padding: 0 1em; color: #57606a; margin: 0; }}
  .doc-nav {{ font-size: .9rem; margin-bottom: 24px; color: #57606a; }}
  @media (prefers-color-scheme: dark) {{
    body {{ color: #e6edf3; background: #0d1117; }}
    th {{ background: #161b22; }}
    tr:nth-child(even) td {{ background: #161b22; }}
    th, td {{ border-color: #30363d; }}
    h1, h2 {{ border-color: #30363d; }}
    code {{ background: rgba(110,118,129,.4); }}
  }}
</style>
</head>
<body>
<div class="wrap">
{nav}
{content}
</div>
<script>
  let current = "{version}";
  async function poll() {{
    try {{
      const r = await fetch("/__version", {{ cache: "no-store" }});
      const v = await r.text();
      if (v && v !== current) location.reload();
    }} catch (e) {{ /* server restarting; ignore */ }}
  }}
  setInterval(poll, 1000);
</script>
</body>
</html>
"""


def find_markdown_files() -> list[Path]:
    return sorted(p for p in REPO_ROOT.glob("*.md") if p.is_file())


def source_version() -> str:
    """A cheap fingerprint of all markdown sources for auto-reload."""
    stamps = []
    for p in find_markdown_files():
        try:
            stamps.append(str(p.stat().st_mtime_ns))
        except OSError:
            continue
    return "-".join(stamps) or "0"


def render_markdown(md_path: Path) -> str:
    text = md_path.read_text(encoding="utf-8")
    md = markdown.Markdown(extensions=MD_EXTENSIONS, output_format="html5")
    return md.convert(text)


def build_nav(active: Path) -> str:
    files = find_markdown_files()
    if len(files) <= 1:
        return ""
    links = []
    for p in files:
        name = html.escape(p.name)
        if p == active:
            links.append(f"<strong>{name}</strong>")
        else:
            links.append(f'<a href="/{name}">{name}</a>')
    return '<div class="doc-nav">Documents: ' + " · ".join(links) + "</div>"


class PreviewHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # noqa: N802
        # Keep the terminal readable: one concise line per request.
        print(f"[preview] {self.address_string()} {fmt % args}")

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self):  # noqa: N802
        self.do_GET()

    def do_GET(self):  # noqa: N802
        path = unquote(urlparse(self.path).path)

        if path == "/__version":
            self._send(200, source_version().encode(), "text/plain; charset=utf-8")
            return

        if path in ("/", ""):
            md_files = find_markdown_files()
            if not md_files:
                self._send(404, b"No markdown files found", "text/plain; charset=utf-8")
                return
            target = md_files[0]
            self._render_and_send(target)
            return

        # Resolve request against repo root, guarding against traversal.
        rel = path.lstrip("/")
        resolved = (REPO_ROOT / rel).resolve()
        if REPO_ROOT not in resolved.parents and resolved != REPO_ROOT:
            self._send(403, b"Forbidden", "text/plain; charset=utf-8")
            return

        if resolved.suffix.lower() == ".md" and resolved.is_file():
            self._render_and_send(resolved)
            return

        if resolved.is_file():
            self._send_static(resolved)
            return

        self._send(404, f"Not found: {html.escape(path)}".encode(), "text/plain; charset=utf-8")

    def _render_and_send(self, md_path: Path) -> None:
        try:
            content = render_markdown(md_path)
        except Exception as exc:  # pragma: no cover - defensive
            body = f"<pre>Failed to render {html.escape(md_path.name)}:\n{html.escape(str(exc))}</pre>"
            self._send(500, body.encode(), "text/html; charset=utf-8")
            return
        page = PAGE_TEMPLATE.format(
            title=html.escape(md_path.stem.replace("-", " ").title()),
            nav=build_nav(md_path),
            content=content,
            version=html.escape(source_version()),
        )
        self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")

    def _send_static(self, file_path: Path) -> None:
        ext = file_path.suffix.lower()
        content_types = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".gif": "image/gif",
            ".svg": "image/svg+xml",
            ".webp": "image/webp",
            ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
        }
        self._send(200, file_path.read_bytes(), content_types.get(ext, "application/octet-stream"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Live Markdown preview server")
    parser.add_argument("--host", default=os.environ.get("PREVIEW_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PREVIEW_PORT", "8000")))
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), PreviewHandler)
    files = ", ".join(p.name for p in find_markdown_files()) or "(none found)"
    print(f"[preview] serving {files}")
    print(f"[preview] listening on http://{args.host}:{args.port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[preview] shutting down")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
