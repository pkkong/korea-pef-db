"""Verified investment and exit events for GP profiles (투자·회수).

Reads the reviewed deal ledgers ``data/deal_candidates_*.csv`` (columns in
``data/deal_candidates.md``). Only rows the ledger marks
``public_eligible=true`` and ``확정``, with an official source (DART or the
GP's own document), reach a profile; press-only rows never do. A row is shown
on a profile only when both its ``gp_id`` and its GP name match that profile,
so an ID that drifted between runs cannot put a deal on the wrong GP.
Free-text ``notes`` are reviewer notes and never shown; the optional
``public_note`` column is the one line written for readers.
"""
from __future__ import annotations

import csv
import html
import re
import sys
from pathlib import Path
from urllib.parse import urlencode, urlparse

DEAL_FILE_GLOB = "deal_candidates_*.csv"
REQUIRED_COLUMNS = {
    "deal_candidate_id", "deal_group_id", "gp_id", "gp_name", "event_stage", "stage_basis", "event_date",
    "target_name", "stic_side", "vehicle_named_in_source", "fss_fund_id", "amount_krw_100mn", "amount_meaning",
    "amount_is_calculated", "source_grade", "source_url", "verification_status", "public_eligible",
}
SOURCE_LABELS = {"DART": "DART 원문", "GP_OFFICIAL": "운용사 공식 원문"}
SIDE_LABELS = {"매수": "매수", "매도": "매도"}


def _clean(value: object) -> str:
    return " ".join(str(value or "").split())


def _e(value: object) -> str:
    return html.escape(_clean(value), quote=True)


def _name_key(value: object) -> str:
    return re.sub(r"\s+", "", _clean(value))


def _https(value: object) -> str:
    text = _clean(value)
    parsed = urlparse(text)
    return text if parsed.scheme == "https" and parsed.netloc else ""


def _amount(value: object) -> float | None:
    try:
        parsed = float(_clean(value).replace(",", ""))
    except ValueError:
        return None
    return parsed if parsed > 0 else None


def read_deal_events(data_dir: Path) -> dict[str, list[dict[str, str]]]:
    """gp_id -> publishable event rows from every deal ledger in ``data_dir``."""
    events: dict[str, list[dict[str, str]]] = {}
    seen: set[str] = set()
    for path in sorted(data_dir.glob(DEAL_FILE_GLOB)):
        with path.open(encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
            if missing:
                print(f"::warning::GP deal ledger {path.name} skipped: missing {sorted(missing)}", file=sys.stderr)
                continue
            for row in reader:
                row = {key: _clean(value) for key, value in row.items() if key}
                if (row["public_eligible"].lower() != "true" or row["verification_status"] != "확정"
                        or row["source_grade"] not in SOURCE_LABELS or not _https(row["source_url"])
                        or not row["gp_id"].isdigit() or not row["target_name"] or not row["event_stage"]
                        or not row["deal_candidate_id"] or row["deal_candidate_id"] in seen):
                    continue
                seen.add(row["deal_candidate_id"])
                events.setdefault(row["gp_id"], []).append(row)
    return events


def events_for_profile(events: dict[str, list[dict[str, str]]], gp_id: str, gp_names: list[object]) -> list[dict[str, str]]:
    names = {_name_key(name) for name in gp_names if _clean(name)}
    return [row for row in events.get(gp_id, []) if _name_key(row["gp_name"]) in names]


def _group(rows: list[dict[str, str]]) -> list[list[dict[str, str]]]:
    groups: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        groups.setdefault(row["deal_group_id"] or row["deal_candidate_id"], []).append(row)
    ordered = [sorted(items, key=lambda r: (r["event_date"], r["deal_candidate_id"])) for items in groups.values()]
    return sorted(ordered, key=lambda items: max(r["event_date"] for r in items), reverse=True)


def _amount_text(row: dict[str, str], amount_label) -> str:
    amount = _amount(row["amount_krw_100mn"])
    if amount is None:
        return ""
    meaning = re.sub(r"\s*계산값$", "", row["amount_meaning"].split("(")[0].strip())
    calculated = "(계산)" if row["amount_is_calculated"].lower() == "true" else ""
    joiner = " = " if "×" in meaning else " "
    return (f"{meaning}{joiner}" if meaning else "") + amount_label(amount) + calculated


def _stage_text(row: dict[str, str]) -> str:
    basis = "펀드·비히클 기준" if row["stage_basis"].startswith("펀드·비히클 기준") else ""
    return f"{row['event_stage']}({basis})" if basis else row["event_stage"]


def _fund_html(row: dict[str, str], fund_names: dict[str, str]) -> str:
    fund_id = row["fss_fund_id"]
    name = fund_names.get(fund_id, "") if fund_id.isdigit() else ""
    if name:
        query = urlencode({"q": name, "state": ""})
        return f'펀드 <a href="/funds.html?{_e(query)}">{_e(name)}</a>'
    vehicle = row["vehicle_named_in_source"]
    if vehicle and "(보도)" not in vehicle and "→" not in vehicle and not fund_id:
        return f"펀드 {_e(vehicle)}(금감원 공시 전)"
    return ""


def _public_note(rows: list[dict[str, str]]) -> str:
    """The ledger's reader-facing line for the deal (``public_note``), shown as written."""
    return next((row.get("public_note", "") for row in rows if row.get("public_note", "")), "")


def _is_joint_purchase(rows: list[dict[str, str]]) -> bool:
    """A fund/vehicle-level deal whose public note says it is shared with another buyer."""
    return any(
        "공동" in row.get("public_note", "") and row["stage_basis"].startswith("펀드·비히클 기준") for row in rows
    )


def render_deal_section(rows: list[dict[str, str]], fund_names: dict[str, str], amount_label) -> str:
    if not rows:
        return ""
    articles = []
    for items in _group(rows):
        sides = {SIDE_LABELS.get(r["stic_side"], "") for r in items} - {""}
        kind = sides.pop() if len(sides) == 1 else "거래"
        if kind == "매수" and _is_joint_purchase(items):
            kind = "공동 매수"
        lines = []
        for row in items:
            date_basis = re.sub(r"일$", "", row.get("event_date_basis", "").split("(")[0].strip())
            parts = [_e(" ".join(v for v in (row["event_date"].replace("-", "."), date_basis) if v)),
                     _e(_stage_text(row))]
            amount = _amount_text(row, amount_label)
            if amount:
                parts.append(_e(amount))
            fund = _fund_html(row, fund_names)
            if fund:
                parts.append(fund)
            parts.append(f'<a href="{_e(row["source_url"])}" target="_blank" rel="noreferrer">'
                         f'{_e(SOURCE_LABELS[row["source_grade"]])} ↗</a>')
            lines.append(f'            <p class="gp-deal-event">{" · ".join(parts)}</p>')
        note = _public_note(items)
        note_html = f'\n            <p class="gp-deal-note">{_e(note)}</p>' if note else ""
        articles.append(
            f"""        <article class="gp-profile-preview-activity-row" data-profile-activity="deal">
          <span>{_e(kind)}</span>
          <div>
            <h3>{_e(items[0]["target_name"])}</h3>
{chr(10).join(lines)}{note_html}
          </div>
        </article>"""
        )
    return f"""    <section class="gp-profile-preview-section gp-profile-preview-activity gp-profile-deals" aria-labelledby="gpDeals">
      <div class="gp-profile-preview-section-head">
        <h2 id="gpDeals">투자·회수</h2>
      </div>
      <p class="gp-deal-scope">DART·운용사 공식 원문으로 확인한 거래만 싣습니다. 보도로만 알려진 거래는 싣지 않습니다.</p>
      <div class="gp-profile-preview-activity-list">
{chr(10).join(articles)}
      </div>
    </section>"""
