"""Write one public service as plain files for a static host (no server, no database at view time).

The pages come from the service's own Flask app, so a static file is byte for byte what the
runtime would answer. LP and GP read only their packaged verified copy; Brief reads one archive
file. Nothing is uploaded here.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SHARED = ("assets/service.css", "assets/service.js")
ICONS = ("site.webmanifest", "apple-touch-icon.png", "favicon.ico")
MAX_FILE = 25 * 1024 * 1024  # Cloudflare Pages limits on the free plan
MAX_FILES = 20_000
GP_MOVED = ("/gps", "/market", "/downloads/gp-ranking-datapack-2025ye.xlsx")


class ExportError(RuntimeError):
    pass


def _brief(archive_path: Path):
    from services.newsletter.web import app as web
    archive = json.loads(archive_path.read_text(encoding="utf-8"))
    if not archive or not archive[0].get("articles"):
        raise ExportError("Brief archive is empty")
    web.load_archive = lambda force_refresh=False: (archive, "static_export")
    gp, lp = web.service_url("gp").rstrip("/"), web.service_url("lp").rstrip("/")
    moved = [f"{path} {gp}{path} 302" for path in GP_MOVED]
    moved += [f"/gp-* {gp}/gp-:splat 302", f"/person-* {gp}/person-:splat 302",
              f"/samples/lp/* {lp}/:splat 302", f"/lp-notices {lp}/ 302", "/daily-news / 302",
              "/api/newsletter/archive /archive.json 302"]
    return web.app, {"index.html": "/", "archive.json": "/archive.json", **{n: "/" + n for n in SHARED + ICONS}}, moved, {
        "report_date": archive[0]["reportDate"], "issue_count": len(archive)}


def _lp():
    from services.lp.web import app as web
    snapshot = web.load_last_good()
    if not snapshot:
        raise ExportError("No verified LP copy is packaged")

    def packaged_only(filename):
        raise OSError("static export reads the packaged copy only")
    web.fetch_lp_program_page = packaged_only
    pages = {name: "/" + name for name in snapshot["pages"] if name != "review.html"}
    return web.app, {**pages, "robots.txt": "/robots.txt", **{n: "/" + n for n in SHARED}}, ["/samples/lp/* /:splat 302"], {
        "run_id": snapshot["run_id"], "page_count": len(pages)}


def _gp():
    from services.gp.web import app as web
    snapshot = web.load_last_good()
    if not snapshot:
        raise ExportError("No verified GP copy is packaged")

    def packaged_only(*_args):
        raise OSError("static export reads the packaged copy only")
    web.fetch_active_snapshot = web.fetch_active_gp_page = packaged_only
    pages = {name: "/" + name for name in snapshot["pages"]}
    if web.load_supplement(snapshot):
        pages["funds.html"] = "/funds.html"
    pages["index.html"] = "/"
    pack = "downloads/gp-ranking-datapack-2025ye.xlsx"
    return web.app, {**pages, pack: "/" + pack, **{n: "/" + n for n in SHARED + ICONS}}, [], {
        "snapshot_id": snapshot["snapshot_id"], "page_count": len(pages)}


def current_addresses(body: bytes) -> bytes:
    """Stored pages and archives name the services by their first address; use the configured one."""
    for service in ("newsletter", "lp", "gp"):
        base = os.environ.get(f"{service.upper()}_PUBLIC_URL", "").rstrip("/")
        if base:
            body = body.replace(f"https://kpef-{service}.vercel.app".encode(), base.encode())
    return body


def missing_links(out: Path) -> dict[str, str]:
    """Local addresses that no exported file answers, with one page that uses each."""
    lost = {}
    for page in out.glob("*.html"):
        for value in re.findall(r'(?<![\w-])(?:href|src)="([^"]+)"', page.read_text(encoding="utf-8")):
            parts = urlsplit(value.replace("&amp;", "&"))
            if parts.scheme or parts.netloc or not parts.path or "${" in value:
                continue
            path = unquote(parts.path).lstrip("/") or "index.html"
            if not (out / path).is_file() and not (out / f"{path}.html").is_file():
                lost.setdefault(path, page.name)
    return lost


def export(service: str, out: Path, archive: Path | None = None) -> dict:
    if out.exists():
        shutil.rmtree(out)
    app, files, moved, identity = _brief(archive) if service == "newsletter" else _lp() if service == "lp" else _gp()
    client = app.test_client()
    for name, address in files.items():
        answer = client.get(address)
        if answer.status_code != 200 or not answer.data:
            raise ExportError(f"{address} answered {answer.status_code}")
        if len(answer.data) > MAX_FILE:
            raise ExportError(f"{name} is larger than the host accepts")
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(current_addresses(answer.data) if name.endswith((".html", ".json", ".js")) else answer.data)
    lost = missing_links(out)
    if lost:
        raise ExportError(f"Links without a page: {dict(list(lost.items())[:5])}")
    # Without this file the host would answer every unknown address with the first page.
    (out / "404.html").write_text('<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                                  '<meta name="robots" content="noindex"><title>페이지를 찾을 수 없습니다</title><link rel="stylesheet" href="/assets/service.css"></head>'
                                  '<body><main style="padding:48px 20px;text-align:center"><h1>페이지를 찾을 수 없습니다</h1><p><a href="/">처음 화면으로</a></p></main></body></html>', encoding="utf-8")
    if moved:
        (out / "_redirects").write_text("\n".join(moved) + "\n", encoding="utf-8")
    (out / "_headers").write_text("/*\n  X-Content-Type-Options: nosniff\n/health.json\n  X-Robots-Tag: noindex\n  Cache-Control: no-store\n", encoding="utf-8")
    health = {"status": "ok", "service": service, "runtime": "static", "release": os.environ.get("SERVICE_RELEASE", "local"), **identity}
    (out / "health.json").write_text(json.dumps(health, ensure_ascii=False), encoding="utf-8")
    count = sum(path.is_file() for path in out.rglob("*"))
    if count > MAX_FILES:
        raise ExportError("Too many files for the host")
    return {**health, "files": count}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--service", choices=("newsletter", "lp", "gp"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--archive", type=Path, help="Brief archive.json")
    args = parser.parse_args()
    if args.service == "newsletter" and not args.archive:
        parser.error("--archive is required for newsletter")
    print(json.dumps(export(args.service, args.out, args.archive), ensure_ascii=False))


if __name__ == "__main__":
    main()
