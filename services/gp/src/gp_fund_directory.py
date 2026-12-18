"""FSS fund directory (E-3 step 2): every PEF the FSS disclosure lists.

Rows come only from ``fund_master`` (built from the FSS quarterly PEF
disclosures in ``data/raw/fss_pef``). Each row shows the fund, its managers as
disclosed (joint managers together), establishment date, the committed amount
in the fund's last disclosed quarter and that quarter. Nothing is estimated:
a fund missing from the latest disclosure is "최근 공시에 없음", not
"청산", because the FSS file does not say why it disappeared.

The page body is built here; gp_service_pages wraps it in the GP page shell.
Publication of ``funds.html`` is gated by ``GP_FUND_DIRECTORY`` until the GP
read-model page-name constraint allows it (migration 20261211100000).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from html import escape

FUND_PAGE = "funds.html"
FUND_DIRECTORY_FLAG = "GP_FUND_DIRECTORY"
PAGE_SIZE = 50


def fund_directory_enabled() -> bool:
    return os.environ.get(FUND_DIRECTORY_FLAG, "").strip().lower() in {"1", "true", "yes", "on"}


def _e(value: object) -> str:
    return escape(str(value if value is not None else ""), quote=True)


def _clean(value: object) -> str:
    return " ".join(str(value or "").split())


def split_gp_names(value: object) -> list[str]:
    return list(dict.fromkeys(name for name in (_clean(part) for part in str(value or "").split(";")) if name))


def period_label(period: object) -> str:
    match = re.fullmatch(r"(\d{4})Q([1-4])", _clean(period))
    return f"{match.group(1)}년 {match.group(2)}분기" if match else _clean(period)


def amount_100mn(trillion_krw: object) -> float | None:
    try:
        value = float(trillion_krw)
    except (TypeError, ValueError):
        return None
    return round(value * 10000, 1) if value > 0 else None


def amount_label(value_100mn: float | None) -> str:
    if value_100mn is None:
        return "—"
    if value_100mn >= 10000:
        return f"{value_100mn / 10000:,.1f}조원"
    return f"{value_100mn:,.0f}억원"


def read_fund_directory(conn: sqlite3.Connection, gp_pages: dict[str, str]) -> list[dict[str, object]]:
    """All FSS funds. ``gp_pages`` maps a standard GP name to its profile page
    and holds only names that belong to exactly one published profile."""
    conn.row_factory = sqlite3.Row
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name='fund_master'"
    ).fetchone()
    if not exists:
        return []
    rows = conn.execute(
        """
        SELECT fund_id, fund_name, fund_type_master, established_date, active_in_latest_period,
               last_seen_period, latest_commitment_trn_krw, latest_canonical_gp_names, latest_source_url
        FROM fund_master
        WHERE COALESCE(fund_name, '') <> ''
        ORDER BY COALESCE(latest_commitment_trn_krw, 0) DESC, fund_name
        """
    ).fetchall()
    lp_links = read_lp_fund_links(conn)
    funds = []
    for row in rows:
        names = split_gp_names(row["latest_canonical_gp_names"])
        established = _clean(row["established_date"])[:10]
        amount = amount_100mn(row["latest_commitment_trn_krw"])
        source = _clean(row["latest_source_url"])
        funds.append({
            "fund_id": str(row["fund_id"]),
            "name": _clean(row["fund_name"]),
            "type": _clean(row["fund_type_master"]),
            "gps": [{"name": name, "page": gp_pages.get(name, "")} for name in names],
            "established": established if re.fullmatch(r"\d{4}-\d{2}-\d{2}", established) else "",
            "active": bool(row["active_in_latest_period"]),
            "period": _clean(row["last_seen_period"]),
            "amount_100mn": amount,
            "source_url": source if source.startswith("https://") else "",
            "lp_links": lp_links.get(str(row["fund_id"]), []),
        })
    return funds


LP_STAGE_LABELS = {"formed": "결성 확인", "committed": "약정", "paid_in": "납입", "withdrawn": "출자 철회"}
LP_STAGE_ORDER = ("formed", "committed", "paid_in", "withdrawn")


def read_lp_fund_links(conn: sqlite3.Connection) -> dict[str, list[dict[str, object]]]:
    """FSS fund ID -> LP-reviewed formation/commitment facts (E-3 step 3).

    Comes from the LP public context (``fundCommitments``); nothing is matched
    here by name or date."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lp_fund_commitment_link'"
    ).fetchone()
    if not exists:
        return {}
    links: dict[str, list[dict[str, object]]] = {}
    for row in conn.execute(
        "SELECT fss_fund_id, lp_name, program_name, program_url, stage, amount_krw, as_of, source_url "
        "FROM lp_fund_commitment_link ORDER BY lp_name, program_name"
    ).fetchall():
        if row[4] not in LP_STAGE_LABELS:
            continue
        links.setdefault(str(row[0]), []).append({
            "lp_name": _clean(row[1]), "program_name": _clean(row[2]), "program_url": _clean(row[3]),
            "stage": row[4], "amount_krw": row[5], "as_of": _clean(row[6]), "source_url": _clean(row[7]),
        })
    for items in links.values():
        items.sort(key=lambda item: (item["lp_name"], item["program_name"], LP_STAGE_ORDER.index(item["stage"])))
    return links


def _lp_links_html(links: list[dict[str, object]]) -> str:
    if not links:
        return ""
    parts = []
    for link in links:
        label = LP_STAGE_LABELS[str(link["stage"])]
        amount = link["amount_krw"]
        if amount and link["stage"] in ("committed", "paid_in"):
            label += f" {amount_label(round(int(amount) / 100_000_000, 1))}"
        parts.append(
            f'<span><a href="{_e(link["program_url"])}">{_e(link["lp_name"])}</a> {_e(label)}'
            f' <a class="fund-lp-source" href="{_e(link["source_url"])}" target="_blank" rel="noreferrer">원문</a></span>'
        )
    return '<p class="fund-lps"><em>LP</em>' + "".join(parts) + "</p>"


def period_sources(funds: list[dict[str, object]]) -> dict[str, str]:
    """Quarter -> its FSS bulletin URL; a quarter with two URLs gets no link."""
    found: dict[str, set[str]] = {}
    for fund in funds:
        if fund["source_url"] and fund["period"]:
            found.setdefault(str(fund["period"]), set()).add(str(fund["source_url"]))
    return {period: next(iter(urls)) for period, urls in sorted(found.items()) if len(urls) == 1}


def _row_html(fund: dict[str, object], sources: dict[str, str]) -> str:
    gps = fund["gps"]
    gp_html = "".join(
        f'<a href="{_e(gp["page"])}">{_e(gp["name"])}</a>' if gp["page"] else f"<span>{_e(gp['name'])}</span>"
        for gp in gps
    )
    joint = '<em class="fund-joint">공동운용</em>' if len(gps) > 1 else ""
    year = str(fund["established"])[:4]
    amount = fund["amount_100mn"]
    # The latest filing is named once in the summary line. Only a fund missing from it
    # says which quarter last listed it, linked to that bulletin (see sources_json).
    last_seen = ""
    if not fund["active"]:
        quarter = _e(period_label(fund["period"]))
        quarter_html = (f'<a class="fund-source" data-src="{_e(fund["period"])}" target="_blank" rel="noreferrer">{quarter}</a>'
                        if fund["period"] in sources else quarter)
        last_seen = f'<p class="fund-last-seen">마지막 공시 {quarter_html}</p>'
    established = fund["established"].replace("-", ".") if fund["established"] else "—"
    return (
        f'<article class="fund-row" data-fund-id="{_e(fund["fund_id"])}" data-year="{_e(year)}" '
        f'data-active="{1 if fund["active"] else 0}" data-amount="{amount or 0}" '
        f'data-established="{_e(fund["established"])}">'
        f'<div class="fund-main"><h3>{_e(fund["name"])}</h3>'
        f'<p class="fund-gps">{gp_html}{joint}</p>{_lp_links_html(fund.get("lp_links") or [])}{last_seen}</div>'
        f'<div class="fund-cell fund-established"><span>설정 </span>{_e(established)}</div>'
        f'<div class="fund-cell fund-amount"><strong>{_e(amount_label(amount))}</strong></div>'
        "</article>"
    )


def render_fund_directory_body(funds: list[dict[str, object]], latest_period: str) -> str:
    years = sorted({str(f["established"])[:4] for f in funds if f["established"]}, reverse=True)
    year_options = "".join(f'<option value="{_e(y)}">{_e(y)}년 설정</option>' for y in years)
    active = sum(1 for f in funds if f["active"])
    sources = period_sources(funds)
    rows = "\n".join(_row_html(f, sources) for f in funds)
    sources_json = json.dumps(sources, ensure_ascii=False, sort_keys=True).replace("</", "<\\/")
    latest_label = _e(period_label(latest_period))
    latest_html = (f'<a class="fund-source" data-src="{_e(latest_period)}" target="_blank" rel="noreferrer">{latest_label}</a>'
                   if latest_period in sources else latest_label)
    return f"""    <h1 class="kpef-sr-only">PEF 펀드 탐색</h1>
    <section class="gp-control-panel fund-control-panel" aria-label="펀드 필터">
      <p class="result-summary gp-directory-summary">{latest_html} 금감원 공시 기준 · <span id="fundVisibleCount">{active:,}개</span></p>
      <label class="kpef-search fund-search">
        <span class="kpef-sr-only">검색</span>
        <input id="fundSearch" type="search" placeholder="펀드명·운용사 검색" autocomplete="off">
      </label>
      <div class="kpef-chips gp-filters">
        <label class="gp-period-control">
          <span class="kpef-sr-only">설정연도</span>
          <select id="fundYear" aria-label="설정연도"><option value="">설정연도 전체</option>{year_options}</select>
        </label>
        <div class="gp-chip-group" id="fundState" role="group" aria-label="공시 상태">
          <button class="kpef-chip active" type="button" data-value="active" aria-pressed="true">운용중</button>
          <button class="kpef-chip" type="button" data-value="" aria-pressed="false">전체</button>
          <button class="kpef-chip" type="button" data-value="absent" aria-pressed="false">최근 공시에 없음</button>
        </div>
        <div class="gp-chip-group" id="fundSort" role="group" aria-label="정렬">
          <button class="kpef-chip active" type="button" data-value="amount" aria-pressed="true">약정총액순</button>
          <button class="kpef-chip" type="button" data-value="established" aria-pressed="false">설정일순</button>
          <button class="kpef-chip" type="button" data-value="name" aria-pressed="false">이름순</button>
        </div>
      </div>
    </section>

    <section class="fund-table" aria-label="펀드 목록">
      <div class="fund-head" aria-hidden="true">
        <span>펀드 · 운용사</span><span>설정일</span><span>약정총액</span>
      </div>
      <div class="fund-list" id="fundList">
{rows}
      </div>
      <p class="gp-empty-note" id="fundEmpty" hidden>조건에 맞는 펀드가 없습니다.</p>
      <script type="application/json" id="fundSources">{sources_json}</script>
    </section>
    <div class="gp-pagination" id="fundPagination" aria-label="펀드 목록 페이지 이동">
      <button type="button" id="fundPrevPage">이전</button>
      <span id="fundPageState">1 / 1</span>
      <button type="button" id="fundNextPage">다음</button>
    </div>
    <p class="fund-note">약정총액은 각 펀드가 마지막으로 공시된 분기의 금감원 공시값입니다. 공동운용 펀드는 공시된 운용사를 모두 표시하며 운용사별로 나누지 않습니다. 최근 공시에 없는 펀드는 해산·전환 여부를 확인하지 않았습니다.</p>"""


FUND_CSS = """
    .fund-search { margin: 0 0 8px; }
    .fund-table { border-top: 1px solid var(--text); }
    .fund-head, .fund-row {
      display: grid; grid-template-columns: minmax(0, 1fr) 96px 112px; gap: 12px; padding: 12px 0;
    }
    .fund-head {
      min-height: 36px; align-items: center; color: var(--secondary);
      font-size: 12px; font-weight: 500; border-bottom: 1px solid var(--separator); padding: 0;
    }
    .fund-head span:not(:first-child) { text-align: right; }
    .fund-row { border-bottom: 1px solid var(--separator); align-items: start; }
    .fund-row[hidden] { display: none; }
    .fund-main { min-width: 0; }
    .fund-main h3 { margin: 0; font-size: 14px; line-height: 1.4; font-weight: 600; }
    .fund-gps { margin: 4px 0 0; display: flex; flex-wrap: wrap; gap: 2px 8px; font-size: 12px; color: var(--secondary); }
    .fund-gps a { color: inherit; text-decoration: underline; text-decoration-color: var(--separator-strong); text-underline-offset: 2px; }
    .fund-lps { margin: 4px 0 0; display: flex; flex-wrap: wrap; gap: 2px 10px; font-size: 12px; color: var(--text); }
    .fund-lps em { font-style: normal; font-weight: 600; font-size: 11px; color: var(--secondary); }
    .fund-lps a { color: inherit; text-decoration: underline; text-underline-offset: 2px; }
    .fund-lps .fund-lp-source { color: var(--secondary); }
    .fund-joint { font-style: normal; font-size: 11px; font-weight: 500; color: var(--secondary); }
    .fund-last-seen { margin: 4px 0 0; font-size: 12px; color: var(--secondary); }
    .fund-source { color: inherit; text-decoration: underline; text-decoration-color: var(--separator-strong); text-underline-offset: 2px; }
    .fund-cell { text-align: right; font-size: 13px; font-variant-numeric: tabular-nums; }
    .fund-cell > span { display: none; }
    .fund-amount strong { font-size: 14px; font-weight: 600; }
    .fund-note { margin: 14px 0 0; font-size: 12px; color: var(--secondary); line-height: 1.5; }
    @media (max-width: 720px) {
      .fund-head { display: none; }
      .fund-row { grid-template-columns: minmax(0, 1fr) auto; gap: 2px 12px; }
      .fund-main { grid-column: 1; grid-row: 1; }
      .fund-amount { grid-column: 2; grid-row: 1; }
      .fund-established { grid-column: 1; grid-row: 2; text-align: left; font-size: 12px; color: var(--secondary); }
      .fund-established > span { display: inline; }
    }
"""


def fund_directory_script() -> str:
    return """  <script>
    (() => {
      const rows = Array.from(document.querySelectorAll(".fund-row"));
      const list = document.getElementById("fundList");
      const search = document.getElementById("fundSearch");
      const year = document.getElementById("fundYear");
      // Chip groups answer like a <select> (value, options, input events) so filtering stays one path.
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
            const on = chips.find((chip) => chip.getAttribute("aria-pressed") === "true") || chips[0];
            return on ? on.dataset.value : "";
          },
          set value(value) { choose(value); },
          addEventListener: (type, listener) => { listeners.push(listener); },
        };
      };
      const state = chipControl("fundState");
      const sort = chipControl("fundSort");
      const count = document.getElementById("fundVisibleCount");
      const empty = document.getElementById("fundEmpty");
      const pageState = document.getElementById("fundPageState");
      const prev = document.getElementById("fundPrevPage");
      const next = document.getElementById("fundNextPage");
      const PAGE = %d;
      let page = 1;
      let sources = {};
      try { sources = JSON.parse(document.getElementById("fundSources").textContent || "{}"); } catch { sources = {}; }
      document.querySelectorAll(".fund-source[data-src]").forEach((link) => {
        if (sources[link.dataset.src]) link.href = sources[link.dataset.src]; else link.remove();
      });
      const text = new Map(rows.map((row) => [row, (row.querySelector(".fund-main")?.textContent || "").toLowerCase()]));
      const name = (row) => row.querySelector("h3")?.textContent || "";
      const params = new URLSearchParams(location.search);
      // ?fund=<FSS fund ID>: exactly that fund (a link from a GP profile); any filter change clears it.
      let fundId = /^[0-9]+$/.test(params.get("fund") || "") ? params.get("fund") : "";
      if (params.get("q")) search.value = params.get("q");
      if (params.get("year")) year.value = params.get("year");
      if (params.has("state")) state.value = params.get("state");
      const defaultSort = sort.options[0]?.value || "";
      if (params.get("sort") && Array.from(sort.options).some((o) => o.value === params.get("sort"))) sort.value = params.get("sort");
      page = Math.max(1, Number.parseInt(params.get("page") || "1", 10) || 1);
      const compare = {
        amount: (a, b) => Number(b.dataset.amount) - Number(a.dataset.amount) || name(a).localeCompare(name(b), "ko"),
        established: (a, b) => (b.dataset.established || "").localeCompare(a.dataset.established || "") || name(a).localeCompare(name(b), "ko"),
        name: (a, b) => name(a).localeCompare(name(b), "ko"),
      };
      const render = (keepPage) => {
        const q = search.value.trim().toLowerCase().replace(/\\s+/g, " ");
        const terms = q ? q.split(" ") : [];
        const matched = rows.filter((row) => {
          if (fundId) return row.dataset.fundId === fundId;
          if (year.value && row.dataset.year !== year.value) return false;
          if (state.value === "active" && row.dataset.active !== "1") return false;
          if (state.value === "absent" && row.dataset.active !== "0") return false;
          return terms.every((term) => text.get(row).includes(term));
        }).sort(compare[sort.value] || compare.amount);
        const pages = Math.max(1, Math.ceil(matched.length / PAGE));
        if (!keepPage) page = 1;
        page = Math.min(page, pages);
        const shown = new Set(matched.slice((page - 1) * PAGE, page * PAGE));
        rows.forEach((row) => { row.hidden = !shown.has(row); });
        matched.forEach((row) => list.append(row));
        count.textContent = `${matched.length.toLocaleString("ko-KR")}개`;
        empty.hidden = matched.length > 0;
        pageState.textContent = `${page} / ${pages}`;
        prev.disabled = page <= 1;
        next.disabled = page >= pages;
        const query = new URLSearchParams();
        if (fundId) query.set("fund", fundId);
        if (search.value.trim()) query.set("q", search.value.trim());
        if (year.value) query.set("year", year.value);
        if (state.value !== "active") query.set("state", state.value);
        if (sort.value !== defaultSort) query.set("sort", sort.value);
        if (page > 1) query.set("page", String(page));
        history.replaceState(null, "", query.toString() ? `?${query}` : location.pathname);
      };
      [search, year, state, sort].forEach((el) => el.addEventListener("input", () => { fundId = ""; render(false); }));
      prev.addEventListener("click", () => { page -= 1; render(true); window.scrollTo(0, 0); });
      next.addEventListener("click", () => { page += 1; render(true); window.scrollTo(0, 0); });
      render(true);
    })();
  </script>""" % PAGE_SIZE


def fund_directory_payload_summary(funds: list[dict[str, object]]) -> dict[str, int]:
    return {
        "fund_directory_count": len(funds),
        "fund_directory_active_count": sum(1 for f in funds if f["active"]),
        "fund_directory_joint_count": sum(1 for f in funds if len(f["gps"]) > 1),
    }


__all__ = [
    "FUND_CSS", "FUND_PAGE", "fund_directory_enabled", "fund_directory_payload_summary",
    "fund_directory_script", "read_fund_directory", "render_fund_directory_body",
]
