#!/usr/bin/env python3
"""Public newsletter freshness and deployment-status checks.

GitHub Actions workflows call this module so mirror, Supabase, Vercel, and
watchdog checks share one tested implementation instead of embedding Python in
workflow YAML.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse, urlunparse
from urllib.error import HTTPError
from urllib.request import Request, urlopen


JsonFetcher = Callable[[str, int], Any]

NEWSLETTER_REQUIRED_FILES = {
    "index.html",
    "daily-news.html",
    "archive.json",
    "health.json",
    ".nojekyll",
    "assets/service.css",
    "assets/service.js",
    "apple-touch-icon.png",
}
NEWSLETTER_ONLY_ZERO_HEALTH_KEYS = ("lp_monitor_count", "gp_count", "gp_profile_page_count")
WATCHDOG_APP_FRESH_DATA_SOURCES = {"supabase", "archive_fallback"}


class AppDisabledError(RuntimeError):
    """The hosting provider has switched the app's deployment off (not a data problem)."""


def is_app_disabled(exc: BaseException) -> bool:
    """Vercel's answer for a deployment it disabled: HTTP 402 with x-vercel-error DEPLOYMENT_DISABLED.

    Only this exact signal counts; any other error, a wrong date or a wrong
    article count still fails the check.
    """
    if not isinstance(exc, HTTPError) or exc.code != 402:
        return False
    headers = exc.headers or {}
    return str(headers.get("x-vercel-error") or "").strip().upper() == "DEPLOYMENT_DISABLED"


def _clean_base_url(value: str) -> str:
    return value.rstrip("/")


def _github_pages_raw_base_url(mirror_url: str) -> str:
    parsed = urlparse(_clean_base_url(mirror_url))
    host = parsed.netloc.lower()
    if not host.endswith(".github.io"):
        return ""
    owner = host[: -len(".github.io")]
    repo = parsed.path.strip("/").split("/", 1)[0]
    if not owner or not repo:
        return ""
    return f"https://raw.githubusercontent.com/{owner}/{repo}/gh-pages"


def _raw_mirror_base_urls(mirror_url: str) -> list[str]:
    bases: list[str] = []
    override = os.environ.get("NEWSLETTER_RAW_MIRROR_URL", "").strip()
    if override:
        bases.append(_clean_base_url(override))
    inferred = _github_pages_raw_base_url(mirror_url)
    if inferred:
        bases.append(inferred)
    deduped: list[str] = []
    for base in bases:
        if base not in deduped and base != _clean_base_url(mirror_url):
            deduped.append(base)
    return deduped


def _cache_busted_url(url: str, label: str, key: str) -> str:
    parsed = urlparse(url)
    sep = "&" if parsed.query else ""
    query = f"{parsed.query}{sep}{label}={int(time.time())}-{key}"
    return urlunparse(parsed._replace(query=query))


def fetch_json_url(url: str, timeout: int = 20) -> Any:
    request = Request(
        url,
        headers={
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "User-Agent": "kpef-newsletter-status/1.0",
        },
    )
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def fetch_json_busted(
    url: str,
    *,
    label: str,
    key: str,
    timeout: int = 20,
    fetcher: JsonFetcher = fetch_json_url,
) -> Any:
    return fetcher(_cache_busted_url(url, label, key), timeout)


def issue_article_count(archive: Any, report_date: str) -> int:
    if not isinstance(archive, list):
        return 0
    entry = next(
        (row for row in archive if isinstance(row, dict) and row.get("reportDate") == report_date),
        None,
    )
    return len(entry.get("articles") or []) if isinstance(entry, dict) else 0


def _syncable_archive_snapshot(
    *,
    requested_report_date: str,
    base_url: str,
    source: str,
    label: str,
    fetcher: JsonFetcher,
) -> dict[str, Any]:
    cache_key = requested_report_date or str(int(time.time()))
    health = fetch_json_busted(
        f"{base_url}/health.json",
        label=label,
        key=cache_key,
        timeout=20,
        fetcher=fetcher,
    )
    archive = fetch_json_busted(
        f"{base_url}/archive.json",
        label=label,
        key=cache_key,
        timeout=20,
        fetcher=fetcher,
    )
    if not isinstance(health, dict):
        raise RuntimeError(f"{source} health.json is not an object")
    if not isinstance(archive, list):
        raise RuntimeError(f"{source} archive.json is not a list")
    source_report_date = str(health.get("report_date") or "")
    report_date = requested_report_date or source_report_date
    if not report_date:
        raise RuntimeError(f"{source} health.json does not contain report_date")
    if source_report_date != report_date:
        raise RuntimeError(f"{source} report_date={source_report_date} expected={report_date}")
    article_count = int(health.get("article_count") or 0)
    archive_count = issue_article_count(archive, report_date)
    if article_count <= 0 or archive_count != article_count:
        raise RuntimeError(f"{source} archive is not syncable: health={article_count} archive={archive_count}")
    return {
        "source": source,
        "health": health,
        "archive": archive,
        "report_date": report_date,
        "article_count": article_count,
        "archive_count": archive_count,
    }


def syncable_public_archive_snapshot(
    *,
    requested_report_date: str,
    mirror_url: str,
    label: str,
    fetcher: JsonFetcher = fetch_json_url,
) -> dict[str, Any]:
    base_url = _clean_base_url(mirror_url)
    errors: list[str] = []
    try:
        return _syncable_archive_snapshot(
            requested_report_date=requested_report_date,
            base_url=base_url,
            source="pages_mirror",
            label=label,
            fetcher=fetcher,
        )
    except Exception as exc:  # noqa: BLE001 - fallback reports all checked sources.
        errors.append(f"pages_mirror: {exc}")

    for raw_base_url in _raw_mirror_base_urls(mirror_url):
        try:
            snapshot = _syncable_archive_snapshot(
                requested_report_date=requested_report_date,
                base_url=raw_base_url,
                source="raw_github_pages",
                label=label,
                fetcher=fetcher,
            )
            snapshot["fallback_reason"] = "; ".join(errors)
            return snapshot
        except Exception as exc:  # noqa: BLE001 - continue checking configured fallbacks.
            errors.append(f"raw_github_pages: {exc}")

    raise RuntimeError("; ".join(errors))


def mirror_snapshot(
    *,
    report_date: str,
    mirror_url: str,
    label: str,
    fetcher: JsonFetcher = fetch_json_url,
) -> dict[str, Any]:
    base_url = _clean_base_url(mirror_url)
    health = fetch_json_busted(
        f"{base_url}/health.json",
        label=label,
        key=report_date,
        timeout=20,
        fetcher=fetcher,
    )
    archive = fetch_json_busted(
        f"{base_url}/archive.json",
        label=label,
        key=report_date,
        timeout=20,
        fetcher=fetcher,
    )
    mirror_date = str(health.get("report_date") or "") if isinstance(health, dict) else ""
    article_count = int(health.get("article_count") or 0) if isinstance(health, dict) else 0
    archive_count = issue_article_count(archive, report_date)
    return {
        "health": health,
        "archive": archive,
        "report_date": mirror_date,
        "article_count": article_count,
        "archive_count": archive_count,
        "fresh": mirror_date == report_date and article_count > 0 and archive_count == article_count,
    }


def mirror_freshness(
    *,
    report_date: str,
    mirror_url: str,
    event_name: str,
    fetcher: JsonFetcher = fetch_json_url,
) -> dict[str, Any]:
    if event_name != "schedule":
        return {
            "should_run": True,
            "reason": "manual run",
            "public_date": "",
            "public_article_count": 0,
            "public_archive_count": 0,
        }

    mirror_date = ""
    article_count = 0
    archive_count = 0
    mirror_error = ""
    mirror_fresh = False
    try:
        snapshot = mirror_snapshot(
            report_date=report_date,
            mirror_url=mirror_url,
            label="freshness",
            fetcher=fetcher,
        )
        mirror_date = str(snapshot["report_date"])
        article_count = int(snapshot["article_count"])
        archive_count = int(snapshot["archive_count"])
        mirror_fresh = bool(snapshot["fresh"])
    except (OSError, json.JSONDecodeError, ValueError, TimeoutError) as exc:
        mirror_error = str(exc)

    if mirror_fresh:
        should_run = False
        reason = f"mirror already fresh ({mirror_date}/{article_count})"
    else:
        should_run = True
        reason = (
            "mirror stale "
            f"(mirror={mirror_date or 'missing'}/{article_count}/{archive_count}"
            f"{' error=' + mirror_error if mirror_error else ''}, expected={report_date})"
        )

    return {
        "should_run": should_run,
        "reason": reason,
        "public_date": mirror_date,
        "public_article_count": article_count,
        "public_archive_count": archive_count,
    }


def check_local_artifacts(site_dir: Path) -> dict[str, Any]:
    health_path = site_dir / "health.json"
    archive_path = site_dir / "archive.json"
    health = json.loads(health_path.read_text(encoding="utf-8"))
    archive = json.loads(archive_path.read_text(encoding="utf-8"))
    missing = sorted(path for path in NEWSLETTER_REQUIRED_FILES if not (site_dir / path).exists())
    if missing:
        raise RuntimeError(f"Missing generated files: {', '.join(missing)}")
    article_count = int(health.get("article_count") or 0)
    if article_count <= 0:
        raise RuntimeError("article_count is 0; keeping the existing public newsletter instead of publishing an empty issue")
    if not isinstance(archive, list):
        raise RuntimeError("archive.json must be a list")
    return {
        "health": health,
        "archive_count": len(archive),
        "article_count": article_count,
    }


def download_verified_archive(
    *,
    requested_report_date: str,
    mirror_url: str,
    out_path: Path,
    fetcher: JsonFetcher = fetch_json_url,
) -> dict[str, Any]:
    snapshot = syncable_public_archive_snapshot(
        requested_report_date=requested_report_date,
        mirror_url=mirror_url,
        label="sync",
        fetcher=fetcher,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(snapshot["archive"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "source": snapshot["source"],
        "report_date": snapshot["report_date"],
        "article_count": snapshot["article_count"],
        "archive_count": snapshot["archive_count"],
        "archive_path": str(out_path),
    }


def verify_public_mirror(
    *,
    report_date: str,
    mirror_url: str,
    expected_health_path: Path,
    expected_archive_path: Path,
    deadline_seconds: int = 180,
    poll_seconds: int = 10,
    fetcher: JsonFetcher = fetch_json_url,
) -> dict[str, Any]:
    expected_health = json.loads(expected_health_path.read_text(encoding="utf-8"))
    expected_archive = json.loads(expected_archive_path.read_text(encoding="utf-8"))
    expected_built_at = str(expected_health.get("built_at") or "")
    expected_article_count = int(expected_health.get("article_count") or 0)
    expected_archive_count = issue_article_count(expected_archive, report_date)
    if expected_article_count <= 0 or expected_archive_count != expected_article_count:
        raise RuntimeError(
            "local newsletter artifact is invalid before public verification "
            f"(health={expected_article_count}, archive={expected_archive_count})"
        )

    base_url = _clean_base_url(mirror_url)
    deadline = time.time() + deadline_seconds
    last_error = ""
    while True:
        try:
            health = fetch_json_busted(
                f"{base_url}/health.json",
                label="verify",
                key=report_date,
                timeout=15,
                fetcher=fetcher,
            )
            archive = fetch_json_busted(
                f"{base_url}/archive.json",
                label="verify",
                key=report_date,
                timeout=15,
                fetcher=fetcher,
            )
            if not isinstance(health, dict):
                raise RuntimeError("health.json is not an object")
            if health.get("report_date") != report_date:
                raise RuntimeError(f"health report_date={health.get('report_date')} expected={report_date}")
            if health.get("services") != "newsletter":
                raise RuntimeError(f"health services={health.get('services')} expected=newsletter")
            if str(health.get("built_at") or "") != expected_built_at:
                raise RuntimeError(f"health built_at={health.get('built_at')} expected={expected_built_at}")
            article_count = int(health.get("article_count") or 0)
            if article_count != expected_article_count:
                raise RuntimeError(f"health article_count={article_count} expected={expected_article_count}")
            for key in NEWSLETTER_ONLY_ZERO_HEALTH_KEYS:
                if int(health.get(key) or 0) != 0:
                    raise RuntimeError(f"newsletter-only health {key}={health.get(key)} expected=0")
            archive_count = issue_article_count(archive, report_date)
            if archive_count != expected_archive_count:
                raise RuntimeError(f"archive article_count={archive_count} expected={expected_archive_count}")
            return {
                "report_date": report_date,
                "health_articles": article_count,
                "archive_articles": archive_count,
            }
        except Exception as exc:  # noqa: BLE001 - status loop reports the last failure.
            last_error = str(exc)
            print(f"public_verify_wait={last_error}")
            if time.time() > deadline:
                raise RuntimeError(f"public verification failed: {last_error}") from exc
            time.sleep(poll_seconds)


def verify_vercel_app(
    *,
    report_date: str,
    app_url: str,
    mirror_url: str,
    deadline_seconds: int = 180,
    poll_seconds: int = 10,
    allow_archive_fallback: bool = False,
    skip_if_app_disabled: bool = False,
    fetcher: JsonFetcher = fetch_json_url,
) -> dict[str, Any]:
    """The app serves ``report_date`` with the verified mirror's article count.

    The mirror itself is always checked first (date and article count). With
    ``skip_if_app_disabled`` a deployment the host has switched off is reported
    and skipped instead of failing, because then readers cannot reach the app
    at all and only the mirror serves the issue.
    """
    sync_source = syncable_public_archive_snapshot(
        requested_report_date=report_date,
        mirror_url=mirror_url,
        label="verify",
        fetcher=fetcher,
    )
    expected_article_count = int(sync_source["article_count"])
    app_base_url = _clean_base_url(app_url)
    deadline = time.time() + deadline_seconds
    last_error = ""
    while True:
        try:
            health = fetch_json_busted(
                f"{app_base_url}/health.json?refresh=1",
                label="verify",
                key=report_date,
                timeout=20,
                fetcher=fetcher,
            )
            archive = fetch_json_busted(
                f"{app_base_url}/archive.json?refresh=1",
                label="verify",
                key=report_date,
                timeout=20,
                fetcher=fetcher,
            )
            if not isinstance(health, dict):
                raise RuntimeError("app health.json is not an object")
            if health.get("report_date") != report_date:
                raise RuntimeError(f"app report_date={health.get('report_date')} expected={report_date}")
            app_source = health.get("data_source")
            allowed_sources = WATCHDOG_APP_FRESH_DATA_SOURCES if allow_archive_fallback else {"supabase"}
            if app_source not in allowed_sources:
                raise RuntimeError(f"app data_source={app_source} expected={','.join(sorted(allowed_sources))}")
            article_count = int(health.get("article_count") or 0)
            if article_count != expected_article_count:
                raise RuntimeError(f"app article_count={article_count} expected={expected_article_count}")
            archive_count = issue_article_count(archive, report_date)
            if archive_count != expected_article_count:
                raise RuntimeError(f"app archive_count={archive_count} expected={expected_article_count}")
            if app_source == "archive_fallback" and _archive_contents(archive) != _archive_contents(sync_source["archive"]):
                raise RuntimeError("fallback archive differs from the verified mirror")
            return {
                "report_date": report_date,
                "article_count": article_count,
                "archive_count": archive_count,
                "source": sync_source["source"],
                "app_source": app_source,
            }
        except Exception as exc:  # noqa: BLE001 - status loop reports the last failure.
            last_error = str(exc)
            print(f"supabase_recovery_verify_wait={last_error}")
            if is_app_disabled(exc):
                # A disabled deployment does not come back within this wait.
                if skip_if_app_disabled:
                    return {
                        "report_date": report_date,
                        "article_count": expected_article_count,
                        "archive_count": int(sync_source["archive_count"]),
                        "source": sync_source["source"],
                        "app_source": "disabled",
                    }
                raise AppDisabledError(f"Vercel verification failed: app deployment disabled ({last_error})") from exc
            if time.time() > deadline:
                raise RuntimeError(f"Vercel verification failed: {last_error}") from exc
            time.sleep(poll_seconds)


def _archive_contents(archive):
    return [
        (issue["reportDate"], [
            (article.get("url"), article.get("title"), article.get("section"), article.get("sectionOrder"))
            for article in issue.get("articles", [])
        ])
        for issue in archive
    ]


# --- New Brief address (static site, scripts/export_static_site.py) ---------

def fetch_bytes_url(url: str, timeout: int = 20) -> bytes:
    """The body exactly as a plain ``curl`` of ``url`` gets it (no cache-busting query)."""
    request = Request(url, headers={"User-Agent": "kpef-newsletter-status/1.0"})
    with urlopen(request, timeout=timeout) as response:
        return response.read()


def _link_path(url: Any) -> str:
    """A GP/LP link without its host, so the same page on a new address compares equal."""
    parsed = urlparse(str(url or ""))
    return parsed.path.rsplit("/", 1)[-1].removesuffix(".html")


def archive_signature(archive: Any) -> list:
    """What readers see per article, independent of the GP/LP host the links name."""
    if not isinstance(archive, list):
        raise ValueError("archive is not a list")
    return [
        (str(issue.get("reportDate") or ""), [
            (article.get("url"), article.get("title"), article.get("gpNames") or [], article.get("lpNames") or [],
             *([_link_path(link.get("url")) for link in article.get(key) or [] if isinstance(link, dict)]
               for key in ("gpProfileLinks", "lpProfileLinks", "programLinks")))
            for article in issue.get("articles") or [] if isinstance(article, dict)
        ])
        for issue in archive if isinstance(issue, dict)
    ]


def static_site_snapshot(static_url: str, *, label: str, key: str, fetcher: JsonFetcher = fetch_json_url) -> dict[str, Any]:
    """The new Brief address: its health must be the static Brief's own."""
    base_url = _clean_base_url(static_url)
    health = fetch_json_busted(f"{base_url}/health.json", label=label, key=key, timeout=20, fetcher=fetcher)
    if not isinstance(health, dict) or health.get("service") != "newsletter" or health.get("runtime") != "static":
        raise RuntimeError(f"{base_url}/health.json is not the static Brief's health")
    archive = fetch_json_busted(f"{base_url}/archive.json", label=label, key=key, timeout=20, fetcher=fetcher)
    return {
        "report_date": str(health.get("report_date") or ""),
        "article_count": int(health.get("article_count") or 0),
        "issue_count": int(health.get("issue_count") or 0),
        "archive": archive,
    }


def static_handoff(
    *,
    report_date: str,
    mirror_url: str,
    static_url: str,
    expected_sha256: str = "",
    deadline_seconds: int = 900,
    poll_seconds: int = 15,
    fetcher: JsonFetcher = fetch_json_url,
    byte_fetcher: Callable[[str, int], bytes] = fetch_bytes_url,
) -> dict[str, Any]:
    """Whether to upload the Brief to the new address now, once the plain
    ``archive.json`` URL the upload downloads serves the verified issue.

    ``expected_sha256`` (a run that just published) is the archive this run
    built: the plain URL must serve those exact bytes, so a lagging GitHub
    Pages cache can never send yesterday's archive, or today's before a tag
    rebuild, to the new address. Without it (a run that found the mirror
    already fresh) the plain URL must match the mirror read with a cache
    buster, and the upload happens only when the new address shows something
    else (missing, older, or other articles or tags).
    """
    if not _clean_base_url(static_url):
        raise RuntimeError("STATIC_NEWSLETTER_URL is not set")
    plain_url = f"{_clean_base_url(mirror_url)}/archive.json"
    deadline = time.time() + deadline_seconds
    expected = None
    if not expected_sha256:
        snapshot = mirror_snapshot(report_date=report_date, mirror_url=mirror_url, label="static", fetcher=fetcher)
        if not snapshot["fresh"]:
            raise RuntimeError(f"mirror is not fresh for {report_date}: {snapshot['report_date']}/{snapshot['article_count']}")
        expected = archive_signature(snapshot["archive"])
    while True:
        try:
            body = byte_fetcher(plain_url, 20)
            if expected_sha256:
                actual = hashlib.sha256(body).hexdigest()
                if actual != expected_sha256:
                    raise RuntimeError(f"plain archive.json sha256={actual[:12]} expected={expected_sha256[:12]}")
                expected = archive_signature(json.loads(body))
            elif archive_signature(json.loads(body)) != expected:
                raise RuntimeError("plain archive.json differs from the fresh mirror")
            break
        except Exception as exc:  # noqa: BLE001 - poll until the cache catches up
            print(f"static_handoff_wait={exc}")
            if time.time() > deadline:
                raise RuntimeError(f"GitHub Pages still serves an older archive.json: {exc}") from exc
            time.sleep(poll_seconds)
    if expected_sha256:
        return {"deploy": True, "reason": f"published {report_date}"}
    try:
        live = static_site_snapshot(static_url, label="static", key=report_date, fetcher=fetcher)
        same = live["report_date"] == report_date and archive_signature(live["archive"]) == expected
    except Exception as exc:  # noqa: BLE001 - missing or unreadable means upload
        return {"deploy": True, "reason": f"new address unreadable ({exc})"}
    if same:
        return {"deploy": False, "reason": f"new address already serves {report_date}"}
    return {"deploy": True, "reason": f"new address shows {live['report_date']}/{live['article_count']}"}


def verify_static_site(
    *,
    report_date: str,
    mirror_url: str,
    static_url: str,
    deadline_seconds: int = 300,
    poll_seconds: int = 15,
    fetcher: JsonFetcher = fetch_json_url,
) -> dict[str, Any]:
    """The new address serves the mirror's issue: same date, count, issue count,
    articles and tags (links compared without their host)."""
    mirror = mirror_snapshot(report_date=report_date, mirror_url=mirror_url, label="static_verify", fetcher=fetcher)
    if not mirror["fresh"]:
        raise RuntimeError(f"mirror is not fresh for {report_date}")
    expected = archive_signature(mirror["archive"])
    issues = len(mirror["archive"]) if isinstance(mirror["archive"], list) else 0
    deadline = time.time() + deadline_seconds
    while True:
        try:
            live = static_site_snapshot(static_url, label="static_verify", key=report_date, fetcher=fetcher)
            seen = (live["report_date"], live["article_count"], live["issue_count"])
            if seen != (report_date, mirror["article_count"], issues):
                raise RuntimeError(f"new address health {seen} expected {(report_date, mirror['article_count'], issues)}")
            if archive_signature(live["archive"]) != expected:
                raise RuntimeError("new address archive.json articles or tags differ from the mirror")
            return {"report_date": report_date, "article_count": live["article_count"], "issue_count": live["issue_count"]}
        except Exception as exc:  # noqa: BLE001 - poll, then report the last mismatch
            print(f"static_verify_wait={exc}")
            if time.time() > deadline:
                raise RuntimeError(f"New Brief address verification failed: {exc}") from exc
            time.sleep(poll_seconds)


def watchdog_freshness(
    *,
    report_date: str,
    mirror_url: str,
    app_url: str,
    static_url: str = "",
    fetcher: JsonFetcher = fetch_json_url,
) -> dict[str, Any]:
    """Whether readers see today's issue, and which side is stale.

    With ``static_url`` (the new Brief address) that site is the reader-facing
    app and the Vercel app is not read. ``app_disabled`` reports a Vercel
    deployment the host switched off, which no database sync can bring back.
    """
    mirror_fresh = False
    sync_source_fresh = False
    app_fresh = False
    mirror_status = "missing"
    sync_source_status = "missing"
    app_status = "missing"
    reference_archive: Any = None  # the fresh public copy, to compare the new address with

    try:
        mirror = mirror_snapshot(
            report_date=report_date,
            mirror_url=mirror_url,
            label="watchdog",
            fetcher=fetcher,
        )
        mirror_fresh = bool(mirror["fresh"])
        mirror_status = f"{mirror['report_date'] or 'missing'}/{mirror['article_count']}/{mirror['archive_count']}"
        if mirror_fresh:
            reference_archive = mirror["archive"]
            sync_source_fresh = True
            sync_source_status = f"pages_mirror/{mirror_status}"
    except (OSError, json.JSONDecodeError, ValueError, TimeoutError) as exc:
        mirror_status = f"error:{exc}"

    if not sync_source_fresh:
        try:
            sync_source = syncable_public_archive_snapshot(
                requested_report_date=report_date,
                mirror_url=mirror_url,
                label="watchdog",
                fetcher=fetcher,
            )
            sync_source_fresh = True
            reference_archive = sync_source["archive"]
            sync_source_status = (
                f"{sync_source['source']}/{sync_source['report_date']}/"
                f"{sync_source['article_count']}/{sync_source['archive_count']}"
            )
        except (OSError, json.JSONDecodeError, ValueError, TimeoutError, RuntimeError) as exc:
            sync_source_status = f"error:{exc}"

    app_disabled = False
    if _clean_base_url(static_url):
        # Same date but other articles or tags (an upload of an older same-day copy) is stale too.
        # Without a readable fresh public copy there is nothing to compare with: that is reported,
        # never taken as a difference (the mirror side is handled by the publish dispatch).
        static_compare = "not_compared"
        try:
            live = static_site_snapshot(static_url, label="watchdog", key=report_date, fetcher=fetcher)
            app_fresh = live["report_date"] == report_date and live["article_count"] > 0
            if app_fresh and reference_archive is None:
                static_compare = "unavailable"
            elif app_fresh:
                try:
                    same = archive_signature(live["archive"]) == archive_signature(reference_archive)
                except ValueError:
                    same = False  # the new address serves no readable archive
                static_compare = "same" if same else "differs"
                app_fresh = same
            app_status = f"static:{live['report_date'] or 'missing'}/{live['article_count']}/{static_compare}"
        except (OSError, json.JSONDecodeError, ValueError, TimeoutError, RuntimeError) as exc:
            app_status = f"static:error:{exc}"
        stale = not (sync_source_fresh and app_fresh)
        return {
            "stale": stale,
            "mirror_fresh": mirror_fresh,
            "sync_source_fresh": sync_source_fresh,
            "app_fresh": app_fresh,
            "app_disabled": False,
            "static": True,
            "static_compare": static_compare,
            "reason": (f"expected={report_date} mirror={mirror_status} sync_source={sync_source_status} "
                       f"app={app_status} stale={'true' if stale else 'false'}"),
        }

    app_base_url = _clean_base_url(app_url)
    try:
        health = fetch_json_busted(
            f"{app_base_url}/health.json?refresh=1",
            label="watchdog",
            key=report_date,
            timeout=20,
            fetcher=fetcher,
        )
        if not isinstance(health, dict):
            raise ValueError("app health.json is not an object")
        app_date = str(health.get("report_date") or "")
        app_articles = int(health.get("article_count") or 0)
        app_source = str(health.get("data_source") or "")
        app_fresh = (
            app_date == report_date
            and app_articles > 0
            and app_source in WATCHDOG_APP_FRESH_DATA_SOURCES
        )
        app_status = f"{app_date or 'missing'}/{app_articles}/{app_source or 'missing'}"
    except (OSError, json.JSONDecodeError, ValueError, TimeoutError) as exc:
        app_status = f"error:{exc}"
        app_disabled = is_app_disabled(exc)

    stale = not (sync_source_fresh and app_fresh)
    reason = (
        f"expected={report_date} mirror={mirror_status} sync_source={sync_source_status} "
        f"app={app_status} stale={'true' if stale else 'false'}"
    )
    return {
        "stale": stale,
        "mirror_fresh": mirror_fresh,
        "sync_source_fresh": sync_source_fresh,
        "app_fresh": app_fresh,
        "app_disabled": app_disabled,
        "static": False,
        "reason": reason,
    }


def github_output_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).replace("\n", " ")


def emit_github_outputs(values: dict[str, Any]) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if not output_path:
        return
    with open(output_path, "a", encoding="utf-8") as output:
        for key, value in values.items():
            output.write(f"{key}={github_output_value(value)}\n")


def print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def main() -> int:
    parser = argparse.ArgumentParser(description="Check public newsletter status and deployment contracts")
    subparsers = parser.add_subparsers(dest="command", required=True)

    mirror_parser = subparsers.add_parser("mirror-freshness")
    mirror_parser.add_argument("--report-date", required=True)
    mirror_parser.add_argument("--mirror-url", required=True)
    mirror_parser.add_argument("--event-name", required=True)

    local_parser = subparsers.add_parser("check-local-artifacts")
    local_parser.add_argument("--site-dir", type=Path, required=True)

    download_parser = subparsers.add_parser("download-verified-archive")
    download_parser.add_argument("--requested-report-date", default="")
    download_parser.add_argument("--mirror-url", required=True)
    download_parser.add_argument("--out", type=Path, required=True)

    public_parser = subparsers.add_parser("verify-public-mirror")
    public_parser.add_argument("--report-date", required=True)
    public_parser.add_argument("--mirror-url", required=True)
    public_parser.add_argument("--expected-health", type=Path, required=True)
    public_parser.add_argument("--expected-archive", type=Path, required=True)
    public_parser.add_argument("--deadline-seconds", type=int, default=180)
    public_parser.add_argument("--poll-seconds", type=int, default=10)

    vercel_parser = subparsers.add_parser("verify-vercel-app")
    vercel_parser.add_argument("--report-date", required=True)
    vercel_parser.add_argument("--app-url", required=True)
    vercel_parser.add_argument("--mirror-url", required=True)
    vercel_parser.add_argument("--deadline-seconds", type=int, default=180)
    vercel_parser.add_argument("--poll-seconds", type=int, default=10)
    vercel_parser.add_argument("--allow-archive-fallback", action="store_true")
    vercel_parser.add_argument(
        "--skip-if-app-disabled",
        action="store_true",
        help="report and skip a deployment the host disabled (HTTP 402 DEPLOYMENT_DISABLED); the mirror is still checked",
    )

    watchdog_parser = subparsers.add_parser("watchdog-freshness")
    watchdog_parser.add_argument("--report-date", required=True)
    watchdog_parser.add_argument("--mirror-url", required=True)
    watchdog_parser.add_argument("--app-url", required=True)
    watchdog_parser.add_argument("--static-url", default="", help="new Brief address; when set, checked instead of --app-url")

    handoff_parser = subparsers.add_parser("static-handoff")
    handoff_parser.add_argument("--report-date", required=True)
    handoff_parser.add_argument("--mirror-url", required=True)
    handoff_parser.add_argument("--static-url", default="")
    handoff_parser.add_argument("--expected-archive", type=Path, help="archive.json this run published")
    handoff_parser.add_argument("--expected-sha256", default="", help="sha256 of the archive.json this run published")
    handoff_parser.add_argument("--deadline-seconds", type=int, default=900)
    handoff_parser.add_argument("--poll-seconds", type=int, default=15)

    static_parser = subparsers.add_parser("verify-static-site")
    static_parser.add_argument("--report-date", required=True)
    static_parser.add_argument("--mirror-url", required=True)
    static_parser.add_argument("--static-url", required=True)
    static_parser.add_argument("--deadline-seconds", type=int, default=300)
    static_parser.add_argument("--poll-seconds", type=int, default=15)

    args = parser.parse_args()

    try:
        if args.command == "mirror-freshness":
            payload = mirror_freshness(
                report_date=args.report_date,
                mirror_url=args.mirror_url,
                event_name=args.event_name,
            )
            emit_github_outputs(payload)
            print(f"newsletter_mirror_freshness should_run={payload['should_run']} reason={payload['reason']}")
        elif args.command == "check-local-artifacts":
            payload = check_local_artifacts(args.site_dir)
            print_json(payload["health"])
            print(f"archive_count={payload['archive_count']}")
        elif args.command == "download-verified-archive":
            payload = download_verified_archive(
                requested_report_date=args.requested_report_date,
                mirror_url=args.mirror_url,
                out_path=args.out,
            )
            emit_github_outputs(
                {
                    "report_date": payload["report_date"],
                    "article_count": payload["article_count"],
                    "source": payload["source"],
                }
            )
            print(
                "public_archive=ok "
                f"source={payload['source']} "
                f"report_date={payload['report_date']} articles={payload['article_count']}"
            )
        elif args.command == "verify-public-mirror":
            payload = verify_public_mirror(
                report_date=args.report_date,
                mirror_url=args.mirror_url,
                expected_health_path=args.expected_health,
                expected_archive_path=args.expected_archive,
                deadline_seconds=args.deadline_seconds,
                poll_seconds=args.poll_seconds,
            )
            print(
                "public_verify_status=ok "
                f"report_date={payload['report_date']} "
                f"health_articles={payload['health_articles']} "
                f"archive_articles={payload['archive_articles']}"
            )
        elif args.command == "verify-vercel-app":
            payload = verify_vercel_app(
                report_date=args.report_date,
                app_url=args.app_url,
                mirror_url=args.mirror_url,
                deadline_seconds=args.deadline_seconds,
                poll_seconds=args.poll_seconds,
                allow_archive_fallback=args.allow_archive_fallback,
                skip_if_app_disabled=args.skip_if_app_disabled,
            )
            if payload["app_source"] == "disabled":
                print(
                    "::warning::옛 앱 확인 못 함: Vercel newsletter app is disabled by the host (HTTP 402 DEPLOYMENT_DISABLED); "
                    f"only the public mirror serves {payload['report_date']} "
                    f"({payload['article_count']} articles, verified from {payload['source']})."
                )
            print(
                f"supabase_recovery_verify_status={'app_not_checked' if payload['app_source'] == 'disabled' else 'ok'} "
                f"source={payload['source']} "
                f"app_source={payload['app_source']} "
                f"report_date={payload['report_date']} articles={payload['article_count']}"
            )
        elif args.command == "watchdog-freshness":
            payload = watchdog_freshness(
                report_date=args.report_date,
                mirror_url=args.mirror_url,
                app_url=args.app_url,
                static_url=args.static_url,
            )
            emit_github_outputs(payload)
            print(f"newsletter_watchdog {payload['reason']}")
        elif args.command == "static-handoff":
            expected = (hashlib.sha256(args.expected_archive.read_bytes()).hexdigest()
                        if args.expected_archive else args.expected_sha256.strip().lower())
            payload = static_handoff(
                report_date=args.report_date,
                mirror_url=args.mirror_url,
                static_url=args.static_url,
                expected_sha256=expected,
                deadline_seconds=args.deadline_seconds,
                poll_seconds=args.poll_seconds,
            )
            emit_github_outputs(payload)
            print(f"static_handoff deploy={github_output_value(payload['deploy'])} {payload['reason']}")
        elif args.command == "verify-static-site":
            payload = verify_static_site(
                report_date=args.report_date,
                mirror_url=args.mirror_url,
                static_url=args.static_url,
                deadline_seconds=args.deadline_seconds,
                poll_seconds=args.poll_seconds,
            )
            print(f"static_verify_status=ok report_date={payload['report_date']} "
                  f"articles={payload['article_count']} issues={payload['issue_count']}")
        else:  # pragma: no cover - argparse prevents this.
            parser.error(f"unknown command: {args.command}")
    except Exception as exc:  # noqa: BLE001 - CLI should present concise operational failures.
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
