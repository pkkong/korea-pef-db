#!/usr/bin/env python3
"""No-network tests for newsletter public status checks."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from email.message import Message
from urllib.error import HTTPError

from services.newsletter.src.newsletter_public_status import (
    AppDisabledError,
    download_verified_archive,
    archive_signature,
    mirror_freshness,
    static_handoff,
    verify_static_site,
    verify_public_mirror,
    verify_vercel_app,
    watchdog_freshness,
)


REPORT_DATE = "2026-06-21"
ARCHIVE = [
    {
        "reportDate": REPORT_DATE,
        "articles": [
            {"title": "A", "url": "https://example.com/a"},
            {"title": "B", "url": "https://example.com/b"},
        ],
    },
    {"reportDate": "2026-06-20", "articles": []},
]
MIRROR_HEALTH = {
    "service": "kpef-newsletter",
    "services": "newsletter",
    "status": "ok",
    "built_at": "2026-06-21T00:00:00+00:00",
    "report_date": REPORT_DATE,
    "article_count": 2,
    "lp_monitor_count": 0,
    "gp_count": 0,
    "gp_profile_page_count": 0,
}
APP_HEALTH = {
    "service": "newsletter",
    "runtime": "vercel-flask",
    "status": "ok",
    "data_source": "supabase",
    "report_date": REPORT_DATE,
    "article_count": 2,
    "issue_count": 2,
}
STALE_MIRROR_HEALTH = {
    **MIRROR_HEALTH,
    "built_at": "2026-06-20T00:00:00+00:00",
    "report_date": "2026-06-20",
    "article_count": 1,
}
STALE_ARCHIVE = [
    {"reportDate": "2026-06-20", "articles": [{"title": "Old", "url": "https://example.com/old"}]},
]


def fake_fetcher(url: str, timeout: int = 20) -> object:
    if url.startswith("https://mirror.example/health.json"):
        return dict(MIRROR_HEALTH)
    if url.startswith("https://mirror.example/archive.json"):
        return list(ARCHIVE)
    if url.startswith("https://app.example/health.json"):
        return dict(APP_HEALTH)
    if url.startswith("https://app.example/archive.json"):
        return list(ARCHIVE)
    raise AssertionError(f"unexpected URL: {url}")


def stale_app_fetcher(url: str, timeout: int = 20) -> object:
    if url.startswith("https://app.example/health.json"):
        stale = dict(APP_HEALTH)
        stale["report_date"] = "2026-06-20"
        return stale
    return fake_fetcher(url, timeout)


def github_pages_lag_fetcher(url: str, timeout: int = 20) -> object:
    if url.startswith("https://pkkong.github.io/kpef-newsletter/health.json"):
        return dict(STALE_MIRROR_HEALTH)
    if url.startswith("https://pkkong.github.io/kpef-newsletter/archive.json"):
        return list(STALE_ARCHIVE)
    if url.startswith("https://raw.githubusercontent.com/pkkong/kpef-newsletter/gh-pages/health.json"):
        return dict(MIRROR_HEALTH)
    if url.startswith("https://raw.githubusercontent.com/pkkong/kpef-newsletter/gh-pages/archive.json"):
        return list(ARCHIVE)
    return fake_fetcher(url, timeout)


def github_pages_lag_stale_app_fetcher(url: str, timeout: int = 20) -> object:
    if url.startswith("https://app.example/health.json"):
        stale = dict(APP_HEALTH)
        stale["report_date"] = "2026-06-20"
        return stale
    return github_pages_lag_fetcher(url, timeout)


def github_pages_lag_archive_fallback_app_fetcher(url: str, timeout: int = 20) -> object:
    if url.startswith("https://app.example/health.json"):
        fallback = dict(APP_HEALTH)
        fallback["data_source"] = "archive_fallback"
        return fallback
    return github_pages_lag_fetcher(url, timeout)


def test_mirror_freshness_skips_network_for_manual_runs() -> None:
    def fail_fetcher(url: str, timeout: int = 20) -> object:
        raise AssertionError("manual freshness should not fetch public URLs")

    payload = mirror_freshness(
        report_date=REPORT_DATE,
        mirror_url="https://mirror.example",
        event_name="workflow_dispatch",
        fetcher=fail_fetcher,
    )

    assert payload["should_run"] is True
    assert payload["reason"] == "manual run"


def test_mirror_freshness_detects_already_fresh_schedule() -> None:
    payload = mirror_freshness(
        report_date=REPORT_DATE,
        mirror_url="https://mirror.example",
        event_name="schedule",
        fetcher=fake_fetcher,
    )

    assert payload["should_run"] is False
    assert payload["public_article_count"] == 2
    assert payload["public_archive_count"] == 2


def test_download_verified_archive_writes_syncable_archive() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "public_archive.json"
        payload = download_verified_archive(
            requested_report_date="",
            mirror_url="https://mirror.example",
            out_path=out,
            fetcher=fake_fetcher,
        )

        assert payload["report_date"] == REPORT_DATE
        assert payload["article_count"] == 2
        assert payload["source"] == "pages_mirror"
        assert json.loads(out.read_text(encoding="utf-8")) == ARCHIVE


def test_download_verified_archive_uses_raw_github_pages_when_pages_lag() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "public_archive.json"
        payload = download_verified_archive(
            requested_report_date=REPORT_DATE,
            mirror_url="https://pkkong.github.io/kpef-newsletter",
            out_path=out,
            fetcher=github_pages_lag_fetcher,
        )

        assert payload["report_date"] == REPORT_DATE
        assert payload["article_count"] == 2
        assert payload["source"] == "raw_github_pages"
        assert json.loads(out.read_text(encoding="utf-8")) == ARCHIVE


def test_verify_public_mirror_matches_local_artifacts() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        health = root / "health.json"
        archive = root / "archive.json"
        health.write_text(json.dumps(MIRROR_HEALTH), encoding="utf-8")
        archive.write_text(json.dumps(ARCHIVE), encoding="utf-8")

        payload = verify_public_mirror(
            report_date=REPORT_DATE,
            mirror_url="https://mirror.example",
            expected_health_path=health,
            expected_archive_path=archive,
            deadline_seconds=0,
            fetcher=fake_fetcher,
        )

        assert payload["health_articles"] == 2
        assert payload["archive_articles"] == 2


def test_verify_vercel_app_requires_supabase_and_mirror_count_match() -> None:
    payload = verify_vercel_app(
        report_date=REPORT_DATE,
        app_url="https://app.example",
        mirror_url="https://mirror.example",
        deadline_seconds=0,
        fetcher=fake_fetcher,
    )

    assert payload["article_count"] == 2
    assert payload["archive_count"] == 2


def test_verify_vercel_app_uses_raw_github_pages_count_when_pages_lag() -> None:
    payload = verify_vercel_app(
        report_date=REPORT_DATE,
        app_url="https://app.example",
        mirror_url="https://pkkong.github.io/kpef-newsletter",
        deadline_seconds=0,
        fetcher=github_pages_lag_fetcher,
    )

    assert payload["article_count"] == 2
    assert payload["archive_count"] == 2
    assert payload["source"] == "raw_github_pages"


def http_error(url: str, code: int, vercel_error: str = "") -> HTTPError:
    headers = Message()
    if vercel_error:
        headers["x-vercel-error"] = vercel_error
    return HTTPError(url, code, "Payment Required", headers, None)


def disabled_app_fetcher(url: str, timeout: int = 20) -> object:
    if url.startswith("https://app.example/"):
        raise http_error(url, 402, "DEPLOYMENT_DISABLED")
    return fake_fetcher(url, timeout)


def test_verify_vercel_app_skips_a_disabled_deployment_only_when_asked() -> None:
    payload = verify_vercel_app(
        report_date=REPORT_DATE,
        app_url="https://app.example",
        mirror_url="https://mirror.example",
        deadline_seconds=60,
        skip_if_app_disabled=True,
        fetcher=disabled_app_fetcher,
    )
    assert payload["app_source"] == "disabled"
    assert payload["article_count"] == 2

    try:
        verify_vercel_app(
            report_date=REPORT_DATE,
            app_url="https://app.example",
            mirror_url="https://mirror.example",
            deadline_seconds=60,
            fetcher=disabled_app_fetcher,
        )
    except AppDisabledError:
        pass
    else:
        raise AssertionError("a disabled app must fail without the skip flag")


def test_verify_vercel_app_still_fails_other_errors_with_the_skip_flag() -> None:
    def plain_402(url: str, timeout: int = 20) -> object:
        if url.startswith("https://app.example/"):
            raise http_error(url, 402)
        return fake_fetcher(url, timeout)

    for fetcher in (plain_402, stale_app_fetcher):
        try:
            verify_vercel_app(
                report_date=REPORT_DATE,
                app_url="https://app.example",
                mirror_url="https://mirror.example",
                deadline_seconds=0,
                skip_if_app_disabled=True,
                fetcher=fetcher,
            )
        except RuntimeError as exc:
            assert not isinstance(exc, AppDisabledError)
        else:
            raise AssertionError(f"{fetcher.__name__} must still fail")


def test_disabled_app_skip_still_checks_the_mirror() -> None:
    def stale_mirror(url: str, timeout: int = 20) -> object:
        if url.startswith("https://mirror.example/health.json"):
            return dict(STALE_MIRROR_HEALTH)
        if url.startswith("https://mirror.example/archive.json"):
            return list(STALE_ARCHIVE)
        return disabled_app_fetcher(url, timeout)

    try:
        verify_vercel_app(
            report_date=REPORT_DATE,
            app_url="https://app.example",
            mirror_url="https://mirror.example",
            deadline_seconds=0,
            skip_if_app_disabled=True,
            fetcher=stale_mirror,
        )
    except Exception as exc:  # noqa: BLE001 - any failure is the expected outcome.
        assert not isinstance(exc, AppDisabledError)
    else:
        raise AssertionError("a stale mirror must fail even when the app is disabled")


def test_mirror_workflow_skips_a_disabled_app_only_after_the_public_check() -> None:
    workflow = (REPO_ROOT / ".github/workflows/deploy-newsletter-pages.yml").read_text(encoding="utf-8")
    step = workflow[workflow.index("- name: Verify official brief while canonical sync is pending"):]
    step = step[: step.index("\n      - name:", 1)] if "\n      - name:" in step[1:] else step
    assert "verify-vercel-app" in step
    assert "steps.verify_public.outcome == 'success' && '--skip-if-app-disabled'" in step
    sync = (REPO_ROOT / ".github/workflows/sync-newsletter-supabase.yml").read_text(encoding="utf-8")
    # The sync may skip a switched-off app because the stored issues are read back first.
    assert sync.index("sync_newsletter_supabase.py \\") < sync.index("--skip-if-app-disabled")
    source = (REPO_ROOT / "services/newsletter/src/sync_newsletter_supabase.py").read_text(encoding="utf-8")
    assert source.index("result = apply_payload(payload)") < source.index("read_back(payload)")


def test_a_switched_off_app_is_told_apart_from_a_checked_one() -> None:
    import contextlib
    import io
    from unittest import mock
    from services.newsletter.src import newsletter_public_status as status

    words = ["newsletter_public_status.py", "verify-vercel-app", "--report-date", REPORT_DATE, "--app-url", "https://app.example",
             "--mirror-url", "https://mirror.example", "--skip-if-app-disabled"]
    for source, shown, hidden in (("disabled", "옛 앱 확인 못 함", "verify_status=ok"), ("supabase", "verify_status=ok", "옛 앱 확인 못 함")):
        result = {"report_date": REPORT_DATE, "article_count": 2, "archive_count": 1, "source": "pages_mirror", "app_source": source}
        with mock.patch.object(status, "verify_vercel_app", return_value=result), mock.patch.object(sys, "argv", words), \
                contextlib.redirect_stdout(io.StringIO()) as said:
            status.main()
        assert shown in said.getvalue() and hidden not in said.getvalue(), said.getvalue()


# --- New Brief address --------------------------------------------------------

STATIC_HEALTH = {"status": "ok", "service": "newsletter", "runtime": "static", "release": "abc",
                 "report_date": REPORT_DATE, "issue_count": len(ARCHIVE), "article_count": 2}


def tagged_archive(gp_host: str = "https://kpef-gp.vercel.app", gp_names=("엠비케이파트너스",)) -> list:
    archive = json.loads(json.dumps(ARCHIVE))
    archive[0]["articles"][0]["gpNames"] = list(gp_names)
    archive[0]["articles"][0]["gpProfileLinks"] = [
        {"id": "2", "name": name, "url": f"{gp_host}/gp-2.html"} for name in gp_names]
    return archive


def static_fetcher(static_health=STATIC_HEALTH, static_archive=None, mirror_archive=None):
    mirror_archive = mirror_archive if mirror_archive is not None else tagged_archive()

    def fetch(url: str, timeout: int = 20) -> object:
        if url.startswith("https://mirror.example/archive.json"):
            return json.loads(json.dumps(mirror_archive))
        if url.startswith("https://static.example/health.json"):
            if static_health is None:
                raise OSError("HTTP Error 404: Not Found")
            return dict(static_health)
        if url.startswith("https://static.example/archive.json"):
            return json.loads(json.dumps(static_archive if static_archive is not None else mirror_archive))
        if url.startswith("https://app.example/"):
            raise AssertionError("the Vercel app must not be read once the new address is set")
        return fake_fetcher(url, timeout)
    return fetch


def plain(archive) -> object:
    body = json.dumps(archive).encode("utf-8")
    return body, lambda url, timeout=20: body


def test_signature_ignores_the_link_host_but_not_tags() -> None:
    assert archive_signature(tagged_archive()) == archive_signature(tagged_archive("https://gp.example.org"))
    assert archive_signature(tagged_archive()) != archive_signature(tagged_archive(gp_names=()))


def test_handoff_after_publishing_waits_for_this_runs_exact_archive() -> None:
    import hashlib
    body, byte_fetcher = plain(tagged_archive())
    payload = static_handoff(report_date=REPORT_DATE, mirror_url="https://mirror.example",
                             static_url="https://static.example",
                             expected_sha256=hashlib.sha256(body).hexdigest(),
                             deadline_seconds=0, fetcher=static_fetcher(), byte_fetcher=byte_fetcher)
    assert payload["deploy"] is True

    lagging_body, lagging = plain(ARCHIVE)  # GitHub Pages still serves the archive before this run
    try:
        static_handoff(report_date=REPORT_DATE, mirror_url="https://mirror.example",
                       static_url="https://static.example", expected_sha256=hashlib.sha256(body).hexdigest(),
                       deadline_seconds=0, fetcher=static_fetcher(), byte_fetcher=lagging)
    except RuntimeError as exc:
        assert "older archive.json" in str(exc)
    else:
        raise AssertionError("a lagging plain archive.json must not be handed to the upload")


def test_handoff_for_an_already_fresh_mirror_uploads_only_when_the_address_differs() -> None:
    _, byte_fetcher = plain(tagged_archive())
    common = dict(report_date=REPORT_DATE, mirror_url="https://mirror.example", static_url="https://static.example",
                  deadline_seconds=0, byte_fetcher=byte_fetcher)
    same = static_handoff(fetcher=static_fetcher(static_archive=tagged_archive("https://gp.example.org")), **common)
    assert same["deploy"] is False
    other_tags = static_handoff(fetcher=static_fetcher(static_archive=tagged_archive(gp_names=())), **common)
    assert other_tags["deploy"] is True
    older = static_handoff(fetcher=static_fetcher(static_health={**STATIC_HEALTH, "report_date": "2026-06-20"},
                                                  static_archive=STALE_ARCHIVE), **common)
    assert older["deploy"] is True
    missing = static_handoff(fetcher=static_fetcher(static_health=None), **common)
    assert missing["deploy"] is True


def test_handoff_needs_the_address() -> None:
    try:
        static_handoff(report_date=REPORT_DATE, mirror_url="https://mirror.example", static_url="",
                       fetcher=static_fetcher(), byte_fetcher=plain(ARCHIVE)[1])
    except RuntimeError as exc:
        assert "STATIC_NEWSLETTER_URL" in str(exc)
    else:
        raise AssertionError("auto deploy without an address must fail")


def test_verify_static_site_checks_date_counts_and_tags() -> None:
    ok = verify_static_site(report_date=REPORT_DATE, mirror_url="https://mirror.example",
                            static_url="https://static.example", deadline_seconds=0,
                            fetcher=static_fetcher(static_archive=tagged_archive("https://gp.example.org")))
    assert ok["article_count"] == 2
    for bad in (static_fetcher(static_health={**STATIC_HEALTH, "article_count": 1}),
                static_fetcher(static_health={**STATIC_HEALTH, "report_date": "2026-06-20"}),
                static_fetcher(static_health={**STATIC_HEALTH, "runtime": "vercel-flask"}),
                static_fetcher(static_archive=tagged_archive(gp_names=()))):
        try:
            verify_static_site(report_date=REPORT_DATE, mirror_url="https://mirror.example",
                               static_url="https://static.example", deadline_seconds=0, fetcher=bad)
        except RuntimeError as exc:
            assert "New Brief address verification failed" in str(exc)
        else:
            raise AssertionError("a new address that differs from the mirror must fail")


def test_watchdog_reads_only_the_new_address_once_set() -> None:
    fresh = watchdog_freshness(report_date=REPORT_DATE, mirror_url="https://mirror.example",
                               app_url="https://app.example", static_url="https://static.example",
                               fetcher=static_fetcher())
    assert fresh["stale"] is False and fresh["static"] is True
    behind = watchdog_freshness(report_date=REPORT_DATE, mirror_url="https://mirror.example",
                                app_url="https://app.example", static_url="https://static.example",
                                fetcher=static_fetcher(static_health={**STATIC_HEALTH, "report_date": "2026-06-20"}))
    assert behind["stale"] is True and behind["sync_source_fresh"] is True and behind["app_fresh"] is False


def test_watchdog_reuploads_a_same_day_copy_with_other_tags_once() -> None:
    common = dict(report_date=REPORT_DATE, mirror_url="https://mirror.example",
                  app_url="https://app.example", static_url="https://static.example")
    old_tags = watchdog_freshness(fetcher=static_fetcher(static_archive=tagged_archive(gp_names=())), **common)
    # The "Dispatch new Brief address upload if only it is stale" condition.
    assert old_tags["stale"] and old_tags["sync_source_fresh"] and not old_tags["app_fresh"] and old_tags["static"]
    assert old_tags["static_compare"] == "differs"
    same = watchdog_freshness(fetcher=static_fetcher(static_archive=tagged_archive("https://gp.example.org")), **common)
    assert same["stale"] is False and same["static_compare"] == "same"


def test_watchdog_does_not_take_an_unreadable_copy_as_a_difference() -> None:
    inner = static_fetcher(static_archive=tagged_archive(gp_names=()))

    def mirror_down(url: str, timeout: int = 20) -> object:
        if url.startswith("https://mirror.example/"):
            raise OSError("HTTP Error 503")
        return inner(url, timeout)

    payload = watchdog_freshness(report_date=REPORT_DATE, mirror_url="https://mirror.example",
                                 app_url="https://app.example", static_url="https://static.example",
                                 fetcher=mirror_down)
    assert payload["static_compare"] == "unavailable"
    assert payload["app_fresh"] is True
    assert payload["sync_source_fresh"] is False  # so the static upload step's condition is not met
    workflow = (REPO_ROOT / ".github/workflows/newsletter-watchdog.yml").read_text(encoding="utf-8")
    assert "if: steps.freshness.outputs.static_compare == 'unavailable'" in workflow
    upload = workflow[workflow.index("- name: Dispatch new Brief address upload if only it is stale"):]
    assert "steps.freshness.outputs.sync_source_fresh == 'true'" in upload[: upload.index("\n", upload.index("if:"))]


def test_watchdog_without_the_new_address_is_unchanged() -> None:
    for fetcher in (fake_fetcher, stale_app_fetcher):
        payload = watchdog_freshness(report_date=REPORT_DATE, mirror_url="https://mirror.example",
                                     app_url="https://app.example", fetcher=fetcher)
        assert payload["static"] is False and "static_compare" not in payload
    assert watchdog_freshness(report_date=REPORT_DATE, mirror_url="https://mirror.example",
                              app_url="https://app.example", static_url="", fetcher=fake_fetcher)["stale"] is False

def test_watchdog_does_not_dispatch_a_sync_for_a_switched_off_vercel_app() -> None:
    payload = watchdog_freshness(report_date=REPORT_DATE, mirror_url="https://mirror.example",
                                 app_url="https://app.example", fetcher=disabled_app_fetcher)
    # Before the guard, exactly these outputs ran "Dispatch Supabase sync if only Vercel app is stale".
    assert payload["stale"] is True and payload["sync_source_fresh"] is True and payload["app_fresh"] is False
    assert payload["app_disabled"] is True
    plain_402 = watchdog_freshness(report_date=REPORT_DATE, mirror_url="https://mirror.example",
                                   app_url="https://app.example",
                                   fetcher=lambda url, timeout=20: (_ for _ in ()).throw(http_error(url, 402))
                                   if url.startswith("https://app.example/") else fake_fetcher(url, timeout))
    assert plain_402["app_disabled"] is False  # any other app error still leads to a sync
    workflow = (REPO_ROOT / ".github/workflows/newsletter-watchdog.yml").read_text(encoding="utf-8")
    step = workflow[workflow.index("- name: Dispatch Supabase sync if only Vercel app is stale"):]
    condition = step[: step.index("\n", step.index("if:"))]
    assert "steps.freshness.outputs.app_disabled != 'true'" in condition
    assert "steps.freshness.outputs.static != 'true'" in condition
    assert '--static-url "${{ vars.STATIC_NEWSLETTER_URL }}"' in workflow


def test_mirror_workflow_uploads_the_new_address_only_when_switched_on() -> None:
    workflow = (REPO_ROOT / ".github/workflows/deploy-newsletter-pages.yml").read_text(encoding="utf-8")
    jobs = workflow[workflow.index("\n  static-handoff:"):]
    handoff = jobs[: jobs.index("\n  static-deploy:")]
    assert "vars.STATIC_BRIEF_AUTO_DEPLOY == 'true'" in handoff
    assert "github.ref == 'refs/heads/main'" in handoff
    assert "needs.build-and-publish.outputs.published == 'success'" in handoff
    assert "static-handoff" in handoff and "--expected-sha256" in handoff
    deploy = jobs[jobs.index("\n  static-deploy:"): jobs.index("\n  static-verify:")]
    assert "uses: ./.github/workflows/deploy-static-site.yml" in deploy and "service: newsletter" in deploy
    assert "needs.static-handoff.outputs.deploy == 'true'" in deploy
    verify = jobs[jobs.index("\n  static-verify:"):]
    assert "verify-static-site" in verify and "needs.static-deploy.result == 'success'" in verify
    assert "schedule" not in jobs  # no new schedule
    build = workflow[workflow.index("- name: Build static newsletter site"):workflow.index("- name: Seal verified private state")]
    assert "GP_PUBLIC_URL: ${{ vars.STATIC_GP_URL }}" in build and "LP_PUBLIC_URL: ${{ vars.STATIC_LP_URL }}" in build


def test_watchdog_freshness_dispatches_only_stale_side() -> None:
    payload = watchdog_freshness(
        report_date=REPORT_DATE,
        mirror_url="https://mirror.example",
        app_url="https://app.example",
        fetcher=stale_app_fetcher,
    )

    assert payload["stale"] is True
    assert payload["mirror_fresh"] is True
    assert payload["sync_source_fresh"] is True
    assert payload["app_fresh"] is False


def test_watchdog_uses_raw_github_pages_as_sync_source_when_pages_lag() -> None:
    payload = watchdog_freshness(
        report_date=REPORT_DATE,
        mirror_url="https://pkkong.github.io/kpef-newsletter",
        app_url="https://app.example",
        fetcher=github_pages_lag_stale_app_fetcher,
    )

    assert payload["stale"] is True
    assert payload["mirror_fresh"] is False
    assert payload["sync_source_fresh"] is True
    assert payload["app_fresh"] is False
    assert "raw_github_pages" in payload["reason"]


def test_watchdog_accepts_archive_fallback_app_when_pages_lag() -> None:
    payload = watchdog_freshness(
        report_date=REPORT_DATE,
        mirror_url="https://pkkong.github.io/kpef-newsletter",
        app_url="https://app.example",
        fetcher=github_pages_lag_archive_fallback_app_fetcher,
    )

    assert payload["stale"] is False
    assert payload["mirror_fresh"] is False
    assert payload["sync_source_fresh"] is True
    assert payload["app_fresh"] is True


def main() -> int:
    test_mirror_freshness_skips_network_for_manual_runs()
    test_mirror_freshness_detects_already_fresh_schedule()
    test_download_verified_archive_writes_syncable_archive()
    test_download_verified_archive_uses_raw_github_pages_when_pages_lag()
    test_verify_public_mirror_matches_local_artifacts()
    test_verify_vercel_app_requires_supabase_and_mirror_count_match()
    test_verify_vercel_app_uses_raw_github_pages_count_when_pages_lag()
    test_verify_vercel_app_skips_a_disabled_deployment_only_when_asked()
    test_verify_vercel_app_still_fails_other_errors_with_the_skip_flag()
    test_disabled_app_skip_still_checks_the_mirror()
    test_mirror_workflow_skips_a_disabled_app_only_after_the_public_check()
    test_signature_ignores_the_link_host_but_not_tags()
    test_handoff_after_publishing_waits_for_this_runs_exact_archive()
    test_handoff_for_an_already_fresh_mirror_uploads_only_when_the_address_differs()
    test_handoff_needs_the_address()
    test_verify_static_site_checks_date_counts_and_tags()
    test_watchdog_reads_only_the_new_address_once_set()
    test_watchdog_reuploads_a_same_day_copy_with_other_tags_once()
    test_watchdog_does_not_take_an_unreadable_copy_as_a_difference()
    test_watchdog_without_the_new_address_is_unchanged()
    test_watchdog_does_not_dispatch_a_sync_for_a_switched_off_vercel_app()
    test_mirror_workflow_uploads_the_new_address_only_when_switched_on()
    test_watchdog_freshness_dispatches_only_stale_side()
    test_watchdog_uses_raw_github_pages_as_sync_source_when_pages_lag()
    test_watchdog_accepts_archive_fallback_app_when_pages_lag()
    print("newsletter public status tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
