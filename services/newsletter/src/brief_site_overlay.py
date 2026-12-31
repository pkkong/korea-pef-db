"""Add new Brief issues to a finished copy of the public site, changing nothing else.

The published site is the only source for everything already published: the order, lead story and
summaries of earlier issues are carried over byte for byte. A new issue changes
  brief/index.html, brief/archive.json, brief/health.json, brief/past/YYYY-MM.json,
  index.html (today's panel and one shortcut), search-index.json, search-index-past.json,
  and the related-article panel of each manager, institution or program page the issue links to.

Both ways of adding an issue end here (scripts/publish_brief_issue.py): 'prepare', the automatic one, where
a new article carries its headline, outlet and links only, and 'add', for an issue a person has decided.
Nothing here opens a network address or a database.

Wording that has differed between releases (the fold's label, the first page's shortcut) is read from the
site itself, so a full build may change it without a change here.

self_check() draws the parts of the newest published issue again from the site's own data. A
difference means the site's screens have changed since this module was written, and stops the run.
"""
from __future__ import annotations

import copy
import json
import re
from datetime import date
from html import escape

RECENT = 30          # issues the Brief page and the first search file carry
PANEL_FIRST = 5      # articles a related-article panel shows before its fold
STEP = 20            # articles one press of the fold opens
HOME_ROWS = 5
SECTION_NAMES = {"Deal": "거래", "LP": "출자", "국민성장펀드": "국민성장펀드", "GP": "운용사", "Market": "시장", "AI & PE": "AI·PE"}
DATA_MARK, DAYS_MARK, PAST_MARK = ("window.KPEF_DAILY_ARCHIVE = ", "window.KPEF_BRIEF_DAYS = ", "window.KPEF_BRIEF_PAST = ")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
ARTICLE_FIELDS = ("id", "rank", "section", "subCategory", "rawSection", "title", "titleBadges", "source", "sourceBadge",
                  "sourceIconUrl", "sourceIconStyle", "url", "summaryText", "summaryLines", "tagVersion", "sectionOrder",
                  "gpNames", "gpProfileLinks", "lpNames", "lpProfileLinks", "peopleCount", "searchTerms", "programLinks")


class OverlayError(RuntimeError):
    """The site is left as it is."""


def h(value) -> str:
    return escape(str(value), quote=True)


def _one(text: str, old: str, new: str, what: str) -> str:
    if text.count(old) != 1:
        raise OverlayError(f"{what}: expected once, found {text.count(old)}")
    return text.replace(old, new)


def _between(text: str, start: str, end: str, what: str) -> tuple[int, int]:
    i = text.find(start)
    j = text.find(end, i + len(start)) if i >= 0 else -1
    if i < 0 or j < 0 or text.count(start) != 1:
        raise OverlayError(f"{what} not found")
    return i, j + len(end)


# --- stories and the lead: one rule for the first page and the Brief ---------------------------------

COMMON_WORDS = frozenset(("사모펀드 운용사 투자 인수 매각 펀드 PEF 단독 국내 글로벌 대표 엑시트 회수 규모 추진 결성 조성 출자 "
                          "블라인드펀드 밸류업 기업 시장 올해 내년 M&A VC PE 파트너스 억원 조원").split())
AMOUNT = re.compile(r"(\d[\d,.]*)\s*(조|억)")
OUTLOOK = re.compile(r"\[[^\]]*(?:미리보기|전망|결산|기획|시리즈)[^\]]*\]|전망|미리보기")


def _named(article: dict) -> set[str]:
    return set(article.get("gpNames") or []) | set(article.get("lpNames") or [])


def _words(article: dict) -> set[str]:
    names = _named(article)
    title = re.sub(r"\[[^\]]*\]", "", article.get("title", ""))
    return {word for word in re.findall(r"[0-9A-Za-z가-힣&]+", title)
            if len(word) >= 2 and word not in COMMON_WORDS and not re.fullmatch(r"[0-9조억원만천]+", word)
            and not any(name.startswith(word[:2]) for name in names)}


def _figure(article: dict) -> str:
    match = AMOUNT.search(article.get("title", ""))
    return match.group(1).replace(",", "") + match.group(2) if match else ""


def same_story(first: dict, article: dict) -> bool:
    """Both name one manager or investor, and the headlines share a figure or two telling words."""
    if not _named(first) & _named(article):
        return False
    if _figure(article) and _figure(article) == _figure(first):
        return True
    known = _words(first)
    return sum(any(a.startswith(b) or b.startswith(a) for b in known) for a in _words(article)) >= 2


def stories(articles: list[dict]) -> list[list[dict]]:
    """Articles grouped by story in the issue's order; an editor's own join (storyWith) comes first."""
    urls = {a.get("url") for a in articles}
    joined = [a.get("storyWith") in urls and a.get("storyWith") != a.get("url") for a in articles]
    groups: list[list[int]] = []
    for n, article in enumerate(articles):
        if joined[n]:
            continue
        group = next((g for g in groups if same_story(articles[g[0]], article)), None)
        if group:
            group.append(n)
        else:
            groups.append([n])
    waiting = [n for n in range(len(articles)) if joined[n]]
    while waiting:
        left = []
        for n in waiting:
            group = next((g for g in groups if any(articles[i].get("url") == articles[n]["storyWith"] for i in g)), None)
            if group:
                group.append(n)
            else:
                left.append(n)
        if len(left) == len(waiting):
            groups += [[n] for n in left]
            break
        waiting = left
    return [[articles[i] for i in [g[0], *sorted(g[1:])]] for g in groups]


def lead_story(groups: list[list[dict]]) -> list[dict]:
    """An editor's pick; else the story most outlets carried, a concrete deal first among equals."""
    picked = next((g for g in groups if any(a.get("leadPick") for a in g)), None)
    if picked:
        return picked

    def may_lead(a):
        return not (a.get("outside") or a.get("section") == "Market" or a.get("subCategory") == "Market View"
                    or OUTLOOK.search(a.get("title", "")) or (a.get("section"), a.get("subCategory")) == ("LP", "Governance"))

    def concrete(a):
        return a.get("section") in {"Deal", "LP"} and bool(_named(a)) and not OUTLOOK.search(a.get("title", ""))
    ranked = [(n, g) for n, g in enumerate(groups) if may_lead(g[0])]
    return min(ranked, key=lambda p: (-len(p[1]), not concrete(p[1][0]), p[0]))[1] if ranked else groups[0]


# --- the Brief page ----------------------------------------------------------------------------------

def _script_json(value) -> str:
    """Data inside a <script>. No '<' may stand in it: '</script' ends the script, and '<!--<script'
    makes a browser read past its end, which leaves the page empty."""
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c")


def _stored_json(value) -> str:
    """As the Brief's own JSON files are written."""
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True) + "\n"


def _script_value(page: str, mark: str) -> tuple[object, int, int]:
    if page.count(mark) != 1:
        raise OverlayError(f"Brief page: {mark.strip()} found {page.count(mark)} times")
    start = page.index(mark) + len(mark)
    value, length = json.JSONDecoder().raw_decode(page[start:])
    return value, start, start + length


def page_issues(page: str) -> list[dict]:
    """The issues the Brief page carries, as its screen shows them."""
    return _script_value(page, DATA_MARK)[0]


def _days(text: str, day: str, count: int) -> str:
    newest, _, counts = text.partition("|")
    gap = (date.fromisoformat(day) - date.fromisoformat(newest)).days
    if gap < 1:
        raise OverlayError(f"{day} is not newer than {newest}")
    return f"{day}|" + ",".join([str(count), *["-"] * (gap - 1), counts])


def noscript(issue: dict) -> str:
    def e(value):
        return h(value).replace("&#x27;", "&#39;")
    rows = "".join(f'<li><a href="{e(a.get("url") or "")}">{e(a.get("title") or "")}</a></li>' for a in issue["articles"] if a.get("url"))
    return (f'<noscript><section class="pn-panel"><h2 class="pn-title">{e(issue["visibleDate"])} 브리프</h2>'
            f'<ol class="pn-list">{rows}</ol></section></noscript>')


def _noscript_span(page: str) -> tuple[int, int]:
    return _between(page, '<noscript><section class="pn-panel"><h2 class="pn-title">', "</noscript>", "Brief page without scripts")


def brief_page(page: str, issue: dict) -> tuple[str, dict | None]:
    """The page with the issue in front, and the issue that leaves it for its month's file."""
    issues, start, end = _script_value(page, DATA_MARK)
    old = issues[0]
    kept, gone = [issue, *issues][:RECENT], (issues[RECENT - 1] if len(issues) >= RECENT else None)
    page = page[:start] + _script_json(kept) + page[end:]
    days, start, end = _script_value(page, DAYS_MARK)
    page = page[:start] + _script_json(_days(days, issue["reportDate"], len(issue["articles"]))) + page[end:]
    if gone:
        months, start, end = _script_value(page, PAST_MARK)
        page = page[:start] + _script_json(sorted({*months, gone["reportDate"][:7]}, reverse=True)) + page[end:]
    start, end = _noscript_span(page)
    page = page[:start] + noscript(issue) + page[end:]
    page = _one(page, f'id="briefDateLabel">{old["visibleDate"]}<', f'id="briefDateLabel">{issue["visibleDate"]}<', "Brief date label")
    box = re.search(r'<input id="briefDateInput"[^>]*>', page)
    if not box or box.group(0).count(old["reportDate"]) != 2:
        raise OverlayError("Brief date box not found")
    return page[:box.start()] + box.group(0).replace(old["reportDate"], issue["reportDate"]) + page[box.end():], gone


# --- the first page ----------------------------------------------------------------------------------

def _link(url: str, inner: str) -> str:
    outside = ' target="_blank" rel="noopener noreferrer"' if url.startswith("http") else ""
    return f'<a href="{h(url)}"{outside}>{inner}</a>'


def _sentences(text: str) -> list[str]:
    found = [m.strip() for m in re.findall(r"(.+?[.?!…](?:[\"'”’)]*)?)(?=\s|$)", re.sub(r"\s+", " ", text or "").strip())]
    whole = [m for m in found if not m.endswith("…")]
    return found[:1] if not whole else [m for m in found if m in whole or m is found[0]]


def home_panel(issue: dict) -> str:
    groups = stories(issue["articles"])
    lead = lead_story(groups)
    rest = [g for g in groups if g is not lead]
    if not issue.get("orderSet"):
        rest.sort(key=lambda g: (bool(OUTLOOK.search(g[0].get("title", ""))), not _named(g[0])))
    rows = []
    for n, group in enumerate([lead, *rest][:HOME_ROWS]):
        a = group[0]
        names = [(x["name"], "/gp/" + x["url"].rsplit("/", 1)[-1]) for x in (a.get("gpProfileLinks") or [])[:2]]
        names += [(x["name"], "/lp/" + x["url"].rsplit("/", 1)[-1]) for x in (a.get("lpProfileLinks") or [])[:1]]
        kind = SECTION_NAMES.get(a.get("section", ""), "브리프" if n == 0 else "")
        meta = " · ".join(filter(None, (f'<span class="pn-kind">{h(kind)}</span>' if kind else "",
                                        h(a["source"] + (f" · 관련 기사 {len(group) - 1}건" if len(group) > 1 else "")))))
        lede = "".join(["<p class=\"lede\">", " ".join(f"<span>{h(s)}</span>" for s in _sentences(a.get("summaryShown", ""))), "</p>"]) \
            if n == 0 and a.get("summaryShown") else ""
        shown = f'<div class="pn-names">{"".join(_link(u, h(name)) for name, u in names[:2])}</div>' if names else ""
        rows.append(f'<article class="pn-article{" pn-lead" if n == 0 else ""}"><p class="pn-article-meta">{meta}</p>'
                    f'<h3 class="pn-article-title">{_link(a["url"], h(a["title"]))}</h3>{lede}{shown}</article>')
    more = f"브리프 기사 {len(groups)}건 모두 보기" if len(groups) > len(rows) else "브리프 보기"
    return (f'<section id="brief" class="pn-panel" style="--o:2" aria-labelledby="brief-title"><h2 class="pn-title" id="brief-title">오늘의 브리프 '
            f'<span class="pn-count">{issue["visibleDate"][5:]}</span></h2><div class="pn-body"><div class="pn-list">{"".join(rows)}</div></div>'
            f'<a class="pn-more" href="/brief/">{more}</a></section>')


def _home_span(page: str) -> tuple[int, int]:
    return _between(page, '<section id="brief" ', "</section>", "today's panel on the first page")


def _has_shortcut(page: str) -> bool:
    """Releases since 2026-12-31 have no Brief shortcut on the first page."""
    return "<div>브리프<small>" in page


def _shortcut(issue: dict) -> str:
    return f"<div>브리프<small>{issue['visibleDate']} · 기사 {len(issue['articles'])}건</small></div>"


def home_page(page: str, old: dict, issue: dict) -> str:
    start, end = _home_span(page)
    page = page[:start] + home_panel(issue) + page[end:]
    if not _has_shortcut(page):
        return page
    return _one(page, _shortcut(old), _shortcut(issue), "Brief shortcut on the first page")


# --- search ------------------------------------------------------------------------------------------

AMP_PHRASE = re.compile(r"[A-Za-z0-9가-힣]+(?:\s*&\s*[A-Za-z0-9가-힣]+)+")


def search_entry(article: dict, visible: str) -> dict:
    """One article's search row. A new article has no summary, so only its headline is searched."""
    entry = {"t": "기사", "n": article["title"], "u": article["url"], "s": article["source"], "d": visible}
    names = " ".join([*(article.get("gpNames") or []), *(article.get("lpNames") or [])])
    refs = [x["url"] for x in [*(article.get("gpProfileLinks") or []), *(article.get("lpProfileLinks") or [])]]
    # 'M&A' is found typed without its '&' too.
    phrases = dict.fromkeys(AMP_PHRASE.findall(" ".join((entry["n"], entry["s"], names))))
    plain = [re.sub(r"\s*&\s*", " ", m) for m in phrases]
    names = " ".join([*filter(None, [names]), *(m for m in plain if m.lower().replace(" ", "") not in names.lower().replace(" ", ""))])
    if names:
        entry["k"] = names
    if refs:
        entry["r"] = list(dict.fromkeys(refs))
    return entry


def _index_text(rows: list[dict]) -> str:
    return "[\n" + ",\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in rows) + "\n]\n"


def search_files(recent: str, past: str, issue: dict, gone: dict | None) -> tuple[str, str]:
    rows, older = json.loads(recent), json.loads(past)
    at = next((n for n, r in enumerate(rows) if r["t"] == "기사"), len(rows))
    rows[at:at] = [search_entry(a, issue["visibleDate"]) for a in issue["articles"]]
    if gone:
        moved = [r for r in rows if r["t"] == "기사" and r.get("d") == gone["visibleDate"]]
        if len(moved) != len(gone["articles"]):
            raise OverlayError(f"search holds {len(moved)} of {len(gone['articles'])} articles of {gone['reportDate']}")
        rows = [r for r in rows if not (r["t"] == "기사" and r.get("d") == gone["visibleDate"])]
        older = moved + older
    return _index_text(rows), _index_text(older)


# --- related articles on manager, institution and program pages ----------------------------------------

ROW = re.compile(r"<article\b[^>]*>.*?</article>", re.S)
PAGE_MORE = ('<button type="button" class="pn-page-more" data-step="20" onclick="const s=+this.dataset.step,'
             "r=[...this.closest('details').querySelectorAll('[data-pn-later]')];r.slice(0,s).forEach((e)=>e.removeAttribute('data-pn-later'));"
             "const n=r.length-s;if(n>0)this.textContent=n>s?s+'건 더 보기 · 남은 '+n.toLocaleString()+'건':n+'건 더 보기';else this.hidden=true\">{}</button>")
PAGE_MORE_ANY = re.compile(r'<button (?:hidden )?type="button" class="pn-page-more".*?</button>', re.S)


def _more(left: int) -> str:
    return f"{STEP}건 더 보기 · 남은 {left:,}건" if left > STEP else f"{left:,}건 더 보기"


def panel_span(page: str) -> tuple[int, int] | None:
    """The related-article panel ('news' on a manager's page, 'briefs' on the institutions' pages)."""
    found = re.search(r'<section id="(?:news|briefs)" class="pn-panel', page)
    if not found:
        return None
    end = page.find("</section>", found.start())
    if end < 0:
        raise OverlayError("related-article panel has no end")
    return found.start(), end + len("</section>")


FOLD_WORDS = re.compile(r"기사 (?:[\d,]+|\{n\})건 (모두 보기|더 보기)")
ISSUE_LABEL = re.compile(r'([?&]date=(\d{4})-(\d\d)-(\d\d)"[^>]*>)(?:\d{4}\.)?\3\.\4 브리프')


def fold_tail(panel: str) -> tuple[str, str]:
    """(the close button and focus script that end a fold, the words of its label), as the site has them."""
    if "<details" not in panel:
        return "", ""
    fold = panel[panel.index("<details"):]
    words = set(FOLD_WORDS.findall(fold))
    if len(words) != 1:
        raise OverlayError(f"the fold of related articles is labelled {sorted(words) or 'in new words'}")
    tail = panel[panel.rindex("</article></div>") + len("</article></div>"):panel.rindex("</details>")]
    return PAGE_MORE_ANY.sub("", tail, count=1), words.pop()


def issue_label(day: str, year: str) -> str:
    """'01.04 브리프'; an issue of another year says so: '2026.12.31 브리프'."""
    return (day[5:] if day[:4] == year else day).replace("-", ".") + " 브리프"


def label_years(panel: str, year: str) -> str:
    """Every row's issue named as in the given year, so no '12.31' of last year stands under a '01.04'."""
    return ISSUE_LABEL.sub(lambda m: m[1] + issue_label(f"{m[2]}-{m[3]}-{m[4]}", year), panel)


def draw_panel(panel: str, new_rows: list[str], fold: tuple[str, str]) -> str:
    """The panel with new_rows in front of its own rows; with none, exactly the panel again."""
    tail, words = fold
    head, _, _ = panel.partition('<div class="pn-list">')
    listed = 'data-pn-i="' in panel                      # an institution's list numbers its rows by kind
    rows = []
    for row in ROW.findall(panel):
        kind = re.search(r' data-kind="([^"]*)"', row[:row.index(">")])
        rows.append((kind.group(1) if kind else "", re.sub(r"^<article(?: data-pn-later)?(?: data-kind=\"[^\"]*\" data-pn-i=\"\d+\")?", "<article", row)))
    rows = [("", row) for row in new_rows] + rows
    total, chips = len(rows), "pn-kinds" in head
    drawn = [row.replace("<article", f'<article data-kind="{kind}" data-pn-i="{n}"', 1) if listed else row
             for n, (kind, row) in enumerate(rows)]
    head, count = re.subn(r'<span class="pn-count">[\d,]+건</span>', f'<span class="pn-count">{total:,}건</span>', head)
    if count != 1:
        raise OverlayError("related-article panel has no count")
    out = f'{head}<div class="pn-list">{"".join(drawn[:PANEL_FIRST])}</div></div>'
    rest = drawn[PANEL_FIRST:]
    if rest:
        if not tail:
            raise OverlayError("no fold to copy for a longer related-article panel")
        left = len(rest) - STEP
        rest = [row if n < STEP else row.replace("<article", "<article data-pn-later", 1) for n, row in enumerate(rest)]
        button = PAGE_MORE.format(_more(left)) if left > 0 else PAGE_MORE.format("").replace("<button ", "<button hidden ", 1) if chips else ""
        label = f"기사 {total if words == '모두 보기' else len(rest):,}건 {words}"   # all of them, or those that open
        summary = (f'<span class="pn-js">{_more(len(rest)) if len(rest) > STEP else label}</span><span class="pn-nojs">{label}</span>'
                   if len(rest) > STEP or chips else label)
        attrs = f' data-label="기사 {{n}}건 {words}"' if listed else ""
        out += (f'<details class="pn-more pn-paged"{attrs}><summary>{summary}</summary><div class="pn-list">{"".join(rest)}</div>'
                f"{button}{tail}</details>")
    return out + "</section>"


def related_row(article: dict, day: str, manager: bool) -> str:
    return (f'<article class="pn-article"{" data-profile-activity=" + chr(34) + "news" + chr(34) if manager else ""}>'
            f'<p class="pn-article-meta pn-has-toggle"><span class="pn-meta-text">{h(article["source"])}</span>'
            f'<span class="pn-toggles"><a href="/brief/?date={day}">{issue_label(day, day[:4])}</a></span></p>'
            f'<h3 class="pn-article-title">{_link(article["url"], h(article["title"]))}</h3></article>')


def _shape(row: str) -> str:
    """A row's tags and classes without its words, addresses and place in the list."""
    row = re.sub(r' (?:data-pn-later|data-kind="[^"]*"|data-pn-i="\d+")', "", row)
    return re.sub(r">[^<]+", ">", re.sub(r' href="[^"]*"', "", row))


def known_row(panel: str, manager: bool) -> bool:
    """Whether a new row would look like the panel's own rows that name their issue."""
    own = {_shape(row) for row in ROW.findall(panel) if ISSUE_LABEL.search(row)}
    new = related_row({"source": "x", "url": "https://x.example/", "title": "x"}, "2026-01-01", manager)
    return not own or _shape(new) in own


def related_pages(issue: dict) -> dict[str, list[dict]]:
    """page path -> the issue's articles that link to it, in the order its panel lists them."""
    pages: dict[str, list[dict]] = {}
    for a in issue["articles"]:
        for x in [*(a.get("gpProfileLinks") or []), *(a.get("lpProfileLinks") or []), *(a.get("programLinks") or [])]:
            rows = pages.setdefault(x["url"].lstrip("/"), [])
            if a not in rows:
                rows.append(a)
    return {page: sorted(rows, key=lambda a: a["url"], reverse=True) for page, rows in sorted(pages.items())}


# --- the new issue -----------------------------------------------------------------------------------

MOVED = re.compile(r'<meta http-equiv="refresh" content="0; url=(gp-\d+)\.html">')


def manager_page(number: str, read, files) -> str:
    """The number of the page a manager is shown on: its own, or the one its old page sends readers to."""
    for _ in range(3):
        path = f"gp/gp-{number}.html"
        if not number.isdigit() or path not in files:
            return ""
        moved = MOVED.search(read(path)[:2000])
        if not moved:
            return number
        number = moved.group(1)[3:]
    return ""


# A link must be one a reader of the headline can check. The archive also links a firm that only the
# article's text mentions; without the text that link cannot be told from a wrong one, so it is left out.
KIND_WORDS = re.compile(r"(?:인베스트먼트파트너스|에쿼티파트너스|프라이빗에쿼티|크레딧앤솔루션|인베스트먼트|파트너스|자산운용|투자증권|"
                        r"벤처투자|캐피탈|컴퍼니|투자|증권|PE|기금|공단|\s)+$")


def _spelling(text: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]", "", text.lower())


def name_table(read) -> dict[str, tuple[set[str], set[str]]]:
    """page address -> (full names, short names), from the site's search. A short name two firms
    share ('IMM', '한국') belongs to neither."""
    table, owners = {}, {}
    for row in json.loads(read("search-index.json")):
        if row["t"] not in ("운용사", "출자기관"):
            continue
        full = {_spelling(n) for n in (row["n"], row.get("a", ""), re.sub(r"^(?:한국|대한)", "", row["n"]))}
        short = {_spelling(KIND_WORDS.sub("", n)) for n in (row["n"], row.get("a", ""))}
        table[row["u"]] = ({n for n in full if len(n) >= 3}, {n for n in short if len(n) >= 2})
        for n in table[row["u"]][1]:
            owners.setdefault(n, set()).add(row["u"])
    return {url: (full, {n for n in short if len(owners[n]) == 1}) for url, (full, short) in table.items()}


def named_in(title: str, url: str, table: dict) -> bool:
    full, short = table.get(url, (set(), set()))
    return any(n in _spelling(title) for n in full | short)


def _headline(article: dict) -> str:
    return re.sub(r"\W", "", str(article.get("title") or "")).lower()


def new_issue(raw: dict, *, read, files, earlier: list[dict]) -> tuple[dict, dict]:
    """(stored issue, issue as shown) from the daily archive: headlines and links only.

    earlier: every issue before this one, of the site and of the daily archive. An article one of them
    carried, by address or headline, is left out, also when a person took it off the site. When that is
    half of the issue or more, the archive has sent old news under a new date, and nothing is made of it.
    (No article came twice in the 240 issues up to 2026-12-30.)
    A link whose page the site does not have is left out."""
    day = str(raw.get("reportDate") or "")
    if not DAY.fullmatch(day) or date.fromisoformat(day).isoformat() != day:
        raise OverlayError(f"bad issue date {day!r}")
    before = [a for i in earlier for a in i.get("articles") or []]
    seen, headlines = {str(a.get("url") or "") for a in before}, {_headline(a) for a in before} - {""}
    articles = raw.get("articles") or []
    old = sum(" ".join(str(a.get("url") or "").split()) in seen or _headline(a) in headlines for a in articles)
    if old * 2 >= len(articles) and old:
        raise OverlayError(f"{day}: {old} of {len(articles)} articles were in earlier issues; the daily archive looks old")
    stored, names = [], name_table(read)
    for item in articles:
        title, source, url = (" ".join(str(item.get(k) or "").split()) for k in ("title", "source", "url"))
        if not title or not source or not re.fullmatch(r"https?://[^\s\"'<>\\]+", url):
            raise OverlayError(f"{day}: an article without a headline, outlet or address")
        if url in seen or _headline(item) in headlines:
            continue
        seen.add(url)
        a = {k: copy.deepcopy(item[k]) for k in ARTICLE_FIELDS if k in item}
        a.update(title=title, source=source, url=url, summaryText="", summaryLines=[], rank=len(stored))
        a["gpProfileLinks"] = [{"id": str(x["id"]), "name": str(x.get("name") or ""), "url": f"/gp/gp-{x['id']}.html"}
                               for x in item.get("gpProfileLinks") or []
                               if (page := manager_page(str(x.get("id") or ""), read, files)) and named_in(title, f"/gp/gp-{page}.html", names)]
        a["lpProfileLinks"] = [{"code": x["code"], "name": x["name"], "url": f"/lp/institution-{x['code']}.html"}
                               for x in item.get("lpProfileLinks") or []
                               if re.fullmatch(r"[a-z0-9_-]+", str(x.get("code") or "")) and f"lp/institution-{x['code']}.html" in files
                               and named_in(title, f"/lp/institution-{x['code']}.html", names)]
        a["programLinks"] = []                      # a person's to add
        for links, field in (("gpProfileLinks", "gpNames"), ("lpProfileLinks", "lpNames")):
            left_out = {x.get("name") for x in item.get(links) or []} - {x["name"] for x in a[links]}
            a[field] = [n for n in a.get(field) or [] if n not in left_out]
        stored.append(a)
    if not stored:
        raise OverlayError(f"{day}: no new article")
    issue = {"reportDate": day, "visibleDate": day.replace("-", "."), "basis": str(raw.get("basis") or ""),
             "articleCount": len(stored), "articles": stored}
    shown = copy.deepcopy(issue)
    managers = {r["u"]: r["n"] for r in json.loads(read("search-index.json")) if r["t"] == "운용사"}
    for a in shown["articles"]:
        links = []
        for x in a["gpProfileLinks"]:
            number = manager_page(x["id"], read, files)
            links.append({**x, "id": number, "name": managers.get(f"/gp/gp-{number}.html", x["name"]), "url": f"/gp/gp-{number}.html"})
        if [x["name"] for x in links] != [x["name"] for x in a["gpProfileLinks"]]:
            a["searchTerms"] = [*(a.get("searchTerms") or []), *(x["name"] for x in links)]
        a["gpProfileLinks"] = links
    first = lead_story(stories(shown["articles"]))[0]
    for a in shown["articles"]:
        if a is first:
            a["lead"] = True
        a["summaryShown"] = ""
    return issue, shown


# --- all of it ---------------------------------------------------------------------------------------

def add_issue(read, files, stored: dict, shown: dict) -> tuple[dict[str, str], list[str]]:
    """(path -> new text, notes). read(path) gives a file's text; files is every path of the site."""
    out: dict[str, str] = {}
    notes: list[str] = []
    old = page_issues(read("brief/index.html"))[0]
    archive = json.loads(read("brief/archive.json"))
    if archive[0]["reportDate"] != old["reportDate"] or shown["reportDate"] <= old["reportDate"]:
        raise OverlayError("the site's newest issue is not older than the new one")
    out["brief/index.html"], gone = brief_page(read("brief/index.html"), shown)
    out["brief/archive.json"] = _stored_json([stored, *archive])
    health = json.loads(read("brief/health.json"))
    health.update(report_date=shown["reportDate"], issue_count=len(archive) + 1, article_count=len(shown["articles"]))
    out["brief/health.json"] = json.dumps(health, ensure_ascii=False)
    if gone:
        path = f"brief/past/{gone['reportDate'][:7]}.json"
        month = json.loads(read(path)) if path in files else []
        out[path] = _stored_json([gone, *month])
    out["index.html"] = home_page(read("index.html"), old, shown)
    out["search-index.json"], out["search-index-past.json"] = search_files(read("search-index.json"), read("search-index-past.json"), shown, gone)
    spare = ("", "")
    for path, rows in related_pages(shown).items():
        if path not in files:
            raise OverlayError(f"no page {path}")
        page = read(path)
        span = panel_span(page)
        if not span:
            notes.append(f"{path}: no related-article panel yet; {len(rows)} article(s) wait for the next full build")
            continue
        panel = page[span[0]:span[1]]
        shown_already = {m.replace("&amp;", "&") for m in re.findall(r'<h3 class="pn-article-title"><a href="([^"]+)"', panel)}
        rows = [a for a in rows if a["url"] not in shown_already]
        if not rows:
            continue
        own = fold_tail(panel)
        if not own[0] and not spare[0]:
            spare = next((t for p in sorted(files) if p.startswith("gp/gp-") for q in [read(p)] for s in [panel_span(q)] if s
                          for t in [fold_tail(q[s[0]:s[1]])] if t[0]), ("", ""))
        new = draw_panel(panel, [related_row(a, shown["reportDate"], path.startswith("gp/")) for a in rows], own if own[0] else spare)
        new = label_years(new, shown["reportDate"][:4])
        out[path] = page[:span[0]] + new + page[span[1]:]
    return out, notes


def self_check(read, files) -> None:
    """The newest published issue drawn again must be what the site shows."""
    page = read("brief/index.html")
    issues, start, end = _script_value(page, DATA_MARK)
    newest = issues[0]
    problems = []
    if page[start:end] != _script_json(issues):
        problems.append("Brief data format")
    if page[slice(*_noscript_span(page))] != noscript(newest):
        problems.append("Brief headline list")
    archive_text = read("brief/archive.json")
    archive = json.loads(archive_text)
    if _stored_json(archive) != archive_text:
        problems.append("Brief archive format")
    if [i["reportDate"] for i in archive[:RECENT]] != [i["reportDate"] for i in issues]:
        problems.append("Brief page and archive hold different issues")
    first = next((a["url"] for a in newest["articles"] if a.get("lead")), None)
    if lead_story(stories(newest["articles"]))[0]["url"] != first:
        problems.append("lead story rule")
    # A lead may carry a line made from the deal ledger, or a summary; the rest of the panel must agree.
    plain = lambda html: re.sub(r'<p class="(?:lede|pn-article-meta pn-clip)">.*?</p>', "", html, flags=re.S)
    home = read("index.html")
    if plain(home[slice(*_home_span(home))]) != plain(home_panel(newest)):
        problems.append("today's panel on the first page")
    if _has_shortcut(home) and home.count(_shortcut(newest)) != 1:
        problems.append("Brief shortcut on the first page")
    for name in ("search-index.json", "search-index-past.json"):
        if _index_text(json.loads(read(name))) != read(name):
            problems.append(f"{name} format")
    rows = {r["u"]: r for r in json.loads(read("search-index.json")) if r["t"] == "기사" and r.get("d") == newest["visibleDate"]}
    drop = lambda r: {k: v for k, v in r.items() if k not in ("x", "p")}
    if {u: drop(r) for u, r in rows.items()} != {a["url"]: search_entry(a, newest["visibleDate"]) for a in newest["articles"]}:
        problems.append("search rows")
    for path in related_pages({"articles": [a for i in issues for a in i["articles"]]}):
        span = panel_span(read(path)) if path in files else None
        if span:
            panel = read(path)[span[0]:span[1]]
            if draw_panel(panel, [], fold_tail(panel)) != panel:
                problems.append(f"related articles on {path}")
            if not known_row(panel, path.startswith("gp/")):
                problems.append(f"rows of related articles on {path}")
    if problems:
        raise OverlayError("the site is drawn differently now: " + "; ".join(problems[:8]))
