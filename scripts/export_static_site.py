"""Write one public service as plain files for a static host (no server, no database at view time).

The pages come from the service's own Flask app, so a static file is byte for byte what the
runtime would answer. LP and GP read only their packaged verified copy; Brief reads one archive
file. Nothing is uploaded here.

With ``--deploy`` the export is meant for the public host and stops unless
- all three new addresses are set, https, distinct and named for the right service, and no
  link to the paused ``kpef-*.vercel.app`` hosts is left in a file;
- the copy is not older than the one the new address serves now (``/health.json``). Only a
  plain 404, or a host name that does not exist yet, counts as the first upload; any other
  answer stops. ``--allow-older`` (by hand only) puts an older copy back, and also uploads
  over an address that answers something other than 200, such as a Pages project with
  nothing uploaded yet. A 200 from another service stops even then.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import sys
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SERVICES = ("newsletter", "lp", "gp")
SHARED = ("assets/service.css", "assets/service.js")
ICONS = ("site.webmanifest", "apple-touch-icon.png", "favicon.ico")
MAX_FILE = 25 * 1024 * 1024  # Cloudflare Pages limits on the free plan
MAX_FILES = 20_000
DATAPACK = "/downloads/gp-ranking-datapack-2025ye.xlsx"
# The old GP runtime answered its stylesheet here too; 200 serves the same file, as Flask did.
GP_MOVES = ["/static/service.css /assets/service.css 200"]
# Old LP sample paths. The target /x.html then moves to /x on the host: two hops, never a loop.
LP_MOVES = ["/samples/lp/* /:splat 302"]
PAUSED = re.compile(r"https://kpef-(?:newsletter|lp|gp)\.vercel\.app")
TEXT_FILES = (".html", ".json", ".js", ".css", ".txt", ".webmanifest")


class ExportError(RuntimeError):
    pass


def _brief_moves(gp: str, lp: str) -> list[str]:
    """Every address the Brief Flask app answered for another service or under another name.

    Pages of another service go to its extensionless address, because the host moves
    /x.html to /x: pointing at /x.html would add a hop. 307 keeps the Flask status.
    """
    moves = [f"{old} {gp}{new} 307" for old, new in (
        ("/gps", "/gps"), ("/gps.html", "/gps"), ("/market", "/market"), ("/market.html", "/market"),
        (DATAPACK, DATAPACK))]
    moves += [f"/gp-* {gp}/gp-:splat 307", f"/person-* {gp}/person-:splat 307",
              f"/samples/lp/* {lp}/:splat 307", f"/lp-notices {lp}/ 307", f"/lp-notices.html {lp}/ 307"]
    # Flask answered these with the same content (200), so the page keeps its own address and query.
    moves += ["/daily-news / 200", "/daily-news.html / 200", "/static/service.css /assets/service.css 200",
              "/api/newsletter/archive /archive.json 200"]
    return moves


def _brief(archive_path: Path):
    from services.newsletter.web import app as web
    archive = json.loads(archive_path.read_text(encoding="utf-8"))
    if not archive or not archive[0].get("articles"):
        raise ExportError("Brief archive is empty")
    # The first issue is the front page; a newer one further down would hide behind it.
    if max(str(issue.get("reportDate") or "") for issue in archive) != archive[0].get("reportDate"):
        raise ExportError("Brief archive is not newest first")
    swaps = [(web, "load_archive", lambda force_refresh=False: (archive, "static_export"))]
    moves = _brief_moves(web.service_url("gp").rstrip("/"), web.service_url("lp").rstrip("/"))
    return web.app, {"index.html": "/", "archive.json": "/archive.json", **{n: "/" + n for n in SHARED + ICONS}}, moves, swaps, {
        "report_date": archive[0]["reportDate"], "issue_count": len(archive), "article_count": len(archive[0]["articles"])}


def _lp():
    from services.lp.web import app as web
    snapshot = web.load_last_good()
    if not snapshot:
        raise ExportError("No verified LP copy is packaged")
    if not snapshot.get("published_at"):
        raise ExportError("The verified LP copy has no publication time; its age cannot be compared")

    def packaged_only(filename):
        raise OSError("static export reads the packaged copy only")
    swaps = [(web, "fetch_lp_program_page", packaged_only)]
    pages = {name: "/" + name for name in snapshot["pages"] if name != "review.html"}
    return web.app, {**pages, "robots.txt": "/robots.txt", **{n: "/" + n for n in SHARED}}, LP_MOVES, swaps, {
        "run_id": snapshot["run_id"], "published_at": snapshot["published_at"], "page_count": len(pages)}


def _gp():
    from services.gp.web import app as web
    from services.gp.web import gp_fund_supplement as funds
    snapshot = web.load_last_good()
    if not snapshot:
        raise ExportError("No verified GP copy is packaged")
    if not snapshot.get("published_at") or not snapshot.get("reporting_period"):
        raise ExportError("The verified GP copy has no publication time or period; its age cannot be compared")

    def packaged_only(*_args):
        raise OSError("static export reads the packaged copy only")
    swaps = [(web, "fetch_active_snapshot", packaged_only), (web, "fetch_active_gp_page", packaged_only)]
    pages = {name: "/" + name for name in snapshot["pages"]}
    if "funds.html" not in pages:
        # The fund directory comes from a separate file built for this exact publication.
        path = funds.supplement_path()
        if not path.is_file():
            raise ExportError(f"GP fund directory file is missing: {path}")
        try:
            funds.read_supplement(path, snapshot)
        except (OSError, ValueError, UnicodeDecodeError, AttributeError, TypeError) as error:
            raise ExportError(f"GP fund directory file does not match the published GP copy: {error}") from None
        pages["funds.html"] = "/funds.html"
    pages["index.html"] = "/"
    return web.app, {**pages, DATAPACK[1:]: DATAPACK, **{n: "/" + n for n in SHARED + ICONS}}, GP_MOVES, swaps, {
        "snapshot_id": snapshot["snapshot_id"], "reporting_period": snapshot["reporting_period"],
        "published_at": snapshot["published_at"], "page_count": len(pages)}


def current_addresses(body: bytes) -> bytes:
    """Stored pages and archives name the services by their first address; use the configured one."""
    for service in SERVICES:
        base = os.environ.get(f"{service.upper()}_PUBLIC_URL", "").rstrip("/")
        if base:
            body = body.replace(f"https://kpef-{service}.vercel.app".encode(), base.encode())
    return body


def check_addresses(env=os.environ) -> dict[str, str]:
    """The three new addresses, required for a deploy: links between services use all three."""
    urls, places = {}, {}
    for service in SERVICES:
        name = f"{service.upper()}_PUBLIC_URL"
        value = (env.get(name) or "").strip().rstrip("/")
        if not value:
            raise ExportError(f"{name} is not set; the pages would keep links to the paused vercel.app host")
        parts = urlsplit(value)
        if parts.scheme != "https" or not parts.hostname or parts.path or parts.query or parts.fragment or parts.username:
            raise ExportError(f"{name} must be a plain https address with no path: {value}")
        host = parts.hostname.lower()
        if host.endswith(".vercel.app"):
            raise ExportError(f"{name} still names a vercel.app host: {value}")
        for other in SERVICES:
            if other != service and re.search(rf"(?<![a-z0-9])kpef-{other}(?![a-z0-9])", host):
                raise ExportError(f"{name} names the {other} site: {value}")
        place = (host, parts.port)
        if place in places:
            raise ExportError(f"{name} and {places[place]} are the same address")
        urls[service], places[place] = value, name
    return urls


def check_no_paused_addresses(out: Path) -> None:
    for path in sorted(out.rglob("*")):
        if path.is_file() and (path.suffix in TEXT_FILES or path.name == "_redirects"):
            found = PAUSED.search(path.read_text(encoding="utf-8", errors="replace"))
            if found:
                raise ExportError(f"{path.relative_to(out)} still links to {found.group(0)} (vercel.app is paused)")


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


def _rules(out: Path) -> list[tuple[str, str, str]]:
    file = out / "_redirects"
    lines = file.read_text(encoding="utf-8").splitlines() if file.is_file() else []
    return [tuple(line.split()) for line in lines if line.strip() and not line.startswith("#")]


def _asset(out: Path, path: str) -> tuple[str, str] | None:
    """How the host answers a path no rule matches: ("file", name), ("move", path) or None.

    Cloudflare Pages moves /x.html to /x and /index.html to / (308) and serves /x from x.html.
    """
    name = path.lstrip("/")
    if (out / name).is_file():
        if name == "index.html" or name.endswith("/index.html"):
            return "move", "/" + name[: -len("index.html")]
        if name.endswith(".html"):
            return "move", "/" + name[:-5]
        return "file", name
    for candidate in (f"{name}.html", f"{name.rstrip('/')}/index.html" if name else "index.html"):
        if (out / candidate.lstrip("/")).is_file():
            return "file", candidate.lstrip("/")
    return None


def follow(out: Path, path: str, rules=None, limit: int = 4) -> tuple[list[str], str]:
    """The moves a request goes through on the host, and where it ends ("file:..." or another site)."""
    rules = _rules(out) if rules is None else rules
    hops, seen = [], {path}
    while True:
        for source, target, status in rules:
            splat = path[len(source) - 1:] if source.endswith("*") and path.startswith(source[:-1]) else None
            if splat is not None or source == path:
                target = target.replace(":splat", splat or "")
                break
        else:
            source = None
        if source is not None and status == "200":
            answer = _asset(out, target)
            if not answer or answer[0] != "file":
                raise ExportError(f"{path} ends nowhere (rewrite to {target})")
            return hops, "file:" + answer[1]
        if source is not None:
            hops.append(target)
            if target.startswith(("https://", "http://")):
                return hops, target
            path = target
        else:
            answer = _asset(out, path)
            if not answer:
                raise ExportError(f"{hops[-1] if hops else path} ends nowhere")
            if answer[0] == "file":
                return hops, "file:" + answer[1]
            hops.append(answer[1])
            path = answer[1]
        if path in seen or len(hops) > limit:
            raise ExportError(f"Moving {hops[0]} loops: {' -> '.join(hops)}")
        seen.add(path)


def check_moves(out: Path) -> None:
    """Every rule, and every page under its .html name, ends on a file or another site within two moves."""
    rules = _rules(out)
    sample = "index.html"
    paths = [source.replace("*", "x" if target.startswith("http") else sample) for source, target, _ in rules]
    paths += ["/" + page.name for page in out.glob("*.html")]
    for path in paths:
        hops, _end = follow(out, path, rules)
        if len(hops) > 2:
            raise ExportError(f"{path} moves {len(hops)} times: {' -> '.join(hops)}")


def read_health(url: str, opener=urlopen) -> tuple[int | None, bytes]:
    """(status, body) of the live health file; (None, b"") only when the host name does not exist."""
    request = Request(url, headers={"User-Agent": "kpef-static-deploy", "Cache-Control": "no-cache"})
    try:
        with opener(request, timeout=20) as response:
            return response.status, response.read(1_000_000)
    except HTTPError as error:
        return error.code, b""
    except URLError as error:
        reason = error.reason
        if isinstance(reason, socket.gaierror) and reason.errno == socket.EAI_NONAME:
            return None, b""
        raise ExportError(f"Could not read {url}: {reason}; not treated as a first upload") from None
    except OSError as error:
        raise ExportError(f"Could not read {url}: {error}; not treated as a first upload") from None


def _moment(value) -> datetime:
    moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise ValueError("time without zone")
    return moment.astimezone(timezone.utc)


def freshness(health: dict) -> tuple:
    """What makes one copy newer than another: Brief by date only (dropping a same-day
    duplicate is normal; the caller matches counts with the public copy), LP by publication
    time (its run id has no order), GP by period and publication time."""
    service = health.get("service")
    if service == "newsletter":
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(health.get("report_date"))):
            raise ValueError("report_date")
        return (health["report_date"],)
    if service == "lp":
        return (_moment(health["published_at"]),)
    if service == "gp":
        if not re.fullmatch(r"\d{4}Q[1-4]", str(health.get("reporting_period"))):
            raise ValueError("reporting_period")
        return health["reporting_period"], _moment(health["published_at"])
    raise ValueError("service")


def compare_with_live(new: dict, base_url: str, *, allow_older: bool = False, get=read_health) -> str:
    url = base_url.rstrip("/") + "/health.json"
    status, body = get(url)
    if status in (None, 404):
        return "first"
    if status != 200:
        if allow_older:
            return "unconfirmed allowed"
        raise ExportError(f"{url} answered {status}; not treated as a first upload (by hand: allow older)")
    try:
        live = json.loads(body)
        if not isinstance(live, dict):
            raise ValueError("not an object")
    except ValueError:
        raise ExportError(f"{url} is not a health file; not treated as a first upload") from None
    if live.get("service") != new["service"]:
        raise ExportError(f"{url} belongs to {live.get('service')!r}, not {new['service']}")
    if live.get("runtime") != "static":
        if allow_older:
            return "older allowed"
        raise ExportError(f"{url} is served by {live.get('runtime')!r}, not this static site; replace it only by hand (allow older)")
    try:
        before = freshness(live)
    except (KeyError, TypeError, ValueError) as error:
        raise ExportError(f"Cannot read the age of the copy at {url} ({error})") from None
    now = freshness(new)
    if now < before:
        if allow_older:
            return "older allowed"
        raise ExportError(f"This copy {now} is older than the live copy {before} at {base_url}; "
                          "put it back only by hand (allow older)")
    return "same" if now == before else "newer"


def export(service: str, out: Path, archive: Path | None = None, *, deploy: bool = False,
           allow_older: bool = False, get=read_health) -> dict:
    urls = check_addresses() if deploy else {}
    if out.exists():
        shutil.rmtree(out)
    app, files, moved, swaps, identity = _brief(archive) if service == "newsletter" else _lp() if service == "lp" else _gp()
    # The app reads only the given copy while files are written; its own readers come back
    # afterwards, whether the export succeeds or not, so the module is left as it was.
    with ExitStack() as stack:
        for module, name, value in swaps:
            stack.enter_context(patch.object(module, name, value))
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
    if service == "gp" and 'href="/funds.html"' not in (out / "index.html").read_text(encoding="utf-8"):
        raise ExportError("GP pages do not link to the fund directory")
    # Without this file the host would answer every unknown address with the first page.
    (out / "404.html").write_text('<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                                  '<meta name="robots" content="noindex"><title>페이지를 찾을 수 없습니다</title><link rel="stylesheet" href="/assets/service.css"></head>'
                                  '<body><main style="padding:48px 20px;text-align:center"><h1>페이지를 찾을 수 없습니다</h1><p><a href="/">처음 화면으로</a></p></main></body></html>', encoding="utf-8")
    if moved:
        (out / "_redirects").write_text("\n".join(moved) + "\n", encoding="utf-8")
    check_moves(out)
    (out / "_headers").write_text("/*\n  X-Content-Type-Options: nosniff\n/health.json\n  X-Robots-Tag: noindex\n  Cache-Control: no-store\n", encoding="utf-8")
    health = {"status": "ok", "service": service, "runtime": "static", "release": os.environ.get("SERVICE_RELEASE", "local"), **identity}
    (out / "health.json").write_text(json.dumps(health, ensure_ascii=False), encoding="utf-8")
    count = sum(path.is_file() for path in out.rglob("*"))
    if count > MAX_FILES:
        raise ExportError("Too many files for the host")
    result = {**health, "files": count}
    if deploy:
        check_no_paused_addresses(out)
        result["live"] = compare_with_live(health, urls[service], allow_older=allow_older, get=get)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--service", choices=SERVICES, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--archive", type=Path, help="Brief archive.json")
    parser.add_argument("--deploy", action="store_true", help="check the new addresses and the live copy's age")
    parser.add_argument("--allow-older", action="store_true", help="with --deploy: put an older copy back on purpose")
    args = parser.parse_args()
    if args.service == "newsletter" and not args.archive:
        parser.error("--archive is required for newsletter")
    try:
        print(json.dumps(export(args.service, args.out, args.archive, deploy=args.deploy,
                                allow_older=args.allow_older), ensure_ascii=False))
    except ExportError as error:
        print(f"::error title=Static export stopped::{error}")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
