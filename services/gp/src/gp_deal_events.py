"""Verified investment and exit events for GP profiles (투자·회수).

Reads the reviewed deal ledgers ``data/deal_candidates_*.csv`` (columns in
``data/deal_candidates.md``). Only rows the ledger marks
``public_eligible=true`` and ``확정``, with an official source (a DART or KIND
filing, or the GP's own document on its own domain), reach a profile;
press-only rows never do. A row is shown on a profile only when both its ``gp_id`` and its GP name match that profile,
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
SOURCE_LABELS = {"DART": "DART 원문", "KIND": "KIND 공시 원문", "GP_OFFICIAL": "운용사 공식 원문"}
# Link text on a row: short, because every row carries one (docs/design_system.md 문구 규칙).
LINK_LABELS = {"DART": "공시", "KIND": "공시", "GP_OFFICIAL": "운용사 원문"}
# Statutory filings are read only from their official hosts (KIND carries the
# same filings as DART). GP_OFFICIAL is checked per profile, against the GP's
# own homepage domain.
FILING_HOSTS = {"DART": {"dart.fss.or.kr"}, "KIND": {"kind.krx.co.kr"}}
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


def _host(url: object) -> str:
    return (urlparse(_clean(url)).hostname or "").lower()


def _on_domain(host: str, domain: str) -> bool:
    return bool(host and domain) and (host == domain or host.endswith("." + domain))


def _source_host_ok(row: dict[str, str]) -> bool:
    hosts = FILING_HOSTS.get(row["source_grade"])
    return True if hosts is None else _host(row["source_url"]) in hosts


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
                        or not _source_host_ok(row)
                        or not row["gp_id"].isdigit() or not row["target_name"] or not row["event_stage"]
                        or not row["deal_candidate_id"] or row["deal_candidate_id"] in seen
                        or _needs_public_note(row) and not row.get("public_note", "")):
                    continue
                seen.add(row["deal_candidate_id"])
                events.setdefault(row["gp_id"], []).append(row)
    return events


def _is_fund_basis(row: dict[str, str]) -> bool:
    return row["stage_basis"].startswith("펀드·비히클 기준")


def _needs_public_note(row: dict[str, str]) -> bool:
    """An indirect structure (A → B) or a fund/vehicle-level stage must carry its reader note."""
    return "→" in row["vehicle_named_in_source"] or _is_fund_basis(row)


def keep_affiliated_funds(
    events: dict[str, list[dict[str, str]]], fund_gp_pairs: set[tuple[str, str]]
) -> dict[str, list[dict[str, str]]]:
    """Drop a row naming an FSS fund that the FSS ledger does not list under that row's GP."""
    kept: dict[str, list[dict[str, str]]] = {}
    for gp_id, rows in events.items():
        for row in rows:
            fund_id = row["fss_fund_id"]
            if fund_id and (fund_id, gp_id) not in fund_gp_pairs:
                print(f"::warning::GP deal row {row['deal_candidate_id']} skipped: fund {fund_id} is not GP {gp_id}'s",
                      file=sys.stderr)
                continue
            kept.setdefault(gp_id, []).append(row)
    return kept


def events_for_profile(
    events: dict[str, list[dict[str, str]]], gp_id: str, gp_names: list[object], homepage_url: object = ""
) -> list[dict[str, str]]:
    """Rows for one profile: matching ID and name; a GP-official source only on that GP's own domain."""
    names = {_name_key(name) for name in gp_names if _clean(name)}
    home = _host(homepage_url)
    home = home[4:] if home.startswith("www.") else home
    return [
        row for row in events.get(gp_id, [])
        if _name_key(row["gp_name"]) in names
        and (row["source_grade"] != "GP_OFFICIAL" or _on_domain(_host(row["source_url"]), home))
    ]


def _group(rows: list[dict[str, str]]) -> list[list[dict[str, str]]]:
    groups: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        groups.setdefault(row["deal_group_id"] or row["deal_candidate_id"], []).append(row)
    ordered = [sorted(items, key=lambda r: (r["event_date"], r["deal_candidate_id"])) for items in groups.values()]
    return sorted(ordered, key=lambda items: max(r["event_date"] for r in items), reverse=True)


def deal_amount_label(value_100mn: float) -> str:
    """A deal amount in 조·억 (2조 700억원, 9,142억원).

    Deal amounts are price × shares from a filing, and rows of one deal are read
    against each other, so they keep 억 precision instead of 0.1조 rounding.
    """
    eok = round(value_100mn)
    if eok < 1:
        return f"{value_100mn:.1f}억원"
    jo, rest = divmod(eok, 10000)
    if not jo:
        return f"{rest:,}억원"
    return f"{jo:,}조원" if not rest else f"{jo:,}조 {rest:,}억원"


def _amount_text(row: dict[str, str]) -> str:
    amount = _amount(row["amount_krw_100mn"])
    if amount is None:
        return ""
    meaning = re.sub(r"\s*계산값$", "", row["amount_meaning"].split("(")[0].strip())
    if "×" not in meaning:
        # The amount follows in 억원; a won figure in the meaning would say it twice.
        meaning = re.sub(r"\s*[0-9][0-9,]*원$", "", meaning)
    calculated = "(계산)" if row["amount_is_calculated"].lower() == "true" else ""
    joiner = " = " if "×" in meaning else " "
    return (f"{meaning}{joiner}" if meaning else "") + deal_amount_label(amount) + calculated


def _stage_text(row: dict[str, str]) -> str:
    # The fund/vehicle basis is said once above the list, not on every row.
    return row["event_stage"]


_FUND_WORDS = ("사모투자", "합자회사", "투자조합", "펀드")
_COMPANY_WORDS = ("주식회사", "유한회사", "(주)", "㈜")


def _fund_html(row: dict[str, str], fund_names: dict[str, str]) -> str:
    """"펀드" only for an FSS-identified fund (exact link); otherwise the named
    special-purpose company, or nothing."""
    fund_id = row["fss_fund_id"]
    name = fund_names.get(fund_id, "") if fund_id.isdigit() else ""
    if name:
        query = urlencode({"fund": fund_id})
        return f'펀드 <a href="/funds.html?{_e(query)}">{_e(name)}</a>'
    if fund_id:
        return ""
    # Drop a trailing explanation such as "(X 펀드 100%)", but keep the "(주)" company mark.
    vehicle = re.sub(r"\s*\((?!주\))[^)]*\)\s*$", "", row["vehicle_named_in_source"]).strip()
    if (vehicle and "→" not in vehicle and "(보도)" not in row["vehicle_named_in_source"]
            and any(word in vehicle for word in _COMPANY_WORDS) and not any(word in vehicle for word in _FUND_WORDS)):
        return f"투자목적회사 {_e(vehicle)}"
    return ""


def _sentences(text: str) -> list[str]:
    return [part.strip().rstrip(".") for part in re.split(r"\.\s+", text.strip()) if part.strip().rstrip(".")]


def _new_note(row: dict[str, str], shown: set[str]) -> str:
    """The row's ``public_note`` as written, minus sentences already shown for this deal."""
    fresh = [sentence for sentence in _sentences(row.get("public_note", "")) if sentence not in shown]
    shown.update(fresh)
    return ". ".join(fresh)


def _is_joint_purchase(rows: list[dict[str, str]]) -> bool:
    """A fund/vehicle-level deal whose public note says it is shared with another buyer."""
    return any("공동" in row.get("public_note", "") and _is_fund_basis(row) for row in rows)


def render_deal_section(rows: list[dict[str, str]], fund_names: dict[str, str]) -> str:
    if not rows:
        return ""
    articles = []
    for items in _group(rows):
        sides = {SIDE_LABELS.get(r["stic_side"], "") for r in items} - {""}
        kind = sides.pop() if len(sides) == 1 else "거래"
        if kind == "매수" and _is_joint_purchase(items):
            kind = "공동 매수"
        lines = []
        shown_notes: set[str] = set()
        shown_fund = ""
        for row in items:
            date_basis = re.sub(r"일$", "", row.get("event_date_basis", "").split("(")[0].strip())
            parts = [_e(" ".join(v for v in (row["event_date"].replace("-", "."), date_basis) if v))]
            stage = _stage_text(row)
            if stage and stage not in date_basis:  # "계약 체결 · 계약" says it twice
                parts.append(_e(stage))
            amount = _amount_text(row)
            if amount:
                parts.append(_e(amount))
            fund = _fund_html(row, fund_names)
            if fund and fund != shown_fund:
                # Name the fund or vehicle once per deal; later rows of the same deal share it.
                parts.append(fund)
                shown_fund = fund
            parts.append(f'<a href="{_e(row["source_url"])}" target="_blank" rel="noreferrer" '
                         f'title="{_e(SOURCE_LABELS[row["source_grade"]])}">'
                         f'{_e(LINK_LABELS[row["source_grade"]])} ↗</a>')
            lines.append(f'              <p class="gp-deal-event">{" · ".join(parts)}</p>')
            note = _new_note(row, shown_notes)
            if note:
                lines.append(f'              <p class="gp-deal-note">{_e(note)}</p>')
        articles.append(
            f"""        <article class="kpef-row gp-deal-row" data-profile-activity="deal">
          <div class="kpef-row-body">
            <div class="gp-deal-head">
              <h3 class="kpef-row-title">{_e(items[0]["target_name"])}</h3>
              <span class="kpef-status">{_e(kind)}</span>
            </div>
            <div class="kpef-row-text">
{chr(10).join(lines)}
            </div>
          </div>
        </article>"""
        )
    basis_note = (" 일부 거래는 펀드나 투자목적회사 명의의 공시입니다."
                  if any(_is_fund_basis(row) for row in rows) else "")
    return f"""    <section class="gp-profile-preview-section gp-profile-deals" aria-labelledby="gpDeals">
      <div class="gp-profile-preview-section-head">
        <h2 id="gpDeals">투자·회수</h2>
      </div>
      <p class="result-summary gp-deal-scope">DART·KIND 공시나 운용사 공식 원문으로 확인한 거래만 싣습니다. 보도로만 알려진 거래는 싣지 않습니다.{basis_note}</p>
      <div class="kpef-list">
{chr(10).join(articles)}
      </div>
    </section>"""
