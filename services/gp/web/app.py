"""Independent GP directory, profiles and market-data HTTP runtime."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock

from flask import Flask, Response, jsonify, request, send_file

if __package__:
    from .gp_public_data import GPPageNotFound, GPPublicDataError, fetch_active_gp_page, fetch_active_snapshot
    from .gp_last_good import describe as describe_last_good, load_last_good
    from .gp_fund_supplement import PAGE_NAME as FUND_PAGE, add_fund_tab, describe as describe_fund_supplement, load_supplement
    from .navigation import rewrite_gp_navigation
else:
    from gp_public_data import GPPageNotFound, GPPublicDataError, fetch_active_gp_page, fetch_active_snapshot
    from gp_last_good import describe as describe_last_good, load_last_good
    from gp_fund_supplement import PAGE_NAME as FUND_PAGE, add_fund_tab, describe as describe_fund_supplement, load_supplement
    from navigation import rewrite_gp_navigation

try:
    from services.shared.web.service_assets import service_css, service_js, app_icon_png
except ModuleNotFoundError as error:
    if error.name not in {"services", "services.shared", "services.shared.web", "services.shared.web.service_assets"}:
        raise
    from service_assets import service_css, service_js, app_icon_png

WEB_ROOT = Path(__file__).resolve().parent
DOWNLOADS_ROOT = WEB_ROOT / "downloads"
GP_RANKING_DATAPACK_NAME = "gp_ranking_datapack_2025YE.xlsx"
GP_RANKING_DATAPACK_PATH = DOWNLOADS_ROOT / GP_RANKING_DATAPACK_NAME
app = Flask(__name__, static_folder=None)

DEFAULT_GP_PAGE_CACHE_SECONDS = 300
DEFAULT_GP_STALE_IF_ERROR_SECONDS = 3600
DEFAULT_GP_LIVE_RETRY_SECONDS = 30
_GP_PAGE_CACHE: dict[str, object] = {"snapshot_id": "", "pages": {}}
_GP_CACHE_LOCK = RLock()
# Per-instance live-read state: after a failure, live reads pause briefly and
# the last verified copy is served instead of retrying on every request.
_GP_LIVE_STATE: dict[str, object] = {"retry_at": 0.0, "error": None}
_LIVE_ERRORS = (GPPublicDataError, OSError, TimeoutError, UnicodeDecodeError, ValueError)


class _LivePaused(GPPublicDataError):
    pass


class GPUnavailable(GPPublicDataError):
    """No live read and no verified copy can serve this request."""


def _cache_headers(content_type: str) -> dict[str, str]:
    return {
        "Content-Type": content_type,
        "Cache-Control": "public, max-age=300, stale-while-revalidate=3600",
    }


def load_gp_page(page_name: str, force_refresh: bool = False) -> dict[str, str]:
    # Serialize refreshes so an older in-flight response cannot restore a
    # snapshot after another request has observed its replacement.
    with _GP_CACHE_LOCK:
        return _load_gp_page(page_name, force_refresh)


def _error_code(error: BaseException) -> str:
    code = getattr(error, "code", None)
    if isinstance(code, int):
        return f"http_{code}"
    if isinstance(error, (TimeoutError, OSError)):
        return "network"
    if isinstance(error, (ValueError, UnicodeDecodeError)):
        return "invalid_response"
    return "unavailable"


def _packaged_page(snapshot: dict, page_name: str, cache_status: str) -> dict[str, str]:
    entry = snapshot["pages"].get(page_name)
    page_source = "snapshot"
    if entry is None and page_name == FUND_PAGE:
        # funds.html built from the same FSS source for this exact snapshot.
        supplement = load_supplement(snapshot)
        if supplement:
            entry, page_source = supplement["page"], "fund_supplement"
    if entry is None:
        # The packaged copy is the complete page set of its snapshot.
        raise GPPageNotFound(f"Verified GP snapshot is missing {page_name}")
    return {
        "page_html": rewrite_gp_navigation(entry["html"]),
        "page_source": page_source,
        "snapshot_id": snapshot["snapshot_id"],
        "reporting_period": snapshot.get("reporting_period", ""),
        "as_of_date": snapshot.get("as_of_date", ""),
        "source_sha256": snapshot.get("source_sha256", ""),
        "cache_status": cache_status,
    }


def _remember(cached_pages: dict, page_name: str, page: dict) -> dict[str, str]:
    if page.get("snapshot_id") != _GP_PAGE_CACHE.get("snapshot_id"):
        cached_pages = {}
    _GP_PAGE_CACHE["snapshot_id"] = page.get("snapshot_id", "")
    now = time.time()
    page["cache_status"] = "fresh"
    page["last_success_at"] = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")
    cache_seconds = int(os.environ.get("GP_PAGE_CACHE_SECONDS", str(DEFAULT_GP_PAGE_CACHE_SECONDS)))
    cached_pages[page_name] = {"page": page, "expires_at": now + max(cache_seconds, 30)}
    _GP_PAGE_CACHE["pages"] = cached_pages
    _GP_LIVE_STATE.update(retry_at=0.0, error=None)
    return dict(page)


def _reuse_for_live_snapshot(cached_pages: dict, page_name: str) -> dict[str, str] | None:
    """Check only the published snapshot id; reuse an identical page already held.

    Saves re-reading large pages (gps.html is ~2 MB) when the publication has
    not changed. Any failure here falls through to the normal live read.
    """
    entry = cached_pages.get(page_name) or {}
    cached = entry.get("page")
    packaged = load_last_good()
    if not isinstance(cached, dict) and not packaged:
        return None
    try:
        live = fetch_active_snapshot()
    except Exception:  # noqa: BLE001 - optional optimisation only
        return None
    if isinstance(cached, dict) and cached.get("snapshot_id") == live["snapshot_id"]:
        return _remember(cached_pages, page_name, dict(cached))
    if packaged and packaged["snapshot_id"] == live["snapshot_id"]:
        page = _packaged_page(packaged, page_name, "fresh")
        if page.get("page_source") != "fund_supplement":
            page["page_source"] = "package"
        return _remember(cached_pages, page_name, page)
    return None


def _load_gp_page(page_name: str, force_refresh: bool) -> dict[str, str]:
    now = time.time()
    pages = _GP_PAGE_CACHE.get("pages")
    cached_pages = pages if isinstance(pages, dict) else {}
    entry = cached_pages.get(page_name) or {}
    cached = entry.get("page")
    if not force_refresh and isinstance(cached, dict) and now < float(entry.get("expires_at") or 0):
        return dict(cached)

    try:
        if not force_refresh and now < float(_GP_LIVE_STATE["retry_at"]):
            raise _LivePaused("GP live read paused after a recent failure")
        reused = _reuse_for_live_snapshot(cached_pages, page_name)
        if reused is not None:
            return reused
        page = dict(fetch_active_gp_page(page_name))
        page["page_html"] = rewrite_gp_navigation(page["page_html"])
    except GPPageNotFound:
        # A page absent from the published snapshot is not an outage.
        cached_pages.pop(page_name, None)
        _GP_LIVE_STATE.update(retry_at=0.0, error=None)
        raise
    except _LIVE_ERRORS as error:
        if not isinstance(error, _LivePaused):
            retry = max(0, int(os.environ.get("GP_LIVE_RETRY_SECONDS", str(DEFAULT_GP_LIVE_RETRY_SECONDS))))
            _GP_LIVE_STATE.update(retry_at=now + retry, error=_error_code(error))
        stale_seconds = max(0, int(os.environ.get("GP_PAGE_STALE_IF_ERROR_SECONDS", str(DEFAULT_GP_STALE_IF_ERROR_SECONDS))))
        if isinstance(cached, dict) and time.time() < float(entry.get("expires_at") or 0) + stale_seconds:
            return {**cached, "cache_status": "stale"}
        packaged = load_last_good()
        if packaged:
            return _packaged_page(packaged, page_name, "last_good")
        raise GPUnavailable("No verified GP copy is available") from None

    return _remember(cached_pages, page_name, page)


def gp_public_page(page_name: str):
    try:
        page = load_gp_page(page_name, force_refresh=request.args.get("refresh") == "1")
    except GPPageNotFound:
        return Response("GP 정보를 찾을 수 없습니다.", status=404, content_type="text/plain; charset=utf-8", headers={"Cache-Control": "public, max-age=300"})
    except (GPPublicDataError, OSError, TimeoutError, UnicodeDecodeError, ValueError):
        return Response("GP 정보를 잠시 불러올 수 없습니다. 잠시 후 다시 시도해 주세요.", status=503, content_type="text/plain; charset=utf-8", headers={"Retry-After": "60", "Cache-Control": "no-store"})
    page_html = page["page_html"]
    if page_name != FUND_PAGE:
        supplement = load_supplement(load_last_good())
        if supplement and page.get("snapshot_id") == supplement["base_snapshot_id"]:
            page_html = add_fund_tab(page_html)
    headers = _cache_headers("text/html; charset=utf-8")
    if page.get("page_source") == "fund_supplement":
        headers["X-GP-Page-Source"] = "fss-fund-supplement"
    headers["X-GP-Data-Source"] = "last-good-snapshot" if page.get("cache_status") == "last_good" else "supabase-public-snapshot"
    headers["X-GP-Snapshot-Id"] = page.get("snapshot_id", "")
    headers["X-GP-Reporting-Period"] = page.get("reporting_period", "")
    headers["X-GP-Cache-Status"] = page.get("cache_status", "fresh")
    headers["X-GP-Last-Success-At"] = page.get("last_success_at", "")
    if page.get("cache_status") in {"stale", "last_good"}:
        headers["Cache-Control"] = "no-store"
    return Response(page_html, headers=headers)


@app.get("/market")
@app.get("/market.html")
def gp_market():
    return gp_public_page("market.html")


@app.get("/")
@app.get("/index.html")
@app.get("/gps")
@app.get("/gps.html")
def gp_directory():
    return gp_public_page("gps.html")


@app.get("/funds")
@app.get("/funds.html")
def gp_fund_directory():
    return gp_public_page("funds.html")


@app.get("/gp-<int:gp_id>.html")
def gp_profile(gp_id: int):
    return gp_public_page(f"gp-{gp_id}.html")


@app.get("/person-<int:person_id>.html")
def person_profile(person_id: int):
    return gp_public_page(f"person-{person_id}.html")


@app.get("/downloads/gp-ranking-datapack-2025ye.xlsx")
def gp_ranking_datapack_download():
    if not GP_RANKING_DATAPACK_PATH.is_file():
        return Response("The requested data pack is unavailable.", status=404, mimetype="text/plain")
    response = send_file(
        GP_RANKING_DATAPACK_PATH,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=GP_RANKING_DATAPACK_NAME,
        max_age=3600,
    )
    response.headers["X-GP-Data-Pack-Period"] = "2025Q4"
    return response


@app.get("/assets/service.css")
def service_css_asset():
    return Response(service_css(), headers=_cache_headers("text/css; charset=utf-8"))


@app.get("/assets/service.js")
def service_js_asset():
    return Response(service_js(), headers=_cache_headers("text/javascript; charset=utf-8"))


@app.get("/static/service.css")
def legacy_static_css_asset():
    return service_css_asset()


@app.get("/site.webmanifest")
def manifest_asset():
    payload = {"name": "Korea PEF GP", "short_name": "KPEF GP", "start_url": "/", "scope": "/", "display": "standalone", "theme_color": "#eaf7ff", "background_color": "#eaf7ff", "icons": [{"src": "/apple-touch-icon.png", "sizes": "180x180", "type": "image/png"}]}
    return Response(json.dumps(payload), headers=_cache_headers("application/manifest+json; charset=utf-8"))


@app.get("/apple-touch-icon.png")
@app.get("/favicon.ico")
def icon_asset():
    return Response(app_icon_png(), headers=_cache_headers("image/png"))


@app.get("/health.json")
def health_json():
    """Report which snapshot is served and whether it was confirmed live.

    ``status`` is ``ok`` only when the published snapshot id was read live; a
    new publication is confirmed only when ``status == "ok"`` and
    ``snapshot_id`` equals its id.
    """
    packaged = describe_last_good(load_last_good())
    try:
        page = load_gp_page("gps.html", force_refresh=request.args.get("refresh") == "1")
    except (GPPublicDataError, OSError, TimeoutError, UnicodeDecodeError, ValueError):
        body = {"status": "unavailable", "service": "gp", "live_error": _GP_LIVE_STATE["error"], "last_good": packaged}
        return jsonify(body), 503, {"Retry-After": "60", "Cache-Control": "no-store"}
    cache_status = page.get("cache_status", "fresh")
    served_from = {"fresh": "live", "stale": "memory_stale", "last_good": "last_good"}.get(cache_status, "live")
    body = {
        "status": "ok" if cache_status == "fresh" else "degraded",
        "service": "gp",
        "release": os.environ.get("SERVICE_RELEASE", "local"),
        "snapshot_id": page.get("snapshot_id", ""),
        "reporting_period": page.get("reporting_period", ""),
        "cache_status": cache_status,
        "served_from": served_from,
        "data_source": "last_good" if cache_status == "last_good" else "supabase",
        "last_success_at": page.get("last_success_at", ""),
        "live_error": None if cache_status == "fresh" else _GP_LIVE_STATE["error"],
        "last_good": packaged,
        "fund_supplement": describe_fund_supplement(load_supplement(load_last_good())),
    }
    if cache_status == "last_good":
        body["publication"] = packaged
    return jsonify(body), 200, {"Cache-Control": "no-store"}
