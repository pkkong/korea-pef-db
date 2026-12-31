"""A new issue goes onto a finished site; everything published before stays as it is."""
import contextlib
import copy
import functools
import http.server
import importlib.util
import io
import json
import re
import shutil
import sys
import tempfile
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.newsletter.src import brief_site_overlay as overlay  # noqa: E402

spec = importlib.util.spec_from_file_location("publish_brief_issue", ROOT / "scripts/publish_brief_issue.py")
publish = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publish)

# The small site of these tests has no page scripts, so only the one test below opens a real browser.
REAL_BROWSER = publish.browser()
FIRST = date(2026, 3, 1)
CLOSE = '<button class="pn-foldclose">접기</button><script>focus()</script>'


def article(n, title, section="Deal", gp=(), lp=(), programs=()):
    return {"id": f"a{n}", "rank": 0, "section": section, "subCategory": "", "title": title, "source": "가나일보",
            "url": f"https://news.example/{n}", "summaryText": "", "summaryLines": [], "gpNames": [x[1] for x in gp],
            "gpProfileLinks": [{"id": i, "name": name, "url": f"/gp/gp-{i}.html"} for i, name in gp],
            "lpNames": [x[1] for x in lp], "programLinks": [{"id": p, "url": f"/lp/program-{p}.html"} for p in programs],
            "lpProfileLinks": [{"code": c, "name": name, "url": f"/lp/institution-{c}.html"} for c, name in lp], "searchTerms": []}


def issue(day, articles):
    day = str(day)
    return {"reportDate": day, "visibleDate": day.replace("-", "."), "basis": "", "articleCount": len(articles), "articles": articles}


def daily(day, articles):
    """As the daily archive has it: other addresses, and summaries that must not go out."""
    out = issue(day, copy.deepcopy(articles))
    for a in out["articles"]:
        a.update(summaryText="기사에서 그대로 옮긴 첫 문장이다. 둘째 문장도 있다.", summaryLines=["기사에서 그대로 옮긴 첫 문장이다."])
        for x in a["gpProfileLinks"] + a["lpProfileLinks"]:
            x["url"] = "https://old.example" + x["url"][3:]
    return out


def news_page(rows, manager=True):
    drawn = [overlay.related_row(a, d, manager) for a, d in rows]
    if not manager:
        drawn = [r.replace("<article", f'<article data-kind="" data-pn-i="{n}"', 1) for n, r in enumerate(drawn)]
    key = "news" if manager else "briefs"
    panel = (f'<section id="{key}" class="pn-panel"><h2 class="pn-title">관련 기사 <span class="pn-count">{len(rows)}건</span></h2>'
             f'<div class="pn-body"><div class="pn-list">{"".join(drawn[:5])}</div></div>')
    if drawn[5:]:
        label = ' data-label="기사 {n}건 모두 보기"' if not manager else ""
        panel += (f'<details class="pn-more pn-paged"{label}><summary>기사 {len(rows)}건 모두 보기</summary><div class="pn-list">'
                  f'{"".join(drawn[5:])}</div>{CLOSE}</details>')
    return f"<html><h1>회사</h1>{panel}</section><p>끝</p></html>"


def make_site(folder: Path, days=32, newest=None) -> list[dict]:
    issues = []
    for n in range(days):
        day = FIRST + timedelta(days=n)
        issues.insert(0, issue(day, [article(f"{n}-1", f"회사{n} 매각 본격화", gp=[("7", "가온파트너스")]),
                                     article(f"{n}-2", f"연금{n} 위탁 공고", "LP", lp=[("nps", "국민연금")])]))
    if newest:
        issues[0] = issue(issues[0]["reportDate"], newest)
    shown = copy.deepcopy(issues)
    for i in shown:
        for a in i["articles"]:
            a["summaryShown"] = ""
        overlay.lead_story(overlay.stories(i["articles"]))[0]["lead"] = True
    newest = shown[0]
    past = {}
    for i in shown[30:]:
        past.setdefault(i["reportDate"][:7], []).append(i)
    days_text = f"{newest['reportDate']}|" + ",".join([str(len(i["articles"])) for i in issues])
    brief = (f'<html><button id="briefDateLabel">{newest["visibleDate"]}</button><input id="briefDateInput" type="date" '
             f'value="{newest["reportDate"]}" min="{FIRST}" max="{newest["reportDate"]}">{overlay.noscript(newest)}<script>'
             f'{overlay.DATA_MARK}{overlay._script_json(shown[:30])};{overlay.DAYS_MARK}{overlay._script_json(days_text)};'
             f'{overlay.PAST_MARK}{overlay._script_json(sorted(past, reverse=True))};</script></html>')
    rows = [{"t": "운용사", "n": "가온PE", "u": "/gp/gp-8.html", "s": "", "a": "가온파트너스"},
            {"t": "운용사", "n": "나래파트너스", "u": "/gp/gp-9.html", "s": ""}, {"t": "운용사", "n": "나래캐피탈", "u": "/gp/gp-10.html", "s": ""},
            {"t": "출자기관", "n": "국민연금기금", "u": "/lp/institution-nps.html", "s": ""}]
    search = [overlay.search_entry(a, i["visibleDate"]) for i in shown[:30] for a in i["articles"]]
    older = [overlay.search_entry(a, i["visibleDate"]) for i in shown[30:] for a in i["articles"]]
    recent = [(i["articles"][0], i["reportDate"]) for i in shown[:7]]
    files = {
        "brief/index.html": brief, "brief/archive.json": overlay._stored_json(issues),
        "brief/health.json": json.dumps({"service": "brief", "report_date": newest["reportDate"], "issue_count": days, "article_count": 2}),
        **{f"brief/past/{month}.json": overlay._stored_json(items) for month, items in past.items()},
        "index.html": f'<html>{overlay.home_panel(newest)}<a href="/brief/">{overlay._shortcut(newest)}</a></html>',
        "search-index.json": overlay._index_text(rows + search), "search-index-past.json": overlay._index_text(older),
        "gp/gp-7.html": '<html><meta http-equiv="refresh" content="0; url=gp-8.html"></html>', "gp/gp-8.html": news_page(recent),
        "gp/gp-9.html": "<html><h1>기사 없는 회사</h1></html>",
        "lp/institution-nps.html": news_page([(i["articles"][1], i["reportDate"]) for i in shown[:6]], manager=False),
        "404.html": "<html>없음</html>"}
    for name, body in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(body.encode())
    for name in publish.SETTINGS:
        shutil.copyfile(publish.SETTINGS_DIR / name, folder / name)
    (folder / publish.MANIFEST).write_bytes(publish.build_manifest(folder))
    return issues


class PublishBriefIssue(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(publish, "browser", lambda: "")
        patch.start()
        self.addCleanup(patch.stop)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.base = self.tmp / "live"
        self.issues = make_site(self.base)
        self.day = str(FIRST + timedelta(days=32))
        self.new = daily(self.day, [
            article("n1", "가온, 새별전자 평택공장 매각 M&A 착수", gp=[("7", "가온파트너스"), ("404", "없는회사")]),
            article("n2", "가온PE의 새별전자 평택공장 매각에 <후보> 다섯 곳", gp=[("7", "가온파트너스")]),
            article("n3", "국민연금 위탁사 선정", "LP", lp=[("nps", "국민연금"), ("none", "없는기관")], programs=["gone"]),
            article("n4", "나래파트너스가 본 내년 시장 전망", "Market", gp=[("9", "나래파트너스")])])
        self.archive = self.tmp / "archive.json"
        self.write([self.new, *self.issues])

    def write(self, issues):
        self.archive.write_text(json.dumps(issues, ensure_ascii=False), encoding="utf-8")

    def run_prepare(self, name="out", base=None, day=None):
        return publish.prepare(self.tmp / name, str(self.archive), day or self.day, base_dir=base or self.base)

    def text(self, name, out="out"):
        return (self.tmp / out / "site" / name).read_text(encoding="utf-8")

    def remake(self):
        (self.base / publish.MANIFEST).write_bytes(publish.build_manifest(self.base))

    def test_the_issue_is_added_with_headlines_only(self):
        report = self.run_prepare()
        self.assertTrue(report["publish"])
        self.assertEqual([self.day], report["added"])
        first = overlay.page_issues(self.text("brief/index.html"))[0]
        self.assertEqual(self.day, first["reportDate"])
        self.assertNotIn("문장이다", json.dumps(first, ensure_ascii=False))
        self.assertEqual({""}, {a["summaryShown"] for a in first["articles"]})
        for name in report["changed"]:
            self.assertNotIn("옮긴 첫 문장", self.text(name))
        self.assertEqual([{"id": "8", "name": "가온PE", "url": "/gp/gp-8.html"}], first["articles"][0]["gpProfileLinks"])
        self.assertEqual(([], ["nps"]), (first["articles"][2]["programLinks"], [x["code"] for x in first["articles"][2]["lpProfileLinks"]]))
        self.assertIn("관련 기사 1건", self.text("index.html"))
        self.assertIn("&lt;후보&gt;", self.text("gp/gp-8.html"))
        self.assertIn('<span class="pn-count">9건</span>', self.text("gp/gp-8.html"))
        self.assertIn('<span class="pn-count">7건</span>', self.text("lp/institution-nps.html"))
        self.assertTrue(any("gp/gp-9.html" in note for note in report["notes"]))

    def test_earlier_issues_and_a_persons_edits_stay(self):
        archive = json.loads((self.base / "brief/archive.json").read_text(encoding="utf-8"))
        page = (self.base / "brief/index.html").read_text(encoding="utf-8")
        shown = overlay.page_issues(page)
        # A person turned the newest issue's order round, chose the lead and wrote a summary.
        for i in (archive[0], shown[0]):
            i["articles"].reverse()
            i["orderSet"] = True
            i["articles"][1]["leadPick"] = True
            i["articles"][1]["summaryText"] = "사람이 쓴 요약이다."
        shown[0]["articles"][1]["summaryShown"] = "사람이 쓴 요약이다."
        start, end = overlay._script_value(page, overlay.DATA_MARK)[1:]
        page = page[:start] + overlay._script_json(shown) + page[end:]
        page = page.replace(page[slice(*overlay._noscript_span(page))], overlay.noscript(shown[0]))
        home = (self.base / "index.html").read_text(encoding="utf-8")
        home = home.replace(home[slice(*overlay._home_span(home))], overlay.home_panel(shown[0]))
        for name, body in (("brief/index.html", page), ("brief/archive.json", overlay._stored_json(archive)), ("index.html", home)):
            (self.base / name).write_bytes(body.encode())
        self.remake()
        self.run_prepare()
        after = overlay.page_issues(self.text("brief/index.html"))
        self.assertEqual(shown[:29], after[1:])
        self.assertEqual(archive, json.loads(self.text("brief/archive.json"))[1:])

    def test_the_same_issue_twice_changes_nothing(self):
        self.run_prepare()
        again = self.run_prepare("again", base=self.tmp / "out/site")
        self.assertEqual((False, []), (again["publish"], again["added"]))
        self.run_prepare("other")
        for name, path in publish.site_files(self.tmp / "out/site").items():
            self.assertEqual(path.read_bytes(), (self.tmp / "other/site" / name).read_bytes(), name)

    def test_a_missed_day_is_caught_up_in_order(self):
        later = str(FIRST + timedelta(days=34))
        self.write([daily(later, [article("n9", "가온, 한빛물산 인수 완료", gp=[("7", "가온파트너스")])]), self.new, *self.issues])
        self.assertEqual([later, self.day], self.run_prepare(day=later)["added"])
        self.assertIn(f'"{later}|1,-,4,2,', self.text("brief/index.html"))

    def test_an_article_already_published_is_not_repeated(self):
        self.new["articles"].append({**self.new["articles"][0], "url": self.issues[3]["articles"][0]["url"]})
        self.write([self.new])
        self.run_prepare()
        self.assertEqual(4, len(json.loads(self.text("brief/archive.json"))[0]["articles"]))

    def test_yesterdays_issue_under_todays_date_stops(self):
        """A person had taken two of its articles off the site: those alone must not become an issue."""
        yesterday = daily(FIRST + timedelta(days=31), [article(f"y{n}", f"어제 기사 {n}번 소식", gp=[("7", "가온파트너스")]) for n in range(8)])
        kept = copy.deepcopy(yesterday)
        kept["articles"] = [{**a, "summaryText": "", "summaryLines": []} for a in kept["articles"][:6]]
        base = self.tmp / "edited"
        make_site(base, newest=kept["articles"])
        stale = {**yesterday, "reportDate": self.day, "visibleDate": self.day.replace("-", ".")}
        for archive in ([stale, yesterday, *self.issues[1:]], [stale, *self.issues[1:]]):   # added, or put in its place
            self.write(archive)
            self.assertStops("looks old", base=base)
            shutil.rmtree(self.tmp / "out")
        moved = copy.deepcopy(stale)                      # the same news at other addresses
        for a in moved["articles"]:
            a["url"] += "?from=rss"
        self.write([moved, yesterday, *self.issues[1:]])
        self.assertStops("looks old", base=base)

    def test_a_few_earlier_articles_are_left_out_and_half_stops(self):
        yesterday = daily(FIRST + timedelta(days=31), [article(f"y{n}", f"어제 기사 {n}번 소식") for n in range(3)])
        fresh = self.new["articles"]
        for count, stops in ((1, False), (3, False), (4, True)):
            old = [yesterday["articles"][0], *yesterday["articles"][1:], self.issues[5]["articles"][0]][:count]
            self.write([{**self.new, "articles": [*fresh, *old]}, yesterday, *self.issues[1:]])
            if stops:
                self.assertStops("4 of 8 articles were in earlier issues", name=f"o{count}")
            else:
                self.run_prepare(f"o{count}")
                found = overlay.page_issues(self.text("brief/index.html", f"o{count}"))[0]["articles"]
                self.assertEqual([a["url"] for a in fresh], [a["url"] for a in found])

    def test_an_issue_without_articles_stops(self):
        self.write([{**self.new, "articles": []}, *self.issues])
        self.assertStops("no new article")

    def test_a_headline_with_script_marks_shows(self):
        titles = ["나래 </script><script>alert(1)</script> 인수", "한빛 <!-- --> <b>공고</b> &lt; 선정", "평범한 \\u003c 소식", "가온 <!--<script 매각 착수"]
        for a, title in zip(self.new["articles"], titles):
            a["title"] = title
        self.write([self.new])
        self.run_prepare()
        page = self.text("brief/index.html")
        self.assertEqual(titles, [a["title"] for a in overlay.page_issues(page)[0]["articles"]])
        self.assertEqual([], publish.unreadable_data(page))
        start, end = overlay._script_value(page, overlay.DATA_MARK)[1:]
        self.assertNotIn("<", page[start:end])
        # As it was written before: only '</' was spelled another way.
        plain = page[start:end].replace("\\\\u003c", "@").replace("\\u003c", "<").replace("@", "\\\\u003c")
        old = page[:start] + "<\\/".join(plain.split("</")) + page[end:]     # the earlier, weak spelling
        self.assertEqual(overlay.page_issues(page), overlay.page_issues(old))
        self.assertTrue(any("to its end" in p for p in publish.unreadable_data(old)))
        site = self.tmp / "out/site"
        (site / "brief/index.html").write_text(old, encoding="utf-8")
        self.assertTrue(any("to its end" in p for p in publish.check(self.tmp / "out/base", site, [self.day])))

    def test_scripts_are_cut_as_a_browser_cuts_them(self):
        for page, found in (("<script>a</script>b<script src='x'>c</script >", ["a", "c"]),
                            ("<script>'<!--'</script>b", ["'<!--'"]),
                            ("<script>'<!--<script '</script>b</script>c", ["'<!--<script '</script>b"]),
                            ("<script>'<!--<script -->'</script>c", ["'<!--<script -->'"]),
                            ("<script>'<!--<script '</script>rest", ["'<!--<script '</script>rest"])):
            self.assertEqual(found, publish.scripts(page))

    def test_a_browser_that_shows_too_little_stops_and_a_missing_one_is_noted(self):
        rows = lambda issue: "".join(f'<h3 class="pn-article-title"><a href="{overlay.h(a["url"])}" rel="x">{overlay.h(a["title"])}</a></h3>'
                                     for a in issue["articles"])
        with mock.patch.object(publish, "browser", lambda: "chrome"):
            with mock.patch.object(publish, "drawn_page", lambda *_: f"<html>{rows(self.new)}</html>"):
                self.assertTrue(any("shows in a browser" in n for n in self.run_prepare("seen")["notes"]))
            with mock.patch.object(publish, "drawn_page", lambda *_: f"<noscript>{rows(self.new)}</noscript>"):
                self.assertStops("4 of 4 articles of the new issue do not show")
            with mock.patch.object(publish, "drawn_page", lambda *_: ""):
                self.assertTrue(any("no browser started" in n for n in self.run_prepare("none")["notes"]))

    @unittest.skipUnless(REAL_BROWSER, "no browser here")
    def test_a_real_browser_runs_the_page(self):
        self.new["articles"][0]["title"] = "가온 <!--<script 매각 착수"
        site = self.tmp / "drawn"
        (site / "brief").mkdir(parents=True)
        data = overlay._script_json([self.new])
        draw = ("<script>for(const a of window.KPEF_DAILY_ARCHIVE[0].articles){const h=document.createElement('h3'),l=document.createElement('a');"
                "h.className='pn-article-title';l.href=a.url;l.textContent=a.title;h.append(l);document.body.append(h)}</script>")
        page = lambda body: f"<html><meta charset=\"utf-8\"><body><script>{overlay.DATA_MARK}{body};</script>{draw}</body></html>"
        with mock.patch.object(publish, "browser", lambda: REAL_BROWSER):
            (site / "brief/index.html").write_text(page(data), encoding="utf-8")
            if not publish.seen_in_browser(site):
                self.skipTest("the browser does not start here")
            (site / "brief/index.html").write_text(page(data.replace("\\u003c", "<")), encoding="utf-8")
            with self.assertRaises(publish.Stop):
                publish.seen_in_browser(site)

    def test_a_firm_the_headline_does_not_name_is_not_linked(self):
        """The archive's own link may rest on the article's text, or on a name two firms share."""
        self.new["articles"] = [
            {**article("m1", "한빛물산 인수전 막 올랐다", gp=[("7", "가온파트너스")]), "summaryText": "가온파트너스가 거론된다고 전해졌다."},
            article("m2", "나래, 새 펀드 결성", gp=[("9", "나래파트너스")]), article("m3", "나래파트너스, 새 펀드 결성", gp=[("9", "나래파트너스")])]
        self.write([self.new])
        self.run_prepare()
        found = overlay.page_issues(self.text("brief/index.html"))[0]["articles"]
        self.assertEqual([[], [], ["9"]], [[x["id"] for x in a["gpProfileLinks"]] for a in found])
        self.assertEqual([[], [], ["나래파트너스"]], [a["gpNames"] for a in found])

    def test_words_of_an_article_never_get_out(self):
        self.run_prepare()
        base, site, words = self.tmp / "out/base", self.tmp / "out/site", "기사에서 그대로 옮긴 첫 문장이다"
        for name, body in (("gp/gp-8.html", self.text("gp/gp-8.html").replace("다섯 곳", f"다섯 곳 {words}", 1)),
                           ("brief/archive.json", self.text("brief/archive.json").replace("\\ub2e4\\uc12f", words.encode("ascii", "backslashreplace").decode(), 1)),
                           ("search-index.json", self.text("search-index.json").replace("다섯 곳", words, 1))):
            self.assertNotEqual(body, self.text(name))
            (site / name).write_text(body, encoding="utf-8")
        found = [p for p in publish.check(base, site, [self.day], [self.new]) if p.startswith("text of an article")]
        self.assertEqual({"gp/gp-8.html", "brief/archive.json", "search"}, {p.rsplit(" ", 1)[-1] for p in found})

    def test_the_file_list_holds_paths_and_hashes_only(self):
        listed = json.loads((self.base / publish.MANIFEST).read_text(encoding="utf-8"))
        self.assertEqual(set(publish.site_files(self.base)) - {publish.MANIFEST}, set(listed))
        self.assertTrue(all(len(v) == 64 and set(v) <= set("0123456789abcdef") for v in listed.values()))

    def test_someone_publishing_meanwhile_starts_it_again(self):
        def changing(times):
            """The live list changes under the first `times` runs."""
            seen, real = [], (self.base / publish.MANIFEST).read_bytes()

            def prepare(out, *_, **__):
                seen.append(1)
                return publish.write_report(self.fresh(out), {"publish": True, "base": publish.sha(real) if len(seen) > times else "old"})
            with mock.patch.object(publish, "prepare", prepare), mock.patch.object(publish, "live_manifest", lambda _: real), \
                    contextlib.redirect_stdout(io.StringIO()):
                out = self.tmp / f"r{times}"
                prepare(out)
                return publish.settle(out, "", self.day, "https://x.example"), len(seen)
        self.assertEqual([1, 2, 3], [changing(n)[1] for n in (0, 1, 2)])
        with self.assertRaises(publish.Stop):
            changing(3)

    def fresh(self, out):
        out.mkdir(parents=True)
        return out

    def assertStops(self, words, name="out", **kw):
        with self.assertRaises(publish.Stop) as caught:
            self.run_prepare(name, **kw)
        self.assertIn(words, str(caught.exception))
        self.assertFalse((self.tmp / name / "report.json").exists())

    def test_a_day_without_an_issue(self):
        """Nothing to do, unless the job that makes the archive failed: its watchdog tells no one."""
        self.write(self.issues)
        noon = f"{self.day}T00:05:00Z"
        day_before = f"{FIRST + timedelta(days=31)}T14:59:59Z"       # 23:59 in Korea, the day before
        run = lambda conclusion, at=noon, status="completed": {"status": status, "conclusion": conclusion, "created_at": at}
        for runs, words in (([], "has not run"), ([run("failure", day_before)], "has not run"), ([run(None, status="in_progress"), run("failure")], "is still running")):
            with mock.patch.object(publish, "fetch", lambda *_, **__: json.dumps({"workflow_runs": runs}).encode()):
                out = self.tmp / f"d{len(list(self.tmp.iterdir()))}"
                report = publish.prepare(out, str(self.archive), self.day, base_dir=self.base, runs="https://x.example")
            self.assertFalse(report["publish"])
            self.assertIn(words, report["notes"][0])
        for runs, words in (([run("failure"), run("success", f"{self.day}T00:01:00Z")], "ended with 'failure'"), ([run("success")], "ended well")):
            with mock.patch.object(publish, "fetch", lambda *_, **__: json.dumps({"workflow_runs": runs}).encode()):
                with self.assertRaises(publish.Stop) as caught:
                    publish.prepare(self.tmp / f"d{len(list(self.tmp.iterdir()))}", str(self.archive), self.day, base_dir=self.base, runs="https://x.example")
            self.assertIn(words, str(caught.exception))
        with mock.patch.object(publish, "fetch", side_effect=publish.Stop("HTTP 403")), self.assertRaises(publish.Stop):
            publish.source_state("https://x.example", self.day)      # cannot tell: say so

    def test_no_issue_for_the_day_stops(self):
        self.write(self.issues)
        self.assertStops("no issue for")

    def test_a_site_without_its_list_stops(self):
        (self.base / publish.MANIFEST).unlink()
        self.assertStops("no readable file list")

    def test_a_site_that_differs_from_its_list_stops(self):
        (self.base / "404.html").write_text("changed", encoding="utf-8")
        self.assertStops("differs from its file list")

    def test_a_changed_screen_stops(self):
        path = self.base / "gp/gp-8.html"
        path.write_text(path.read_text(encoding="utf-8").replace('class="pn-article-title"', 'class="pn-article-name"', 1), encoding="utf-8")
        home = self.base / "index.html"
        home.write_text(home.read_text(encoding="utf-8").replace("오늘의 브리프", "오늘 브리프"), encoding="utf-8")
        self.remake()
        self.assertStops("drawn differently")

    def test_the_sites_own_fold_words_are_kept(self):
        """'기사 9건 모두 보기' counts all the rows, '기사 4건 더 보기' those that open: whichever the site has."""
        for name in ("gp/gp-8.html", "lp/institution-nps.html"):
            path = self.base / name
            page = path.read_text(encoding="utf-8")
            path.write_text(re.sub(r"기사 (\{n\}|\d+)건 모두 보기", lambda m: f"기사 {m[1] if m[1] == '{n}' else int(m[1]) - 5}건 더 보기", page), encoding="utf-8")
        home = self.base / "index.html"                    # and the first page may have no Brief shortcut
        home.write_text(re.sub(r'<a href="/brief/"><div>브리프<small>.*?</a>', "", home.read_text(encoding="utf-8")), encoding="utf-8")
        self.remake()
        self.run_prepare()
        self.assertIn("<summary>기사 4건 더 보기</summary>", self.text("gp/gp-8.html"))
        self.assertIn('data-label="기사 {n}건 더 보기"><summary>기사 2건 더 보기</summary>', self.text("lp/institution-nps.html"))
        self.assertNotIn("모두 보기", self.text("gp/gp-8.html") + self.text("lp/institution-nps.html"))

    def test_a_fold_in_new_words_stops(self):
        path = self.base / "gp/gp-8.html"
        path.write_text(path.read_text(encoding="utf-8").replace("건 모두 보기", "건 펼치기"), encoding="utf-8")
        self.remake()
        self.assertStops("in new words")

    def test_a_new_year(self):
        """The first issue of January stands first, and last year's issues say their year on the pages it goes to."""
        new = {**self.new, "reportDate": "2027-01-04", "visibleDate": "2027.01.04"}
        self.write([new, *self.issues])
        report = self.run_prepare(day="2027-01-04")
        page = self.text("gp/gp-8.html")
        labels = re.findall(r">([\d.]+) 브리프</a>", page)
        self.assertEqual(["01.04", "01.04", "2026.04.01", "2026.03.31"], labels[:4])
        self.assertFalse([x for x in labels if len(x) == 5 and x != "01.04"])
        self.assertEqual("2027.01.04", json.loads(self.text("search-index.json"))[4]["d"])
        self.assertEqual("2027-01-04", overlay.page_issues(self.text("brief/index.html"))[0]["reportDate"])
        self.assertIn("brief/past/2026-03.json", report["changed"])      # an issue leaving the page goes to its own month
        self.assertEqual([], publish.label_problems("gp/gp-8.html", page, "2027-01-04"))
        self.assertIn("without its year", publish.label_problems("x", page.replace("2026.04.01 브", "04.01 브"), "2027-01-04")[0])
        self.assertIn("without its year", publish.label_problems("x", page.replace("2026.04.01 브", "2025.04.01 브"), "2027-01-04")[0])
        self.assertIn("do not stand first", publish.label_problems("x", self.text("gp/gp-8.html", "out").replace("date=2027-01-04", "date=2026-01-04", 1), "2027-01-04")[0])

    def decided(self):
        new = json.loads(json.dumps({**self.new, "reportDate": "2027-01-04", "visibleDate": "2027.01.04"}))
        for a in new["articles"]:
            a["programLinks"] = []
            a["lpProfileLinks"] = [x for x in a["lpProfileLinks"] if x["code"] == "nps"]
            a["gpProfileLinks"] = [{"id": "8", "name": "가온PE", "url": "https://kpef-gp.vercel.app/gp-8.html"} for x in a["gpProfileLinks"] if x["id"] == "7"]
            for x in a["lpProfileLinks"]:
                x["url"] = "/lp/institution-nps.html"
            a["summaryText"], a["summaryLines"] = "", []
        line = "가온PE가 새별전자 평택공장을 판다."
        new["articles"][0].update(summaryText=line, summaryLines=[line], summaryOwn=True, leadPick=True)
        return new

    def add(self, issues):
        try:
            from services.newsletter.src import brief_lead  # noqa: F401
        except ImportError:
            self.skipTest("the full build's own functions are not in this checkout")
        self.write(issues)
        return publish.add(self.tmp / "added", self.archive, "2027-01-04", self.base, ordered=True)

    def test_a_decided_issue_keeps_its_summary_and_lead(self):
        report = self.add([self.decided(), *self.issues])
        self.assertEqual(["2027-01-04"], report["added"])
        first = overlay.page_issues(self.text("brief/index.html", "added"))[0]
        self.assertTrue(first["orderSet"])
        self.assertIn("새별전자 평택공장을 판다.", self.text("index.html", "added"))
        rows = {r["u"]: r for r in json.loads(self.text("search-index.json", "added"))}
        self.assertEqual("가온PE가 새별전자 평택공장을 판다.", rows["https://news.example/n1"]["x"])
        self.assertIn('<span class="pn-count">9건</span>', self.text("gp/gp-8.html", "added"))

    def test_a_decided_issue_with_the_first_addresses_is_stored_with_the_sites_own(self):
        # 12/31: the collector named the pages by their first address (kpef-gp/kpef-lp.vercel.app), LP ones too.
        new = self.decided()
        for a in new["articles"]:
            for x in a["lpProfileLinks"]:
                x["url"] = "https://kpef-lp.vercel.app/institution-nps.html"
        self.assertTrue(any(a["lpProfileLinks"] for a in new["articles"]) and any(a["gpProfileLinks"] for a in new["articles"]))
        report = self.add([new, *self.issues])
        self.assertEqual(["2027-01-04"], report["added"])
        stored = json.loads(self.text("brief/archive.json", "added"))[0]
        urls = [x["url"] for a in stored["articles"] for x in [*a["gpProfileLinks"], *a["lpProfileLinks"]]]
        self.assertIn("/gp/gp-8.html", urls)
        self.assertIn("/lp/institution-nps.html", urls)
        self.assertEqual([], [u for u in urls if not u.startswith("/")])
        page = self.text("brief/index.html", "added")
        self.assertNotIn("vercel.app/gp-8", page)
        self.assertNotIn("vercel.app/institution-nps", page)
        self.assertIn('<span class="pn-count">9건</span>', self.text("gp/gp-8.html", "added"))

    def test_a_decided_issue_with_another_outside_address_stops(self):
        new = self.decided()
        for a in new["articles"]:
            for x in a["lpProfileLinks"]:
                x["url"] = "https://kpef-lp.example.com/institution-nps.html"
        with self.assertRaisesRegex(publish.Stop, "not to this site's page"):
            self.add([new, *self.issues])

    def test_a_decided_issue_on_other_past_issues_stops(self):
        past = copy.deepcopy(self.issues)
        past[3]["articles"][0]["title"] = "바뀐 제목"
        with self.assertRaisesRegex(publish.Stop, "not the published ones"):
            self.add([self.decided(), *past])

    def test_the_trial_tells_a_changed_screen_before_it_goes_out(self):
        (self.base / publish.MANIFEST).unlink()             # a build that is not published yet has no list
        before = publish.build_manifest(self.base)
        with mock.patch.object(publish, "add", lambda *a, **k: {"changed": ["gp/gp-8.html", "lp/institution-nps.html"]}):
            done = publish.trial(self.base)
            self.assertEqual(["2026-04-02", "2027-01-01", "2027-01-04"], [d["day"] for d in done if d["way"] == "automatic"])
            self.assertEqual(before, publish.build_manifest(self.base))
            self.assertFalse((self.base / publish.MANIFEST).exists())
            path = self.base / "lp/institution-nps.html"     # only the rows' own markup changed
            path.write_text(path.read_text(encoding="utf-8").replace('class="pn-article-title"', 'class="pn-article-name"'), encoding="utf-8")
            with self.assertRaisesRegex(publish.Stop, "2027-01-04, automatic: .*drawn differently"):
                publish.trial(self.base)
            (self.base / "_headers").write_text("other", encoding="utf-8")
            with self.assertRaisesRegex(publish.Stop, "_headers differ"):
                publish.trial(self.base)

    def test_a_bad_address_stops(self):
        self.new["articles"][0]["url"] = "javascript:alert(1)"
        self.write([self.new])
        self.assertStops("without a headline")

    def test_checks_catch_a_changed_past_issue_and_a_dead_link(self):
        self.run_prepare()
        base, site = self.tmp / "out/base", self.tmp / "out/site"
        archive = json.loads(self.text("brief/archive.json"))
        archive[5]["articles"][0]["title"] = "바뀐 제목"
        (site / "brief/archive.json").write_text(overlay._stored_json(archive), encoding="utf-8")
        (site / "gp/gp-8.html").write_text(self.text("gp/gp-8.html").replace("<p>끝</p>", '<a href="/gp/gp-0.html">x</a>/Users/x'), encoding="utf-8")
        (site / "404.html").write_text("changed", encoding="utf-8")
        (site / publish.MANIFEST).write_bytes(publish.build_manifest(site))
        found = "; ".join(publish.check(base, site, [self.day]))
        for words in ("earlier issues changed in the archive", "links to nothing", "internal words", "unexpected change: 404.html", "outside its Brief panel"):
            self.assertIn(words, found)

    def test_copy_and_verify_over_http(self):
        """The host serves pages without .html; the copy must still be the whole site."""
        class Pages(http.server.SimpleHTTPRequestHandler):
            def do_GET(self):
                path = self.path.split("?")[0]
                if path in ("/_headers", "/_redirects"):
                    return self.send_error(404)
                if not path.endswith("/") and "." not in path.rsplit("/", 1)[-1]:
                    self.path = path + ".html"
                return super().do_GET()

            def log_message(self, *_):
                pass
        served = self.tmp / "served"
        shutil.copytree(self.base, served)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Pages, directory=str(served)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url, out = f"http://127.0.0.1:{server.server_address[1]}", self.tmp / "out"
        report = publish.prepare(out, str(self.archive), self.day, base_url=url)
        self.assertEqual({n: p.read_bytes() for n, p in publish.site_files(self.base).items()},
                         {n: p.read_bytes() for n, p in publish.site_files(out / "base").items()})
        self.assertEqual(report, publish.settle(out, str(self.archive), self.day, url))
        with mock.patch.object(publish.time, "sleep"), self.assertRaises(publish.Stop):
            publish.verify(out, url, wait=0)                       # not uploaded yet
        for name in report["changed"]:
            (served / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(out / "site" / name, served / name)
        self.assertGreaterEqual(publish.verify(out, url, wait=0), len(report["changed"]))
        with contextlib.redirect_stdout(io.StringIO()):            # someone else has published the day: nothing left to do
            self.assertFalse(publish.settle(out, str(self.archive), self.day, url)["publish"])
        with mock.patch.object(publish, "copy_live") as copied:    # the next run of the same morning
            again = publish.prepare(self.tmp / "later", str(self.archive), self.day, base_url=url)
        self.assertEqual((False, 0), (again["publish"], copied.call_count))

    def test_the_command_ends_with_an_error_and_says_why(self):
        self.write(self.issues)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = publish.main(["prepare", "--out", str(self.tmp / "out"), "--site-dir", str(self.base), "--archive", str(self.archive), "--day", self.day])
        self.assertEqual(1, code)
        self.assertIn("STOPPED", err.getvalue())

    def test_the_lead_rule_is_the_first_pages_rule(self):
        try:
            from services.newsletter.src import brief_lead
        except ImportError:
            self.skipTest("the first page's own rule is not in this checkout")
        for i in [self.new, *self.issues[:5]]:
            mine, theirs = overlay.stories(i["articles"]), brief_lead.stories(i["articles"])
            self.assertEqual(theirs, mine)
            self.assertEqual(brief_lead.lead_story(theirs), overlay.lead_story(mine))

    def test_the_workflow_is_off_until_the_switch_is_set(self):
        flow = (ROOT / ".github/workflows/publish-brief-issue.yml").read_text(encoding="utf-8")
        self.assertNotIn("schedule:\n", flow)
        self.assertEqual(2, flow.count("vars.BRIEF_AUTO_PUBLISH == 'true'"))
        self.assertEqual(1, flow.count("secrets.CLOUDFLARE_API_TOKEN"))
        self.assertIn("permissions:\n  contents: read\n", flow)

    def test_everything_the_workflow_runs_is_pinned(self):
        flow = (ROOT / ".github/workflows/publish-brief-issue.yml").read_text(encoding="utf-8")
        used = re.findall(r"uses: (\S+)", flow)
        self.assertEqual(3, len(used))
        for action in used:
            self.assertRegex(action, r"@[0-9a-f]{40}$")
        self.assertRegex(flow, r"npm ci [^\n]*--ignore-scripts")
        self.assertNotIn("npm install", flow)
        lock = json.loads((ROOT / "services/home/uploader/package-lock.json").read_text(encoding="utf-8"))["packages"]
        self.assertRegex(lock[""]["dependencies"]["wrangler"], r"^\d+\.\d+\.\d+$")
        self.assertEqual(lock[""]["dependencies"]["wrangler"], lock["node_modules/wrangler"]["version"])
        for name, package in lock.items():
            if name:
                self.assertTrue(package["integrity"].startswith("sha512-") and package["resolved"].startswith("https://registry.npmjs.org/"), name)

    def test_the_workflow_follows_the_runs_that_exist(self):
        """A workflow_run on a renamed workflow would never start, without a word."""
        folder = ROOT / ".github/workflows"
        flow = (folder / "publish-brief-issue.yml").read_text(encoding="utf-8")
        followed = flow.split("workflows: [", 1)[1].split("]", 1)[0].split(", ")
        names = [p.read_text(encoding="utf-8").split("\n", 1)[0].removeprefix("name: ") for p in folder.glob("*.yml")]
        self.assertEqual("Newsletter publish watchdog", followed[0])
        self.assertLessEqual(set(followed), set(names))


if __name__ == "__main__":
    unittest.main()
