"""Offline integrity checks for the standalone research page; no model calls."""

from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ids = []
        self.links = []
        self.assets = []
        self.modes = []
        self.atoms = []
        self.sections = []
        self.language = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.append(attrs["id"])
        if tag == "html":
            self.language = attrs.get("lang")
        if tag == "a":
            self.links.append(attrs["href"])
            if attrs.get("target") == "_blank":
                assert "noopener" in attrs.get("rel", ""), attrs
        if tag in {"script", "link"}:
            self.assets.append(attrs.get("src") or attrs.get("href"))
        if attrs.get("data-mode"):
            self.modes.append(attrs["data-mode"])
        if attrs.get("data-atom"):
            self.atoms.append(attrs["data-atom"])
        if tag == "section":
            self.sections.append(attrs.get("id"))


def check():
    root = Path(__file__).resolve().parent
    page = PageParser()
    html = (root / "index.html").read_text(encoding="utf-8")
    page.feed(html)
    assert page.language == "zh-CN"
    assert not [key for key, count in Counter(page.ids).items() if count > 1]
    for href in page.links:
        if href.startswith("#"):
            assert href[1:] in page.ids, f"Broken fragment: {href}"
        else:
            assert urlparse(href).scheme == "https", href
    for asset in page.assets:
        assert asset and (root / asset).is_file(), f"Missing asset: {asset}"
    assert set(page.modes) == {"e2e", "local"}
    assert set(page.atoms) == {"reach", "spawn", "attack", "visual"}
    assert len(page.sections) == 9
    assert "保留原 rubric 权重" in html
    assert "非评测结果" in html
    assert "未启动新的游戏生成或自动评测" in html
    assert "不是已经接入" in html
    assert "33 个文件" in html
    assert html.count('class="pass"') == 9  # 1 old + 8 new, same CP6 rubric set
    assert html.count('class="uncertain"') == 11
    print(f"PASS: {len(page.sections)} sections, {len(page.ids)} unique IDs, "
          f"{len(page.links)} valid link shapes/fragments, 2 offline assets, "
          "CP6 matrix and scope labels verified.")


if __name__ == "__main__":
    check()
