"""Collect the Teachers' Mutual Aid Association's official PEF notices.

New result notices are review candidates.  Only hash-bound, manually reviewed
sources may alter the public program or GP list.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import io
import json
import re
import time
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
try:
    from .ktcu_listing import parse_rows, last_page
except ImportError:
    from ktcu_listing import parse_rows, last_page
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlparse
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[3]
BASE = "https://www.ktcu.or.kr"
LIST = BASE + "/PPW-CSB-000101?srchKey=sj&srchText=PEF"
SEARCH_TERMS = ("PEF", "블라인드", "운용사", "펀드")
MAX_LIST_PAGES = 10
REVIEW = ROOT / "data/ktcu_program_review.json"
HISTORY_REGISTRY = ROOT / "data/ktcu_history_reviews.json"
PROGRAM_ID = "ktcu-2026-blind-pef"
# 2026-12-04 user decision: a blind 경영참여형/기관전용 PEF call limited to
# managers with a domestic office is domestic PE even without a region clause.
HISTORY_REQUIRED_FACTS = {"commitment_amount", "manager_count", "blind", "vehicle",
                          "venture_excluded", "domestic_office", "deadline"}


def _clean(value):
    return re.sub(r"\s+", " ", value).strip()


class NoticePage(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.title = []
        self.date = []
        self.body = []
        self.attachments = []
        self.link = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = set(attrs.get("class", "").split())
        zone = self.stack[-1][1] if self.stack else None
        if "notice-tit" in classes:
            zone = "heading"
        elif "notice-cont" in classes:
            zone = "body"
        elif zone == "heading" and tag == "h3":
            zone = "title"
        elif zone == "heading" and "date" in classes:
            zone = "date"
        if tag == "a" and "/comm/getFile?" in attrs.get("href", ""):
            self.link = attrs["href"]
        if tag in ("br", "p", "li", "tr", "div") and zone == "body":
            self.body.append("\n")
        if tag not in ("br", "img", "input", "meta", "link", "hr", "source", "wbr"):
            self.stack.append((tag, zone))

    def handle_endtag(self, tag):
        if tag == "a" and self.link:
            self.attachments.append((self.link, _clean(getattr(self, "link_text", ""))))
            self.link = None
            self.link_text = ""
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, value):
        zone = self.stack[-1][1] if self.stack else None
        if zone == "title":
            self.title.append(value)
        elif zone == "date":
            self.date.append(value)
        elif zone == "body":
            self.body.append(value)
        if self.link:
            self.link_text = getattr(self, "link_text", "") + value


def parse_notice(source_id, raw):
    page = NoticePage()
    page.feed(raw.decode("utf-8"))
    title, date, body = _clean(" ".join(page.title)), _clean(" ".join(page.date)), _clean(" ".join(page.body))
    if not title or not re.fullmatch(r"20\d\d-\d\d-\d\d", date) or len(body) < 30:
        raise ValueError(f"Invalid KTCU notice {source_id}")
    digest = hashlib.sha256(json.dumps([title, date, body], ensure_ascii=False).encode()).hexdigest()
    return {"source_id": str(source_id), "url": f"{BASE}/PPW-CSB-000101/{source_id}",
            "title": title, "date": date, "body": body, "sha256": digest,
            "attachments": [{"url": urljoin(BASE, path), "name": name} for path, name in page.attachments]}


def _pe_candidate_title(title):
    """Broad discovery only; a matching title never approves PE scope."""
    upper = title.upper()
    return ("PEF" in upper or ("블라인드" in title and "펀드" in title)
            or (any(t in title for t in ('운용사','펀드')) and any(t in title for t in ('모집','선정','출자'))))


def _current_program_title(title):
    return "2026" in title and "블라인드" in title and "PEF" in title.upper()


def _history_recipes():
    if not HISTORY_REGISTRY.exists():
        return []
    payload = json.loads(HISTORY_REGISTRY.read_text())
    if payload.get("kind") != "ktcu_history_reviews_v1":
        raise ValueError("Unexpected KTCU history review registry")
    return payload["programs"]


def _history_sources():
    return {str(source["source_id"]): source for recipe in _history_recipes() for source in recipe["sources"]}


def _squash(text):
    return re.sub(r"\s+", "", text or "")


def _history_project_one(recipe, by_id, checked_at):
    """Rebuild one reviewed past recruitment from hash-pinned originals only."""
    if not HISTORY_REQUIRED_FACTS <= {fact["field"] for fact in recipe["facts"]}:
        raise ValueError("교직원공제회 과거 공고 필수 검토 근거 누락")
    sources = {}
    for approved in recipe["sources"]:
        n = by_id.get(str(approved["source_id"]))
        if not n:
            raise ValueError(f"교직원공제회 공식 공고 {approved['source_id']} 수집 실패")
        actual = hashlib.sha256(json.dumps([n["title"], n["date"], n["body"]], ensure_ascii=False).encode()).hexdigest()
        if (n["title"] != approved["title"] or n["date"] != approved["date"]
                or actual != approved["sha256"] or n.get("sha256") != approved["sha256"]):
            raise ValueError(f"교직원공제회 공식 공고 {approved['source_id']} 원문 변경")
        if n.get("attachment_hashes", {}) != approved["attachment_hashes"]:
            raise ValueError(f"교직원공제회 공식 공고 {approved['source_id']} 첨부 변경 또는 누락")
        if approved["event"] != "모집 공고" or n["date"][:4] != recipe["year"]:
            raise ValueError("교직원공제회 과거 공고 단계·연도 불일치")
        sources[str(approved["source_id"])] = (approved, n)
    for fact in recipe["facts"]:
        approved, n = sources[str(fact["source_id"])]
        location = fact["location"]
        if location != "body" and location not in approved["attachment_hashes"]:
            raise ValueError(f"{fact['field']} 근거 첨부가 검토 원문에 없음")
        text = n["body"] if location == "body" else n.get("attachment_texts", {}).get(location, "")
        if not fact["quote"] or _squash(fact["quote"]) not in _squash(text):
            raise ValueError(f"교직원공제회 검토 문구 변경: {fact['field']}")
    approved, n = next(iter(sources.values()))
    p = copy.deepcopy(recipe["program"])
    if not str(p.get("deadline", "")).startswith(recipe["year"]):
        raise ValueError("교직원공제회 접수 마감 연도 불일치")
    p.update({"id": recipe["id"], "institution_id": "ktcu", "institution_name": "한국교직원공제회",
              "asset_scope": "PE", "selected_gps": [], "applicants_gps": [], "shortlisted_gps": [],
              "events": [{"date": n["date"], "type": "모집 공고", "title": n["title"], "url": n["url"]}],
              "schedule_stages": [
                  {"stage": "announcement", "label": "모집 공고", "original_label": "모집 공고", "date": n["date"],
                   "precision": "date", "status": "confirmed", "source_url": n["url"]},
                  {"stage": "application", "label": "접수 마감", "original_label": "제안서 접수 마감",
                   "date": p["deadline"], "precision": "datetime", "status": "announced_deadline",
                   "source_url": n["url"]}],
              "status": "접수 마감" if datetime.fromisoformat(checked_at) >= datetime.fromisoformat(p["deadline"]) else "모집 공고",
              "checked_at": checked_at, "collection_checked_at": checked_at,
              "review_evidence": recipe["facts"]})
    return p


def _history_project(notices, checked_at):
    by_id = {str(n["source_id"]): n for n in notices}
    programs, holds = [], []
    for recipe in _history_recipes():
        try:
            programs.append(_history_project_one(recipe, by_id, checked_at))
        except (ValueError, KeyError, TypeError, IndexError) as error:
            holds.append({"program_id": recipe["id"], "reason": str(error)})
    return programs, holds


def discovery_candidates(notices):
    approved = {str(s["source_id"]) for s in json.loads(REVIEW.read_text())["sources"]} | set(_history_sources())
    return [{"institution_id": "ktcu", "source_id": n["source_id"], "title": n["title"],
             "date": n["date"], "url": n["url"]}
            for n in notices if n["source_id"] not in approved and not _current_program_title(n["title"])]


def project(notices, checked_at, seed_program=None):
    programs, holds = _project_current(notices, checked_at, seed_program)
    history_programs, history_holds = _history_project(notices, checked_at)
    return programs + history_programs, holds + history_holds


def _project_current(notices, checked_at, seed_program=None):
    recipe = json.loads(REVIEW.read_text())
    seed = seed_program or next(p for p in json.loads((ROOT / "data/lp_programs_pilot.json").read_text())["programs"]
                                if p["id"] == PROGRAM_ID)
    found = {str(n["source_id"]): n for n in notices}
    approved = recipe["sources"]
    holds = []
    for source in approved:
        n = found.get(str(source["source_id"]))
        actual_hash = (hashlib.sha256(json.dumps([n["title"], n["date"], n["body"]], ensure_ascii=False).encode()).hexdigest()
                       if n and all(k in n for k in ("title", "date", "body")) else None)
        if not n or n.get("sha256") != actual_hash or any(n.get(k) != source[k] for k in ("url", "title", "date", "sha256")):
            holds.append({"program_id": PROGRAM_ID, "reason": "검토된 교직원공제회 원문 변경 또는 누락"})
            return [], holds
        for file_name, digest in source.get("attachment_hashes", {}).items():
            if n.get("attachment_hashes", {}).get(file_name) != digest:
                holds.append({"program_id": PROGRAM_ID, "reason": "검토된 교직원공제회 첨부 변경 또는 누락"})
                return [], holds
        for quote in source.get("body_quotes", []):
            if quote not in n["body"]:
                holds.append({"program_id": PROGRAM_ID, "reason": "교직원공제회 핵심 조건 문구 변경"})
                return [], holds
        for quote in source.get("attachment_quotes", []):
            if quote not in n.get("attachment_text", ""):
                holds.append({"program_id": PROGRAM_ID, "reason": "교직원공제회 PDF 조건 확인 실패"})
                return [], holds
    if any(n["source_id"] not in {s["source_id"] for s in approved}
           and _current_program_title(n["title"]) for n in notices):
        return [], [{"program_id": PROGRAM_ID, "reason": "교직원공제회 새 단계 공고 연결·GP 명단 검토 필요"}]
    program = copy.deepcopy(seed)
    program["status"] = "접수 마감" if datetime.fromisoformat(checked_at) >= datetime.fromisoformat(program["deadline"]) else "접수 중"
    program["events"] = [e for e in program["events"] if e["type"] != "공고상 접수 마감"]
    program["selected_gps"] = []
    program["shortlisted_gps"] = []
    program["applicants_gps"] = []
    stage_names = {"접수 현황": ("application", "접수 현황"),
                   "서류심사 결과": ("screening", "1차 심사 결과"),
                   "최종 선정": ("selection", "최종 선정")}
    for source in approved:
        event = source.get("event", "모집 공고")
        if event == "모집 공고":
            continue
        if event not in stage_names:
            raise ValueError("Unknown reviewed KTCU stage")
        n = found[str(source["source_id"])]
        names = source.get("manager_names", [])
        if len(names) != len(set(names)) or any(name not in n["body"] + " " + n.get("attachment_text", "")
                                                   for name in names):
            holds.append({"program_id": PROGRAM_ID, "reason": "교직원공제회 단계별 GP 명단 근거 불일치"})
            return [], holds
        program["events"].append({"date": n["date"], "type": event, "title": n["title"], "url": n["url"]})
        stage, label = stage_names[event]
        program["schedule_stages"] = [s for s in program["schedule_stages"] if s["stage"] != stage or s["status"] == "announced_deadline"]
        program["schedule_stages"].append({"stage": stage, "label": label, "original_label": event,
                                            "date": n["date"], "precision": "day", "status": "confirmed",
                                            "source_url": n["url"], "detail": f"{len(names)}개 팀" if names else None})
        if event == "접수 현황":
            program["applicants_gps"] = names
            program["status"] = "심사 중"
        elif event == "서류심사 결과":
            if program["applicants_gps"] and not set(names) <= set(program["applicants_gps"]):
                holds.append({"program_id": PROGRAM_ID, "reason": "교직원공제회 서류 통과 GP가 접수 명단과 다름"})
                return [], holds
            program["shortlisted_gps"] = names
            program["status"] = "심사 중"
        else:
            prior = program["shortlisted_gps"] or program["applicants_gps"]
            if prior and not set(names) <= set(prior):
                holds.append({"program_id": PROGRAM_ID, "reason": "교직원공제회 최종 GP가 앞 단계 명단과 다름"})
                return [], holds
            if not names:
                holds.append({"program_id": PROGRAM_ID, "reason": "교직원공제회 선정 결과에 GP 명단 없음"})
                return [], holds
            program["selected_gps"] = [{"id": "ktcu-" + hashlib.sha256(name.encode()).hexdigest()[:16],
                                        "name": name, "source_url": n["url"], "asset_scope": "PE"}
                                       for name in names]
            program["status"] = "선정 완료"
    program["checked_at"] = checked_at
    program["collection_checked_at"] = checked_at
    return [program], holds


def link_suggestions(notices, title):
    approved_ids = {s["source_id"] for s in json.loads(REVIEW.read_text())["sources"]}
    return [{"source_id": n["source_id"], "title": n["title"], "date": n["date"], "url": n["url"],
             "stage": "후속 공고", "programs": [{"id": PROGRAM_ID, "title": title}],
             "sha256": n["sha256"], "attachment_hashes": n.get("attachment_hashes", {})}
            for n in notices if n["source_id"] not in approved_ids and _current_program_title(n["title"])]


def _history_notice(source_id, approved, fetch):
    """Re-read one reviewed past notice and its named offering files (HWP/PDF)."""
    try:
        from .lp_attachment_text import extract_attachment
    except ImportError:
        from lp_attachment_text import extract_attachment
    notice = parse_notice(source_id, fetch(f"{BASE}/PPW-CSB-000101/{source_id}"))
    names = set(approved.get("attachment_hashes", {}))
    notice["attachment_hashes"], notice["attachment_texts"] = {}, {}
    for attachment in notice["attachments"]:
        if attachment["name"] not in names:
            continue
        raw = fetch(attachment["url"])
        # Download tokens rotate; the file name and content hash are the identity.
        notice["attachment_hashes"][attachment["name"]] = hashlib.sha256(raw).hexdigest()
        notice["attachment_texts"][attachment["name"]] = extract_attachment(raw)["text"]
    notice["attachments"] = [{"name": a["name"]} for a in notice["attachments"]]
    return notice


def _get(url):
    if urlparse(url).scheme != 'https' or urlparse(url).hostname != 'www.ktcu.or.kr':
        raise ValueError('Unexpected KTCU source')
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=25) as response:
                if urlparse(response.geturl()).hostname != 'www.ktcu.or.kr':
                    raise ValueError('KTCU redirected outside official host')
                _get.last = {'status': getattr(response, 'status', None), 'final_url': response.geturl()}
                return response.read()
        except HTTPError as error:
            if error.code not in (408, 429, 500, 502, 503, 504) or attempt == 2:
                raise
        except (URLError, TimeoutError, ConnectionError):
            if attempt == 2:
                raise
        time.sleep(attempt + 1)


def collect(seed_program, checked_at, fetch=None):
    fetch = fetch or _get
    ids = {}
    end = datetime.fromisoformat(checked_at.replace('Z','+00:00'))
    if end.tzinfo is None:
        raise ValueError('KTCU checked_at must include timezone')
    end = end.astimezone(ZoneInfo('Asia/Seoul')).date()
    start = end - timedelta(days=364)
    for term in SEARCH_TERMS:
        seen = set()
        for page_no in range(1, MAX_LIST_PAGES + 1):
            url = f"{BASE}/PPW-CSB-000101?" + urlencode({"srchKey": "sj", "srchText": term, "curPage": page_no})
            listing = fetch(url).decode("utf-8")
            rows = parse_rows(listing,url)
            final = last_page(listing,url)
            for row in rows:
                if start.isoformat() <= row['date'] <= end.isoformat():
                    source_id=row['source_id'].split(':',1)[1]
                    if source_id in ids and any(ids[source_id][k]!=row[k] for k in ('title','date')):
                        raise ValueError('Conflicting KTCU listing metadata')
                    ids[source_id]=row
            regular=[r for r in rows if not r['pinned']]
            if not rows or (final is not None and page_no==final) or (regular and all(r['date']<start.isoformat() for r in regular)):
                break
            fresh={r['source_id'] for r in regular}-seen
            if not fresh:
                raise ValueError(f"KTCU official {term} listing pagination did not advance")
            seen.update(r['source_id'] for r in regular)
        else:
            raise ValueError(f"KTCU official {term} listing exceeded {MAX_LIST_PAGES} pages")
    recipe = json.loads(REVIEW.read_text())
    selected = {str(source["source_id"]) for source in recipe["sources"]}
    history = _history_sources()
    selected |= set(history)
    for source_id, row in ids.items():
        if _pe_candidate_title(row['title']):
            selected.add(source_id)
    notices = []
    approved_by_id = {s["source_id"]: s for s in recipe["sources"]}
    history_holds = []
    for source_id in sorted(selected, key=int):
        if source_id in history and source_id not in ids:
            # A past reviewed notice must not stop the current program's run;
            # the publisher keeps the last verified copy when this read fails.
            try:
                notices.append(_history_notice(source_id, history[source_id], fetch))
            except Exception as error:
                history_holds.append({'source_id': source_id, 'url': f"{BASE}/PPW-CSB-000101/{source_id}",
                                      'reason': f'교직원공제회 과거 검토 원문 재수집 실패: {type(error).__name__}'})
            continue
        notice = parse_notice(source_id, fetch(f"{BASE}/PPW-CSB-000101/{source_id}"))
        if source_id in ids and any(notice[k]!=ids[source_id][k] for k in ('title','date')):
            raise ValueError('KTCU listing/detail metadata differs')
        notice["attachment_hashes"] = {}
        if source_id in approved_by_id:
            names = set(approved_by_id[source_id].get("attachment_hashes", {}))
            for attachment in notice["attachments"]:
                if attachment["name"] not in names:
                    continue
                raw = fetch(attachment["url"])
                if not raw.startswith(b"%PDF"):
                    raise ValueError("Reviewed KTCU PDF invalid")
                notice["attachment_hashes"][attachment["name"]] = hashlib.sha256(raw).hexdigest()
                from pypdf import PdfReader
                notice["attachment_text"] = _clean(" ".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(raw)).pages))
        # Download tokens rotate on each page load; the notice is the stable
        # original link, while the verified filename and content hash persist.
        notice["attachments"] = [{"name": a["name"]} for a in notice["attachments"]]
        notices.append(notice)
    programs, holds = project(notices, checked_at, seed_program)
    holds.extend(history_holds)
    holds.extend({'source_id': n['source_id'], 'url': n['url'],
                  'reason': '신규 공고 PE 범위·첨부 검토 필요'}
                 for n in notices if n['source_id'] not in approved_by_id and n['source_id'] not in history
                 and not _current_program_title(n['title']))
    suggestions = link_suggestions(notices, seed_program["title"])
    return {"notices": notices, "programs": programs, "holds": holds,
            "link_suggestions": suggestions, "discovery_candidates": discovery_candidates(notices)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--failed-outline', type=Path,
                        help='where to keep the outline (tags, ids, classes, text lengths) of a page that failed to parse')
    args = parser.parse_args()
    checked_at = datetime.now(timezone.utc).isoformat()
    seed = next(p for p in json.loads((ROOT / 'data/lp_programs_pilot.json').read_text())['programs'] if p['id'] == PROGRAM_ID)
    try:
        from .lp_collection_failure import LastResponse, report as failure_report, write as write_report
    except ImportError:
        from lp_collection_failure import LastResponse, report as failure_report, write as write_report
    last = LastResponse(_get)
    try:
        result = {'checked_at': checked_at, **collect(seed, checked_at, fetch=last)}
    except Exception as error:
        # A failure report, not '공고 0건': the publication keeps stored KTCU data with this error.
        write_report(args.output, failure_report(checked_at, error, last, args.failed_outline, institution='교직원공제회',
                                                board_id='ulList', link_suggestions=[]))
        raise
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(args.output.suffix + '.tmp')
    temporary.write_text(json.dumps(result, ensure_ascii=False) + '\n')
    temporary.replace(args.output)
    print(json.dumps({'notices': len(result['notices']), 'programs': len(result['programs']), 'holds': len(result['holds'])}))


if __name__ == '__main__':
    main()
