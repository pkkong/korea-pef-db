#!/usr/bin/env python3
"""Put the day's Brief on a finished site without rebuilding it.

  manifest SITE            write SITE/site-files.json: every file's path and SHA-256, nothing else
  prepare  --out DIR       copy the live site, add the new issue(s) of the daily archive, check
  add      --out DIR       the same for one issue a person has decided (--issue: that issue in front of the
                           published ones), with its order, lead, summaries and links, onto --site-dir
  trial    SITE            before a full build goes out: both ways add an issue to it, for the next day and
                           for next year's first days. A changed screen shows here, not on publishing morning
  verify   --out DIR       after the upload: the live addresses serve exactly the prepared files
  settle   --out DIR       just before the upload: if the live site changed meanwhile, prepare again (twice at most)

prepare writes DIR/site (the whole folder to upload), DIR/base (the copy) and DIR/report.json.
It ends with an error, and nothing is uploaded, when the live site has no file list or does not match
it, when the archive's issue is mostly earlier news, or when any check fails. When the day is already
published it ends well with "publish": false. When the archive has no issue for the day it asks the
job that makes the archive (--source-runs): that job failed, or ended well without an issue: an error;
it has not run or is still running: "publish": false, nothing to do.
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urljoin, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.newsletter.src import brief_site_overlay as overlay  # noqa: E402

MANIFEST = "site-files.json"
SETTINGS = ("_headers", "_redirects")     # read by the host, never served: this repository keeps their text
SETTINGS_DIR = ROOT / "services/home/pages_settings"
MAX_FILES, MAX_FILE = 20_000, 25 * 1024 * 1024
MAX_NEW = 7                               # days one run may catch up
AGAIN = 2                                 # fresh starts when the live site changes under a run
KST = timezone(timedelta(hours=9))
Stop = overlay.OverlayError


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def site_files(site: Path) -> dict[str, Path]:
    return {p.relative_to(site).as_posix(): p for p in sorted(site.rglob("*")) if p.is_file()}


# --- the file list -----------------------------------------------------------------------------------

def build_manifest(site: Path) -> bytes:
    files = {name: p for name, p in site_files(site).items() if name != MANIFEST}
    if "brief/index.html" not in files or "index.html" not in files:
        raise Stop("not a whole site: index.html or brief/index.html is missing")
    return (json.dumps({name: sha(p.read_bytes()) for name, p in files.items()}, ensure_ascii=False, indent=0, sort_keys=True) + "\n").encode()


def read_manifest(raw: bytes) -> dict[str, str]:
    try:
        files = json.loads(raw)
        good = len(files) > 1 and all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in files.values())
    except (ValueError, TypeError, AttributeError):
        good = False
    if not good:
        raise Stop("the live site has no readable file list (site-files.json); publish once by hand with one")
    for name in files:
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or "\\" in name or name != path.as_posix():
            raise Stop(f"bad path in the file list: {name!r}")
    return files


# --- the live site -----------------------------------------------------------------------------------

def address(base: str, name: str) -> str:
    """The address a file is served at: pages without index.html or .html."""
    if name == "index.html" or name.endswith("/index.html"):
        name = name[:-len("index.html")]
    elif name.endswith(".html"):
        name = name[:-len(".html")]
    return f"{base.rstrip('/')}/{quote(name)}"


def fetch(url: str, tries: int = 4, headers: dict[str, str] | None = None) -> bytes:
    host = urlsplit(url).netloc
    for attempt in range(tries):
        try:
            with urlopen(Request(url, headers={"User-Agent": "site-check/1", "Cache-Control": "no-cache", **(headers or {})}), timeout=60) as reply:
                if urlsplit(reply.geturl()).netloc != host:
                    raise Stop(f"{url} is answered by another site")
                return reply.read(MAX_FILE + 1)
        except HTTPError as error:
            if error.code < 500 and error.code != 429 or attempt == tries - 1:
                raise Stop(f"{url}: HTTP {error.code}") from None
        except (URLError, TimeoutError, ConnectionError, OSError) as error:
            if attempt == tries - 1:
                raise Stop(f"{url}: {type(error).__name__}") from None
        time.sleep(2 ** attempt)
    raise AssertionError


def live_manifest(base: str) -> bytes:
    return fetch(f"{base.rstrip('/')}/{MANIFEST}?t={time.time_ns()}")


def copy_live(base: str, out: Path) -> bytes:
    """Every file of the live site, each one matching the site's own list."""
    raw = live_manifest(base)
    files = read_manifest(raw)
    other = [n for n in SETTINGS if n in files and sha((SETTINGS_DIR / n).read_bytes()) != files[n]]
    if other:
        raise Stop(f"the live site was published with another {' and '.join(other)}; copy it to {SETTINGS_DIR.relative_to(ROOT)}")

    def one(item):
        name, digest = item
        body = (SETTINGS_DIR / name).read_bytes() if name in SETTINGS else fetch(address(base, name))
        if sha(body) != digest:
            return name
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return None
    with ThreadPoolExecutor(8) as pool:
        wrong = [name for name in pool.map(one, files.items()) if name]
    if wrong:
        raise Stop(f"{len(wrong)} live file(s) differ from the file list: {', '.join(wrong[:5])}")
    (out / MANIFEST).write_bytes(raw)
    return raw


# --- checks ------------------------------------------------------------------------------------------

INTERNAL = re.compile(r"/Users/|/home/runner|/private/tmp")
BROKEN = re.compile(r"#(?:REF|DIV/0|VALUE|NAME)[!?]|#N/A|>(?:undefined|None|NaN)<")
LINK = re.compile(r'\b(?:href|src)="([^"]*)"')
ALLOWED = re.compile(r"index\.html|search-index(?:-past)?\.json|brief/(?:index\.html|archive\.json|health\.json|past/\d{4}-\d{2}\.json)"
                     r"|gp/gp-\d+\.html|lp/(?:institution|program)-[a-z0-9_-]+\.html|" + re.escape(MANIFEST))


def missing_links(name: str, page: str, files) -> set[str]:
    out = set()
    for raw in LINK.findall(page):
        link = urlsplit(raw.replace("&amp;", "&"))
        if link.scheme or link.netloc or not link.path or "${" in raw or "'" in raw:
            continue
        path = unquote(urljoin("/" + name, link.path)).lstrip("/")
        if not {path, path + "index.html", path + ".html", path + "/index.html"} & set(files):
            out.add(raw)
    return out


def _outside_panels(name: str, page: str) -> str:
    """A page without the parts a new issue may change."""
    if name == "brief/index.html":
        for mark in (overlay.DATA_MARK, overlay.DAYS_MARK, overlay.PAST_MARK):
            _, start, end = overlay._script_value(page, mark)
            page = page[:start] + page[end:]
        page = re.sub(r"<noscript><section.*?</noscript>", "", page, count=1, flags=re.S)
        page = re.sub(r'<input id="briefDateInput"[^>]*>', "", page, count=1)
        return re.sub(r'(id="briefDateLabel">)[^<]*', r"\1", page, count=1)
    if name == "index.html":
        start, end = overlay._home_span(page)
        page = page[:start] + page[end:]
        return re.sub(r"<div>브리프<small>[^<]*</small></div>", "", page, count=1)
    start, end = overlay.panel_span(page) or (0, 0)
    return page[:start] + page[end:]


def _plain(body: str) -> str:
    """A file's words as a reader gets them: JSON and HTML spellings undone, spaces gone."""
    body = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), body)
    return re.sub(r"\s+", "", unescape(body).replace('\\"', '"').replace("\\/", "/"))


def carried_text(raw_issues: list[dict], issues: list[dict], before: dict[str, str], after: dict[str, str], size: int = 12) -> list[str]:
    """Files that now hold words of an article's text. The daily archive carries a few sentences of
    each article; any 12 letters of them in a row are looked for, wherever they might have ended up.
    Headlines and firms' names (issues: the new ones as shown), and what a file already said, do not count."""
    said = [str(a.get(k) or "") for i in issues for a in i["articles"] for k in ("title", "source")]
    said += [str(n) for i in issues for a in i["articles"] for k in ("gpNames", "lpNames") for n in a.get(k) or []]
    said += [str(x.get("name") or "") for i in issues for a in i["articles"] for k in ("gpProfileLinks", "lpProfileLinks") for x in a.get(k) or []]
    said = [_plain(x) for x in said]
    pieces = set()
    for a in (a for i in raw_issues for a in i.get("articles") or []):
        for text in [str(a.get("summaryText") or ""), *map(str, a.get("summaryLines") or [])]:
            text = _plain(text)
            pieces |= {text[n:n + size] for n in range(len(text) - size + 1)}
    pieces -= {x[n:n + size] for x in said for n in range(len(x) - size + 1)}
    found = []
    for name, body in after.items():
        now = _plain(body)
        held = pieces & {now[n:n + size] for n in range(len(now) - size + 1)} if pieces else set()
        if held:
            was = _plain(before.get(name, ""))
            if any(now.count(p) > was.count(p) for p in held):
                found.append(name)
    return found


SCRIPT = re.compile(r"<script(?:\s[^>]*)?>", re.I)
IN_SCRIPT = re.compile(r"<!--|-->|<(/?)script(?=[\s/>])", re.I)


def scripts(page: str) -> list[str]:
    """The page's scripts as a browser cuts them: after '<!--' a '<script' hides the next '</script'."""
    out, at = [], 0
    while opened := SCRIPT.search(page, at):
        start = at = opened.end()
        comment = nested = False
        for mark in IN_SCRIPT.finditer(page, start):
            if mark.group(0) == "<!--":
                comment = True
            elif mark.group(0) == "-->":
                comment = nested = False
            elif not mark.group(1):
                nested = nested or comment
            elif nested:
                nested = False
            else:
                out.append(page[start:mark.start()])
                at = mark.end()
                break
        else:
            return [*out, page[start:]]            # never closed: the rest of the page is script
    return out


def unreadable_data(page: str) -> list[str]:
    """Problems that would keep a browser from the Brief page's data."""
    problems = []
    holding = [s for s in scripts(page) if overlay.DATA_MARK in s]
    if len(holding) != 1 or "<" in re.sub(r'"(?:[^"\\]|\\.)*"', "", holding[0]):
        problems.append("Brief page: a browser does not read the data's script to its end")
    for mark in (overlay.DATA_MARK, overlay.DAYS_MARK, overlay.PAST_MARK):
        value, start, end = overlay._script_value(page, mark)
        if "<" in page[start:end]:
            problems.append(f"Brief page: '<' in the data of {mark.split()[0]}")
        try:
            read = len(holding) == 1 and overlay._script_value(holding[0], mark)[0] == value
        except (ValueError, overlay.OverlayError):
            read = False
        if not read:
            problems.append(f"Brief page: a browser does not read {mark.split()[0]}")
    return problems


def browser() -> str:
    names = ("google-chrome", "google-chrome-stable", "chromium", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    return next((found for n in names if (found := shutil.which(n))), "")


class Pages(http.server.SimpleHTTPRequestHandler):
    """A site folder served as the host serves it: pages without .html."""

    def do_GET(self):
        path = self.path.split("?")[0]
        if not path.endswith("/") and "." not in path.rsplit("/", 1)[-1]:
            self.path = path + ".html"
        return super().do_GET()

    def log_message(self, *_):
        pass


def drawn_page(site: Path, path: str, chrome: str) -> str:
    """The page after its scripts have run, from a browser without a window that reaches no other host.
    Empty when the browser itself does not start."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Pages, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
            done = subprocess.run(
                [chrome, "--headless=new", "--disable-gpu", "--mute-audio", "--no-first-run", f"--user-data-dir={profile}",
                 "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1", "--virtual-time-budget=10000", "--dump-dom",
                 f"http://127.0.0.1:{server.server_address[1]}{path}"], capture_output=True, timeout=120)
    except OSError:
        return ""
    except subprocess.TimeoutExpired:
        raise Stop(f"the browser did not finish drawing {path}") from None
    finally:
        server.shutdown()
        server.server_close()
    return "" if done.returncode else done.stdout.decode("utf-8", "replace")


def seen_in_browser(site: Path) -> bool:
    """Whether a browser looked. It stops when a headline of the newest issue is not on the drawn Brief page."""
    chrome = browser()
    page = drawn_page(site, "/brief/", chrome) or drawn_page(site, "/brief/", chrome) if chrome else ""
    if not page:
        return False
    issue = overlay.page_issues((site / "brief/index.html").read_text(encoding="utf-8"))[0]
    drawn = re.sub(r"<(script|noscript|style)\b.*?</\1>", "", page, flags=re.S)
    rows = {(unescape(url), " ".join(unescape(re.sub(r"<[^>]+>", "", text)).split()))
            for url, text in re.findall(r'<h3 class="pn-article-title"><a href="([^"]*)"[^>]*>(.*?)</a>', drawn, re.S)}
    hidden = [a["title"] for a in issue["articles"] if (a["url"], " ".join(a["title"].split())) not in rows]
    if hidden:
        raise Stop(f"{len(hidden)} of {len(issue['articles'])} articles of the new issue do not show in a browser: {hidden[:3]}")
    return True


def label_problems(name: str, page: str, day: str) -> list[str]:
    """A related-article panel the issue went to: its rows stand first, and each label tells its own year."""
    span = overlay.panel_span(page)
    labels = re.findall(r'[?&]date=(\d{4}-\d\d-\d\d)"[^>]*>\s*([\d.]+) 브리프', page[span[0]:span[1]] if span else "")
    problems = []
    new = sum(d == day for d, _ in labels)
    if not new or any(d != day for d, _ in labels[:new]):
        problems.append(f"{name}: the new issue's articles do not stand first")
    wrong = [f"{text} for {d}" for d, text in labels if f"{text} 브리프" != overlay.issue_label(d, day[:4])]
    if wrong:
        problems.append(f"{name}: an issue is named without its year: {wrong[:3]}")
    return problems


def check(base: Path, site: Path, added: list[str], raw_issues: list[dict] = (), decided: bool = False) -> list[str]:
    """Problems that stop the publication; empty when the site may go out. decided: a person chose the
    issue's summaries, so it may carry them."""
    before, after = site_files(base), site_files(site)
    text = lambda folder, name: (folder / name).read_text(encoding="utf-8")
    problems = []
    changed = [n for n in after if n not in before or before[n].read_bytes() != after[n].read_bytes()]
    if set(before) - set(after):
        problems.append(f"files gone: {sorted(set(before) - set(after))[:5]}")
    problems += [f"unexpected change: {n}" for n in changed if not ALLOWED.fullmatch(n)]
    if len(after) > MAX_FILES:
        problems.append(f"{len(after)} files, limit {MAX_FILES}")
    problems += [f"{n} is over 25 MiB" for n, p in after.items() if p.stat().st_size > MAX_FILE]
    # Earlier issues: not one letter changes, in the archive, on the Brief page, in the past files or in search.
    old, new = json.loads(text(base, "brief/archive.json")), json.loads(text(site, "brief/archive.json"))
    if [i["reportDate"] for i in new[:len(added)]] != added or new[len(added):] != old:
        problems.append("earlier issues changed in the archive")

    def shown(folder):
        issues = list(overlay.page_issues(text(folder, "brief/index.html")))
        for name in sorted(site_files(folder), reverse=True):
            if re.fullmatch(r"brief/past/\d{4}-\d{2}\.json", name):
                issues += json.loads(text(folder, name))
        return {i["reportDate"]: i for i in issues}, len(issues)
    (was, was_count), (now, now_count) = shown(base), shown(site)
    if {d: i for d, i in now.items() if d not in added} != was or now_count != was_count + len(added) or now_count != len(new):
        problems.append("earlier issues changed on the Brief page or in its past files")

    def search(folder, articles_of):
        rows = json.loads(text(folder, "search-index.json")) + json.loads(text(folder, "search-index-past.json"))
        days = {d.replace("-", ".") for d in articles_of}
        return [json.dumps(r, ensure_ascii=False, sort_keys=True) for r in rows if not (r["t"] == "기사" and r.get("d") in days)]
    if sorted(search(base, added)) != sorted(search(site, added)):
        problems.append("earlier search rows changed")
    for day in added:
        issue = now.get(day) or {"articles": []}
        if not decided and any(a.get("summaryShown") or a.get("summaryText") or a.get("summaryLines") for a in issue["articles"]):
            problems.append(f"{day}: an article carries a summary")
        if sum(bool(a.get("lead")) for a in issue["articles"]) != 1:
            problems.append(f"{day}: not one lead story")
    # An issue leaving the Brief page moves to its month's file, so the two are read together.
    moved = lambda name: "brief" if re.fullmatch(r"brief/(?:index\.html|past/.*)", name) else "search" if name.startswith("search-index") else name
    words = lambda folder: {key: "\n".join(text(folder, n) for n in changed if moved(n) == key and (folder / n).exists())
                            for key in {moved(n) for n in changed}}
    problems += [f"text of an article in {n}" for n in carried_text(list(raw_issues), [now[d] for d in added if d in now], words(base), words(site))]
    problems += unreadable_data(text(site, "brief/index.html"))
    for name in changed:
        if name == MANIFEST:
            continue
        body, was_body = text(site, name), text(base, name) if name in before else ""
        for what, rule in (("internal words", INTERNAL), ("broken value", BROKEN)):
            fresh = sorted(set(rule.findall(body)) - set(rule.findall(was_body)))
            if fresh:
                problems.append(f"{name}: {what} {fresh[:3]}")
        if name.endswith(".html"):
            lost = missing_links(name, body, after) - missing_links(name, was_body, before)
            if lost:
                problems.append(f"{name}: links to nothing {sorted(lost)[:3]}")
            if _outside_panels(name, body) != _outside_panels(name, was_body):
                problems.append(f"{name}: changed outside its Brief panel")
            if name.startswith(("gp/", "lp/")):
                problems += label_problems(name, body, next((d for d in added if f'date={d}"' in body), added[0]))
    if text(site, MANIFEST).encode() != build_manifest(site):
        problems.append("the file list is not this site's")
    return problems


# --- commands ----------------------------------------------------------------------------------------

def source_state(runs: str, day: str) -> str:
    """How the job that makes the daily archive stands on the day: 'none', 'running', 'success' or how it failed.

    runs: the address of its runs in GitHub's API. A public repository's runs can be read by anyone;
    a token only raises the number of calls allowed."""
    token = os.environ.get("GITHUB_TOKEN", "")
    for headers in ([{"Authorization": f"Bearer {token}"}] if token else []) + [{}]:
        try:
            found = json.loads(fetch(runs, headers=headers))["workflow_runs"]
            mine = [r for r in found if datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")).astimezone(KST).date().isoformat() == day]
            if any(r["status"] != "completed" for r in mine):
                return "running"
            return str(max(mine, key=lambda r: r["created_at"])["conclusion"]) if mine else "none"
        except (Stop, ValueError, KeyError, TypeError):
            continue
    raise Stop("cannot read how the daily archive's job ended")


def read_archive(source: str, day: str, wait: int, runs: str = "") -> list[dict] | str:
    """The daily archive once it holds the day's issue, or why there is none and nothing is wrong.
    A cached older copy may be served for a few minutes."""
    until, failed = time.monotonic() + wait, False
    while True:
        remote = source.startswith("https://")
        raw = fetch(f"{source}?t={time.time_ns()}") if remote else Path(source).read_bytes()
        try:
            issues = json.loads(raw)
            newest = max(str(i["reportDate"]) for i in issues)
        except (ValueError, KeyError, TypeError):
            raise Stop("the daily archive cannot be read") from None
        if day in {i["reportDate"] for i in issues}:
            return issues
        missing = f"the daily archive has no issue for {day} (newest {newest})"
        state = source_state(runs, day) if runs else ""
        if state not in ("", "none", "running", "success") and not failed:
            # It may have failed after it had put the archive out: give the address five minutes to show it.
            until, failed = min(until, time.monotonic() + 300), True
        if not remote or time.monotonic() >= until:
            if failed and state not in ("none", "running", "success"):
                raise Stop(f"{missing}: the job that makes it ended with '{state}'")
            if state in ("none", "running"):
                return f"{missing}: the job that makes it {'has not run' if state == 'none' else 'is still running'}"
            raise Stop(missing + (": the job that makes it ended well" if state else ""))
        time.sleep(60)


def live_day(base_url: str) -> str:
    """The newest issue the live site shows."""
    try:
        day = str(json.loads(fetch(f"{base_url.rstrip('/')}/brief/health.json?t={time.time_ns()}"))["report_date"])
    except (ValueError, KeyError, TypeError):
        day = ""
    if not overlay.DAY.fullmatch(day):
        raise Stop("the live Brief does not say which issue it shows")
    return day


def write_report(out: Path, report: dict) -> dict:
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return report


def _write(site: Path, changes: dict[str, str]) -> None:
    for name, body in changes.items():
        (site / name).parent.mkdir(parents=True, exist_ok=True)
        (site / name).write_bytes(body.encode())


def _own_list(folder: Path) -> bytes:
    """The folder's file list, which must be its own."""
    raw = (folder / MANIFEST).read_bytes() if (folder / MANIFEST).exists() else b""
    read_manifest(raw)
    if raw != build_manifest(folder):
        raise Stop("the folder differs from its file list")
    return raw


def _finish(out: Path, report: dict, raw_issues: list[dict] = (), decided: bool = False, look: bool = True) -> dict:
    """The last part of both ways: the file list, every check, and the report."""
    base, site = out / "base", out / "site"
    (site / MANIFEST).write_bytes(build_manifest(site))
    problems = check(base, site, report["added"], raw_issues, decided)
    if problems:
        raise Stop("checks failed: " + "; ".join(problems[:10]))
    overlay.self_check(lambda name: (site / name).read_text(encoding="utf-8"), site_files(site))
    if look:
        report["notes"].append("every article of the new issue shows in a browser" if seen_in_browser(site)
                               else "no browser started here; the page's data was only read by a browser's rules")
    old, new = site_files(base), site_files(site)
    report.update(publish=True, changed=[n for n in new if n not in old or old[n].read_bytes() != new[n].read_bytes()], files=len(new))
    return write_report(out, report)


FIRST_ADDRESS = re.compile(r"^https://kpef-(gp|lp)\.vercel\.app/([a-z0-9_-]+\.html)$")


def decided_issue(issues: list[dict], published: list[dict], ordered: bool) -> tuple[dict, dict, dict[str, dict]]:
    """(stored issue, issue as shown, what its search rows carry besides) for an issue a person decided,
    made by the functions the full build uses, so the next full build draws the same."""
    from services.home.src.search_index import _summary
    from services.newsletter.src import section_display
    from services.newsletter.web.newsletter_ui import screen_archive
    from services.shared.web.panels import article_date
    if issues[1:] != published:
        raise Stop("the issues after the new one are not the published ones")
    # The collector may still name the manager and institution pages by their first address. The published
    # archive keeps this site's own paths, so the new issue is stored and shown with them; any other address stops.
    issues = [json.loads(json.dumps(issues[0])), *issues[1:]]
    for a in issues[0]["articles"]:
        for x in [*(a.get("gpProfileLinks") or []), *(a.get("lpProfileLinks") or []), *(a.get("programLinks") or [])]:
            x["url"] = FIRST_ADDRESS.sub(r"/\1/\2", str(x.get("url") or ""))
    shown = screen_archive(issues)[0]
    if ordered:                                  # what brief_section_display.json's "ordered" does in a full build
        shown["orderSet"] = True
    for a in shown["articles"]:
        for x in [*(a.get("gpProfileLinks") or []), *(a.get("lpProfileLinks") or []), *(a.get("programLinks") or [])]:
            if not str(x.get("url") or "").startswith("/"):
                raise Stop(f"a link that is not to this site's page: {x.get('url')} ({a['title'][:40]})")
    more = {}
    for a in section_display.apply(issues)[0]["articles"]:
        ran, summary = article_date(a.get("publishedDate", "")), _summary(a)
        more[a["url"]] = {**({"p": ran} if ran else {}), **({"x": summary} if summary else {})}
    if set(more) != {a["url"] for a in shown["articles"]}:
        raise Stop("the first page and the Brief would show different articles")
    return issues[0], shown, more


def add(out: Path, issue: Path, day: str, site_dir: Path, ordered: bool, look: bool = True) -> dict:
    """One decided issue onto a finished site folder, which is only read."""
    if out.exists() and any(out.iterdir()):
        raise Stop(f"{out} is not empty")
    base, site = out / "base", out / "site"
    base.mkdir(parents=True)
    shutil.copytree(site_dir, base, dirs_exist_ok=True)
    raw = _own_list(base)
    read = lambda name: (base / name).read_text(encoding="utf-8")
    files = site_files(base)
    overlay.self_check(read, files)
    issues = json.loads(issue.read_text(encoding="utf-8"))
    if issues[0]["reportDate"] != day:
        raise Stop(f"the decided issue is of {issues[0]['reportDate']}, not {day}")
    stored, shown, more = decided_issue(issues, json.loads(read("brief/archive.json")), ordered)
    changes, notes = overlay.add_issue(read, files, stored, shown)
    rows = json.loads(changes["search-index.json"])
    for r in rows:
        if r["t"] == "기사" and r.get("d") == shown["visibleDate"]:
            r.update(more[r["u"]])
    changes["search-index.json"] = overlay._index_text(rows)
    shutil.copytree(base, site)
    _write(site, changes)
    return _finish(out, {"day": day, "base": sha(raw), "publish": False, "added": [day], "changed": [], "notes": notes}, decided=True, look=look)


def trial_days(newest: str) -> list[str]:
    """The next day, and the first and fourth of the next January."""
    year = int(newest[:4]) + 1
    return [(datetime.fromisoformat(newest) + timedelta(days=1)).date().isoformat(), f"{year}-01-01", f"{year}-01-04"]


def trial_issue(archive: list[dict], day: str) -> dict:
    """An issue for the day out of published articles with links to every kind of page, under other
    headlines and addresses, each with a summary that the automatic way must leave out."""
    rows = [a for i in archive for a in i["articles"]]
    picked = []
    for field in ("gpProfileLinks", "lpProfileLinks", "programLinks", "title"):
        picked += [a for a in rows if a.get(field) and a not in picked][:6]
    articles = []
    for n, a in enumerate(json.loads(json.dumps(picked))):
        for key in ("leadPick", "storyWith", "summaryOwn"):
            a.pop(key, None)
        line = f"점검용으로 {n}번째 기사에 붙인 요약 문장이며 공개되지 않습니다."
        names = " ".join(x["name"] for x in [*(a.get("gpProfileLinks") or []), *(a.get("lpProfileLinks") or [])])   # a headline must name what it links to
        a.update(id=f"trial-{day}-{n}", rank=n, title=f"[점검 {n}] {names} {a['title']}", url=f"https://news.example/{day}/{n}", summaryText=line, summaryLines=[line])
        articles.append(a)
    return {"reportDate": day, "visibleDate": day.replace("-", "."), "basis": "", "articleCount": len(articles), "articles": articles}


def trial(site_dir: Path, days: list[str] | None = None, look: bool = True) -> list[dict]:
    """Both ways of adding an issue, tried on a finished site for each day. Every problem is told at once."""
    archive = json.loads((site_dir / "brief/archive.json").read_text(encoding="utf-8"))
    done, failed = [], []
    other = [n for n in SETTINGS if (site_dir / n).exists() and (site_dir / n).read_bytes() != (SETTINGS_DIR / n).read_bytes()]
    if other:
        failed.append(f"{' and '.join(other)} differ from {SETTINGS_DIR.relative_to(ROOT)}, which the automatic way copies")
    with tempfile.TemporaryDirectory() as folder:
        if not (site_dir / MANIFEST).exists():       # written when the site is published; the folder itself is only read
            site_dir = Path(shutil.copytree(site_dir, Path(folder) / "site"))
            (site_dir / MANIFEST).write_bytes(build_manifest(site_dir))
        _try_days(site_dir, archive, days or trial_days(archive[0]["reportDate"]), look, done, failed)
    if failed:
        raise Stop("a new issue cannot go onto this site: " + " | ".join(failed))
    return done


def _try_days(site_dir: Path, archive: list[dict], days: list[str], look: bool, done: list[dict], failed: list[str]) -> None:
    for day in dict.fromkeys(days):
        issue = trial_issue(archive, day)
        decided = json.loads(json.dumps(issue))
        decided["articles"][0].update(leadPick=True, summaryOwn=True)
        for way in ("automatic", "decided"):
            with tempfile.TemporaryDirectory() as folder:
                source, out = Path(folder) / "archive.json", Path(folder) / "out"
                source.write_text(json.dumps([issue if way == "automatic" else decided, *archive], ensure_ascii=False), encoding="utf-8")
                try:
                    report = (prepare(out, str(source), day, base_dir=site_dir, look=look) if way == "automatic"
                              else add(out, source, day, site_dir, ordered=True, look=look))
                    for kind in ("gp/", "lp/institution-"):
                        if not any(n.startswith(kind) for n in report["changed"]):
                            raise Stop(f"no {kind} page was reached, so its panel was not tried")
                    done.append({"day": day, "way": way, "changed": len(report["changed"])})
                except (Stop, KeyError, ValueError, TypeError, AttributeError, StopIteration, ImportError) as error:
                    failed.append(f"{day}, {way}: {type(error).__name__ + ': ' if not isinstance(error, Stop) else ''}{error}")


def prepare(out: Path, archive: str, day: str, base_url: str = "", base_dir: Path | None = None, wait: int = 0, runs: str = "",
            look: bool = True) -> dict:
    if out.exists() and any(out.iterdir()):
        raise Stop(f"{out} is not empty")
    base, site = out / "base", out / "site"
    base.mkdir(parents=True)
    report = {"day": day, "base": "", "publish": False, "added": [], "changed": [], "notes": []}
    if not base_dir and live_day(base_url) >= day:
        return write_report(out, {**report, "notes": [f"{day} is already published"]})
    source = read_archive(archive, day, wait, runs)
    if isinstance(source, str):
        return write_report(out, {**report, "notes": [source]})
    if base_dir:
        shutil.copytree(base_dir, base, dirs_exist_ok=True)
        raw = _own_list(base)
    else:
        raw = copy_live(base_url, base)
    report["base"] = sha(raw)
    read_base = lambda name: (base / name).read_text(encoding="utf-8")
    live = json.loads(read_base("brief/archive.json"))
    newest = live[0]["reportDate"]
    if newest < day:
        overlay.self_check(read_base, site_files(base))
        # Issue by issue, oldest first, so a day an earlier run missed is caught up in its place.
        waiting = sorted((i for i in source if newest < str(i["reportDate"]) <= day), key=lambda i: i["reportDate"])
        if len(waiting) > MAX_NEW:
            raise Stop(f"{len(waiting)} issues are waiting; more than {MAX_NEW} needs a person")
        shutil.copytree(base, site)
        read = lambda name: (site / name).read_text(encoding="utf-8")
        for raw_issue in waiting:
            files = site_files(site)
            stored, shown = overlay.new_issue(raw_issue, read=read, files=files, earlier=[
                *live, *(i for i in source if str(i["reportDate"]) < str(raw_issue["reportDate"]))])
            changes, notes = overlay.add_issue(read, files, stored, shown)
            _write(site, changes)
            report["added"].insert(0, stored["reportDate"])
            report["notes"] += [*notes, f"{stored['reportDate']}: {len(stored['articles'])} of {len(raw_issue['articles'])} articles are new"]
        return _finish(out, report, waiting, look=look)
    return write_report(out, report)


def settle(out: Path, archive: str, day: str, base_url: str, runs: str = "") -> dict:
    """The report of a prepared site whose base is live right now. When someone else has published
    since, that release is the new base: everything is thrown away and prepared again from it."""
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    for left in range(AGAIN, -1, -1):
        if not report["publish"] or sha(live_manifest(base_url)) == report["base"]:
            return report
        if left:
            print("the live site changed meanwhile; preparing again from the new one")
            shutil.rmtree(out)
            report = prepare(out, archive, day, base_url, runs=runs)
    raise Stop(f"the live site kept changing after {AGAIN} fresh starts; nothing is uploaded")


def verify(out: Path, base_url: str, wait: int = 300, sample: int = 40) -> int:
    """Every changed file and a spread of the others, as the live address serves them."""
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    files = {n: p for n, p in site_files(out / "site").items() if n not in SETTINGS}
    others = [n for n in files if n not in report["changed"]]
    names = [*report["changed"], *others[::max(1, len(others) // sample)]]
    until = time.monotonic() + wait
    while True:
        def differs(name):
            try:
                return fetch(address(base_url, name) + f"?t={time.time_ns()}") != files[name].read_bytes()
            except Stop:
                return True
        with ThreadPoolExecutor(8) as pool:
            wrong = [n for n, bad in zip(names, pool.map(differs, names)) if bad]
        if not wrong:
            return len(names)
        if time.monotonic() >= until:
            raise Stop(f"{len(wrong)} of {len(names)} live files are not the uploaded ones: {', '.join(wrong[:5])}")
        names = wrong if len(wrong) < len(names) else names
        time.sleep(15)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("manifest").add_argument("site", type=Path)
    sub = commands.add_parser("trial")
    sub.add_argument("site", type=Path)
    sub.add_argument("--day", action="append", help="another day to try instead of the usual ones; may be repeated")
    sub = commands.add_parser("add")
    sub.add_argument("--out", type=Path, required=True)
    sub.add_argument("--site-dir", type=Path, required=True, help="the finished site folder")
    sub.add_argument("--issue", type=Path, required=True, help="the archive with the decided issue in front")
    sub.add_argument("--day", required=True)
    sub.add_argument("--ordered", action="store_true", help="a person set the issue's order")
    for name in ("prepare", "settle", "verify"):
        sub = commands.add_parser(name)
        sub.add_argument("--out", type=Path, required=True)
        sub.add_argument("--site-url", default="")
        if name != "verify":
            sub.add_argument("--archive", required=True, help="address or file of the daily archive")
            sub.add_argument("--source-runs", default="", help="address of the runs of the job that makes the archive")
            sub.add_argument("--day", default="", help="the issue that must be there; today in Korea when empty")
        if name == "prepare":
            sub.add_argument("--site-dir", type=Path, help="a finished site folder instead of the live site (local trial)")
            sub.add_argument("--wait", type=int, default=0, help="seconds to wait for the day's issue")
    args = parser.parse_args(argv)
    try:
        if args.command == "manifest":
            body = build_manifest(args.site)
            (args.site / MANIFEST).write_bytes(body)
            print(f"{MANIFEST}: {len(json.loads(body))} files")
            return 0
        if args.command == "trial":
            for row in trial(args.site, args.day):
                print(f"{row['day']} {row['way']}: {row['changed']} files changed, all checks passed")
            return 0
        if args.command == "add":
            print(json.dumps(add(args.out, args.issue, args.day, args.site_dir, args.ordered), ensure_ascii=False, indent=1))
            return 0
        if not (args.site_url.startswith("https://") or args.command == "prepare" and args.site_dir):
            raise Stop("--site-url must be an https address")
        if args.command == "verify":
            print(f"{verify(args.out, args.site_url)} live files are the uploaded ones")
        else:
            day = args.day or datetime.now(KST).date().isoformat()
            if not overlay.DAY.fullmatch(day):
                raise Stop(f"bad day {day!r}")
            report = (prepare(args.out, args.archive, day, args.site_url, args.site_dir, args.wait, args.source_runs) if args.command == "prepare"
                      else settle(args.out, args.archive, day, args.site_url, args.source_runs))
            if not report["publish"]:
                print(f"NOTHING TO DO: {'; '.join(report['notes'])}")
            print(json.dumps(report, ensure_ascii=False, indent=1))
            if os.environ.get("GITHUB_OUTPUT"):
                with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
                    handle.write(f"publish={'true' if report['publish'] else 'false'}\n")
    except Stop as error:
        print(f"STOPPED: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
