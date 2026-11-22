import json
import unittest

from x402trust import categories as c
from x402trust.pages import categories_page


def row(resource, name="", desc="", tags=()):
    return {"resource": resource, "service_name": name, "description": desc, "tags": json.dumps(list(tags))}


class Categorize(unittest.TestCase):
    def test_common_kinds(self):
        self.assertEqual(c.categorize(row("https://a.example/v1/price/btc", desc="Real-time token price", tags=["prices"])), "markets")
        self.assertEqual(c.categorize(row("https://a.example/v1/chat", desc="Chat completions with GPT")), "ai")
        self.assertEqual(c.categorize(row("https://a.example/v2/purchase", "Bitrefill", "Buy gift cards and top-ups")), "commerce")
        self.assertEqual(c.categorize(row("https://a.example/twitter/user", desc="Twitter profile data")), "news")
        self.assertEqual(c.categorize(row("https://a.example/wallet/holders", desc="On-chain wallet intelligence")), "onchain")
        self.assertEqual(c.categorize(row("https://a.example/image/generate", desc="Generate images")), "media")

    def test_tags_outweigh_the_url_and_generic_words_alone_are_other(self):
        self.assertEqual(c.categorize(row("https://a.example/v1/chat", tags=["weather"])), "data")
        self.assertEqual(c.categorize(row("https://a.example/v1/thing")), "other")
        self.assertEqual(c.categorize(row("https://a.example/api/v1/data")), "other")

    def test_bad_tags_never_raise(self):
        self.assertEqual(c.categorize({"resource": None, "tags": "not json"}), "other")
        self.assertEqual(c.categorize({"tags": ["prices"]}), "markets")

    def test_seller_category_is_the_most_common_named_one(self):
        rows = [{"category": "ai"}, {"category": "ai"}, {"category": "media"}, {"category": "other"}]
        self.assertEqual(c.seller_category(rows), "ai")
        self.assertEqual(c.seller_category([{"category": "other"}]), "other")


class CategoriesPage(unittest.TestCase):
    def test_ranks_by_grade_then_verified_and_skips_ungraded(self):
        index = [("Beta", "beta.example", "B", True, 3, "ai"), ("Alpha", "alpha.example", "A", False, 1, "ai"),
                 ("Ace", "ace.example", "A", True, 1, "ai"), ("New", "new.example", None, False, 1, "ai"),
                 ("Shop", "shop.example", "C", False, 2, "commerce")]
        html = categories_page(index)
        ai = html[html.index('id="ai"'):html.index('id="commerce"')]
        self.assertLess(ai.index("ace.example"), ai.index("alpha.example"))
        self.assertLess(ai.index("alpha.example"), ai.index("beta.example"))
        self.assertNotIn("new.example", html)
        self.assertIn("Top 3 of 3 graded sellers", html)
        self.assertIn("doesn't judge how good the content is", html)


if __name__ == "__main__":
    unittest.main()
