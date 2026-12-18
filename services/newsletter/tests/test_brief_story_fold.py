"""Same-story articles fold under one row as '관련 기사 N건' (closed by default)."""
from __future__ import annotations

import unittest

from services.shared.web.service_assets import service_css, service_js


class StoryFoldTests(unittest.TestCase):
    def setUp(self):
        self.script = service_js()

    def test_issue_rows_fold_and_start_closed(self):
        self.assertIn("groupItems.forEach((cluster) => list.append(makeStory(cluster)));", self.script)
        self.assertIn("summary.textContent = `관련 기사 ${formatCount(cluster.length - 1)}건`;", self.script)
        self.assertIn('more.className = "related-stories";', self.script)
        self.assertNotIn(".open = true", self.script)
        self.assertIn(".related-stories summary", service_css())

    def test_story_words_come_from_the_headline_without_series_labels(self):
        self.assertIn('const text = String(article.title || "").replace(/\\[[^\\]]*\\]/g, " ");', self.script)
        tokens = self.script[self.script.index("const issueTokens"):self.script.index("const tokenMatches")]
        self.assertNotIn("gpNames", tokens)
        self.assertNotIn("lpNames", tokens)

    def test_a_match_needs_two_words_one_of_them_rare(self):
        self.assertIn("const RARE_DATES = 3;", self.script)
        self.assertIn("return specific ? score : 0;", self.script)
        self.assertIn("if (issueOverlap(seed, remaining[index]) >= 2) {", self.script)

    def test_search_hits_are_never_folded(self):
        self.assertIn("groups.get(key).push([article]);", self.script)

    def test_lead_tags_show_once(self):
        merge = self.script[self.script.index("const mergeTags"):self.script.index("const makeStory")]
        self.assertIn("if (seen.has(item.url) || seen.has(item.name)) return false;", merge)
        self.assertIn("[...new Set(values.filter(Boolean))]", merge)


if __name__ == "__main__":
    unittest.main()
