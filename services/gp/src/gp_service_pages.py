#!/usr/bin/env python
"""Build public GP directory pages for the newsletter static site."""

from __future__ import annotations

import html
import csv
import json
import os
import re
import sqlite3
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlparse

from services.shared.src.brand_assets import (
    BRAND_MARKS,
    brand_key_for_domain,
    brand_logo_url,
    brand_style_attr,
    brand_style_string,
    preferred_domain,
    prepare_brand_asset_cache,
)
from services.shared.web.service_assets import kpef_base_css
from services.shared.web.identity_marks import mark_label
from services.shared.src.daily_news_common import normalize_url
from services.gp.src import gp_fund_directory as fund_directory
from services.gp.src import gp_deal_events as deal_events


MARKET_REQUIRED_TABLES = ("v_period_summary", "source_document")
PROFILE_REQUIRED_TABLES = ("gp_profile", "gp_house")
NEWS_REQUIRED_TABLES = ("news_entity_link", "news_document")
PEOPLE_REQUIRED_TABLES = ("person", "person_role")
PERSON_PROFILE_REQUIRED_TABLES = ("person", "person_role", "person_education", "person_source")
TOP_GP_PAGE_LIMIT = 120
PROFILE_ACTIVITY_ROW_LIMIT = 6
DEAL_TAG_HINTS = {
    "section:deal",
    "topic:deal",
    "topic:deal_watch",
    "section:portfolio",
    "topic:portfolio",
}
DEAL_KEYWORDS = (
    "m&a",
    "acquisition",
    "buyout",
    "exit",
    "stake",
    "인수",
    "매각",
    "엑시트",
    "우선협상",
    "블록딜",
    "경영권",
    "품으로",
    "사들",
    "지분 인수",
    "투자 유치",
    "회수",
    "딜",
)
APP_ICON_FILE = "apple-touch-icon.png"
REPO_ROOT = Path(__file__).resolve().parents[3]
FSS_SOURCE_REGISTRY = REPO_ROOT / "data" / "source_registry_fss_pef.csv"
DEAL_DATA_DIR = REPO_ROOT / "data"
OFFICIAL_PEOPLE_SOURCE_GRADES = (
    "official",
    "official_exchange_disclosure",
    "official_filing",
    "official_public_institution",
)
OFFICIAL_PEOPLE_SOURCE_GRADES_SQL = ", ".join(
    f"'{grade}'" for grade in OFFICIAL_PEOPLE_SOURCE_GRADES
)
SENIOR_PERSON_TITLE_RE = re.compile(
    r"(?:"
    r"\b(?:ceo|coo|cio|cfo|cro|cto|cso)\b|"
    r"\b(?:chairman|president|vice president|partner|managing director|director|founder|co-founder|head of)\b|"
    r"대표|회장|사장|부사장|전무|상무|이사|파트너|본부장|투자총괄|최고|창립|창업|상임고문"
    r")",
    re.IGNORECASE,
)


def _app_head_meta() -> str:
    return f"""  <meta name="theme-color" content="#111827">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-title" content="KPEF Brief">
  <meta name="apple-mobile-web-app-status-bar-style" content="default">
  <link rel="apple-touch-icon" href="{APP_ICON_FILE}">
  <link rel="icon" type="image/png" href="{APP_ICON_FILE}">
  <link rel="manifest" href="site.webmanifest">"""


def write_gp_pages(site_dir: Path, db_path: Path, report_date: str) -> dict[str, int]:
    """Write market, GP directory, and top-GP profile pages into a static site directory."""
    site_dir.mkdir(parents=True, exist_ok=True)
    prepare_brand_asset_cache(site_dir)
    _remove_stale_gp_pages(site_dir)

    zero_counts = _zero_counts()
    if not db_path.exists():
        (site_dir / "market.html").write_text(
            _render_empty_market(report_date, "시장 통계가 준비되는 중입니다."),
            encoding="utf-8",
        )
        (site_dir / "gps.html").write_text(
            _render_empty_directory(report_date, "GP 공개 정보가 준비되는 중입니다."),
            encoding="utf-8",
        )
        return zero_counts

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        market_ready = _db_objects_exist(conn, MARKET_REQUIRED_TABLES)
        if market_ready:
            market_context = _read_market_context(conn)
            (site_dir / "market.html").write_text(
                _render_market_page(report_date, market_context),
                encoding="utf-8",
            )
        else:
            (site_dir / "market.html").write_text(
                _render_empty_market(report_date, "시장 통계가 준비되는 중입니다."),
                encoding="utf-8",
            )

        if not _db_objects_exist(conn, PROFILE_REQUIRED_TABLES):
            (site_dir / "gps.html").write_text(
                _render_empty_directory(report_date, "GP 공개 정보가 준비되는 중입니다."),
                encoding="utf-8",
            )
            return zero_counts

        gps = _read_gp_profiles(conn)
        if not gps:
            (site_dir / "gps.html").write_text(
                _render_empty_directory(report_date, "표시할 GP 프로필이 없습니다."),
                encoding="utf-8",
            )
            return zero_counts

        news_by_gp = _read_gp_news(conn) if _db_objects_exist(conn, NEWS_REQUIRED_TABLES) else {}
        funds_by_gp = _read_gp_funds(conn)
        people_by_gp = _read_gp_people(conn) if _db_objects_exist(conn, PEOPLE_REQUIRED_TABLES) else {}
        lp_signals_by_gp = _read_lp_signals(conn)
        period_metrics_by_gp = _read_gp_period_metrics(conn)
        deal_events_by_gp = deal_events.keep_affiliated_funds(
            deal_events.read_deal_events(DEAL_DATA_DIR), _read_fund_gp_pairs(conn)
        )
        deal_fund_names = _read_fund_names(
            conn, {row["fss_fund_id"] for rows in deal_events_by_gp.values() for row in rows}
        )
        for gp in gps:
            gp_id = str(gp["source_gp_id"])
            gp["news"] = news_by_gp.get(gp_id, [])
            gp["news_count"] = len(gp["news"])
            gp["deal_news"] = [item for item in gp["news"] if _is_deal_news(item)]
            gp["deal_news_count"] = len(gp["deal_news"])
            gp["funds"] = funds_by_gp.get(gp_id, [])
            gp["people"] = people_by_gp.get(gp_id, [])
            gp["active_fund_signal_count"] = len(gp["funds"])
            gp["lp_signals"] = lp_signals_by_gp.get(gp_id, [])
            gp["lp_signal_count"] = len(gp["lp_signals"])
            gp["period_metrics"] = period_metrics_by_gp.get(gp_id, {})
            gp["deal_events"] = deal_events.events_for_profile(
                deal_events_by_gp, gp_id, [gp.get("standard_gp_name"), gp.get("display_name"), gp.get("house_name")],
                gp.get("homepage_url"),
            )
            gp["deal_fund_names"] = deal_fund_names

        ranked_gps = sorted(gps, key=_gp_sort_key)
        # FSS-only names can appear in the directory, but they do not receive a
        # profile page until source-backed profile facts exist.
        top_gps = [gp for gp in ranked_gps if _has_public_profile(gp)][:TOP_GP_PAGE_LIMIT]
        top_ids = {str(gp["source_gp_id"]) for gp in top_gps}
        for gp in gps:
            gp["profile_page"] = _gp_page_name(gp["source_gp_id"]) if str(gp["source_gp_id"]) in top_ids else ""

        person_profile_ids = {
            int(person["person_id"])
            for gp_id, people in people_by_gp.items()
            if gp_id in top_ids
            for person in people
            if _is_public_person_profile_candidate(person)
        }
        person_profiles = (
            _read_public_person_profiles(conn, person_profile_ids)
            if person_profile_ids and _db_objects_exist(conn, PERSON_PROFILE_REQUIRED_TABLES)
            else {}
        )
        gp_by_id = {str(gp["source_gp_id"]): gp for gp in gps}
        for people in people_by_gp.values():
            for person in people:
                person_id = int(person["person_id"])
                person["profile_page"] = _person_page_name(person_id) if person_id in person_profiles else ""
        for person in person_profiles.values():
            source_gp_id = str(person["source_gp_id"])
            gp = gp_by_id.get(source_gp_id, {})
            person["gp_profile_page"] = _clean(gp.get("profile_page"))
            person["reporting_period"] = _clean(
                gp.get("latest_period_label") or gp.get("last_seen_period")
            )

        (site_dir / "gps.html").write_text(
            _render_directory_page(report_date, ranked_gps),
            encoding="utf-8",
        )
        fund_counts: dict[str, int] = {}
        if fund_directory.fund_directory_enabled():
            funds = fund_directory.read_fund_directory(conn, _unique_profile_pages(gps))
            if funds:
                (site_dir / fund_directory.FUND_PAGE).write_text(
                    _render_fund_directory_page(report_date, funds),
                    encoding="utf-8",
                )
                fund_counts = fund_directory.fund_directory_payload_summary(funds)
        for gp in top_gps:
            (site_dir / _gp_page_name(gp["source_gp_id"])).write_text(
                _render_gp_detail_page(report_date, gp, ranked_gps),
                encoding="utf-8",
            )
        for person in person_profiles.values():
            (site_dir / _person_page_name(person["person_id"])).write_text(
                _render_person_profile_page(report_date, person),
                encoding="utf-8",
            )

        return {
            "gp_count": len(gps),
            "active_gp_count": sum(1 for gp in gps if _as_bool(gp.get("active_in_latest_period"))),
            "top_gp_page_count": len(top_gps),
            "person_profile_page_count": len(person_profiles),
            "news_link_count": sum(int(gp.get("news_count") or 0) for gp in gps),
            "deal_signal_count": sum(int(gp.get("deal_news_count") or 0) for gp in gps),
            "lp_signal_count": sum(int(gp.get("lp_signal_count") or 0) for gp in gps),
            **fund_counts,
        }
    finally:
        conn.close()


def _zero_counts() -> dict[str, int]:
    return {
        "gp_count": 0,
        "active_gp_count": 0,
        "top_gp_page_count": 0,
        "person_profile_page_count": 0,
        "news_link_count": 0,
        "deal_signal_count": 0,
        "lp_signal_count": 0,
    }


def _remove_stale_gp_pages(site_dir: Path) -> None:
    for pattern in ("gp-*.html", "person-*.html"):
        for path in site_dir.glob(pattern):
            path.unlink()


def _db_object_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE name = ?
          AND type IN ('table', 'view')
        LIMIT 1
        """,
        (name,),
    ).fetchone()
    return row is not None


def _db_objects_exist(conn: sqlite3.Connection, names: tuple[str, ...]) -> bool:
    return all(_db_object_exists(conn, name) for name in names)


def _has_public_profile(gp: dict[str, object]) -> bool:
    verification_level = _clean(gp.get("verification_level")).upper()
    if verification_level in {"", "FSS_NAME_ONLY"}:
        return False
    return bool(
        _clean(gp.get("primary_source_url"))
        or _clean(gp.get("homepage_url"))
        or _clean(gp.get("legal_entity_name_ko"))
    )


def _read_gp_profiles(conn: sqlite3.Connection) -> list[dict[str, object]]:
    rows = conn.execute(
        """
        SELECT
            p.source_gp_id,
            COALESCE(NULLIF(p.display_name_ko, ''), NULLIF(p.standard_gp_name, ''), h.gp_name) AS display_name,
            p.standard_gp_name,
            h.gp_name AS house_name,
            p.legal_entity_name_ko,
            p.legal_entity_name_en,
            p.homepage_url,
            p.established_date,
            p.representative_name,
            p.headquarters_address,
            p.license_type,
            p.license_status,
            p.profile_status,
            p.verification_level,
            p.primary_source_url,
            p.source_note,
            p.latest_period_label,
            p.latest_as_of_date,
            p.latest_primary_rank,
            p.latest_primary_active_fund_count,
            p.latest_primary_aum_proxy_krw_100mn,
            p.latest_primary_market_share_pct,
            p.cumulative_primary_rank,
            p.cumulative_primary_fund_count,
            p.cumulative_primary_commitment_proxy_krw_100mn,
            p.cumulative_primary_active_fund_count_latest,
            p.first_seen_period,
            p.first_seen_date,
            p.last_seen_period,
            p.last_seen_date,
            p.active_in_latest_period,
            p.alias_names,
            p.raw_name_variants,
            p.research_priority,
            p.research_priority_reason,
            p.research_note,
            p.source_basis,
            p.company_category,
            p.firm_founded_date,
            p.firm_founded_year,
            p.firm_description,
            p.phone_number,
            p.contact_email,
            h.first_seen_period_id AS house_first_seen_period,
            h.last_seen_period_id AS house_last_seen_period
        FROM gp_profile p
        LEFT JOIN gp_house h
          ON h.gp_id = p.source_gp_id
        WHERE p.source_gp_id IS NOT NULL
        ORDER BY
            CASE WHEN p.latest_primary_rank IS NULL THEN 1 ELSE 0 END,
            p.latest_primary_rank,
            CASE WHEN p.cumulative_primary_rank IS NULL THEN 1 ELSE 0 END,
            p.cumulative_primary_rank,
            display_name
        """
    ).fetchall()
    return [dict(row) for row in rows]


def _read_gp_news(conn: sqlite3.Connection) -> dict[str, list[dict[str, object]]]:
    tag_select = ", tags.tag_values" if _db_object_exists(conn, "news_tag") else ", '' AS tag_values"
    tag_join = (
        """
        LEFT JOIN (
            SELECT
                news_id,
                GROUP_CONCAT(tag_type || ':' || tag_value, ';') AS tag_values
            FROM news_tag
            GROUP BY news_id
        ) tags
          ON tags.news_id = nd.news_id
        """
        if _db_object_exists(conn, "news_tag")
        else ""
    )
    rows = conn.execute(
        f"""
        SELECT
            nel.entity_ref,
            nel.entity_name,
            nel.matched_alias,
            nel.link_source,
            nel.confidence,
            nd.news_id,
            nd.source_url,
            nd.source_domain,
            nd.publisher,
            nd.title,
            nd.published_at,
            nd.discovered_at,
            nd.excerpt_text,
            nd.relevance_score,
            nd.relevance_label,
            nd.review_status,
            nd.is_pe_relevant
            {tag_select}
        FROM news_entity_link nel
        JOIN news_document nd
          ON nd.news_id = nel.news_id
        {tag_join}
        WHERE nel.entity_type = 'GP'
          AND nel.entity_ref LIKE 'gp:%'
        ORDER BY
            COALESCE(nd.published_at, nd.discovered_at, '') DESC,
            nd.relevance_score DESC,
            nd.news_id DESC
        """
    ).fetchall()

    news_by_gp: dict[str, list[dict[str, object]]] = defaultdict(list)
    seen_by_gp: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        gp_id = str(row["entity_ref"] or "").removeprefix("gp:")
        if not gp_id:
            continue
        dedupe_keys = _news_dedupe_keys(row)
        if any(key in seen_by_gp[gp_id] for key in dedupe_keys):
            continue
        seen_by_gp[gp_id].update(dedupe_keys)
        news_by_gp[gp_id].append(dict(row))
    return dict(news_by_gp)


def _read_gp_funds(conn: sqlite3.Connection) -> dict[str, list[dict[str, object]]]:
    if not _db_object_exists(conn, "fund_master"):
        return {}
    rows = conn.execute(
        """
        SELECT
            p.source_gp_id,
            fm.fund_id,
            fm.fund_name,
            fm.fund_type_master,
            fm.established_date,
            fm.lifecycle_status,
            fm.active_in_latest_period,
            fm.first_seen_period,
            fm.last_seen_period,
            fm.latest_commitment_trn_krw,
            fm.max_commitment_trn_krw,
            fm.latest_source_url,
            fm.latest_canonical_gp_names,
            fm.all_canonical_gp_names
        FROM gp_profile p
        JOIN fund_master fm
          ON (
            INSTR(
                ';' || REPLACE(REPLACE(COALESCE(fm.latest_canonical_gp_names, ''), '; ', ';'), ' ;', ';') || ';',
                ';' || p.standard_gp_name || ';'
            ) > 0
            OR INSTR(
                ';' || REPLACE(REPLACE(COALESCE(fm.all_canonical_gp_names, ''), '; ', ';'), ' ;', ';') || ';',
                ';' || p.standard_gp_name || ';'
            ) > 0
          )
        WHERE p.source_gp_id IS NOT NULL
        ORDER BY
            p.source_gp_id,
            COALESCE(fm.max_commitment_trn_krw, fm.latest_commitment_trn_krw, 0) DESC,
            fm.fund_name
        """
    ).fetchall()
    funds_by_gp: dict[str, list[dict[str, object]]] = defaultdict(list)
    seen_by_gp: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        gp_id = str(row["source_gp_id"])
        fund_id = str(row["fund_id"])
        if fund_id in seen_by_gp[gp_id]:
            continue
        seen_by_gp[gp_id].add(fund_id)
        funds_by_gp[gp_id].append(dict(row))
    return dict(funds_by_gp)


def _read_gp_people(conn: sqlite3.Connection) -> dict[str, list[dict[str, object]]]:
    """Return current GP people only when their profile has an official source."""
    rows = conn.execute(
        f"""
        SELECT
            pr.org_id AS source_gp_id,
            p.person_id,
            p.person_name_ko,
            p.person_name_en,
            COALESCE(NULLIF(pr.title, ''), NULLIF(p.current_title, '')) AS role_title,
            pr.team,
            COALESCE(NULLIF(pr.source_url, ''), NULLIF(p.primary_source_url, '')) AS source_url,
            pr.source_title,
            pr.source_grade
        FROM person_role pr
        JOIN person p
          ON p.person_id = pr.person_id
        WHERE pr.org_type = 'GP'
          AND pr.is_current = 1
          AND pr.org_id IS NOT NULL
          AND COALESCE(p.profile_status, '') = 'active'
          AND COALESCE(NULLIF(pr.source_url, ''), NULLIF(p.primary_source_url, '')) <> ''
          AND LOWER(COALESCE(pr.source_grade, '')) IN ({OFFICIAL_PEOPLE_SOURCE_GRADES_SQL})
        ORDER BY
            pr.org_id,
            CASE LOWER(COALESCE(pr.title, p.current_title, ''))
                WHEN 'partner' THEN 0
                WHEN 'operating partner' THEN 1
                WHEN 'managing director' THEN 2
                ELSE 3
            END,
            -- Within a title: people with a Korean name first (가나다), then
            -- English-only names (person_name_ko holds the English then).
            CASE WHEN p.person_name_ko GLOB '*[가-힣]*' THEN 0 ELSE 1 END,
            p.person_name_ko,
            p.person_id
        """
    ).fetchall()
    people_by_gp: dict[str, list[dict[str, object]]] = defaultdict(list)
    seen_by_gp: dict[str, set[int]] = defaultdict(set)
    for row in rows:
        gp_id = str(row["source_gp_id"] or "")
        person_id = int(row["person_id"])
        if not gp_id or person_id in seen_by_gp[gp_id]:
            continue
        seen_by_gp[gp_id].add(person_id)
        people_by_gp[gp_id].append(dict(row))
    return dict(people_by_gp)


def _is_public_person_profile_candidate(person: dict[str, object]) -> bool:
    """Only publish detailed profiles for current senior roles from official sources."""
    title = _clean(person.get("role_title"))
    return bool(title and SENIOR_PERSON_TITLE_RE.search(title))


def _read_public_person_profiles(
    conn: sqlite3.Connection,
    person_ids: set[int],
) -> dict[int, dict[str, object]]:
    """Load source-backed detail data for the senior People profile pages."""
    if not person_ids:
        return {}

    placeholders = ", ".join("?" for _ in person_ids)
    ordered_ids = tuple(sorted(person_ids))
    current_rows = conn.execute(
        f"""
        SELECT
            p.person_id,
            p.person_name_ko,
            p.person_name_en,
            pr.org_id AS source_gp_id,
            pr.org_name AS gp_name,
            COALESCE(NULLIF(pr.title, ''), NULLIF(p.current_title, '')) AS role_title,
            pr.team,
            COALESCE(NULLIF(pr.source_url, ''), NULLIF(p.primary_source_url, '')) AS source_url,
            pr.source_title
        FROM person p
        JOIN person_role pr
          ON pr.person_id = p.person_id
        WHERE p.person_id IN ({placeholders})
          AND pr.org_type = 'GP'
          AND pr.is_current = 1
          AND COALESCE(p.profile_status, '') = 'active'
          AND COALESCE(NULLIF(pr.source_url, ''), NULLIF(p.primary_source_url, '')) <> ''
          AND LOWER(COALESCE(pr.source_grade, '')) IN ({OFFICIAL_PEOPLE_SOURCE_GRADES_SQL})
        ORDER BY p.person_id, pr.role_id
        """,
        ordered_ids,
    ).fetchall()
    profiles: dict[int, dict[str, object]] = {}
    for row in current_rows:
        person_id = int(row["person_id"])
        if person_id in profiles:
            continue
        profiles[person_id] = {
            **dict(row),
            "roles": [],
            "education": [],
            "sources": [],
        }

    if not profiles:
        return {}

    profile_ids = tuple(sorted(profiles))
    profile_placeholders = ", ".join("?" for _ in profile_ids)
    role_rows = conn.execute(
        f"""
        SELECT
            role_id,
            person_id,
            org_name,
            title,
            team,
            role_start_date,
            role_end_date,
            is_current,
            source_url,
            source_title
        FROM person_role
        WHERE person_id IN ({profile_placeholders})
          AND COALESCE(source_url, '') <> ''
          AND LOWER(COALESCE(source_grade, '')) IN ({OFFICIAL_PEOPLE_SOURCE_GRADES_SQL})
        ORDER BY person_id, is_current DESC, role_end_date DESC, role_id DESC
        """,
        profile_ids,
    ).fetchall()
    for row in role_rows:
        profiles[int(row["person_id"])]["roles"].append(dict(row))

    education_rows = conn.execute(
        f"""
        SELECT
            education_id,
            person_id,
            school_name,
            school_name_en,
            degree,
            major,
            start_year,
            graduation_year,
            source_url,
            source_title
        FROM person_education
        WHERE person_id IN ({profile_placeholders})
          AND COALESCE(source_url, '') <> ''
          AND LOWER(COALESCE(source_grade, '')) IN ({OFFICIAL_PEOPLE_SOURCE_GRADES_SQL})
        ORDER BY person_id, graduation_year DESC, education_id DESC
        """,
        profile_ids,
    ).fetchall()
    for row in education_rows:
        profiles[int(row["person_id"])]["education"].append(dict(row))

    source_rows = conn.execute(
        f"""
        SELECT
            source_evidence_id,
            person_id,
            source_title,
            source_url
        FROM person_source
        WHERE person_id IN ({profile_placeholders})
          AND COALESCE(source_url, '') <> ''
          AND LOWER(COALESCE(source_grade, '')) IN ({OFFICIAL_PEOPLE_SOURCE_GRADES_SQL})
        ORDER BY person_id, source_evidence_id
        """,
        profile_ids,
    ).fetchall()
    source_urls_by_person: dict[int, set[str]] = defaultdict(set)
    for row in source_rows:
        person_id = int(row["person_id"])
        source_url = _safe_url(row["source_url"])
        if not source_url or source_url in source_urls_by_person[person_id]:
            continue
        source_urls_by_person[person_id].add(source_url)
        profiles[person_id]["sources"].append(dict(row))
    for person_id, profile in profiles.items():
        source_url = _safe_url(profile.get("source_url"))
        if source_url and source_url not in source_urls_by_person[person_id]:
            profile["sources"].append(
                {
                    "source_url": source_url,
                    "source_title": _clean(profile.get("source_title")) or "공식 팀 소개",
                }
            )

    return profiles


def _read_lp_signals(conn: sqlite3.Connection) -> dict[str, list[dict[str, object]]]:
    required = ("lp_notice_gp_link", "lp_commitment_notice")
    if any(not _db_object_exists(conn, name) for name in required):
        return {}
    lp_name_select = "COALESCE(li.lp_name, l.lp_code, '') AS lp_name" if _db_object_exists(conn, "lp_institution") else "COALESCE(l.lp_code, '') AS lp_name"
    lp_join = "LEFT JOIN lp_institution li ON li.lp_code = n.lp_code" if _db_object_exists(conn, "lp_institution") else ""
    rows = conn.execute(
        f"""
        SELECT
            l.source_gp_id,
            l.gp_name,
            l.matched_alias,
            l.link_source,
            l.confidence AS link_confidence,
            n.notice_id,
            n.lp_code,
            {lp_name_select},
            n.source_type,
            n.event_type,
            n.event_date,
            n.announced_date,
            n.title,
            n.notice_url,
            n.asset_class,
            n.strategy,
            n.program_name,
            n.allocation_amount_krw_100mn,
            n.commitment_amount_krw_100mn,
            n.amount_confidence
        FROM lp_notice_gp_link l
        JOIN lp_commitment_notice n
          ON n.notice_id = l.notice_id
        {lp_join}
        WHERE COALESCE(n.public_visible, 1) = 1
        ORDER BY
            l.source_gp_id,
            COALESCE(n.event_date, n.announced_date, n.discovered_at, '') DESC,
            n.notice_id DESC
        """
    ).fetchall()
    signals_by_gp: dict[str, list[dict[str, object]]] = defaultdict(list)
    seen_by_gp: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        gp_id = str(row["source_gp_id"])
        notice_id = str(row["notice_id"])
        if notice_id in seen_by_gp[gp_id]:
            continue
        seen_by_gp[gp_id].add(notice_id)
        signals_by_gp[gp_id].append(dict(row))
    formations = _read_lp_formations(conn)
    for gp_id, signals in signals_by_gp.items():
        for signal in signals:
            signal["formations"] = formations.get((gp_id, str(signal["notice_id"])), [])
    return dict(signals_by_gp)


def _read_lp_formations(conn: sqlite3.Connection) -> dict[tuple[str, str], list[dict[str, object]]]:
    """(GP, selection notice) -> funds the LP service confirmed as formed from an official source."""
    if not _db_object_exists(conn, "lp_notice_gp_formation"):
        return {}
    formations: dict[tuple[str, str], list[dict[str, object]]] = defaultdict(list)
    for row in conn.execute(
        "SELECT source_gp_id, notice_id, fund_name, amount_krw, as_of, source_url, source_kind, fund_name_is_legal "
        "FROM lp_notice_gp_formation ORDER BY as_of DESC, fund_name"
    ).fetchall():
        formations[(str(row[0]), str(row[1]))].append(
            {"fund_name": _clean(row[2]), "amount_krw": row[3], "as_of": _clean(row[4]), "source_url": _clean(row[5]),
             "source_kind": _clean(row[6]), "fund_name_is_legal": None if row[7] is None else bool(row[7])}
        )
    return dict(formations)


def _read_fund_gp_pairs(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    """(FSS fund ID, GP ID) pairs the FSS ledger records; empty when the table is absent."""
    if not _db_object_exists(conn, "fund_gp_affiliation"):
        return set()
    return {(str(row[0]), str(row[1])) for row in conn.execute("SELECT fund_id, gp_id FROM fund_gp_affiliation")}


def _read_fund_names(conn: sqlite3.Connection, fund_ids: set[str]) -> dict[str, str]:
    """FSS fund ID -> fund name, for funds a verified deal row names by ID."""
    ids = sorted(fund_id for fund_id in fund_ids if fund_id.isdigit())
    if not ids or not _db_object_exists(conn, "fund_master"):
        return {}
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT fund_id, fund_name FROM fund_master WHERE CAST(fund_id AS TEXT) IN ({placeholders})", ids
    ).fetchall()
    return {str(row[0]): _clean(row[1]) for row in rows if _clean(row[1])}


def _read_gp_period_metrics(conn: sqlite3.Connection) -> dict[str, dict[str, dict[str, object]]]:
    if not _db_object_exists(conn, "v_gp_period_commitment"):
        return {}
    rows = conn.execute(
        """
        SELECT
            gp_id,
            period_label,
            as_of_date,
            fund_count,
            ROUND(commitment_amount_krw_mn / 100.0, 2) AS commitment_krw_100mn
        FROM v_gp_period_commitment
        WHERE gp_id IS NOT NULL
          AND period_label IS NOT NULL
        ORDER BY as_of_date
        """
    ).fetchall()
    metrics: dict[str, dict[str, dict[str, object]]] = defaultdict(dict)
    for row in rows:
        gp_id = str(row["gp_id"])
        period = _clean(row["period_label"])
        if not gp_id or not period:
            continue
        metrics[gp_id][period] = {
            "asOf": _short_date(row["as_of_date"]),
            "funds": int(_as_float(row["fund_count"])),
            "aum100mn": round(_as_float(row["commitment_krw_100mn"]), 2),
        }
    return dict(metrics)


def _read_market_context(conn: sqlite3.Connection) -> dict[str, object]:
    periods = [
        dict(row)
        for row in conn.execute(
            """
            SELECT
                period_label,
                as_of_date,
                regime,
                fund_count,
                primary_gp_count,
                commitment_amount_krw_mn,
                paid_in_amount_krw_mn
            FROM v_period_summary
            ORDER BY as_of_date
            """
        ).fetchall()
    ] if _db_object_exists(conn, "v_period_summary") else []
    latest = periods[-1] if periods else {}
    latest_period = _clean(latest.get("period_label")) if latest else ""
    safe_latest_period = re.sub(r"[^0-9A-Za-z_]+", "", latest_period)
    ranking_table = f"analytics_gp_ranking_{safe_latest_period}" if safe_latest_period else ""
    top_gps: list[dict[str, object]] = []
    if ranking_table and _db_object_exists(conn, ranking_table):
        top_gps = [
            dict(row)
            for row in conn.execute(
                f"""
                SELECT
                    rank,
                    gp_name,
                    active_fund_count,
                    commitment_aum_proxy_trn_krw,
                    market_share_pct
                FROM {ranking_table}
                ORDER BY rank
                LIMIT 20
                """
            ).fetchall()
        ]
    elif latest_period and _db_object_exists(conn, "v_gp_period_commitment"):
        rows = [
            dict(row)
            for row in conn.execute(
                """
                WITH gp_amount AS (
                    SELECT
                        gp_name,
                        fund_count AS active_fund_count,
                        commitment_amount_krw_mn,
                        SUM(commitment_amount_krw_mn) OVER () AS total_commitment
                    FROM v_gp_period_commitment
                    WHERE period_label = ?
                      AND gp_name IS NOT NULL
                )
                SELECT
                    ROW_NUMBER() OVER (ORDER BY commitment_amount_krw_mn DESC, gp_name) AS rank,
                    gp_name,
                    active_fund_count,
                    ROUND(commitment_amount_krw_mn / 1000000.0, 6) AS commitment_aum_proxy_trn_krw,
                    ROUND(commitment_amount_krw_mn / total_commitment * 100.0, 4) AS market_share_pct
                FROM gp_amount
                ORDER BY rank
                LIMIT 20
                """,
                (latest_period,),
            ).fetchall()
        ]
        top_gps = rows

    new_by_year = [
        dict(row)
        for row in conn.execute(
            """
            SELECT year, new_fund_count, first_seen_commitment_trn_krw
            FROM analytics_new_funds_by_year
            ORDER BY year DESC
            LIMIT 8
            """
        ).fetchall()
    ] if _db_object_exists(conn, "analytics_new_funds_by_year") else []
    new_by_quarter = [
        dict(row)
        for row in conn.execute(
            """
            SELECT established_quarter, new_fund_count, first_seen_commitment_trn_krw
            FROM analytics_new_funds_by_quarter
            ORDER BY established_quarter DESC
            LIMIT 8
            """
        ).fetchall()
    ] if _db_object_exists(conn, "analytics_new_funds_by_quarter") else []
    disappeared = [
        dict(row)
        for row in conn.execute(
            """
            SELECT
                absent_period,
                COUNT(*) AS fund_count,
                ROUND(SUM(commitment_amount_krw_mn) / 1000000.0, 6) AS commitment_trn_krw
            FROM v_fund_disappeared_next_period
            GROUP BY absent_period
            ORDER BY absent_period DESC
            LIMIT 6
            """
        ).fetchall()
    ] if _db_object_exists(conn, "v_fund_disappeared_next_period") else []
    sources = [
        dict(row)
        for row in conn.execute(
            """
            SELECT period_label, as_of_date, title, source_url
            FROM source_document
            WHERE document_type = 'quarterly_pef_status'
            ORDER BY as_of_date DESC
            LIMIT 6
            """
        ).fetchall()
    ] if _db_object_exists(conn, "source_document") else []

    prior_year = {}
    if latest:
        year = int(_as_float(str(latest_period)[:4])) if re.match(r"^\d{4}Q[1-4]$", latest_period) else 0
        quarter = latest_period[-2:] if re.match(r"^\d{4}Q[1-4]$", latest_period) else ""
        prior_label = f"{year - 1}{quarter}" if year and quarter else ""
        prior_year = next((row for row in periods if row.get("period_label") == prior_label), {})

    return {
        "periods": periods,
        "latest": latest,
        "prior_year": prior_year,
        "top_gps": top_gps,
        "new_by_year": new_by_year,
        "new_by_quarter": new_by_quarter,
        "disappeared": disappeared,
        "sources": sources,
        "top10_share": sum(_as_float(row.get("market_share_pct")) for row in top_gps[:10]),
        "top20_share": sum(_as_float(row.get("market_share_pct")) for row in top_gps[:20]),
    }


def _news_dedupe_keys(row: sqlite3.Row) -> list[str]:
    url = normalize_url(str(row["source_url"] or ""))
    title = re.sub(r"\s*\[[^\]]*(?:\]|$)", "", _clean(row["title"]))
    title = re.sub(r"\.{2,}|…+", "", title)
    title_key = re.sub(r"[^0-9A-Za-z가-힣]", "", title).lower()[:42]
    keys: list[str] = []
    if title_key:
        keys.append(f"title:{title_key}")
    if url and "news.google.com" not in url:
        keys.append(f"url:{url}")
    if not keys:
        keys.append(f"news:{row['news_id']}")
    return keys


def _is_deal_news(row: dict[str, object]) -> bool:
    tag_values = {tag.strip().lower() for tag in _clean(row.get("tag_values")).split(";") if tag.strip()}
    if tag_values & DEAL_TAG_HINTS:
        return True
    title = _clean(row.get("title")).lower()
    excerpt = _clean(row.get("excerpt_text")).lower()
    haystack = f"{title} {excerpt}"
    return any(keyword in haystack for keyword in DEAL_KEYWORDS)


def _render_directory_controls(period_options_html: str, count_label: str, as_of_label: str) -> str:
    """List controls on the shared parts: one summary line, then one scrolling row with
    the 기준일 dropdown (many quarters, so not chips) and chips for 집계 기준 and 정렬."""
    return f"""    <h1 class="kpef-sr-only">PEF 운용사 목록</h1>
    <section class="gp-control-panel" aria-label="운용사 필터">
      <p class="result-summary gp-directory-summary"><span id="gpAsOfNote">{_e(as_of_label)}</span> · <span id="gpVisibleCount">{_e(count_label)}</span></p>
      <div class="kpef-chips gp-filters">
        <label class="gp-period-control">
          <span class="kpef-sr-only">기준일</span>
          <select id="gpPeriod" aria-label="기준일">
{period_options_html}
          </select>
        </label>
        <div class="gp-chip-group" id="gpScope" role="group" aria-label="집계 기준">
          <button class="kpef-chip active" type="button" data-value="active" aria-pressed="true">운용중</button>
          <button class="kpef-chip" type="button" data-value="cumulative" aria-pressed="false">누적·공동 GP 포함</button>
        </div>
        <div class="gp-chip-group" id="gpSort" role="group" aria-label="정렬">
          <button class="kpef-chip active" type="button" data-value="aum" aria-pressed="true">약정액순</button>
          <button class="kpef-chip" type="button" data-value="funds" aria-pressed="false">펀드수순</button>
          <button class="kpef-chip" type="button" data-value="name" aria-pressed="false">이름순</button>
        </div>
      </div>
    </section>"""


def _render_empty_directory(report_date: str, message: str) -> str:
    empty_card = f"""      <article class="gp-card">
        <span class="kpef-logo mono" aria-hidden="true"><span class="kpef-logo-mono">GP</span></span>
        <div class="gp-card-main">
          <div class="gp-card-title">
            <h2>표시할 운용사가 없습니다</h2>
          </div>
          <p class="gp-empty-row-copy">기준일 {_e(report_date)}</p>
        </div>
        <dl class="gp-metrics">
          <div><dt>약정액</dt><dd>-</dd></div>
          <div><dt>펀드수</dt><dd>-</dd></div>
        </dl>
      </article>"""
    period_option = f'            <option value="{_e(report_date)}" selected>{_e(_format_date_dot(report_date) or report_date)}</option>'
    controls = _render_directory_controls(period_option, "0개 표시", "금감원 PEF 운용현황 기준")
    return f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>PEF 운용사 목록 - GP</title>
{_app_head_meta()}
  {_base_styles()}
</head>
<body>
  <main class="gp-shell">
    {_render_service_header("gp")}
{controls}

    <section class="gp-directory-table" aria-label="GP 목록">
      <div class="gp-directory-head" aria-hidden="true">
        <span></span>
        <span>운용사명</span>
        <span>약정액</span>
        <span>펀드수</span>
      </div>
      <div class="gp-directory" id="gpDirectory">
{empty_card}
      </div>
    </section>
  </main>
  {_render_bottom_nav()}
  {_service_header_script(redirect_search=True)}
</body>
</html>
"""


def _render_empty_market(report_date: str, message: str) -> str:
    source = _latest_registry_source()
    latest = {
        "period_label": source.get("period_label") or "-",
        "as_of_date": source.get("as_of_date") or report_date,
    }
    context = {
        "latest": latest,
        "sources": [source] if source else [],
        "empty_message": message,
    }
    return _render_market_page(report_date, context)


def _latest_registry_source() -> dict[str, str]:
    if not FSS_SOURCE_REGISTRY.exists():
        return {}
    latest: dict[str, str] = {}
    with FSS_SOURCE_REGISTRY.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            period = _clean(row.get("period_label") or row.get("period"))
            if period and period >= _clean(latest.get("period_label")):
                latest = {key: _clean(value) for key, value in row.items()}
    return latest


def _bar_width(value: object, maximum: float) -> str:
    if maximum <= 0:
        return "0%"
    width = max(3.0, min(100.0, _as_float(value) / maximum * 100.0))
    return f"{width:.1f}%"


def _quarter_index(label: object) -> int | None:
    matched = re.fullmatch(r"(\d{4})Q([1-4])", _clean(label))
    return int(matched.group(1)) * 4 + int(matched.group(2)) - 1 if matched else None


def _render_market_trend_chart(periods: list[dict[str, object]]) -> str:
    rows = [row for row in periods if _quarter_index(row.get("period_label")) is not None]
    rows = sorted(rows, key=lambda row: _quarter_index(row.get("period_label")) or 0)[-6:]
    if not rows:
        return """      <div class="market-chart market-trend-chart" aria-label="출자약정액 추이">
        <div class="market-chart-empty">표시할 시장 추이가 없습니다.</div>
      </div>"""
    max_commitment = max(_as_float(row.get("commitment_amount_krw_mn")) for row in rows)
    items = []
    previous = None
    for row in rows:
        index = _quarter_index(row.get("period_label")) or 0
        if previous is not None and index - previous > 1:
            # Quarters with no FSS bulletin in the registry: a visible gap, never an estimate.
            items.append(f"""          <div class="market-chart-gap" aria-label="{index - previous - 1}개 분기 자료 없음">
            <span>{index - previous - 1}개 분기<br>자료 없음</span>
          </div>""")
        previous = index
        label = _clean(row.get("period_label"))
        trn = _as_float(row.get("commitment_amount_krw_mn")) / 1000000
        items.append(f"""          <div class="market-chart-bar">
            <strong>{trn:,.1f}</strong>
            <i style="height:{_bar_width(row.get("commitment_amount_krw_mn"), max_commitment)}"></i>
            <span>{_e(label[:4])}년<br>{_e(label[-1])}분기</span>
          </div>""")
    items_html = "\n".join(items)
    return f"""      <p class="market-chart-unit">출자약정액, 조원</p>
      <div class="market-chart market-trend-chart" aria-label="출자약정액 추이(조원)">
{items_html}
      </div>"""


def _render_market_top_gp_bars(top_gps: list[dict[str, object]]) -> str:
    rows = top_gps[:8]
    if not rows:
        return """      <div class="market-chart market-rank-chart" aria-label="상위 GP 약정액">
        <div class="market-chart-empty">표시할 GP 순위가 없습니다.</div>
      </div>"""
    max_commitment = max(_as_float(row.get("commitment_aum_proxy_trn_krw")) for row in rows)
    bars = "\n".join(
        f"""          <div class="market-rank-bar">
            <span>{_e(row.get("gp_name"))}</span>
            <i><b style="width:{_bar_width(row.get("commitment_aum_proxy_trn_krw"), max_commitment)}"></b></i>
            <strong>{_e(_format_trn_krw_as_100mn(row.get("commitment_aum_proxy_trn_krw")))}</strong>
          </div>"""
        for row in rows
    )
    return f"""      <div class="market-chart market-rank-chart" aria-label="상위 GP 약정액">
{bars}
      </div>"""


def _render_market_page(report_date: str, context: dict[str, object]) -> str:
    latest = context.get("latest") if isinstance(context.get("latest"), dict) else {}
    prior_year = context.get("prior_year") if isinstance(context.get("prior_year"), dict) else {}
    periods = list(context.get("periods") or [])
    top_gps = list(context.get("top_gps") or [])
    new_by_year = list(context.get("new_by_year") or [])
    new_by_quarter = list(context.get("new_by_quarter") or [])
    disappeared = list(context.get("disappeared") or [])
    sources = list(context.get("sources") or [])
    latest_period = _clean(latest.get("period_label")) or "-"
    latest_date = _format_date_dot(latest.get("as_of_date")) or _e(report_date)
    period_rows = list(reversed(periods[-10:]))
    trend_chart_html = _render_market_trend_chart(periods)
    top_gp_chart_html = _render_market_top_gp_bars(top_gps)
    top10_share = _format_pct(context.get("top10_share"))
    top20_share = _format_pct(context.get("top20_share"))

    kpis = [
        ("펀드 수", _format_int(latest.get("fund_count")), _format_delta(latest.get("fund_count"), prior_year.get("fund_count"), "개")),
        ("운용 GP", _format_int(latest.get("primary_gp_count")), _format_delta(latest.get("primary_gp_count"), prior_year.get("primary_gp_count"), "개")),
        ("출자약정액", _format_trn_krw_as_100mn(_as_float(latest.get("commitment_amount_krw_mn")) / 1000000), _format_delta_trn(latest.get("commitment_amount_krw_mn"), prior_year.get("commitment_amount_krw_mn"))),
        ("상위 10개 비중", top10_share, f"상위 20개 {top20_share}" if top20_share != "-" else ""),
    ]
    kpi_html = "\n".join(
        f"""        <div>
          <span>{_e(label)}</span>
          <strong>{_e(value)}</strong>
          {f'<em>{_e(delta)}</em>' if delta else ''}
        </div>"""
        for label, value, delta in kpis
    )
    period_html = "\n".join(
        f"""          <div class="market-row market-period-row">
            <span>{_e(_format_period_label(row.get("period_label")))}</span>
            <span>{_e(_format_int(row.get("fund_count")))}</span>
            <span>{_e(_format_int(row.get("primary_gp_count")))}</span>
            <span>{_e(_format_trn_krw_as_100mn(_as_float(row.get("commitment_amount_krw_mn")) / 1000000))}</span>
          </div>"""
        for row in period_rows
    ) or _empty_table_row("표시할 시장 추이가 없습니다.")
    top_gp_html = "\n".join(
        f"""          <div class="market-row market-gp-row">
            <span>{_e(row.get("rank"))}</span>
            <strong>{_e(row.get("gp_name"))}</strong>
            <span>{_e(_format_trn_krw_as_100mn(row.get("commitment_aum_proxy_trn_krw")))}</span>
            <span>{_e(_format_int(row.get("active_fund_count")))}</span>
          </div>"""
        for row in top_gps[:10]
    ) or _empty_table_row("표시할 GP 순위가 없습니다.")
    new_year_html = "\n".join(
        f"""          <div class="market-row market-new-row">
            <span>{_e(row.get("year"))}</span>
            <span>{_e(_format_int(row.get("new_fund_count")))}</span>
            <span>{_e(_format_trn_krw_as_100mn(row.get("first_seen_commitment_trn_krw")))}</span>
          </div>"""
        for row in new_by_year
    ) or _empty_table_row("표시할 신규 결성 이력이 없습니다.")
    new_quarter_html = "\n".join(
        f"""          <div class="market-row market-new-row">
            <span>{_e(_format_period_label(row.get("established_quarter")))}</span>
            <span>{_e(_format_int(row.get("new_fund_count")))}</span>
            <span>{_e(_format_trn_krw_as_100mn(row.get("first_seen_commitment_trn_krw")))}</span>
          </div>"""
        for row in new_by_quarter
    ) or _empty_table_row("표시할 분기별 결성 이력이 없습니다.")
    disappeared_html = "\n".join(
        f"""          <div class="market-row market-new-row">
            <span>{_e(_format_period_label(row.get("absent_period")))}</span>
            <span>{_e(_format_int(row.get("fund_count")))}</span>
            <span>{_e(_format_trn_krw_as_100mn(row.get("commitment_trn_krw")))}</span>
          </div>"""
        for row in disappeared
    ) or _empty_table_row("표시할 이탈 추정 이력이 없습니다.")
    source_html = "\n".join(
        f"""          <li>
            <a href="{_e(row.get("source_url"))}" target="_blank" rel="noreferrer">{_e(_format_period_label(row.get("period_label")))}</a>
            <span>{_e(_format_date_dot(row.get("as_of_date")))}</span>
          </li>"""
        for row in sources
    ) or "          <li><span>기준 자료 없음</span></li>"
    metric_note_html = f"""      <p class="market-metric-note">
        운용 GP 수는 펀드별 대표 운용사 집계입니다.
      </p>"""

    return f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>PEF 시장 - GP</title>
{_app_head_meta()}
  {_base_styles()}
</head>
<body>
  <main class="gp-shell">
    {_render_service_header("market")}
    <header class="gp-hero market-hero">
      <div class="gp-hero-copy">
        <h1>시장 개요</h1>
        <p>금감원 PEF 운용현황 {_e(_format_period_label(latest_period))} 기준</p>
      </div>
    </header>

    <section class="market-section market-overview-section" aria-label="시장 개요">
      <div class="market-kpis">
{kpi_html}
      </div>
{metric_note_html}
    </section>

    <section class="market-section" aria-label="분기별 시장 추이">
      <div class="market-section-head">
        <h2>분기별 시장 추이</h2>
      </div>
{trend_chart_html}
      <div class="market-table">
        <div class="market-head market-period-row"><span>기준</span><span>펀드</span><span>GP</span><span>약정액</span></div>
{period_html}
      </div>
    </section>

    <section class="market-section" aria-label="상위 GP">
      <div class="market-section-head">
        <h2>상위 GP</h2>
      </div>
{top_gp_chart_html}
      <div class="market-table">
        <div class="market-head market-gp-row"><span>순위</span><span>운용사</span><span>약정액</span><span>펀드</span></div>
{top_gp_html}
      </div>
    </section>

    <section class="market-section" aria-label="연도별 신규 펀드">
        <div class="market-section-head">
          <h2>연도별 신규 펀드</h2>
        </div>
        <div class="market-table">
          <div class="market-head market-new-row"><span>연도</span><span>펀드</span><span>약정액</span></div>
{new_year_html}
        </div>
    </section>
    <section class="market-section" aria-label="분기별 신규 펀드">
        <div class="market-section-head">
          <h2>분기별 신규 펀드</h2>
        </div>
        <div class="market-table">
          <div class="market-head market-new-row"><span>분기</span><span>펀드</span><span>약정액</span></div>
{new_quarter_html}
        </div>
    </section>

    <section class="market-section" aria-label="펀드 이탈 추정">
      <div class="market-section-head">
        <h2>다음 분기 미등장 펀드</h2>
        <p>분기 자료 비교 기준이며 청산 확정을 의미하지 않습니다.</p>
      </div>
      <div class="market-table">
        <div class="market-head market-new-row"><span>미등장 분기</span><span>펀드</span><span>약정액</span></div>
{disappeared_html}
      </div>
    </section>

    <section class="market-section market-source-note" aria-label="기준 자료">
      <strong>기준 자료</strong>
      <ul>
{source_html}
      </ul>
    </section>
  </main>
  {_render_bottom_nav()}
  {_service_header_script(redirect_search=True)}
</body>
</html>
"""


def _render_directory_page(report_date: str, gps: list[dict[str, object]]) -> str:
    cards = "\n".join(_render_gp_card(gp, bool(gp.get("profile_page"))) for gp in gps)
    latest_date = _latest_gp_as_of_date(gps) or report_date
    period_options = _gp_period_options(gps)
    period_options_html = "\n".join(
        f'            <option value="{_e(period)}"{ " selected" if index == 0 else ""} title="{_e(_format_date_dot(as_of))}">{_e(_format_period_label(period))}</option>'
        for index, (period, as_of) in enumerate(period_options)
    ) or f'            <option value="{_e(_clean(gps[0].get("latest_period_label")) if gps else "")}" selected>{_e(_format_date_dot(latest_date) or latest_date)}</option>'

    latest_label = _format_period_label(period_options[0][0]) if period_options else (_format_date_dot(latest_date) or latest_date)
    as_of_label = f"금감원 PEF 운용현황 {latest_label} 기준"
    controls = _render_directory_controls(period_options_html, f"{len(gps):,}개 표시", as_of_label)
    return f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>PEF 운용사 목록 - GP</title>
{_app_head_meta()}
  {_base_styles()}
</head>
<body>
  <main class="gp-shell">
    {_render_service_header("gp")}
{controls}

    <section class="gp-directory-table" aria-label="GP 목록">
      <div class="gp-directory-head" aria-hidden="true">
        <span></span>
        <span>운용사명</span>
        <span>약정액</span>
        <span>펀드수</span>
      </div>
      <div class="gp-directory" id="gpDirectory">
{cards}
      </div>
    </section>
    <div class="gp-pagination" id="gpPagination" aria-label="GP 목록 페이지 이동">
      <button type="button" id="gpPrevPage">이전</button>
      <span id="gpPageState">1 / 1</span>
      <button type="button" id="gpNextPage">다음</button>
    </div>
  </main>
  {_render_bottom_nav()}
  {_directory_script()}
  {_service_header_script()}
</body>
</html>
"""


def _unique_profile_pages(gps: list[dict[str, object]]) -> dict[str, str]:
    """Standard GP name -> profile page, only for names owned by one profile."""
    pages: dict[str, set[str]] = defaultdict(set)
    for gp in gps:
        name = _clean(gp.get("standard_gp_name"))
        if name:
            pages[name].add(_clean(gp.get("profile_page")))
    return {name: next(iter(found)) for name, found in pages.items() if len(found) == 1 and next(iter(found))}


def _render_fund_directory_page(report_date: str, funds: list[dict[str, object]]) -> str:
    latest_period = max((str(f["period"]) for f in funds if f["active"]), default="")
    return f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>PEF 펀드 목록 - GP</title>
{_app_head_meta()}
  {_base_styles()}
  <style>{fund_directory.FUND_CSS}</style>
</head>
<body>
  <main class="gp-shell">
    {_render_service_header("fund")}
{fund_directory.render_fund_directory_body(funds, latest_period)}
  </main>
  {_render_bottom_nav()}
  {fund_directory.fund_directory_script()}
  {_service_header_script(redirect_search=True)}
</body>
</html>
"""


def _render_gp_card(gp: dict[str, object], has_profile_page: bool) -> str:
    gp_id = str(gp["source_gp_id"])
    name = _gp_name(gp)
    avatar_label = _avatar_label(name)
    active_funds = _format_int(gp.get("latest_primary_active_fund_count"))
    aum = _format_krw_100mn(gp.get("latest_primary_aum_proxy_krw_100mn"))
    representative = _people_list(gp.get("representative_name"))
    homepage = _safe_url(gp.get("homepage_url"))
    avatar_markup = _avatar_markup(homepage, avatar_label, name, name)
    profile_url = _gp_page_name(gp_id) if has_profile_page else ""
    title = (
        f'<a href="{_e(profile_url)}">{_e(name)}</a>'
        if profile_url
        else _e(name)
    )
    search_blob = " ".join(
        [
            name,
            _clean(gp.get("standard_gp_name")),
            _clean(gp.get("house_name")),
            _clean(gp.get("legal_entity_name_ko")),
            representative,
            _clean(gp.get("alias_names")),
            " ".join(_clean(item.get("lp_name")) for item in gp.get("lp_signals", [])[:3]),
            " ".join(_clean(item.get("fund_name")) for item in gp.get("funds", [])[:5]),
        ]
    )
    rank_sort = _sort_number(gp.get("latest_primary_rank"), default=999999)
    aum_sort = _sort_number(gp.get("latest_primary_aum_proxy_krw_100mn"), default=0)
    active_sort = _sort_number(gp.get("latest_primary_active_fund_count"), default=0)
    cumulative_aum = _format_krw_100mn(gp.get("cumulative_primary_commitment_proxy_krw_100mn"))
    cumulative_funds = _format_int(gp.get("cumulative_primary_fund_count"))
    cumulative_aum_sort = _sort_number(gp.get("cumulative_primary_commitment_proxy_krw_100mn"), default=0)
    cumulative_fund_sort = _sort_number(gp.get("cumulative_primary_fund_count"), default=0)
    period_metrics = gp.get("period_metrics") if isinstance(gp.get("period_metrics"), dict) else {}
    period_metrics_json = html.escape(
        json.dumps(period_metrics, ensure_ascii=False, separators=(",", ":")),
        quote=True,
    )

    return f"""      <article class="gp-card"
        data-url="{_e(profile_url)}"
        data-profile="{'detail' if profile_url else 'fss-name-only'}"
        data-search="{_e(search_blob)}"
        data-active="{1 if _as_bool(gp.get("active_in_latest_period")) else 0}"
        data-rank="{rank_sort}"
        data-aum="{aum_sort}"
        data-funds="{active_sort}"
        data-cumulative-aum="{cumulative_aum_sort}"
        data-cumulative-funds="{cumulative_fund_sort}"
        data-cumulative-aum-label="{_e(cumulative_aum)}"
        data-cumulative-funds-label="{_e(cumulative_funds)}"
        data-period-metrics="{period_metrics_json}"
        data-name="{_e(name)}">
        {avatar_markup}
        <div class="gp-card-main">
          <div class="gp-card-title">
            <h2>{title}</h2>
          </div>
        </div>
        <dl class="gp-metrics">
          <div><dt>약정액</dt><dd data-gp-aum>{_e(aum)}</dd></div>
          <div><dt>펀드수</dt><dd data-gp-funds>{_e(active_funds)}</dd></div>
        </dl>
      </article>"""


def _render_gp_detail_page(report_date: str, gp: dict[str, object], ranked_gps: list[dict[str, object]]) -> str:
    del ranked_gps
    return _render_gp_profile_page(report_date, gp)


def _render_gp_profile_page(report_date: str, gp: dict[str, object]) -> str:
    """Render the shared public profile layout for every source-backed GP."""
    name = _gp_name(gp)
    homepage = _safe_url(gp.get("homepage_url"))
    avatar_markup = _avatar_markup(homepage, _avatar_label(name), name, name, extra_class="gp-detail-logo")
    funds = list(gp.get("funds", []))
    people = list(gp.get("people", []))
    active_fund_count = sum(1 for fund in funds if _as_bool(fund.get("active_in_latest_period")))
    historical_fund_count = len(funds) - active_fund_count
    reporting_period = _clean(gp.get("latest_period_label") or gp.get("last_seen_period") or report_date)
    period_label = _format_period_label(reporting_period)
    company_rows = _render_profile_preview_company_rows(gp, homepage)
    people_section = _render_profile_preview_people_section(people)
    fund_rows = _render_profile_preview_fund_rows(funds)
    activity_section = _render_profile_preview_activity_section(gp)
    deal_section = deal_events.render_deal_section(
        list(gp.get("deal_events", [])), dict(gp.get("deal_fund_names") or {})
    )
    description = _profile_summary(gp)
    description_html = f'<p class="gp-profile-preview-description">{_e(description)}</p>' if description else ""
    source_note = f"금감원 PEF 운용현황 {period_label} 기준"

    return f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>{_e(name)} - PEF 운용사</title>
{_app_head_meta()}
  {_reporting_period_meta(reporting_period)}
  {_base_styles()}
</head>
<body>
  <main class="gp-shell gp-profile-preview">
    {_render_service_header("gp")}
    <nav class="gp-profile-preview-back" aria-label="경로">
      <a href="gps.html">운용사 목록</a>
    </nav>

    <header class="gp-profile-preview-hero">
      {avatar_markup}
      <div>
        <h1 class="kpef-detail-title gp-profile-title">{_e(name)}</h1>
        <p class="kpef-detail-sub">{_e(source_note)}</p>
        {description_html}
      </div>
    </header>

    <dl class="kpef-figures gp-profile-preview-figures" aria-label="핵심 수치">
      <div class="kpef-figure"><dt>약정액</dt><dd>{_e(_format_krw_100mn(gp.get("latest_primary_aum_proxy_krw_100mn")))}</dd></div>
      <div class="kpef-figure"><dt>약정액 순위</dt><dd>{_e(_format_rank(gp.get("latest_primary_rank")))}</dd></div>
      <div class="kpef-figure"><dt>누적 약정액</dt><dd>{_e(_format_krw_100mn(gp.get("cumulative_primary_commitment_proxy_krw_100mn")))}</dd></div>
      <div class="kpef-figure"><dt>확인 펀드</dt><dd>{len(funds):,}개</dd></div>
    </dl>

    <section class="gp-profile-preview-section" aria-labelledby="gpCompanyInfo">
      <div class="gp-profile-preview-section-head">
        <h2 id="gpCompanyInfo">회사 정보</h2>
      </div>
      <dl class="gp-profile-preview-info-list">
{company_rows}
      </dl>
    </section>

{people_section}

    <section class="gp-profile-preview-section gp-profile-preview-funds" aria-labelledby="gpFundHistory">
      <div class="gp-profile-preview-section-head gp-profile-preview-fund-head">
        <div>
          <h2 id="gpFundHistory">금감원 확인 펀드</h2>
          <p>공동 운용 펀드는 각 GP에 함께 표시합니다.</p>
        </div>
        <strong>{len(funds):,}개</strong>
      </div>
      <div class="kpef-chips gp-profile-preview-filter" role="group" aria-label="펀드 상태">
        <button class="kpef-chip active" type="button" data-fund-filter="all" aria-pressed="true">전체 {len(funds):,}</button>
        <button class="kpef-chip" type="button" data-fund-filter="active" aria-pressed="false">운용중 {active_fund_count:,}</button>
        <button class="kpef-chip" type="button" data-fund-filter="historical" aria-pressed="false">최근 공시에 없음 {historical_fund_count:,}</button>
      </div>
      <div class="gp-profile-preview-fund-list">
{fund_rows}
      </div>
      <p class="gp-profile-preview-empty" id="gpFundEmpty" hidden>해당 상태의 펀드가 없습니다.</p>
    </section>

{deal_section}

{activity_section}

  </main>
  {_render_bottom_nav()}
  {_service_header_script(redirect_search=True)}
  {_profile_preview_script()}
</body>
</html>
"""


def _render_profile_preview_company_rows(gp: dict[str, object], homepage: str) -> str:
    homepage_link = (
        f'<a href="{_e(homepage)}" target="_blank" rel="noreferrer">{_e(_homepage_label(homepage))}</a>'
        if homepage
        else ""
    )
    facts = [
        ("법인명", _clean(gp.get("legal_entity_name_ko")) or _clean(gp.get("legal_entity_name_en"))),
        ("대표", _people_list(gp.get("representative_name"))),
        ("설립", _format_date_dot(gp.get("firm_founded_date")) or _clean(gp.get("firm_founded_year")) or _format_date_dot(gp.get("established_date"))),
        ("다른 표기", _clean(gp.get("alias_names")) or _clean(gp.get("raw_name_variants"))),
        ("홈페이지", homepage_link, True),
    ]
    rows = []
    for label, value, *raw_value in facts:
        if not _clean(value):
            continue
        raw = bool(raw_value and raw_value[0])
        body = str(value) if raw else _e(str(value))
        rows.append(
            f"""        <div class="gp-profile-preview-info-row">
          <dt>{_e(label)}</dt>
          <dd>{body}</dd>
        </div>"""
        )
    return "\n".join(rows) or "        <div class=\"gp-profile-preview-info-row\"><dt>회사 정보</dt><dd>-</dd></div>"


def _render_profile_preview_activity_section(gp: dict[str, object]) -> str:
    """Keep LP links and news in the same quiet row pattern as profile facts."""
    rows: list[str] = []
    for signal in list(gp.get("lp_signals", []))[:PROFILE_ACTIVITY_ROW_LIMIT]:
        title = _clean(signal.get("title")) or "LP 출자 이력"
        url = _safe_url(signal.get("notice_url"))
        rows.append(
            _render_profile_preview_activity_row(
                "출자 연결",
                title,
                url,
                _join_values(
                    [
                        _clean(signal.get("lp_name")) or _clean(signal.get("lp_code")),
                        _lp_event_label(signal.get("event_type")),
                        _format_date_dot(signal.get("event_date") or signal.get("announced_date")),
                    ]
                ),
                "".join(_render_lp_formation(item) for item in signal.get("formations") or []),
            )
        )

    deal_items = list(gp.get("deal_news", []))[:PROFILE_ACTIVITY_ROW_LIMIT]
    deal_urls = {_safe_url(item.get("source_url")) for item in deal_items if _safe_url(item.get("source_url"))}
    for item in deal_items:
        rows.append(
            _render_profile_preview_activity_row(
                "관련 딜",
                _clean(item.get("title")) or "관련 기사",
                _safe_url(item.get("source_url")),
                _join_values([_clean(item.get("publisher")), _format_date_dot(item.get("published_at") or item.get("discovered_at"))]),
            )
        )
    news_row_count = len(deal_items)
    for item in list(gp.get("news", [])):
        if news_row_count >= PROFILE_ACTIVITY_ROW_LIMIT:
            break
        url = _safe_url(item.get("source_url"))
        if url and url in deal_urls:
            continue
        rows.append(
            _render_profile_preview_activity_row(
                "관련 기사",
                _clean(item.get("title")) or "관련 기사",
                url,
                _join_values([_clean(item.get("publisher")), _format_date_dot(item.get("published_at") or item.get("discovered_at"))]),
            )
        )
        news_row_count += 1

    if not rows:
        return ""
    return f"""    <section class=\"gp-profile-preview-section gp-profile-preview-activity\" aria-labelledby=\"gpActivity\">
      <div class=\"gp-profile-preview-section-head\">
        <h2 id=\"gpActivity\">관련 정보</h2>
      </div>
      <div class=\"gp-profile-preview-activity-list\">
{chr(10).join(rows)}
      </div>
    </section>"""


def _render_profile_preview_activity_row(kind: str, title: str, url: str, meta: str, extra_html: str = "") -> str:
    linked_title = f'<a href="{_e(url)}" target="_blank" rel="noreferrer">{_e(title)}</a>' if url else _e(title)
    activity = "news" if kind in {"관련 딜", "관련 기사"} else "lp"
    return f"""        <article class=\"gp-profile-preview-activity-row\" data-profile-activity=\"{activity}\">
          <span>{_e(kind)}</span>
          <div>
            <h3>{linked_title}</h3>
            {f'<p>{_e(meta)}</p>' if meta else ''}{extra_html}
          </div>
        </article>"""


def _render_profile_preview_fund_rows(fund_rows: list[dict[str, object]]) -> str:
    if not fund_rows:
        return '<p class="gp-empty-note">금감원 공개 자료에서 연결된 펀드가 확인되지 않았습니다.</p>'
    rows = []
    for fund in fund_rows:
        name = _clean(fund.get("fund_name")) or "펀드"
        url = _safe_url(fund.get("latest_source_url"))
        title = f'<a href="{_e(url)}" target="_blank" rel="noreferrer">{_e(name)}</a>' if url else _e(name)
        active = _as_bool(fund.get("active_in_latest_period"))
        state = "active" if active else "historical"
        # The last disclosed commitment, as on funds.html; a one-quarter peak is not the fund size.
        amount = _format_trn_krw_as_100mn(
            fund.get("latest_commitment_trn_krw") or fund.get("max_commitment_trn_krw")
        )
        established = _format_date_dot(fund.get("established_date"))
        last_seen = _format_period_label(fund.get("last_seen_period"))
        meta = _join_values(
            [
                f"설정 {established}" if established else "설정일 미확인",
                # Active funds are in the latest filing named in the header; only older ones need a date.
                f"마지막 공시 {last_seen}" if last_seen and not active else ("최근 공시에 없음" if not active else ""),
            ]
        )
        rows.append(
            f"""        <article class="gp-profile-preview-fund-row" data-fund-state="{state}">
          <div class="gp-profile-preview-fund-copy">
            <h3>{title}</h3>
            <p>{_e(meta or "금감원 공개 운용 현황 기준")}</p>
          </div>
          <div class="gp-profile-preview-fund-amount">
            <strong>{_e(amount)}</strong>
          </div>
        </article>"""
        )
    return "\n".join(rows)


def _render_profile_preview_people_section(people_rows: list[dict[str, object]]) -> str:
    if not people_rows:
        return ""
    source_url = _safe_url(people_rows[0].get("source_url"))
    source_link = (
        f'<a class="gp-profile-preview-people-source" href="{_e(source_url)}" target="_blank" rel="noreferrer">공식 팀 페이지</a>'
        if source_url
        else ""
    )
    rows = []
    for person in people_rows:
        name = _clean(person.get("person_name_ko")) or _clean(person.get("person_name_en")) or "-"
        english_name = _clean(person.get("person_name_en"))
        english_html = (
            f'<span>{_e(english_name)}</span>'
            if english_name and english_name.casefold() != name.casefold()
            else ""
        )
        role = _clean(person.get("role_title"))
        team = _clean(person.get("team"))
        meta = _join_values([role, team])
        profile_page = _clean(person.get("profile_page"))
        identity = f"""<div>
              <h3>{_e(name)}{english_html}</h3>
              <p>{_e(meta or "PEF 운용사")}</p>
            </div>"""
        row_body = (
            f'<a class="gp-profile-preview-person-link" href="{_e(profile_page)}">{identity}<span aria-hidden="true"></span></a>'
            if profile_page
            else f"<div>{identity}</div>"
        )
        rows.append(
            f"""        <article class="gp-profile-preview-person-row">
          {row_body}
        </article>"""
        )
    return f"""    <section class="gp-profile-preview-section gp-profile-preview-people" aria-labelledby="gpPeople">
      <div class="gp-profile-preview-section-head gp-profile-preview-people-head">
        <h2 id="gpPeople">주요 인물</h2>
        {source_link}
      </div>
      <div class="gp-profile-preview-people-list">
{chr(10).join(rows)}
      </div>
    </section>"""


def _render_gp_people_rows(people_rows: list[dict[str, object]]) -> str:
    if not people_rows:
        return '<p class="gp-empty-note">공식 공개 자료에서 확인된 현재 인물이 없습니다.</p>'
    rows = []
    for person in people_rows:
        name = _clean(person.get("person_name_ko")) or _clean(person.get("person_name_en")) or "-"
        english_name = _clean(person.get("person_name_en"))
        english_html = (
            f'<span>{_e(english_name)}</span>'
            if english_name and english_name.casefold() != name.casefold()
            else ""
        )
        meta = _join_values([person.get("role_title"), person.get("team")])
        identity = f"""<div>
              <h3>{_e(name)}{english_html}</h3>
              <p>{_e(meta)}</p>
            </div>"""
        profile_page = _clean(person.get("profile_page"))
        row_body = (
            f'<a class="gp-person-row-link" href="{_e(profile_page)}">{identity}<span aria-hidden="true"></span></a>'
            if profile_page
            else identity
        )
        rows.append(f"""          <article class="gp-person-row">
            {row_body}
          </article>""")
    return '<div class="gp-person-list">\n' + "\n".join(rows) + "\n        </div>"


def _render_person_profile_page(report_date: str, person: dict[str, object]) -> str:
    name = _clean(person.get("person_name_ko")) or _clean(person.get("person_name_en")) or "인물"
    english_name = _clean(person.get("person_name_en"))
    english_html = (
        f'<p class="person-profile-english">{_e(english_name)}</p>'
        if english_name and english_name.casefold() != name.casefold()
        else ""
    )
    gp_name = _clean(person.get("gp_name")) or "GP"
    gp_profile_page = _clean(person.get("gp_profile_page"))
    gp_link = (
        f'<a href="{_e(gp_profile_page)}">{_e(gp_name)}</a>'
        if gp_profile_page
        else f'<a href="gps.html">{_e(gp_name)}</a>'
    )
    role_title = _clean(person.get("role_title"))
    team = _clean(person.get("team"))
    reporting_period = _clean(person.get("reporting_period")) or report_date
    current_rows = _render_person_current_rows(gp_link, role_title, team)
    career_section = _render_person_career_section(list(person.get("roles", [])))
    education_section = _render_person_education_section(list(person.get("education", [])))
    source_section = _render_person_source_section(list(person.get("sources", [])))

    return f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>{_e(name)} - PEF 운용 인물</title>
{_app_head_meta()}
  {_reporting_period_meta(reporting_period)}
  {_base_styles()}
</head>
<body>
  <main class="gp-shell person-profile">
    {_render_service_header("gp")}
    <nav class="person-profile-back" aria-label="경로">
      {gp_link}
      <span>{_e(name)}</span>
    </nav>

    <header class="person-profile-hero">
      <span class="person-profile-avatar" aria-hidden="true">{_e(_avatar_label(name, fallback="PE"))}</span>
      <div>
        <span class="person-profile-kicker">PEF 운용 인물</span>
        <h1>{_e(name)}</h1>
        {english_html}
        <p>{_e(_join_values([role_title, gp_name, team]))}</p>
      </div>
    </header>

    <section class="person-profile-section" aria-labelledby="personCurrentRole">
      <div class="person-profile-section-head">
        <h2 id="personCurrentRole">현재 역할</h2>
      </div>
      <dl class="person-profile-info-list">
{current_rows}
      </dl>
    </section>

{career_section}
{education_section}
{source_section}

    <footer class="person-profile-source-note">
      <p>공식 공개 자료 기준</p>
    </footer>
  </main>
  {_render_bottom_nav()}
  {_service_header_script(redirect_search=True)}
</body>
</html>
"""


def _render_person_current_rows(gp_link: str, role_title: str, team: str) -> str:
    facts = [("소속", gp_link, True), ("직함", role_title), ("조직", team)]
    rows = []
    for label, value, *raw_value in facts:
        if not _clean(value):
            continue
        raw = bool(raw_value and raw_value[0])
        body = str(value) if raw else _e(value)
        rows.append(
            f"""        <div class="person-profile-info-row">
          <dt>{_e(label)}</dt>
          <dd>{body}</dd>
        </div>"""
        )
    return "\n".join(rows)


def _render_person_career_section(role_rows: list[dict[str, object]]) -> str:
    seen: set[tuple[str, str, str]] = set()
    rows = []
    for role in role_rows:
        if _as_bool(role.get("is_current")):
            continue
        org_name = _clean(role.get("org_name"))
        role_title = _clean(role.get("title"))
        team = _clean(role.get("team"))
        key = (org_name, role_title, team)
        if not org_name or key in seen:
            continue
        seen.add(key)
        period = _format_person_role_period(role.get("role_start_date"), role.get("role_end_date"))
        meta = _join_values([role_title, team])
        rows.append(
            f"""        <article class="person-profile-row">
          <div>
            <h3>{_e(org_name)}</h3>
            <p>{_e(meta)}</p>
          </div>
          <span>{_e(period)}</span>
        </article>"""
        )
    if not rows:
        return ""
    return f"""    <section class="person-profile-section" aria-labelledby="personCareer">
      <div class="person-profile-section-head">
        <h2 id="personCareer">경력</h2>
      </div>
      <div class="person-profile-list">
{chr(10).join(rows)}
      </div>
    </section>"""


def _render_person_education_section(education_rows: list[dict[str, object]]) -> str:
    seen: set[tuple[str, str, str]] = set()
    rows = []
    for education in education_rows:
        school = _clean(education.get("school_name")) or _clean(education.get("school_name_en"))
        degree = _clean(education.get("degree"))
        major = _clean(education.get("major"))
        key = (school, degree, major)
        if not school or key in seen:
            continue
        seen.add(key)
        years = _format_person_education_years(education.get("start_year"), education.get("graduation_year"))
        rows.append(
            f"""        <article class="person-profile-row">
          <div>
            <h3>{_e(school)}</h3>
            <p>{_e(_join_values([degree, major]))}</p>
          </div>
          <span>{_e(years)}</span>
        </article>"""
        )
    if not rows:
        return ""
    return f"""    <section class="person-profile-section" aria-labelledby="personEducation">
      <div class="person-profile-section-head">
        <h2 id="personEducation">학력</h2>
      </div>
      <div class="person-profile-list">
{chr(10).join(rows)}
      </div>
    </section>"""


def _render_person_source_section(source_rows: list[dict[str, object]]) -> str:
    rows = []
    for source in source_rows:
        source_url = _safe_url(source.get("source_url"))
        if not source_url:
            continue
        title = _clean(source.get("source_title")) or "공식 인물 소개"
        rows.append(
            f"""        <a class="person-profile-source-row" href="{_e(source_url)}" target="_blank" rel="noreferrer">
          <span>{_e(title)}</span><i aria-hidden="true"></i>
        </a>"""
        )
    if not rows:
        return ""
    return f"""    <section class="person-profile-section person-profile-sources" aria-labelledby="personSources">
      <div class="person-profile-section-head">
        <h2 id="personSources">공식 출처</h2>
      </div>
      <div class="person-profile-source-list">
{chr(10).join(rows)}
      </div>
    </section>"""


def _format_person_role_period(start_date: object, end_date: object) -> str:
    start = _format_date_dot(start_date)
    end = _format_date_dot(end_date)
    if start and end:
        return f"{start} - {end}"
    return start or end


def _format_person_education_years(start_year: object, graduation_year: object) -> str:
    start = _clean(start_year)
    graduation = _clean(graduation_year)
    if start and graduation:
        return f"{start} - {graduation}"
    return start or graduation


def _profile_preview_script() -> str:
    return """  <script>
    (() => {
      const buttons = Array.from(document.querySelectorAll("[data-fund-filter]"));
      const rows = Array.from(document.querySelectorAll("[data-fund-state]"));
      const empty = document.getElementById("gpFundEmpty");
      const apply = (filter) => {
        let visible = 0;
        rows.forEach((row) => {
          const show = filter === "all" || row.dataset.fundState === filter;
          row.hidden = !show;
          if (show) visible += 1;
        });
        buttons.forEach((button) => {
          const active = button.dataset.fundFilter === filter;
          button.classList.toggle("active", active);
          button.setAttribute("aria-pressed", String(active));
        });
        if (empty) empty.hidden = visible > 0;
      };
      buttons.forEach((button) => button.addEventListener("click", () => apply(button.dataset.fundFilter || "all")));
    })();
  </script>"""


def _render_profile_facts(gp: dict[str, object], homepage_link: str) -> str:
    facts = [
        ("운용사명", _gp_name(gp)),
        ("법인명", _clean(gp.get("legal_entity_name_ko")) or _clean(gp.get("legal_entity_name_en"))),
        ("대표", _people_list(gp.get("representative_name"))),
        ("홈페이지", homepage_link, True),
        ("설립", _format_date_dot(gp.get("firm_founded_date")) or _clean(gp.get("firm_founded_year")) or _format_date_dot(gp.get("established_date"))),
        ("본점/주소", _clean(gp.get("headquarters_address"))),
        ("인허가", _join_values([_public_code_label(gp.get("license_type")), _public_code_label(gp.get("license_status"))])),
        ("최근 기준 기간", _clean(gp.get("latest_period_label")) or _clean(gp.get("house_last_seen_period"))),
    ]
    rows = []
    for item in facts:
        label, value = item[:2]
        raw = bool(item[2]) if len(item) > 2 else False
        if not _clean(value):
            continue
        rows.append(_fact_row(label, value, raw=raw))
    return "\n".join(rows)


def _render_coverage_facts(gp: dict[str, object]) -> str:
    market_share = _format_pct(gp.get("latest_primary_market_share_pct"))
    facts = [
        ("최신 순위", _format_rank(gp.get("latest_primary_rank"))),
        ("누적 순위 (복수 GP 반영)", _format_rank(gp.get("cumulative_primary_rank"))),
        ("약정액 점유율", market_share),
        ("최초 확인 기간", _clean(gp.get("first_seen_period")) or _clean(gp.get("house_first_seen_period"))),
        ("최근 확인 기간", _clean(gp.get("last_seen_period")) or _clean(gp.get("house_last_seen_period"))),
        ("자료 범위", _material_basis_note(gp)),
    ]
    return "\n".join(_fact_row(label, value) for label, value in facts if _clean(value) and _clean(value) != "-")


def _render_signal_bar(gp: dict[str, object]) -> str:
    news_count = int(gp.get("news_count") or 0)
    deal_count = int(gp.get("deal_news_count") or 0)
    lp_count = int(gp.get("lp_signal_count") or 0)
    return f"""    <section class="gp-signal-bar" aria-label="관련 정보 요약">
      <div><span>출자 연결</span><strong>{lp_count:,}</strong><em>공고·선정 이력</em></div>
      <div><span>딜 관련</span><strong>{deal_count:,}</strong><em>딜 관련 기사</em></div>
      <div><span>관련 뉴스</span><strong>{news_count:,}</strong><em>관련 기사</em></div>
    </section>"""


def _render_fund_rows(fund_rows: list[dict[str, object]]) -> str:
    if not fund_rows:
        return '<p class="gp-empty-note">금감원 공개 자료에서 연결된 펀드가 확인되지 않았습니다.</p>'
    rows = []
    for fund in fund_rows:
        name = _clean(fund.get("fund_name")) or "펀드"
        url = _safe_url(fund.get("latest_source_url"))
        title = f'<a href="{_e(url)}" target="_blank" rel="noreferrer">{_e(name)}</a>' if url else _e(name)
        amount = _format_trn_krw_as_100mn(fund.get("latest_commitment_trn_krw") or fund.get("max_commitment_trn_krw"))
        active_label = "운용중" if _as_bool(fund.get("active_in_latest_period")) else "최근 공시에 없음"
        period_label = _clean(fund.get("last_seen_period"))
        meta = _join_values(
            [
                active_label,
                _format_date_dot(fund.get("established_date")) if fund.get("established_date") else "설정일 미확인",
                f"최근 확인 {period_label}" if period_label else "",
            ]
        )
        rows.append(
            f"""          <article class="gp-fund-row">
            <h3>{title}</h3>
            <span><small>최대 총약정액</small>{_e(amount)}</span>
            <p>{_e(meta or "공개 운용 현황 기준")}</p>
          </article>"""
        )
    return '<div class="gp-fund-list">\n' + "\n".join(rows) + "\n        </div>"


def _render_lp_signal_rows(signal_rows: list[dict[str, object]]) -> str:
    if not signal_rows:
        return '<p class="gp-empty-note">이 GP와 직접 연결된 공개 LP 공고·선정 이력이 없습니다.</p>'
    rows = []
    for signal in signal_rows:
        title = _clean(signal.get("title")) or "LP 출자 이력"
        url = _safe_url(signal.get("notice_url"))
        linked_title = f'<a href="{_e(url)}" target="_blank" rel="noreferrer">{_e(title)}</a>' if url else _e(title)
        lp_name = _clean(signal.get("lp_name")) or _clean(signal.get("lp_code")) or "LP"
        date = _format_date_dot(signal.get("event_date") or signal.get("announced_date"))
        amount = _format_krw_100mn(signal.get("allocation_amount_krw_100mn") or signal.get("commitment_amount_krw_100mn"))
        meta = _join_values(
            [
                lp_name,
                _lp_event_label(signal.get("event_type")),
                signal.get("asset_class"),
                signal.get("strategy"),
                amount if amount != "-" else "",
            ]
        )
        meta_line = _join_values([date, meta])
        meta_html = f"<span>{_e(meta_line)}</span>" if meta_line else ""
        rows.append(
            f"""          <article class="gp-lp-row">
            {meta_html}
            <h3>{linked_title}</h3>
          </article>"""
        )
    return '<div class="gp-lp-list">\n' + "\n".join(rows) + "\n        </div>"


LP_FORMATION_SOURCE_LABELS = {
    "government": "정부 발표 원문",
    "lp_official": "기관 공식 원문",
    "gp_official": "운용사 공식 원문",
    "fss_disclosure": "금감원 공시",
}


def _render_lp_formation(item: dict[str, object]) -> str:
    """One line under a selection: the fund it led to, from the official source.

    Not an FSS fund row: such funds often have no FSS record yet."""
    url = _safe_url(item.get("source_url"))
    if not url:
        return ""
    date = _short_date(item.get("as_of")).replace("-", ".")
    amount = item.get("amount_krw")
    amount_text = (
        f"결성 총액 {fund_directory.amount_label(round(int(amount) / 100_000_000, 1))}"
        if isinstance(amount, int) and amount > 0
        else ""
    )
    text = _join_values(["결성 완료 " + date if date else "결성 완료", amount_text])
    fund_name = _clean(item.get("fund_name"))
    if fund_name and item.get("fund_name_is_legal") is False:
        fund_name += " (원문에 법적 펀드명 없음 — 부문 이름)"
    title_attr = f' title="{_e(fund_name)}"' if fund_name else ""
    source_label = LP_FORMATION_SOURCE_LABELS.get(_clean(item.get("source_kind")), "결성 원문")
    return (
        f'\n            <p class="gp-lp-formation"{title_attr}>{_e(text)} · '
        f'<a href="{_e(url)}" target="_blank" rel="noreferrer">{_e(source_label)} ↗</a></p>'
    )


def _brief_issue_link(item: dict[str, object]) -> str:
    """Link a Brief-archive article back to the Brief issue it ran in (E-3)."""
    if _clean(item.get("link_source")) != "gp_public_archive":
        return ""
    day = _clean(item.get("published_at"))[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return ""
    base = (os.environ.get("NEWSLETTER_PUBLIC_URL") or "https://kpef-newsletter.vercel.app").rstrip("/")
    return f' · <a href="{_e(base)}/?date={_e(day)}">브리프 {_e(day[5:].replace("-", "."))}</a>'


def _render_news_timeline(news_rows: list[dict[str, object]], empty_label: str = "최근 공개 뉴스가 없습니다.") -> str:
    if not news_rows:
        return f'<p class="gp-empty-note">{_e(empty_label)}</p>'
    rows = []
    for item in news_rows:
        title = _clean(item.get("title")) or "뉴스"
        url = _safe_url(item.get("source_url"))
        publisher = _clean(item.get("publisher")) or _clean(item.get("source_domain")) or "언론"
        date = _format_date_dot(item.get("published_at") or item.get("discovered_at"))
        excerpt = _clean(item.get("excerpt_text"))
        linked_title = (
            f'<a href="{_e(url)}" target="_blank" rel="noreferrer">{_e(title)}</a>'
            if url
            else _e(title)
        )
        excerpt_html = f"<p>{_e(excerpt[:180])}</p>" if excerpt else ""
        meta = _join_values([publisher, date])
        brief_link = _brief_issue_link(item)
        rows.append(
            f"""          <article class="gp-news-row">
            <span>{_e(meta)}{brief_link}</span>
            <h3>{linked_title}</h3>
            {excerpt_html}
          </article>"""
        )
    return '<div class="gp-news-list">\n' + "\n".join(rows) + "\n        </div>"


def _render_peer_links(current_gp: dict[str, object], ranked_gps: list[dict[str, object]]) -> str:
    current_id = str(current_gp["source_gp_id"])
    peers = [gp for gp in ranked_gps if str(gp["source_gp_id"]) != current_id and gp.get("profile_page")][:6]
    if not peers:
        return '<p class="gp-empty-note">표시할 비교 GP가 없습니다.</p>'
    rows = []
    for gp in peers:
        rows.append(
            f"""          <a class="gp-peer-row" href="{_e(str(gp.get("profile_page")))}">
            <strong>{_e(_gp_name(gp))}</strong>
            <span>{_e(_format_rank(gp.get("latest_primary_rank")))}</span>
            <span>{_e(_format_krw_100mn(gp.get("latest_primary_aum_proxy_krw_100mn")))}</span>
          </a>"""
        )
    return '<div class="gp-peer-list">\n' + "\n".join(rows) + "\n        </div>"


def _render_aliases(value: object) -> str:
    items = [item.strip() for item in re.split(r"[;,|]", _clean(value)) if item.strip()]
    if not items:
        return "<p>함께 쓰이는 별칭이 없습니다.</p>"
    return "<p>" + " ".join(f"<span>{_e(item)}</span>" for item in items[:12]) + "</p>"


def _render_chip(label: str, extra_class: str = "") -> str:
    if not label:
        return ""
    class_attr = f' class="{_e(extra_class)}"' if extra_class else ""
    return f"<span{class_attr}>{_e(label)}</span>"


def _avatar_label(value: object, fallback: str = "GP") -> str:
    """Short label shared with LP tiles: MBK, IMM, 한투, 스틱 ..."""
    return mark_label(_clean(value)) or fallback


# Official icons that are themselves a dark filled square; in a 40px circle they read as a tile.
def _symbol_logo(homepage_url: object, label: object) -> str:
    """Official brand logo URL for the white circle; "" only when there is none.

    Verified official marks always stay; the monogram is the fallback (CEO
    2026-12-18). Marks drawn on their own coloured tile (MBK, IMM, 한앤) sit
    inside the white circle as they are: the circle itself stays white.
    """
    logo_url = _brand_logo_url(homepage_url, label)
    if not logo_url:
        return ""
    key = brand_key_for_domain(preferred_domain(_safe_url(homepage_url), label))
    mark = BRAND_MARKS.get(key, {}) if key else {}
    if mark.get("monogram") == "true":
        return ""
    return logo_url


def _favicon_url(url: object) -> str:
    return brand_logo_url(_safe_url(url))


def _logo_style_attr(url: object) -> str:
    return brand_style_attr(_safe_url(url))


def _brand_logo_url(homepage_url: object, label: object) -> str:
    return brand_logo_url(_safe_url(homepage_url), label)


def _brand_logo_style_attr(homepage_url: object, label: object) -> str:
    """Only the image size from the brand registry: the circle is always white
    (docs/design_system.md), so the registry's disc colour and border are dropped."""
    style = brand_style_string(_safe_url(homepage_url), label)
    keep = [part.strip() for part in style.split(";") if part.strip() and not part.strip().startswith(("--logo-bg", "--logo-border"))]
    return f' style="{_e("; ".join(keep) + ";")}"' if keep else ""


def _avatar_markup(homepage_url: object, label: str, seed: object = "", brand_label: object = "", extra_class: str = "") -> str:
    """One logo slot (the shared kpef-logo part): a white circle with the official
    mark, or the monogram when there is no mark or it fails to load."""
    logo_url = _symbol_logo(homepage_url, brand_label)
    classes = "kpef-logo" + (f" {extra_class}" if extra_class else "")
    mono = f'<span class="kpef-logo-mono">{_e(label)}</span>'
    if logo_url:
        style_attr = _brand_logo_style_attr(homepage_url, brand_label)
        return (
            f'<span class="{classes}" aria-hidden="true"{style_attr}>'
            f'<img src="{logo_url}" alt="" loading="lazy" referrerpolicy="no-referrer" '
            f'onerror="this.parentElement.classList.add(\'mono\'); this.parentElement.removeAttribute(\'style\'); this.remove()">'
            f'{mono}</span>'
        )
    return f'<span class="{classes} mono" aria-hidden="true">{mono}</span>'


def _card_status_label(latest_rank: str, has_profile_page: bool) -> str:
    return ""


def _fact_row(label: str, value: object, raw: bool = False) -> str:
    body = str(value) if raw else _e(str(value))
    return f"""          <div>
            <dt>{_e(label)}</dt>
            <dd>{body}</dd>
          </div>"""


# Some official marks are drawn white for a dark site header and vanish in the
# white circle. When a same-origin mark loads with almost no dark pixels, show
# the monogram instead. Cross-origin marks cannot be read and are left as they are.
_LOGO_CONTRAST_SCRIPT = """  <script>
    (() => {
      const check = (img) => {
        const slot = img.closest(".kpef-logo");
        if (!slot || slot.classList.contains("mono") || !img.naturalWidth) return;
        try {
          const canvas = document.createElement("canvas");
          canvas.width = canvas.height = 32;
          const ctx = canvas.getContext("2d");
          ctx.drawImage(img, 0, 0, 32, 32);
          const data = ctx.getImageData(0, 0, 32, 32).data;
          let seen = 0, dark = 0;
          for (let i = 0; i < data.length; i += 4) {
            if (data[i + 3] < 40) continue;
            seen += 1;
            if (0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2] < 215) dark += 1;
          }
          if (seen && dark / seen < 0.01) {
            slot.classList.add("mono");
            slot.removeAttribute("style");
          }
        } catch (error) { /* cross-origin mark: keep it */ }
      };
      document.addEventListener("load", (event) => {
        if (event.target instanceof HTMLImageElement) check(event.target);
      }, true);
      document.addEventListener("DOMContentLoaded", () => {
        Array.from(document.images).forEach((img) => { if (img.complete) check(img); });
      });
    })();
  </script>"""


def _render_service_header(active_tab: str = "gp") -> str:
    market_active = " active" if active_tab == "market" else ""
    market_current = ' aria-current="page"' if active_tab == "market" else ""
    gp_active = " active" if active_tab == "gp" else ""
    gp_current = ' aria-current="page"' if active_tab == "gp" else ""
    fund_tab = ""
    if fund_directory.fund_directory_enabled():
        fund_active = " active" if active_tab == "fund" else ""
        fund_current = ' aria-current="page"' if active_tab == "fund" else ""
        fund_tab = (f'\n        <a class="brief-section-tab{fund_active}" href="{fund_directory.FUND_PAGE}"'
                    f'{fund_current}>펀드</a>')
    return f"""    <header class="app-header gp-app-header">
      <div class="service-bar">
        <strong class="service-title gp-hide-when-search">GP</strong>
        <section class="search-area" id="searchArea" aria-label="GP 검색">
          <label class="search-box">
            <span aria-hidden="true"></span>
            <input id="gpSearch" type="search" placeholder="운용사명, 대표, 별칭, 펀드명 검색" autocomplete="off">
          </label>
          <button class="search-close" id="searchClose" type="button" aria-label="검색 닫기"></button>
        </section>
        <div class="service-actions gp-hide-when-search" aria-label="GP 도구">
          <button class="header-icon search-toggle" id="searchToggle" type="button" aria-label="검색 열기" aria-expanded="false"></button>
        </div>
      </div>
      <nav class="brief-section-tabs gp-section-tabs" aria-label="GP 메뉴">
        <a class="brief-section-tab{market_active}" href="market.html"{market_current}>시장</a>
        <a class="brief-section-tab{gp_active}" href="gps.html"{gp_current}>운용사</a>{fund_tab}
      </nav>
    </header>
{_LOGO_CONTRAST_SCRIPT}"""


def _render_bottom_nav() -> str:
    return """  <nav class="bottom-nav newsletter-only" aria-label="하단 메뉴">
    <a href="index.html">
      <span aria-hidden="true" class="nav-dot nav-icon-brief"></span>
      <strong>브리프</strong>
    </a>
    <a href="lp-notices.html">
      <span aria-hidden="true" class="nav-dot nav-icon-lp"></span>
      <strong>LP</strong>
    </a>
    <a class="active" href="gps.html">
      <span aria-hidden="true" class="nav-dot nav-icon-gp"></span>
      <strong>GP</strong>
    </a>
  </nav>"""


def _service_header_script(redirect_search: bool = False) -> str:
    redirect = "true" if redirect_search else "false"
    return f"""  <script>
    (() => {{
      const serviceBar = document.querySelector(".service-bar");
      const searchArea = document.getElementById("searchArea");
      const searchInput = document.getElementById("gpSearch");
      const searchToggle = document.getElementById("searchToggle");
      const searchClose = document.getElementById("searchClose");
      const redirectSearch = {redirect};

      const openSearch = () => {{
        serviceBar?.classList.add("search-open");
        searchArea?.classList.add("active");
        searchToggle?.setAttribute("aria-expanded", "true");
        window.requestAnimationFrame(() => searchInput?.focus());
      }};

      const closeSearch = () => {{
        if (searchInput) searchInput.value = "";
        serviceBar?.classList.remove("search-open");
        searchArea?.classList.remove("active");
        searchToggle?.setAttribute("aria-expanded", "false");
        if (!redirectSearch) searchInput?.dispatchEvent(new Event("input", {{ bubbles: true }}));
      }};

      searchToggle?.addEventListener("click", openSearch);
      searchClose?.addEventListener("click", closeSearch);

      if (searchInput && !redirectSearch) {{
        const params = new URLSearchParams(window.location.search);
        const query = params.get("q") || "";
        if (query) {{
          openSearch();
          searchInput.value = query;
          searchInput.dispatchEvent(new Event("input", {{ bubbles: true }}));
        }}
      }}

      if (searchInput && redirectSearch) {{
        searchInput.addEventListener("keydown", (event) => {{
          if (event.key !== "Enter") return;
          event.preventDefault();
          const query = searchInput.value.trim();
          window.location.href = query ? `gps.html?q=${{encodeURIComponent(query)}}` : "gps.html";
        }});
      }}
    }})();
  </script>"""


def _directory_script() -> str:
    return """  <script>
    (() => {
      const input = document.getElementById("gpSearch");
      // Chip groups answer like a <select> (value, options, change) so the list logic stays one path.
      const chipControl = (id) => {
        const group = document.getElementById(id);
        if (!group || group.tagName === "SELECT") return group;
        const chips = Array.from(group.querySelectorAll("[data-value]"));
        const listeners = [];
        const choose = (value) => chips.forEach((chip) => {
          const on = chip.dataset.value === value;
          chip.classList.toggle("active", on);
          chip.setAttribute("aria-pressed", String(on));
        });
        chips.forEach((chip) => chip.addEventListener("click", () => {
          if (chip.getAttribute("aria-pressed") === "true") return;
          choose(chip.dataset.value);
          listeners.forEach((listener) => listener());
        }));
        return {
          options: chips.map((chip) => ({ value: chip.dataset.value })),
          get value() {
            return (chips.find((chip) => chip.getAttribute("aria-pressed") === "true") || chips[0])?.dataset.value || "";
          },
          set value(value) { choose(value); },
          addEventListener: (type, listener) => { if (type === "change") listeners.push(listener); },
        };
      };
      const periodSelect = document.getElementById("gpPeriod");
      const scopeSelect = chipControl("gpScope");
      const sort = chipControl("gpSort");
      const list = document.getElementById("gpDirectory");
      const visible = document.getElementById("gpVisibleCount");
      const pagination = document.getElementById("gpPagination");
      const prevPage = document.getElementById("gpPrevPage");
      const nextPage = document.getElementById("gpNextPage");
      const pageState = document.getElementById("gpPageState");
      const cards = Array.from(document.querySelectorAll(".gp-card"));
      let currentPage = 1;
      let orderedCards = [...cards];

      const num = (card, key, fallback = 0) => {
        const value = Number(card.dataset[key]);
        return Number.isFinite(value) ? value : fallback;
      };

      const formatAum100mn = (value) => {
        const parsed = Number(value);
        if (!Number.isFinite(parsed) || parsed <= 0) return "-";
        if (parsed >= 10000) return `${(parsed / 10000).toLocaleString("ko-KR", { minimumFractionDigits: 1, maximumFractionDigits: 1 })}조원`;
        return `${Math.round(parsed).toLocaleString("ko-KR")}억원`;
      };

      const syncMetrics = () => {
        const period = periodSelect?.value || "";
        const scope = scopeSelect?.value || "active";
        cards.forEach((card) => {
          let aum = 0;
          let funds = 0;
          let aumLabel = "-";
          let fundsLabel = "-";
          let periodHit = true;
          if (scope === "cumulative") {
            aum = num(card, "cumulativeAum");
            funds = num(card, "cumulativeFunds");
            aumLabel = card.dataset.cumulativeAumLabel || formatAum100mn(aum);
            fundsLabel = card.dataset.cumulativeFundsLabel || (funds ? Math.round(funds).toLocaleString("ko-KR") : "-");
          } else {
            let metrics = {};
            try {
              metrics = JSON.parse(card.dataset.periodMetrics || "{}");
            } catch {
              metrics = {};
            }
            const row = metrics[period];
            periodHit = Boolean(row);
            if (row) {
              aum = Number(row.aum100mn) || 0;
              funds = Number(row.funds) || 0;
              aumLabel = formatAum100mn(aum);
              fundsLabel = funds ? Math.round(funds).toLocaleString("ko-KR") : "-";
            }
          }
          card.dataset.currentAum = String(aum);
          card.dataset.currentFunds = String(funds);
          card.dataset.periodHit = periodHit ? "1" : "0";
          const aumNode = card.querySelector("[data-gp-aum]");
          const fundsNode = card.querySelector("[data-gp-funds]");
          if (aumNode) aumNode.textContent = aumLabel;
          if (fundsNode) fundsNode.textContent = fundsLabel;
        });
      };

      const applySort = () => {
        const mode = sort?.value || "aum";
        orderedCards = [...cards].sort((a, b) => {
          if (mode === "aum") return num(b, "currentAum") - num(a, "currentAum");
          if (mode === "funds") return num(b, "currentFunds") - num(a, "currentFunds");
          if (mode === "name") return (a.dataset.name || "").localeCompare(b.dataset.name || "", "ko");
          return num(a, "rank", 999999) - num(b, "rank", 999999);
        });
        orderedCards.forEach((card) => list?.appendChild(card));
      };

      const getPageSize = (matchCount) => {
        return Math.min(Math.max(matchCount, 1), 50);
      };

      const apply = (options = {}) => {
        if (options.resetPage) currentPage = 1;
        const query = (input?.value || "").trim().toLowerCase();
        const matches = [];
        orderedCards.forEach((card) => {
          const haystack = (card.dataset.search || card.innerText || "").toLowerCase();
          const show = card.dataset.periodHit !== "0" && (!query || haystack.includes(query));
          if (show) matches.push(card);
          card.hidden = true;
        });
        const pageSize = getPageSize(matches.length);
        const totalPages = Math.max(1, Math.ceil(matches.length / pageSize));
        currentPage = Math.min(Math.max(currentPage, 1), totalPages);
        const start = (currentPage - 1) * pageSize;
        const end = Math.min(start + pageSize, matches.length);
        matches.slice(start, end).forEach((card) => {
          card.hidden = false;
        });
        if (visible) {
          const range = matches.length ? `${(start + 1).toLocaleString("ko-KR")}-${end.toLocaleString("ko-KR")}` : "0";
          visible.textContent = matches.length > pageSize
            ? `${matches.length.toLocaleString("ko-KR")}개 · ${range}`
            : `${matches.length.toLocaleString("ko-KR")}개 표시`;
        }
        if (pagination) pagination.hidden = matches.length <= pageSize;
        if (pageState) pageState.textContent = `${currentPage.toLocaleString("ko-KR")} / ${totalPages.toLocaleString("ko-KR")}`;
        if (prevPage) prevPage.disabled = currentPage <= 1;
        if (nextPage) nextPage.disabled = currentPage >= totalPages;
        writeState(query);
      };

      // Every control lives in the URL so Back from a profile returns to the same list.
      const defaults = {
        period: periodSelect?.options[0]?.value || "",
        scope: scopeSelect?.options[0]?.value || "",
        sort: sort?.options[0]?.value || "",
      };
      const asOfNote = document.getElementById("gpAsOfNote");
      const showAsOf = () => {
        const option = periodSelect?.selectedOptions?.[0];
        if (asOfNote && option) asOfNote.textContent = `금감원 PEF 운용현황 ${option.textContent.trim()} 기준`;
      };
      const writeState = (query) => {
        const url = new URL(window.location.href);
        const set = (key, value, fallback) => {
          if (value && value !== fallback) url.searchParams.set(key, value);
          else url.searchParams.delete(key);
        };
        set("q", query, "");
        set("period", periodSelect?.value || "", defaults.period);
        set("scope", scopeSelect?.value || "", defaults.scope);
        set("sort", sort?.value || "", defaults.sort);
        set("page", String(currentPage), "1");
        if (url.href !== window.location.href) window.history.replaceState(window.history.state, "", url);
      };
      const restoreState = () => {
        const params = new URLSearchParams(window.location.search);
        const pick = (select, key) => {
          const value = params.get(key);
          if (select && value && Array.from(select.options).some((option) => option.value === value)) select.value = value;
        };
        pick(periodSelect, "period");
        pick(scopeSelect, "scope");
        pick(sort, "sort");
        const page = Number.parseInt(params.get("page") || "1", 10);
        currentPage = Number.isFinite(page) && page > 0 ? page : 1;
      };

      input?.addEventListener("input", () => apply({ resetPage: true }));
      periodSelect?.addEventListener("change", () => {
        showAsOf();
        syncMetrics();
        applySort();
        apply({ resetPage: true });
      });
      scopeSelect?.addEventListener("change", () => {
        syncMetrics();
        applySort();
        apply({ resetPage: true });
      });
      sort?.addEventListener("change", () => {
        applySort();
        apply({ resetPage: true });
      });
      cards.forEach((card) => {
        const url = card.dataset.url || "";
        if (!url) return;
        card.tabIndex = 0;
        card.setAttribute("role", "link");
        card.addEventListener("click", (event) => {
          if (event.target.closest("a, button, input, select")) return;
          window.location.href = url;
        });
        card.addEventListener("keydown", (event) => {
          if (event.key !== "Enter" && event.key !== " ") return;
          event.preventDefault();
          window.location.href = url;
        });
      });
      prevPage?.addEventListener("click", () => {
        currentPage -= 1;
        apply();
        list?.scrollIntoView({ block: "start", behavior: "smooth" });
      });
      nextPage?.addEventListener("click", () => {
        currentPage += 1;
        apply();
        list?.scrollIntoView({ block: "start", behavior: "smooth" });
      });
      restoreState();
      showAsOf();
      syncMetrics();
      applySort();
      apply();
    })();
  </script>"""


def _base_styles() -> str:
    # The shared sheet (services/shared/web/kpef_base.css) goes first; GP-only rules follow.
    return """  <style>
""" + kpef_base_css() + """
    :root {
      --line: var(--separator);
      --line-strong: var(--separator-strong);
      --accent-soft: var(--surface-muted);
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      overflow-x: hidden;
      background: var(--bg);
      color: var(--text);
      font-family: Pretendard, "Pretendard Variable", -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Noto Sans KR", system-ui, sans-serif;
      letter-spacing: 0;
    }
    a { color: inherit; }
    button,
    input {
      font: inherit;
    }
    .search-open > .gp-hide-when-search {
      display: none;
    }
    .header-icon {
      display: inline-flex;
      position: relative;
      width: 38px;
      height: 38px;
      flex: 0 0 38px;
      align-items: center;
      justify-content: center;
      border: 0;
      border-radius: 0;
      background: transparent;
      color: var(--text);
      cursor: pointer;
    }
    .search-toggle::before {
      width: 14px;
      height: 14px;
      border: 2px solid currentColor;
      border-radius: 50%;
      background: transparent;
      content: "";
    }
    .search-toggle::after {
      position: absolute;
      right: 10px;
      bottom: 10px;
      width: 7px;
      height: 2px;
      border-radius: 2px;
      background: currentColor;
      content: "";
      transform: rotate(45deg);
    }
    .search-area {
      display: none;
      min-width: 0;
      flex: 1 1 auto;
      gap: 8px;
      padding: 0;
      background: transparent;
    }
    .search-area.active {
      display: flex;
    }
    .search-box {
      display: flex;
      align-items: center;
      gap: 8px;
      width: 100%;
      height: 38px;
      padding: 0 13px;
      border-radius: 12px;
      background: var(--surface-muted);
    }
    .search-box span {
      position: relative;
      width: 13px;
      height: 13px;
      flex: 0 0 auto;
      border: 2px solid var(--tertiary);
      border-radius: 50%;
    }
    .search-box span::after {
      position: absolute;
      right: -5px;
      bottom: -3px;
      width: 6px;
      height: 2px;
      border-radius: 2px;
      background: var(--tertiary);
      content: "";
      transform: rotate(45deg);
    }
    .search-box input {
      width: 100%;
      border: 0;
      outline: 0;
      background: transparent;
      color: var(--text);
      font-size: 16px;
    }
    .search-box input::placeholder {
      color: #8e8e93;
    }
    .search-close {
      display: inline-flex;
      position: relative;
      width: 38px;
      height: 38px;
      flex: 0 0 38px;
      align-items: center;
      justify-content: center;
      border: 0;
      border-radius: 50%;
      background: var(--surface);
      color: var(--secondary);
      cursor: pointer;
    }
    .search-close::before,
    .search-close::after {
      position: absolute;
      width: 16px;
      height: 2px;
      border-radius: 2px;
      background: currentColor;
      content: "";
    }
    .search-close::before {
      transform: rotate(45deg);
    }
    .search-close::after {
      transform: rotate(-45deg);
    }
    .gp-shell {
      width: min(1180px, calc(100% - 32px));
      margin: 0 auto;
      padding: 0 0 calc(94px + env(safe-area-inset-bottom));
    }
    .gp-hero {
      display: grid;
      gap: 8px;
      align-items: end;
      margin: 18px 0 12px;
    }
    .gp-hero-copy, .gp-detail-hero > div { display: grid; gap: 10px; }
    .gp-detail-title-head {
      display: grid;
      grid-template-columns: 54px minmax(0, 1fr);
      gap: 14px;
      align-items: center;
    }
    .gp-detail-title-head p { grid-column: 1 / -1; }
    .gp-hero-copy > span,
    .gp-detail-title-head div > span,
    .gp-empty > span {
      width: fit-content;
      color: var(--secondary);
      font-size: 12.5px;
      font-weight: 700;
    }
    h1 {
      margin: 0;
      color: var(--text);
      font-size: 24px;
      font-weight: 700;
      line-height: 1.16;
      letter-spacing: 0;
    }
    .gp-hero-copy p,
    .gp-detail-hero p {
      max-width: 780px;
      margin: 0;
      color: var(--secondary);
      font-size: 14px;
      line-height: 1.55;
    }
    .gp-detail-kpis {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 8px;
    }
    .gp-detail-kpis div,
.gp-detail-card,
.gp-card,
.gp-panel,
.gp-disclaimer,
.gp-empty {
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--surface);
      box-shadow: none;
    }
    .gp-detail-kpis div {
      min-width: 0;
      padding: 12px;
    }
    .gp-detail-kpis {
      border-top: 1px solid var(--line);
      border-bottom: 1px solid var(--line);
    }
    .gp-detail-kpis div {
      border: 0;
      border-radius: 0;
      background: transparent;
      box-shadow: none;
      padding: 13px 0;
    }
    .gp-detail-kpis span,
    .gp-fact-list dt {
      display: block;
      color: var(--secondary);
      font-size: 11.5px;
      font-weight: 700;
    }
    .gp-detail-kpis strong {
      display: block;
      margin-top: 5px;
      color: var(--text);
      font-size: 22px;
      line-height: 1.15;
      overflow-wrap: anywhere;
    }
    .gp-directory-table {
      overflow: hidden;
      border: 1px solid var(--line-strong);
      border-radius: 6px;
      background: var(--surface);
      box-shadow: none;
    }
    .gp-directory-head {
      display: grid;
      grid-template-columns: 44px minmax(0, 1fr) 132px;
      gap: 10px;
      align-items: start;
      min-height: 44px;
      padding: 0 10px;
      border-bottom: 1px solid var(--line-strong);
      background: var(--surface-muted);
      color: var(--secondary);
      font-size: 12px;
      font-weight: 700;
      text-align: right;
      letter-spacing: 0;
    }
    .gp-directory-head span:first-child { text-align: center; }
    .gp-directory-head span:nth-child(3),
    .gp-directory-head span:nth-child(5) {
      display: none;
    }
    .gp-directory-head span:nth-child(4) {
      font-size: 0;
    }
    .gp-directory-head span:nth-child(4)::after {
      content: "순위 / 약정액";
      font-size: 12px;
    }
    .gp-directory {
      display: grid;
      gap: 0;
    }
    .gp-card {
      display: grid;
      grid-template-columns: 44px minmax(0, 1fr) 132px;
      gap: 10px;
      align-items: center;
      min-height: 76px;
      border: 0;
      border-bottom: 1px solid var(--line);
      border-radius: 0;
      padding: 10px;
      box-shadow: none;
    }
    .gp-card:last-child { border-bottom: 0; }
    .gp-card[hidden] { display: none; }
    .gp-card-main {
      display: grid;
      grid-column: 2;
      grid-row: 1;
      gap: 6px;
    }
    .gp-card-title {
      display: grid;
      gap: 4px;
      min-width: 0;
    }
    .gp-card-title > span {
      color: var(--tertiary);
      font-size: 11px;
      font-weight: 700;
    }
    .gp-card h2 {
      margin: 0;
      color: var(--text);
      font-size: 15px;
      line-height: 1.34;
      overflow-wrap: break-word;
      word-break: keep-all;
    }
    .gp-card h2 a { text-decoration: none; }
    .gp-card h2 a:hover { color: var(--accent); }
    .gp-empty-row-copy {
      margin: 4px 0 0;
      color: var(--secondary);
      font-size: 12px;
      line-height: 1.4;
    }
    .gp-chips {
      display: none;
      flex-wrap: wrap;
      gap: 6px;
    }
    .gp-chips span {
      border: 1px solid var(--line);
      border-radius: 999px;
      padding: 4px 7px;
      background: var(--surface-muted);
      color: var(--text);
      font-size: 11px;
      font-weight: 700;
    }
    .gp-chips span.strong {
      border-color: var(--line-strong);
      background: var(--surface-muted);
      color: var(--text);
    }
    .gp-metrics {
      display: grid;
      grid-column: 3;
      grid-row: 1;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 7px;
      margin: 0;
      text-align: right;
    }
    .gp-metrics div {
      min-width: 0;
      border: 0;
      border-radius: 0;
      padding: 0;
      background: transparent;
    }
    .gp-metrics div:nth-child(2),
    .gp-metrics div:nth-child(4) { display: none; }
    .gp-metrics dt {
      color: var(--secondary);
      font-size: 10.5px;
      font-weight: 700;
      white-space: nowrap;
    }
    .gp-metrics dd {
      margin: 4px 0 0;
      color: var(--text);
      font-size: 14px;
      font-weight: 700;
      line-height: 1.2;
      overflow-wrap: anywhere;
    }
    .gp-signal-strip {
      display: none;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 6px;
    }
    .gp-signal-strip span {
      min-width: 0;
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 6px 7px;
      background: var(--surface-muted);
      color: var(--secondary);
      font-size: 11px;
      font-weight: 700;
      line-height: 1.25;
      white-space: nowrap;
    }
    .gp-signal-strip strong {
      color: var(--text);
      font-size: 12px;
    }
    .gp-meta-line {
      display: none;
      flex-wrap: wrap;
      gap: 7px;
      color: var(--secondary);
      font-size: 12px;
      font-weight: 700;
      line-height: 1.4;
    }
    .gp-meta-line a,
    .gp-detail-card a {
      color: var(--accent);
      text-decoration: none;
      font-weight: 700;
    }
    .gp-pagination {
      display: flex;
      gap: 8px;
      align-items: center;
      justify-content: center;
      margin: 12px 0 4px;
      color: var(--secondary);
      font-size: 12px;
      font-weight: 700;
    }
    .gp-pagination[hidden] {
      display: none;
    }
    .gp-pagination button {
      min-width: 70px;
      min-height: 34px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--surface);
      color: var(--text);
      font: inherit;
      font-size: 12px;
      font-weight: 700;
      cursor: pointer;
    }
    .gp-pagination button:disabled {
      color: var(--tertiary);
      background: var(--surface-muted);
      cursor: default;
    }
    .gp-pagination span {
      min-width: 72px;
      text-align: center;
    }
    .gp-empty-note {
      margin: 0;
      color: var(--secondary);
      font-size: 12px;
      line-height: 1.45;
    }
    .gp-news-row a {
      color: var(--text);
      text-decoration: none;
      font-weight: 700;
    }
    .gp-disclaimer {
      margin-top: 12px;
      padding: 14px;
    }
    .gp-disclaimer h2,
    .gp-panel h2 {
      margin: 0 0 10px;
      font-size: 17px;
      line-height: 1.35;
    }
    .gp-panel-heading {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 10px;
    }
    .gp-panel-heading h2 { margin-bottom: 0; }
    .gp-panel-heading > span {
      flex: 0 0 auto;
      color: var(--secondary);
      font-size: 12px;
      font-weight: 700;
    }
    .gp-disclaimer p {
      margin: 0;
      color: var(--secondary);
      font-size: 13px;
      line-height: 1.58;
    }
    .gp-disclaimer p + p { margin-top: 8px; }
    .gp-breadcrumb {
      display: flex;
      flex-wrap: wrap;
      gap: 7px;
      margin-bottom: 12px;
      color: var(--secondary);
      font-size: 12px;
      font-weight: 700;
    }
    .gp-breadcrumb a { color: var(--accent); text-decoration: none; }
    .gp-breadcrumb span::before { content: "/"; margin-right: 7px; color: var(--tertiary); }
    .gp-detail-hero {
      display: grid;
      gap: 14px;
      align-items: end;
      margin: 10px 0 12px;
    }
    .gp-detail-card {
      display: grid;
      gap: 7px;
      padding: 0;
      border: 0;
      border-radius: 0;
      background: transparent;
      box-shadow: none;
      color: var(--secondary);
      font-size: 13px;
      line-height: 1.45;
    }
    .gp-detail-card strong {
      color: var(--accent);
      font-size: 17px;
    }
    .gp-signal-bar {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 8px;
      margin: 10px 0;
      border-top: 1px solid var(--line);
      border-bottom: 1px solid var(--line);
    }
    .gp-signal-bar div {
      min-width: 0;
      border: 0;
      border-radius: 0;
      padding: 13px 0;
      background: transparent;
      box-shadow: none;
    }
    .gp-signal-bar span,
    .gp-signal-bar em {
      display: block;
      color: var(--secondary);
      font-size: 11.5px;
      font-style: normal;
      font-weight: 700;
      line-height: 1.35;
    }
    .gp-signal-bar strong {
      display: block;
      margin: 4px 0;
      color: var(--text);
      font-size: 22px;
      line-height: 1.1;
    }
    .gp-detail-grid {
      display: grid;
      gap: 10px;
      margin-top: 10px;
    }
    .gp-panel {
      min-width: 0;
      border: 0;
      border-top: 1px solid var(--line);
      border-radius: 0;
      padding: 18px 0;
      background: transparent;
      box-shadow: none;
    }
    .gp-fact-list {
      display: grid;
      gap: 9px;
      margin: 0;
    }
    .gp-fact-list div {
      min-width: 0;
      border-top: 1px solid var(--line);
      padding-top: 9px;
    }
    .gp-fact-list div:first-child {
      border-top: 0;
      padding-top: 0;
    }
    .gp-fact-list dd {
      margin: 4px 0 0;
      color: var(--text);
      font-size: 13px;
      font-weight: 700;
      line-height: 1.48;
      overflow-wrap: anywhere;
    }
    .gp-news-list {
      display: grid;
      gap: 10px;
    }
    .gp-fund-list,
    .gp-lp-list {
      display: grid;
      gap: 8px;
    }
    .gp-person-list {
      display: grid;
    }
    .gp-person-row {
      min-width: 0;
      border-top: 1px solid var(--line);
      padding: 10px 0;
    }
    .gp-person-row:first-child { border-top: 0; padding-top: 0; }
    .gp-person-row h3 {
      display: flex;
      flex-wrap: wrap;
      align-items: baseline;
      gap: 4px 7px;
      margin: 0;
      color: var(--text);
      font-size: 14px;
      font-weight: 700;
      line-height: 1.4;
    }
    .gp-person-row h3 span {
      color: var(--secondary);
      font-size: 11.5px;
      font-weight: 600;
    }
    .gp-person-row p {
      margin: 4px 0 0;
      color: var(--secondary);
      font-size: 12px;
      font-weight: 600;
      line-height: 1.4;
    }
    .gp-person-row-link {
      display: grid;
      grid-template-columns: minmax(0, 1fr) 16px;
      gap: 10px;
      align-items: center;
      color: inherit;
      text-decoration: none;
    }
    .gp-person-row-link > span,
    .gp-profile-preview-person-link > span {
      width: 7px;
      height: 7px;
      border-top: 1.5px solid var(--secondary);
      border-right: 1.5px solid var(--secondary);
      transform: rotate(45deg);
    }
    .gp-fund-row,
    .gp-lp-row {
      border-top: 1px solid var(--line);
      padding-top: 9px;
    }
    .gp-fund-row:first-child,
    .gp-lp-row:first-child {
      border-top: 0;
      padding-top: 0;
    }
    .gp-fund-row h3,
    .gp-lp-row h3 {
      margin: 0 0 4px;
      font-size: 14px;
      line-height: 1.42;
      overflow-wrap: anywhere;
    }
    .gp-fund-row a,
    .gp-lp-row a {
      color: var(--text);
      text-decoration: none;
      font-weight: 700;
    }
    .gp-fund-row span,
    .gp-lp-row span {
      display: block;
      color: var(--secondary);
      font-size: 11.5px;
      font-weight: 700;
      line-height: 1.4;
    }
    .gp-fund-row span small {
      display: block;
      margin-bottom: 1px;
      color: var(--tertiary);
      font-size: 10.5px;
      font-weight: 600;
    }
    .gp-fund-row p {
      margin: 0;
      color: var(--secondary);
      font-size: 12px;
      line-height: 1.45;
    }
    .gp-news-row {
      border-top: 1px solid var(--line);
      padding-top: 10px;
    }
    .gp-news-row:first-child {
      border-top: 0;
      padding-top: 0;
    }
    .gp-news-row span {
      color: var(--secondary);
      font-size: 11.5px;
      font-weight: 700;
    }
    .gp-news-row span a {
      color: inherit;
      text-decoration: underline;
      text-underline-offset: 2px;
    }
    .gp-news-row h3 {
      margin: 4px 0;
      font-size: 14px;
      line-height: 1.42;
    }
    .gp-news-row p {
      margin: 0;
      color: var(--secondary);
      font-size: 12px;
      line-height: 1.48;
    }
    .gp-peer-list {
      display: grid;
      gap: 7px;
    }
    .gp-peer-row {
      display: grid;
      grid-template-columns: minmax(0, 1fr) 64px 86px;
      gap: 8px;
      align-items: center;
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 9px;
      background: var(--surface-muted);
      color: var(--text);
      text-decoration: none;
      font-size: 12px;
    }
    .gp-peer-row strong {
      min-width: 0;
      overflow-wrap: anywhere;
      font-size: 13px;
    }
    .gp-peer-row span {
      color: var(--secondary);
      text-align: right;
      font-weight: 700;
    }
    .gp-alias-box {
      margin-top: 12px;
      border-top: 1px solid var(--line);
      padding-top: 10px;
    }
    .gp-alias-box strong {
      display: block;
      margin-bottom: 7px;
      color: var(--secondary);
      font-size: 11.5px;
      font-weight: 700;
    }
    .gp-alias-box p {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin: 0;
      color: var(--secondary);
      font-size: 12px;
      line-height: 1.45;
    }
    .gp-alias-box span {
      border: 1px solid var(--line);
      border-radius: 999px;
      padding: 4px 7px;
      background: var(--surface-muted);
      color: var(--text);
      font-weight: 700;
    }
    .gp-empty {
      display: grid;
      gap: 10px;
      margin-top: 20px;
      padding: 24px;
    }
    .gp-empty p {
      margin: 0;
      color: var(--secondary);
      font-size: 15px;
      line-height: 1.55;
    }
    .gp-empty small {
      color: var(--secondary);
      font-size: 12px;
      line-height: 1.45;
    }
    @media (min-width: 720px) {
      .gp-hero { grid-template-columns: minmax(0, 1.2fr) minmax(360px, 0.8fr); }
      .gp-card-main { grid-template-columns: minmax(0, 1fr); align-items: start; }
      .gp-detail-hero { grid-template-columns: minmax(0, 1.2fr) minmax(300px, 0.8fr); }
      .gp-detail-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .gp-detail-lower { grid-template-columns: minmax(0, 1.25fr) minmax(320px, 0.75fr); }
      .gp-fact-list div {
        display: grid;
        grid-template-columns: 132px minmax(0, 1fr);
        gap: 14px;
        align-items: start;
      }
      .gp-fact-list dd { margin-top: 0; }
    }
    @media (min-width: 760px) {
      .gp-shell { padding-bottom: calc(106px + env(safe-area-inset-bottom)); }
    }
    @media (min-width: 960px) {
      .gp-shell {
        width: min(1460px, calc(100% - 56px));
      }
      h1 {
        font-size: 38px;
      }
      .gp-detail-kpis {
        grid-template-columns: repeat(3, minmax(0, 1fr));
      }
      .gp-directory-head {
        display: grid;
        grid-template-columns: 48px minmax(230px, 1.18fr) minmax(128px, 0.56fr) minmax(320px, 1.36fr) minmax(184px, 0.78fr) minmax(126px, 0.5fr);
        gap: 16px;
        align-items: center;
        min-height: 42px;
        padding: 0 16px;
        border-bottom: 1px solid var(--line-strong);
        background: #f0f1f2;
        color: var(--secondary);
        font-size: 12px;
        font-weight: 700;
        text-align: left;
      }
      .gp-directory-head span {
        display: block;
        font-size: 12px;
      }
      .gp-directory-head span:nth-child(2) {
        text-align: left;
      }
      .gp-directory-head span:nth-child(4)::after {
        content: none;
      }
      .gp-directory {
        gap: 0;
      }
      .gp-directory-table {
        border: 1px solid var(--line-strong);
        background: var(--surface);
        box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
      }
      .gp-card {
        grid-template-columns: 48px minmax(230px, 1.18fr) minmax(128px, 0.56fr) minmax(320px, 1.36fr) minmax(184px, 0.78fr) minmax(126px, 0.5fr);
        gap: 16px;
        align-items: center;
        border: 0;
        border-radius: 0;
        border-bottom: 1px solid var(--line);
        min-height: 72px;
        padding: 12px 16px;
        box-shadow: none;
      }
      .gp-card:last-child {
        border-bottom: 0;
      }
      .gp-card-main {
        grid-column: 2;
        grid-row: 1;
      }
      .gp-meta-line {
        grid-column: 3;
        grid-row: 1;
        display: grid;
        gap: 4px;
      }
      .gp-metrics {
        grid-column: 4;
        grid-row: 1;
      }
      .gp-signal-strip {
        grid-column: 5;
        grid-row: 1;
      }
      .gp-card h2 {
        font-size: 15px;
      }
      .gp-card-title > span {
        font-size: 10.5px;
      }
      .gp-chips span {
        background: #f5f5f5;
        border-color: #e3e3e3;
        color: var(--secondary);
      }
      .gp-chips {
        display: flex;
      }
      .gp-metrics {
        grid-template-columns: repeat(4, minmax(0, 1fr));
        text-align: left;
      }
      .gp-metrics div:nth-child(2),
      .gp-metrics div:nth-child(4) {
        display: block;
      }
      .gp-signal-strip {
        display: grid;
      }
      .gp-metrics div,
      .gp-signal-strip span {
        border: 0;
        border-radius: 0;
        padding: 0;
        background: transparent;
      }
      .gp-metrics dt,
      .gp-signal-strip span {
        font-size: 10.5px;
      }
      .gp-metrics dd {
        font-size: 12.5px;
      }
    }
    @media (max-width: 620px) {
      .gp-shell {
        width: min(100% - 20px, 1240px);
        padding-top: 12px;
        padding-bottom: calc(52px + env(safe-area-inset-bottom));
      }
      h1 { font-size: 28px; line-height: 1.12; }
      .gp-hero-copy p,
      .gp-detail-hero p { font-size: 14px; line-height: 1.58; }
      .gp-detail-kpis,
      .gp-metrics,
      .gp-signal-strip,
      .gp-signal-bar { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .gp-peer-row { grid-template-columns: minmax(0, 1fr) 56px; }
      .gp-peer-row span:last-child { display: none; }
    }

    /* Newsletter-aligned GP public UI contract. Keep this block as the final
       override so GP follows the shared public visual language. */
    :root {
      --shell: 1080px;
    }
    html {
      overflow-x: hidden;
      background: var(--surface);
    }
    body {
      background: var(--surface);
      color: var(--text);
      -webkit-font-smoothing: antialiased;
    }
    body,
    button,
    input,
    select {
      font-variant-numeric: tabular-nums;
      font-feature-settings: "tnum" 1, "lnum" 1;
    }
    a { text-decoration: none; }
    .gp-shell {
      width: min(calc(100% - 28px), var(--shell));
      max-width: 100%;
      padding: max(14px, env(safe-area-inset-top)) 0 calc(88px + env(safe-area-inset-bottom));
    }
    .gp-app-header {
      max-width: 900px;
      margin: 0 auto 2px;
    }
    .gp-hero {
      display: block;
      margin: 9px 0 7px;
    }
    .gp-detail-hero {
      display: block;
      margin: 12px 0 10px;
    }
    .gp-hero-copy,
    .gp-detail-hero > div {
      gap: 6px;
    }
    .gp-hero-copy > span,
    .gp-detail-title-head div > span,
    .gp-empty > span {
      border: 0;
      padding-left: 0;
      color: var(--secondary);
      font-size: 12px;
      font-weight: 600;
    }
    h1 {
      font-size: 26px;
      font-weight: 700;
      line-height: 1.14;
    }
    .gp-hero h1 {
      font-size: 16px;
      font-weight: 700;
      line-height: 1.35;
    }
    .gp-detail-title-head h1 {
      font-size: 23px;
      font-weight: 700;
      line-height: 1.18;
    }
    .gp-hero-copy p,
    .gp-detail-hero p {
      max-width: 720px;
      color: var(--secondary);
      font-size: 14px;
      line-height: 1.58;
    }
    .gp-control-meta {
      color: var(--secondary);
      font-size: 12px;
      line-height: 1.45;
    }
    .gp-directory-table {
      overflow: hidden;
      border: 1px solid var(--line);
      border-radius: 6px;
      background: var(--surface);
      box-shadow: none;
    }
    .gp-directory-head {
      grid-template-columns: 40px minmax(0, 1fr) 90px;
      min-height: 38px;
      padding: 0 8px;
      border-bottom: 1px solid var(--line);
      background: var(--surface-muted);
      color: var(--secondary);
      font-size: 12px;
      font-weight: 700;
      text-align: right;
    }
    .gp-directory-head span:first-child {
      grid-column: 1;
    }
    .gp-directory-head span:nth-child(2) {
      grid-column: 2;
      text-align: left;
    }
    .gp-directory-head span:nth-child(3),
    .gp-directory-head span:nth-child(5) {
      display: none;
    }
    .gp-directory-head span:nth-child(4) {
      grid-column: 3;
      display: block;
      font-size: 12px;
      text-align: right;
    }
    .gp-directory-head span:nth-child(4)::after {
      content: none;
    }
    .gp-card {
      grid-template-columns: 40px minmax(0, 1fr) 90px;
      align-items: start;
      min-height: 68px;
      border-bottom: 1px solid var(--line);
      padding: 9px 8px;
      background: var(--surface);
    }
    .gp-card:last-child { border-bottom: 0; }
    .gp-card-title {
      gap: 2px;
    }
    .gp-card-main {
      grid-column: 2;
      grid-row: 1;
    }
    .gp-card-title > span,
    .gp-chips {
      display: none !important;
    }
    .gp-card h2 {
      font-size: 14.5px;
      font-weight: 700;
      line-height: 1.36;
      letter-spacing: 0;
    }
    .gp-metrics {
      grid-column: 3;
      grid-row: 1;
      gap: 5px;
      grid-template-columns: 1fr;
      text-align: right;
    }
    .gp-metrics dt {
      color: var(--secondary);
      font-size: 10.5px;
      font-weight: 600;
    }
    .gp-metrics dd {
      color: var(--text);
      font-size: 12.5px;
      font-weight: 700;
    }
    .gp-signal-strip {
      display: none !important;
    }
    .gp-meta-line {
      color: var(--secondary);
      font-size: 12px;
      font-weight: 600;
    }
    .gp-pagination {
      margin: 12px 0 2px;
      font-size: 12px;
      font-weight: 700;
    }
    .gp-pagination button {
      min-height: 34px;
      border-color: var(--line);
      border-radius: 8px;
      background: var(--surface);
      font-size: 12px;
      font-weight: 700;
    }
    .gp-breadcrumb {
      margin: 14px 0 12px;
      color: var(--secondary);
      font-size: 12px;
      font-weight: 600;
    }
    .gp-detail-title-head {
      grid-template-columns: 50px minmax(0, 1fr);
      gap: 12px;
    }
    .gp-detail-card {
      margin-top: 8px;
      color: var(--secondary);
      font-size: 12.5px;
      font-weight: 600;
    }
    .gp-detail-kpis,
    .gp-signal-bar {
      gap: 0;
      margin: 10px 0;
      border-top: 1px solid var(--line);
      border-bottom: 1px solid var(--line);
    }
    .gp-detail-kpis div,
    .gp-signal-bar div {
      padding: 10px 0;
    }
    .gp-detail-kpis span,
    .gp-signal-bar span,
    .gp-signal-bar em,
    .gp-fact-list dt {
      color: var(--secondary);
      font-size: 11.5px;
      font-weight: 600;
    }
    .gp-detail-kpis strong,
    .gp-signal-bar strong {
      margin-top: 4px;
      color: var(--text);
      font-size: 17px;
      font-weight: 700;
    }
    .gp-panel,
    .gp-disclaimer {
      border: 0;
      border-top: 1px solid var(--line);
      border-radius: 0;
      background: transparent;
      box-shadow: none;
    }
    .gp-panel {
      padding: 15px 0;
    }
    .gp-panel h2,
    .gp-disclaimer h2 {
      margin-bottom: 10px;
      font-size: 15px;
      font-weight: 700;
      line-height: 1.35;
    }
    .gp-fact-list div,
    .gp-fund-row,
    .gp-lp-row,
    .gp-news-row {
      border-top-color: var(--line);
    }
    .gp-fact-list dd {
      color: var(--text);
      font-size: 13px;
      font-weight: 600;
      line-height: 1.5;
    }
    .gp-fund-row h3,
    .gp-lp-row h3,
    .gp-news-row h3 {
      font-size: 14px;
      font-weight: 700;
      line-height: 1.45;
    }
    .gp-fund-row span,
    .gp-lp-row span,
    .gp-news-row span,
    .gp-news-row p,
    .gp-empty-note {
      color: var(--secondary);
      font-size: 12px;
      font-weight: 600;
    }
    .gp-peer-row {
      border-color: var(--line);
      border-radius: 6px;
      background: var(--surface);
      box-shadow: none;
    }
    .gp-alias-box span {
      border-color: var(--line);
      background: var(--surface-muted);
      font-weight: 600;
    }
    .gp-disclaimer {
      margin-top: 6px;
      padding: 16px 0 0;
    }
    .gp-disclaimer p {
      color: var(--secondary);
      font-size: 12.5px;
      line-height: 1.58;
    }
    @media (min-width: 760px) {
      .gp-shell {
        padding-bottom: calc(106px + env(safe-area-inset-bottom));
      }
    }
    @media (min-width: 960px) {
      .gp-shell {
        width: min(calc(100% - 48px), var(--shell));
      }
      h1 {
        font-size: 32px;
      }
      .gp-hero {
        margin-top: 22px;
        margin-bottom: 16px;
      }
      .gp-directory-head {
        grid-template-columns: 48px minmax(230px, 1.15fr) minmax(130px, 0.56fr) minmax(300px, 1.34fr) minmax(170px, 0.74fr);
        gap: 16px;
        min-height: 42px;
        padding: 0 16px;
        text-align: left;
      }
      .gp-directory-head span:nth-child(3),
      .gp-directory-head span:nth-child(5) {
        display: block;
      }
      .gp-card {
        grid-template-columns: 48px minmax(230px, 1.15fr) minmax(130px, 0.56fr) minmax(300px, 1.34fr) minmax(170px, 0.74fr);
        gap: 16px;
        min-height: 72px;
        padding: 12px 16px;
      }
      .gp-meta-line {
        display: grid;
        grid-column: 3;
        grid-row: 1;
        gap: 4px;
      }
      .gp-metrics {
        grid-column: 4;
        grid-row: 1;
        grid-template-columns: repeat(4, minmax(0, 1fr));
        text-align: left;
      }
      .gp-metrics div:nth-child(2),
      .gp-metrics div:nth-child(4) {
        display: block;
      }
      .gp-signal-strip {
        display: grid !important;
        grid-column: 5;
        grid-row: 1;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 4px 8px;
      }
      .gp-signal-strip span {
        border: 0;
        border-radius: 0;
        padding: 0;
        background: transparent;
        color: var(--secondary);
        font-size: 11px;
        font-weight: 600;
      }
      .gp-signal-strip strong {
        color: var(--text);
        font-size: 12px;
        font-weight: 700;
      }
      .gp-detail-hero {
        display: grid;
        grid-template-columns: minmax(0, 1fr) minmax(220px, 0.32fr);
        gap: 22px;
        align-items: end;
      }
      .gp-detail-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
      }
      .gp-detail-lower {
        grid-template-columns: minmax(0, 1.18fr) minmax(320px, 0.82fr);
      }
      .gp-detail-kpis {
        grid-template-columns: repeat(4, minmax(0, 1fr));
      }
      .gp-signal-bar {
        grid-template-columns: repeat(3, minmax(0, 1fr));
      }
    }
    @media (max-width: 620px) {
      .gp-shell {
        width: calc(100% - 28px);
        padding-top: max(14px, env(safe-area-inset-top));
      }
      h1 {
        font-size: 26px;
      }
      .gp-detail-kpis,
      .gp-signal-bar {
        grid-template-columns: repeat(2, minmax(0, 1fr));
      }
      .gp-card h2 {
        font-size: 15px;
      }
    }
    .market-hero .gp-hero-copy p {
      margin-top: 3px;
      color: var(--secondary);
      font-size: 12.5px;
      font-weight: 600;
    }
    .market-kpis {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 0;
      margin: 0;
      border-top: 1px solid var(--line);
      border-bottom: 1px solid var(--line);
    }
    .market-kpis div {
      min-width: 0;
      padding: 12px 0;
    }
    .market-kpis span,
    .market-kpis em {
      display: block;
      color: var(--secondary);
      font-size: 11.5px;
      font-style: normal;
      font-weight: 600;
      line-height: 1.35;
    }
    .market-kpis strong {
      display: block;
      margin: 4px 0 3px;
      color: var(--text);
      font-size: 18px;
      font-weight: 700;
      line-height: 1.15;
    }
    .market-metric-note {
      margin: 10px 0 0;
      color: var(--secondary);
      font-size: 11.5px;
      font-weight: 600;
      line-height: 1.5;
    }
    .market-chart {
      margin: 0 0 10px;
      border: 1px solid var(--line);
      border-radius: 6px;
      background: var(--surface);
    }
    .market-trend-chart {
      display: grid;
      grid-template-columns: repeat(8, minmax(0, 1fr));
      align-items: end;
      gap: 8px;
      min-height: 164px;
      padding: 12px;
    }
    .market-chart-bar {
      display: grid;
      grid-template-rows: 18px minmax(48px, 1fr) 18px;
      gap: 6px;
      align-items: end;
      min-width: 0;
      height: 136px;
      color: var(--secondary);
      font-size: 10.5px;
      font-weight: 600;
      text-align: center;
    }
    .market-chart-bar i {
      display: block;
      width: 100%;
      min-height: 8px;
      border-radius: 4px 4px 0 0;
      background: var(--text);
    }
    .market-chart-bar strong {
      overflow: hidden;
      color: var(--text);
      font-size: 10.5px;
      font-weight: 700;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .market-chart-empty {
      display: grid;
      grid-column: 1 / -1;
      min-height: 120px;
      place-items: center;
      color: var(--secondary);
      font-size: 12px;
      font-weight: 600;
      text-align: center;
    }
    .market-rank-chart {
      display: grid;
      gap: 8px;
      padding: 12px;
    }
    .market-rank-bar {
      display: grid;
      grid-template-columns: minmax(90px, 1fr) minmax(90px, 2fr) 70px;
      gap: 8px;
      align-items: center;
      min-height: 24px;
      font-size: 11.5px;
      font-weight: 600;
    }
    .market-rank-bar span {
      overflow: hidden;
      color: var(--text);
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .market-rank-bar i {
      display: block;
      overflow: hidden;
      height: 8px;
      border-radius: 999px;
      background: var(--surface-muted);
    }
    .market-rank-bar b {
      display: block;
      height: 100%;
      border-radius: inherit;
      background: var(--text);
    }
    .market-rank-bar strong {
      color: var(--secondary);
      font-size: 11px;
      font-weight: 700;
      text-align: right;
    }
    .market-section {
      position: relative;
      margin: 0 0 18px;
      border-top: 0;
      padding-top: 0;
    }
    .market-section + .market-section {
      margin-top: 18px;
      padding-top: 20px;
    }
    .market-section + .market-section::before {
      position: absolute;
      top: 0;
      left: 50%;
      width: 100vw;
      height: 8px;
      transform: translateX(-50%);
      background: #f7f7f8;
      content: "";
    }
    .market-overview-section {
      margin-top: 6px;
    }
    .market-section-head {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 8px;
    }
    .market-section h2 {
      margin: 0;
      color: var(--text);
      font-size: 15px;
      font-weight: 700;
      line-height: 1.35;
    }
    .market-section-head p {
      margin: 0;
      color: var(--secondary);
      font-size: 11.5px;
      font-weight: 600;
      line-height: 1.4;
      text-align: right;
    }
    .market-table {
      overflow: hidden;
      border: 1px solid var(--line);
      border-radius: 6px;
      background: var(--surface);
    }
    .market-head,
    .market-row {
      display: grid;
      gap: 10px;
      align-items: center;
      min-height: 40px;
      padding: 0 10px;
      border-bottom: 1px solid var(--line);
      font-size: 12.5px;
      line-height: 1.35;
    }
    .market-head {
      background: var(--surface-muted);
      color: var(--secondary);
      font-weight: 700;
    }
    .market-row {
      color: var(--text);
      font-weight: 600;
    }
    .market-row:last-child {
      border-bottom: 0;
    }
    .market-period-row {
      grid-template-columns: minmax(62px, 0.85fr) minmax(48px, 0.7fr) minmax(42px, 0.6fr) minmax(72px, 0.9fr);
      text-align: right;
    }
    .market-period-row span:first-child {
      text-align: left;
    }
    .market-gp-row {
      grid-template-columns: 36px minmax(0, 1fr) minmax(72px, 0.72fr) minmax(44px, 0.52fr);
      text-align: right;
    }
    .market-gp-row strong {
      min-width: 0;
      color: var(--text);
      font-size: 13px;
      font-weight: 700;
      text-align: left;
      word-break: keep-all;
      overflow-wrap: anywhere;
    }
    .market-gp-row span:nth-child(1) {
      text-align: center;
    }
    .market-new-row {
      grid-template-columns: minmax(72px, 1fr) minmax(48px, 0.7fr) minmax(86px, 0.9fr);
      text-align: right;
    }
    .market-new-row span:first-child {
      text-align: left;
    }
    .market-empty-row {
      display: block;
      padding: 12px;
      color: var(--secondary);
    }
    .market-grid {
      display: grid;
      gap: 0;
    }
    .market-source-note {
      margin-bottom: 0;
      color: var(--secondary);
      font-size: 12px;
      line-height: 1.5;
    }
    .market-source-note strong {
      display: block;
      margin-bottom: 6px;
      color: var(--text);
      font-size: 13px;
      font-weight: 700;
    }
    .market-source-note ul {
      display: grid;
      gap: 5px;
      margin: 0;
      padding: 0;
      list-style: none;
    }
    .market-source-note li {
      display: flex;
      justify-content: space-between;
      gap: 12px;
    }
    .market-source-note a {
      color: var(--text);
      font-weight: 600;
    }
    @media (max-width: 959px) {
      .gp-hero { margin-bottom: 8px; }
    }
    .gp-directory-head,
    .gp-card {
      grid-template-columns: 40px minmax(0, 1fr) minmax(78px, 0.7fr) minmax(48px, 0.46fr) !important;
      gap: 9px;
      align-items: center;
    }
    .gp-directory-head {
      min-height: 38px;
      text-align: right;
    }
    .gp-directory-head span {
      display: block !important;
      grid-column: auto !important;
      font-size: 12px !important;
    }
    .gp-directory-head span:nth-child(2) {
      text-align: left;
    }
    .gp-directory-head span:nth-child(3),
    .gp-directory-head span:nth-child(4) {
      text-align: right;
    }
    .gp-card {
      min-height: 64px;
      align-items: center;
    }
    .gp-card-main {
      grid-column: 2;
    }
    .gp-card h2 {
      font-size: 14.5px;
      font-weight: 700;
      line-height: 1.36;
    }
    .gp-metrics {
      display: contents;
    }
    .gp-metrics div {
      display: block !important;
      min-width: 0;
      text-align: right;
    }
    .gp-metrics div:first-child {
      grid-column: 3;
    }
    .gp-metrics div:last-child {
      grid-column: 4;
    }
    .gp-metrics dt {
      display: none;
    }
    .gp-metrics dd {
      margin: 0;
      color: var(--text);
      font-size: 12.5px;
      font-weight: 700;
      line-height: 1.25;
    }
    .gp-chips,
.gp-signal-strip,
.gp-meta-line {
      display: none !important;
    }
    @media (max-width: 620px) {
      .market-trend-chart {
        grid-template-columns: repeat(4, minmax(0, 1fr));
        min-height: 220px;
      }
      .market-chart-bar {
        height: 96px;
      }
      .market-rank-bar {
        grid-template-columns: minmax(80px, 1fr) minmax(80px, 1.4fr) 60px;
      }
    }
    @media (min-width: 760px) {
      .market-kpis {
        grid-template-columns: repeat(4, minmax(0, 1fr));
      }
      .market-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 18px;
      }
      .market-section h2 {
        font-size: 16px;
      }
      .market-head,
      .market-row {
        min-height: 44px;
        padding: 0 14px;
        font-size: 13px;
      }
      .gp-directory-head,
      .gp-card {
        grid-template-columns: 48px minmax(260px, 1fr) minmax(112px, 0.42fr) minmax(76px, 0.28fr) !important;
        gap: 16px;
        padding-right: 16px;
        padding-left: 16px;
      }
      .gp-card {
        min-height: 70px;
      }
      .gp-card h2 {
        font-size: 15px;
      }
      .gp-metrics dd {
        font-size: 13px;
      }
    }

    /* List controls on the shared parts (result-summary, kpef-chips): one row that scrolls sideways. */
    .gp-control-panel { margin: 12px 0 10px; }
    .gp-directory-summary { margin: 0 0 8px; }
    .gp-directory-summary a { text-decoration: underline; text-decoration-color: var(--separator-strong); text-underline-offset: 2px; }
    .gp-filters {
      flex-wrap: nowrap;
      gap: 6px 12px;
      margin: 0;
      overflow-x: auto;
      scrollbar-width: none;
    }
    .gp-filters::-webkit-scrollbar { display: none; }
    .gp-period-control { display: inline-flex; flex: 0 0 auto; }
    .gp-period-control select {
      height: 28px;
      padding: 0 6px;
      border: 1px solid var(--separator);
      border-radius: 999px;
      background: var(--surface);
      color: var(--text);
      font-size: 12.5px;
    }
    .gp-chip-group { display: inline-flex; flex: 0 0 auto; gap: 6px; }
    /* Shared GP profile layout. */
    .gp-profile-preview {
      width: min(calc(100% - 32px), 760px);
      padding-bottom: calc(100px + env(safe-area-inset-bottom));
    }
    .gp-profile-preview .gp-app-header {
      margin-bottom: 10px;
    }
    .gp-profile-preview-back {
      margin: 12px 0 22px;
      font-size: 13px;
      font-weight: 700;
    }
    .gp-profile-preview-back a {
      display: inline-flex;
      align-items: center;
      min-height: 28px;
      color: var(--text-body);
    }
    .gp-profile-preview-back a::before {
      width: 8px;
      height: 8px;
      margin-right: 8px;
      border-bottom: 1.5px solid currentColor;
      border-left: 1.5px solid currentColor;
      content: "";
      transform: rotate(45deg);
    }
    .gp-detail-logo {
      width: 56px;
      height: 56px;
      flex-basis: 56px;
    }
    .gp-detail-logo > span { font-size: 15px; }
    .gp-profile-preview-hero {
      display: grid;
      grid-template-columns: 56px minmax(0, 1fr);
      gap: 14px;
      align-items: center;
    }
    .gp-profile-title { margin-top: 0; }
    .gp-profile-preview-description {
      max-width: 620px;
      margin: 8px 0 0;
      color: var(--text-body);
      font-size: 13px;
      line-height: 1.55;
    }
    .gp-profile-preview-filter { margin: 0 0 4px; }
    .gp-profile-preview-section {
      margin: 0 -16px;
      border-top: 8px solid var(--separator);
      padding: 24px 16px 0;
    }
    .gp-profile-preview-section-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      margin-bottom: 14px;
    }
    .gp-profile-preview-section-head h2 {
      margin: 0;
      color: var(--text);
      font-size: 18px;
      font-weight: 700;
      line-height: 1.35;
    }
    .gp-profile-preview-info-list {
      margin: 0;
    }
    .gp-profile-preview-info-row {
      display: grid;
      grid-template-columns: minmax(80px, 0.42fr) minmax(0, 1fr);
      gap: 16px;
      min-height: 53px;
      align-items: center;
      border-top: 1px solid var(--separator);
    }
    .gp-profile-preview-info-row dt {
      color: var(--secondary);
      font-size: 14px;
      font-weight: 600;
    }
    .gp-profile-preview-info-row dd {
      margin: 0;
      color: var(--text-body);
      font-size: 14px;
      font-weight: 600;
      line-height: 1.45;
      overflow-wrap: anywhere;
    }
    .gp-profile-preview-info-row a {
      color: var(--text);
      text-decoration: underline;
      text-decoration-color: var(--separator-strong);
      text-underline-offset: 3px;
    }
    .gp-profile-preview-people {
      padding-bottom: 4px;
    }
    .gp-profile-preview-people-head {
      margin-bottom: 4px;
    }
    .gp-profile-preview-people-source {
      display: inline-flex;
      align-items: center;
      min-height: 30px;
      color: var(--text);
      font-size: 13px;
      font-weight: 700;
      white-space: nowrap;
    }
    .gp-profile-preview-people-source::after {
      width: 6px;
      height: 6px;
      margin-left: 7px;
      border-top: 1.5px solid currentColor;
      border-right: 1.5px solid currentColor;
      content: "";
      transform: rotate(45deg);
    }
    .gp-profile-preview-people-list {
      display: grid;
    }
    .gp-profile-preview-activity {
      padding-bottom: 4px;
    }
    .gp-profile-preview-activity-list {
      display: grid;
    }
    .gp-profile-preview-activity-row {
      display: grid;
      grid-template-columns: 68px minmax(0, 1fr);
      gap: 12px;
      align-items: start;
      min-height: 62px;
      border-top: 1px solid var(--separator);
      padding: 12px 0;
    }
    .gp-profile-preview-activity-row > span {
      padding-top: 2px;
      color: var(--secondary);
      font-size: 11px;
      font-weight: 700;
      line-height: 1.4;
    }
    .gp-profile-preview-activity-row h3 {
      margin: 0;
      color: var(--text-body);
      font-size: 14px;
      font-weight: 700;
      line-height: 1.45;
      overflow-wrap: anywhere;
    }
    .gp-profile-preview-activity-row h3 a {
      color: inherit;
    }
    .gp-profile-preview-activity-row p {
      margin: 4px 0 0;
      color: var(--secondary);
      font-size: 12px;
      font-weight: 600;
      line-height: 1.4;
    }
    /* 투자·회수 on the shared row parts (kpef-list / kpef-row / kpef-status). */
    .gp-profile-deals .gp-deal-scope { margin: 0 0 2px; }
    .gp-deal-row { grid-template-columns: minmax(0, 1fr); }
    .gp-deal-head {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 10px;
    }
    .gp-deal-event,
    .gp-deal-note { margin: 0; }
    .gp-deal-note { color: var(--secondary); }
    .gp-deal-row .gp-deal-event a {
      color: inherit;
      text-decoration: underline;
      text-decoration-color: var(--separator-strong);
      text-underline-offset: 2px;
    }
    .gp-profile-preview-activity-row p.gp-lp-formation {
      color: var(--text-body);
      font-weight: 700;
    }
    .gp-profile-preview-activity-row p.gp-lp-formation a {
      color: inherit;
      text-decoration: underline;
      text-underline-offset: 2px;
    }
    .gp-profile-preview-person-row {
      display: flex;
      align-items: center;
      min-height: 64px;
      border-top: 1px solid var(--separator);
      padding: 12px 0;
    }
    .gp-profile-preview-person-link {
      display: grid;
      grid-template-columns: minmax(0, 1fr) 16px;
      gap: 10px;
      width: 100%;
      align-items: center;
      color: inherit;
      text-decoration: none;
    }
    .gp-profile-preview-person-row h3 {
      display: flex;
      flex-wrap: wrap;
      align-items: baseline;
      gap: 4px 7px;
      margin: 0;
      color: var(--text-body);
      font-size: 15px;
      font-weight: 700;
      line-height: 1.35;
    }
    .gp-profile-preview-person-row h3 span {
      color: var(--secondary);
      font-size: 12px;
      font-weight: 600;
    }
    .gp-profile-preview-person-row p {
      margin: 5px 0 0;
      color: var(--secondary);
      font-size: 12px;
      font-weight: 600;
      line-height: 1.35;
    }
    .gp-profile-preview-funds {
      padding-bottom: 4px;
    }
    .gp-profile-preview-fund-head {
      align-items: flex-start;
      margin-bottom: 16px;
    }
    .gp-profile-preview-fund-head p {
      margin: 5px 0 0;
      color: var(--secondary);
      font-size: 12px;
      font-weight: 600;
      line-height: 1.45;
    }
    .gp-profile-preview-fund-head > strong {
      padding-top: 2px;
      color: var(--text-body);
      font-size: 14px;
      font-weight: 700;
      white-space: nowrap;
    }
    .gp-profile-preview-fund-list {
      display: grid;
    }
    .gp-profile-preview-fund-row {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      gap: 16px;
      align-items: center;
      min-height: 84px;
      border-top: 1px solid var(--separator);
      padding: 14px 0;
    }
    .gp-profile-preview-fund-row[hidden] { display: none; }
    .gp-profile-preview-fund-copy { min-width: 0; }
    .gp-profile-preview-fund-copy h3 {
      margin: 0;
      color: var(--text-body);
      font-size: 14px;
      font-weight: 700;
      line-height: 1.45;
      overflow-wrap: anywhere;
    }
    .gp-profile-preview-fund-copy a { color: inherit; }
    .gp-profile-preview-fund-copy p {
      margin: 5px 0 0;
      color: var(--secondary);
      font-size: 12px;
      font-weight: 600;
      line-height: 1.4;
    }
    .gp-profile-preview-fund-amount {
      display: grid;
      justify-items: end;
      gap: 6px;
      min-width: 72px;
    }
    .gp-profile-preview-fund-amount strong {
      color: var(--text-body);
      font-size: 13px;
      font-weight: 700;
      line-height: 1.3;
      text-align: right;
      white-space: nowrap;
    }
    .gp-profile-preview-empty {
      margin: 16px 0;
      color: var(--secondary);
      font-size: 13px;
      font-weight: 600;
    }
    .person-profile {
      width: min(calc(100% - 32px), 760px);
      padding-bottom: calc(100px + env(safe-area-inset-bottom));
    }
    .person-profile-back {
      display: flex;
      flex-wrap: wrap;
      gap: 7px;
      margin: 14px 0 18px;
      color: var(--secondary);
      font-size: 12px;
      font-weight: 600;
    }
    .person-profile-back a {
      color: var(--text);
      text-decoration: none;
    }
    .person-profile-back span::before {
      margin-right: 7px;
      color: var(--tertiary);
      content: "/";
    }
    .person-profile-hero {
      display: grid;
      grid-template-columns: 58px minmax(0, 1fr);
      gap: 14px;
      align-items: center;
      padding-bottom: 24px;
    }
    .person-profile-avatar {
      display: grid;
      width: 58px;
      height: 58px;
      place-items: center;
      border-radius: 50%;
      background: var(--surface-muted);
      color: var(--text);
      font-size: 14px;
      font-weight: 700;
    }
    .person-profile-kicker {
      display: block;
      margin-bottom: 4px;
      color: var(--secondary);
      font-size: 12px;
      font-weight: 600;
    }
    .person-profile-hero h1 {
      margin: 0;
      color: var(--text);
      font-size: 25px;
      font-weight: 700;
      line-height: 1.2;
    }
    .person-profile-english {
      margin: 4px 0 0;
      color: var(--secondary);
      font-size: 13px;
      font-weight: 600;
      line-height: 1.4;
    }
    .person-profile-hero > div > p:last-child {
      margin: 6px 0 0;
      color: var(--text-body);
      font-size: 13px;
      font-weight: 600;
      line-height: 1.45;
    }
    .person-profile-section {
      margin: 0 -16px;
      border-top: 8px solid var(--separator);
      padding: 24px 16px 0;
    }
    .person-profile-section-head {
      margin-bottom: 12px;
    }
    .person-profile-section-head h2 {
      margin: 0;
      color: var(--text);
      font-size: 18px;
      font-weight: 700;
      line-height: 1.35;
    }
    .person-profile-info-list { margin: 0; }
    .person-profile-info-row {
      display: grid;
      grid-template-columns: minmax(80px, 0.42fr) minmax(0, 1fr);
      gap: 16px;
      min-height: 53px;
      align-items: center;
      border-top: 1px solid var(--separator);
    }
    .person-profile-info-row:first-child { border-top: 0; }
    .person-profile-info-row dt {
      color: var(--secondary);
      font-size: 14px;
      font-weight: 600;
    }
    .person-profile-info-row dd {
      margin: 0;
      color: var(--text-body);
      font-size: 14px;
      font-weight: 600;
      line-height: 1.45;
      overflow-wrap: anywhere;
    }
    .person-profile-info-row a { color: var(--text); text-decoration: underline; text-decoration-color: var(--separator-strong); text-underline-offset: 3px; }
    .person-profile-list { display: grid; }
    .person-profile-row {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      gap: 14px;
      align-items: center;
      min-height: 62px;
      border-top: 1px solid var(--separator);
      padding: 11px 0;
    }
    .person-profile-row:first-child { border-top: 0; padding-top: 0; }
    .person-profile-row h3 {
      margin: 0;
      color: var(--text-body);
      font-size: 15px;
      font-weight: 700;
      line-height: 1.4;
    }
    .person-profile-row p {
      margin: 4px 0 0;
      color: var(--secondary);
      font-size: 12px;
      font-weight: 600;
      line-height: 1.4;
    }
    .person-profile-row > span {
      color: var(--secondary);
      font-size: 11.5px;
      font-weight: 600;
      white-space: nowrap;
    }
    .person-profile-sources { padding-bottom: 4px; }
    .person-profile-source-list { display: grid; }
    .person-profile-source-row {
      display: grid;
      grid-template-columns: minmax(0, 1fr) 16px;
      gap: 10px;
      min-height: 54px;
      align-items: center;
      border-top: 1px solid var(--separator);
      color: var(--text-body);
      font-size: 14px;
      font-weight: 600;
      text-decoration: none;
    }
    .person-profile-source-row:first-child { border-top: 0; }
    .person-profile-source-row i {
      width: 7px;
      height: 7px;
      border-top: 1.5px solid var(--secondary);
      border-right: 1.5px solid var(--secondary);
      transform: rotate(45deg);
    }
    .person-profile-source-note {
      margin: 0 -16px;
      border-top: 8px solid var(--separator);
      padding: 18px 16px 0;
    }
    .person-profile-source-note p {
      margin: 0;
      color: var(--secondary);
      font-size: 12px;
      font-weight: 600;
      line-height: 1.5;
    }
    @media (min-width: 700px) {
      .gp-profile-preview { width: min(calc(100% - 48px), 760px); }
      .gp-profile-preview-section { margin-right: 0; margin-left: 0; padding-right: 0; padding-left: 0; }
      .gp-profile-preview-section { padding-top: 28px; }
      .person-profile { width: min(calc(100% - 48px), 760px); }
      .person-profile-section,
      .person-profile-source-note { margin-right: 0; margin-left: 0; padding-right: 0; padding-left: 0; }
      .person-profile-section { padding-top: 28px; }
      .person-profile-source-note { padding-top: 20px; }
    }
    /* Cross-service frame (2026-11-13): 브리프·LP·GP share one 900px column and
       gutter, so the header and every list or profile line up across services. */
    .gp-shell,
    .gp-profile-preview,
    .person-profile { width: min(calc(100% - 28px), 900px); }
    .gp-app-header { max-width: none; }
    /* The list reads like the shared table: one top rule, no box, no tinted header. */
    .gp-directory-table,
    .gp-directory-table:hover {
      border: 0;
      border-top: 1px solid var(--text);
      border-radius: 0;
      box-shadow: none;
    }
    .gp-directory-head { background: transparent; }
    /* Market: plain tables and one chart line, like the shared table part. */
    .market-chart,
    .market-table {
      border: 0;
      border-radius: 0;
      background: transparent;
    }
    .market-table { border-top: 1px solid var(--text); }
    .market-head { background: transparent; font-weight: 500; }
    .market-row { font-weight: 400; }
    .market-chart-unit { margin: 0 0 4px; color: var(--secondary); font-size: 12px; }
    .market-trend-chart {
      display: flex;
      align-items: stretch;
      gap: 6px;
      min-height: 0;
      padding: 4px 0 0;
      border-bottom: 1px solid var(--separator);
    }
    .market-chart-bar {
      display: grid;
      flex: 1 1 0;
      grid-template-rows: 16px 96px 30px;
      gap: 4px;
      height: auto;
      align-items: end;
      font-weight: 500;
      line-height: 1.2;
    }
    .market-chart-bar i { border-radius: 2px 2px 0 0; }
    .market-chart-bar strong { font-weight: 600; font-variant-numeric: tabular-nums; }
    .market-chart-gap {
      display: grid;
      flex: 0 0 40px;
      place-items: center;
      align-self: stretch;
      border-left: 1px dashed var(--separator-strong);
      border-right: 1px dashed var(--separator-strong);
      color: var(--tertiary);
      font-size: 9.5px;
      line-height: 1.3;
      text-align: center;
    }
    @media (min-width: 760px) {
      .market-chart-bar { grid-template-rows: 16px 132px 30px; }
      .market-chart-gap { flex-basis: 64px; font-size: 10.5px; }
    }
  </style>"""


def _gp_sort_key(gp: dict[str, object]) -> tuple[float | int | str, ...]:
    latest_rank = _as_float(gp.get("latest_primary_rank"))
    cumulative_rank = _as_float(gp.get("cumulative_primary_rank"))
    rank_bucket = 0 if latest_rank > 0 else 1 if cumulative_rank > 0 else 2
    rank_value = latest_rank if latest_rank > 0 else cumulative_rank if cumulative_rank > 0 else 999999
    active_funds = _as_float(gp.get("latest_primary_active_fund_count"))
    aum = _as_float(gp.get("latest_primary_aum_proxy_krw_100mn"))
    news_count = _as_float(gp.get("news_count"))
    return (rank_bucket, rank_value, -active_funds, -aum, -news_count, _gp_name(gp))


def _gp_name(gp: dict[str, object]) -> str:
    return (
        _clean(gp.get("display_name"))
        or _clean(gp.get("standard_gp_name"))
        or _clean(gp.get("house_name"))
        or f"GP {gp.get('source_gp_id')}"
    )


def _gp_page_name(source_gp_id: object) -> str:
    safe_id = re.sub(r"[^0-9A-Za-z_-]+", "-", str(source_gp_id)).strip("-")
    return f"gp-{safe_id or 'unknown'}.html"


def _person_page_name(person_id: object) -> str:
    safe_id = re.sub(r"[^0-9]+", "", str(person_id))
    return f"person-{safe_id or 'unknown'}.html"


def _format_rank(value: object) -> str:
    parsed = _as_float(value)
    return f"{int(parsed):,}위" if parsed > 0 else "-"


def _format_int(value: object) -> str:
    parsed = _as_float(value)
    return f"{int(round(parsed)):,}" if parsed > 0 else "-"


def _format_krw_100mn(value: object) -> str:
    parsed = _as_float(value)
    if parsed <= 0:
        return "-"
    # 표기 규칙: 1조 이상은 소수 첫째 자리 조원, 미만은 억원 (docs/design_system.md).
    if parsed >= 10000:
        return f"{parsed / 10000:,.1f}조원"
    return f"{round(parsed):,}억원"


def _format_trn_krw_as_100mn(value: object) -> str:
    parsed = _as_float(value)
    return _format_krw_100mn(parsed * 10000) if parsed > 0 else "-"


def _people_list(value: object) -> str:
    """Several names read "진대제, 민현기"; the source separator ";" is not shown."""
    return ", ".join(part.strip() for part in re.split(r"[;；]", _clean(value)) if part.strip())


def _format_pct(value: object) -> str:
    parsed = _as_float(value)
    return f"{parsed:.1f}%" if parsed > 0 else "-"


def _format_date_dot(value: object) -> str:
    text = _short_date(value)
    if re.fullmatch(r"\d{4}-\d{2}(?:-\d{2})?", text):  # 2005-03-02 or 2005-03
        return text.replace("-", ".")
    return text


def _format_period_label(value: object) -> str:
    text = _clean(value)
    matched = re.fullmatch(r"(\d{4})Q([1-4])", text, re.IGNORECASE)
    if matched:
        return f"{matched.group(1)}년 {matched.group(2)}분기"
    return text


def _reporting_period_meta(value: object) -> str:
    period = _clean(value)
    return f'<meta name="kpef-fss-reporting-period" content="{_e(period)}">' if period else ""


def _format_delta(current: object, previous: object, suffix: str = "") -> str:
    current_value = _as_float(current)
    previous_value = _as_float(previous)
    if not current_value or not previous_value:
        return ""
    delta = current_value - previous_value
    if abs(delta) < 0.000001:
        return "전년 동일"
    sign = "+" if delta > 0 else "-"
    return f"전년 대비 {sign}{abs(int(round(delta))):,}{suffix}"


def _format_delta_trn(current_krw_mn: object, previous_krw_mn: object) -> str:
    current_value = _as_float(current_krw_mn)
    previous_value = _as_float(previous_krw_mn)
    if not current_value or not previous_value:
        return ""
    delta_trn = (current_value - previous_value) / 1000000
    if abs(delta_trn) < 0.05:
        return "전년 동일"
    sign = "+" if delta_trn > 0 else "-"
    return f"전년 대비 {sign}{abs(delta_trn):,.1f}조원"


def _short_date(value: object) -> str:
    text = _clean(value)
    if not text:
        return ""
    return text[:10]


def _latest_gp_as_of_date(gps: list[dict[str, object]]) -> str:
    dates = sorted({_short_date(gp.get("latest_as_of_date")) for gp in gps if _short_date(gp.get("latest_as_of_date"))})
    return dates[-1] if dates else ""


def _gp_period_options(gps: list[dict[str, object]]) -> list[tuple[str, str]]:
    periods: dict[str, str] = {}
    for gp in gps:
        metrics = gp.get("period_metrics")
        if isinstance(metrics, dict):
            for period, values in metrics.items():
                if not isinstance(values, dict):
                    continue
                as_of = _short_date(values.get("asOf"))
                if period and as_of:
                    periods[str(period)] = as_of
        latest_period = _clean(gp.get("latest_period_label"))
        latest_as_of = _short_date(gp.get("latest_as_of_date"))
        if latest_period and latest_as_of:
            periods[latest_period] = latest_as_of
    return sorted(periods.items(), key=lambda item: (item[1], item[0]), reverse=True)


def _empty_table_row(message: str) -> str:
    return f"""          <div class="market-row market-empty-row">
            <span>{_e(message)}</span>
          </div>"""


def _profile_summary(gp: dict[str, object]) -> str:
    """Only a sourced firm description; the figures below already say the rest."""
    return _public_firm_description(gp.get("firm_description"))


def _public_firm_description(value: object) -> str:
    text = _clean(value)
    if not text:
        return ""
    if not re.search(r"[가-힣]", text):
        return ""
    blocked = (
        "작업 큐",
        "검토 대기",
        "보완 필요",
        "프로필 팩트",
        "자동 매칭",
        "데이터 수집",
        "관리자",
        "oper" + "ator",
        "source",
        "evidence",
        "aum proxy",
        "fss_name_only",
    )
    lower = text.lower()
    if any(term in lower for term in blocked):
        return ""
    return text[:220]


def _verification_label(value: object) -> str:
    key = _clean(value)
    normalized_key = re.sub(r"[\s-]+", "_", key).upper()
    if normalized_key == "OFFICIAL_SOURCE_VERIFIED":
        return "공식 자료"
    if normalized_key == "IDENTIFIER_VERIFIED":
        return "법인정보 확인"
    if normalized_key == "MANUAL_VERIFIED":
        return "공개자료 확인"
    if normalized_key == "SUPPORTING_SOURCE_ONLY":
        return "공개자료"
    if normalized_key == "FSS" + "_NAME_ONLY":
        return "운용 현황"
    return ""


def _category_label(value: object) -> str:
    labels = {
        "PE_HOUSE": "PE 운용사",
        "PE_HOUSE_PUBLIC": "상장 PE 운용사",
        "ASSET_MANAGER": "자산운용",
        "SECURITIES": "증권",
        "FINANCIAL_GROUP": "금융그룹",
        "PE_HOUSE_FINANCIAL_GROUP_AFFILIATE": "금융계열 PE",
        "VC": "벤처캐피탈",
        "VC_AND_PE_HOUSE": "PE·VC 운용사",
        "PUBLIC_FINANCIAL_INSTITUTION": "정책금융기관",
        "MULTI_ASSET_ALTERNATIVE_MANAGER": "대체투자 운용사",
        "PRIVATE_CREDIT_MANAGER": "사모대출 운용사",
        "BANK_PUBLIC": "은행",
        "NPL_RESTRUCTURING_AND_PE_MANAGER": "구조조정·PE 운용사",
        "unknown": "",
    }
    key = _clean(value)
    normalized_key = re.sub(r"[\s-]+", "_", key).upper()
    return labels.get(key) or labels.get(normalized_key) or ""


def _lp_event_label(value: object) -> str:
    labels = {
        "candidate": "후보",
        "new_notice": "신규 공고",
        "deadline_soon": "마감 임박",
        "deadline_closed": "접수 마감",
        "shortlist": "숏리스트",
        "final_selection": "최종 선정",
        "revision": "정정",
        "cancellation": "취소",
        "performance_update": "성과 업데이트",
    }
    key = _clean(value)
    return labels.get(key, key.replace("_", " ").title() if key else "공고")


def _fund_status_label(value: object) -> str:
    labels = {
        "active": "운용중",
        "liquidated": "청산완료",
        "closed": "청산완료",
        "dissolved": "청산완료",
    }
    key = _clean(value)
    normalized_key = re.sub(r"[\s-]+", "_", key).lower()
    if normalized_key in {"active_in_latest_" + "fss", "active_in_latest_period"}:
        return "최신 기준 운용중"
    if normalized_key in labels:
        return labels[normalized_key]
    return _public_code_label(value)


def _public_code_label(value: object) -> str:
    text = _clean(value)
    if not text or text == "-":
        return ""
    lower = text.lower()
    if re.search(r"\b(source|evidence|profile|proxy|fss_name_only|unverified)\b", lower):
        return ""
    if "_" in text or re.fullmatch(r"[A-Z0-9_-]+", text):
        return ""
    return text


def _public_source_basis(value: object) -> str:
    text = _clean(value)
    if not text:
        return ""
    lower = text.lower()
    if "fss quarterly pef status" in lower:
        return "금감원 PEF 운용 현황에서 운용사명, 펀드 연결, 약정액 기준 지표가 확인됩니다. 회사 정보는 별도 공개자료가 있는 경우에만 표시합니다."
    if re.search(r"\b(source|evidence|gp_profile|legal identifiers)\b", text, re.IGNORECASE):
        return "공개자료에서 확인되는 항목만 표시합니다."
    return "공개자료에서 확인되는 항목만 표시합니다."


def _material_basis_note(gp: dict[str, object]) -> str:
    source_basis = _public_source_basis(gp.get("source_basis"))
    if source_basis:
        return source_basis
    sources = []
    if any(
        _format != "-"
        for _format in (
            _format_rank(gp.get("latest_primary_rank")),
            _format_int(gp.get("latest_primary_active_fund_count")),
            _format_krw_100mn(gp.get("latest_primary_aum_proxy_krw_100mn")),
        )
    ):
        sources.append("금감원 PEF 운용 현황")
    if int(gp.get("news_count") or 0):
        sources.append("공개 뉴스")
    if int(gp.get("lp_signal_count") or 0):
        sources.append("LP 공고")
    if any(_clean(gp.get(key)) for key in ("homepage_url", "legal_entity_name_ko", "legal_entity_name_en", "representative_name")):
        sources.append("공개 회사 자료")
    if not sources:
        return ""
    return f"{_join_values(sources)}에서 확인되는 항목 기준입니다."


def _detail_limit_note(gp: dict[str, object]) -> str:
    return (
        "순위와 약정액은 공개 운용 현황 기준이며 실제 순자산이나 미실현 가치를 의미하지 않습니다. "
        "관련 뉴스는 운용사명 기준으로 연결됩니다."
    )


def _is_verified(value: object) -> bool:
    return _clean(value) in {"OFFICIAL_SOURCE_VERIFIED", "IDENTIFIER_VERIFIED", "MANUAL_VERIFIED"}


def _homepage_label(url: str) -> str:
    parsed = urlparse(url)
    return parsed.netloc.replace("www.", "") or "홈페이지"


def _safe_url(value: object) -> str:
    text = _clean(value)
    if not text:
        return ""
    parsed = urlparse(text)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return text
    return ""


def _join_values(values: list[object]) -> str:
    parts = [_clean(value) for value in values if _clean(value)]
    return " · ".join(parts)


def _clean(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _e(value: object) -> str:
    return html.escape(_clean(value), quote=True)


def _as_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "y"}


def _as_float(value: object) -> float:
    if value is None:
        return 0.0
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return 0.0


def _sort_number(value: object, default: float) -> str:
    parsed = _as_float(value)
    if parsed <= 0:
        parsed = default
    if parsed == int(parsed):
        return str(int(parsed))
    return str(parsed)
