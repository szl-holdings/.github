"""Exercise touch targets, router navigation, and rendered org-card text."""
import json
from html.parser import HTMLParser
from pathlib import Path

CARD = Path(__file__).resolve().parents[1] / "huggingface/org-card"
SPACE_URL = "https://huggingface.co/spaces/SZLHOLDINGS/llm-router-live"


def test_org_card_navigation_has_full_size_hit_regions() -> None:
    html = (CARD / "index.html").read_text(encoding="utf-8")
    rule = html.split("#szl-hf-org-card nav a {", 1)[1].split("}", 1)[0]
    assert "--tap: 44px" in html
    assert "min-width: 44px" in rule
    assert "height: auto" in rule
    assert "min-height: var(--tap)" in rule
    assert "justify-content: center" in rule
    assert "border-radius: var(--radius-md)" in rule
    assert "border-radius: 999px" not in rule


class RouterLinks(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_chain = False
        self.chain = []
        self.cards = []
        self.link = None

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "ul":
            self.in_chain = fields.get("aria-label") == "SZL Router authority chain"
        if tag == "a":
            if self.in_chain:
                self.chain.append(fields.get("href"))
            if "szl-hf-card" in fields.get("class", "").split():
                self.link = fields.get("href")

    def handle_data(self, data):
        if self.link is not None and data.strip() == "SZL Router":
            self.cards.append(self.link)

    def handle_endtag(self, tag):
        if tag == "ul":
            self.in_chain = False
        if tag == "a":
            self.link = None


def test_router_navigation() -> None:
    links = RouterLinks()
    links.feed((CARD / "index.html").read_text(encoding="utf-8"))
    links.close()
    assert links.chain == [
        "https://github.com/szl-holdings/szl-router",
        SPACE_URL,
        "https://a-11-oy.com/code",
        "https://a11oy.net",
    ], links.chain
    assert links.cards == [SPACE_URL], links.cards


def test_readback_markers_are_present_in_card_source() -> None:
    manifest = json.loads(CARD.with_suffix(".manifest.json").read_text(encoding="utf-8"))
    markers = manifest["runtime_transforms"]["README.md"]["required_markers"]
    source = (CARD / "README.md").read_text(encoding="utf-8")
    missing = [marker for marker in markers if marker not in source]
    assert not missing, missing


if __name__ == "__main__":
    test_org_card_navigation_has_full_size_hit_regions()
    test_router_navigation()
    test_readback_markers_are_present_in_card_source()
    print("3 HF org-card navigation and readback tests passed")
