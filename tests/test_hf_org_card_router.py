"""Check the links users actually follow in the rendered HF organization card."""
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPACE_URL = "https://huggingface.co/spaces/SZLHOLDINGS/llm-router-live"


class RouterLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_chain = False
        self.chain = []
        self.cards = []
        self.card_href = None
        self.card_text = []

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "ul":
            self.in_chain = fields.get("aria-label") == "SZL Router authority chain"
        if tag != "a":
            return
        if self.in_chain:
            self.chain.append(fields.get("href"))
        if "szl-hf-card" in fields.get("class", "").split():
            self.card_href = fields.get("href")
            self.card_text = []

    def handle_data(self, data):
        if self.card_href is not None:
            self.card_text.append(data.strip())

    def handle_endtag(self, tag):
        if tag == "ul":
            self.in_chain = False
        if tag == "a" and self.card_href is not None:
            if "SZL Router" in self.card_text:
                self.cards.append(self.card_href)
            self.card_href = None


class RouterNavigationTest(unittest.TestCase):
    def setUp(self):
        self.links = RouterLinks()
        self.links.feed((ROOT / "huggingface/org-card/index.html").read_text(encoding="utf-8"))
        self.links.close()

    def test_distinct_source_runtime_operator_and_proof(self):
        self.assertCountEqual(self.links.chain, [
            "https://github.com/szl-holdings/szl-router",
            SPACE_URL,
            "https://a-11-oy.com/code",
            "https://a11oy.net",
        ])

    def test_portfolio_opens_runtime(self):
        self.assertEqual(self.links.cards, [SPACE_URL])


if __name__ == "__main__":
    unittest.main()
