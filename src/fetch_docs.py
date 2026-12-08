"""抓 ultralytics 文档正文，存成 markdown。

只抓 sitemap 里指定前缀的页面。正文取 Docusaurus 的 article 节点，转成 md。
已经抓过的跳过（按文件存在判断），可以反复跑。

用法：
    python src/fetch_docs.py                # 抓默认范围
    python src/fetch_docs.py modes tasks    # 只抓指定前缀
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from markdownify import markdownify

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
MD_DIR = RAW / "md"
SITEMAP = RAW / "sitemap.xml"
BASE = "https://docs.ultralytics.com"

# 默认范围：流程核心 + 任务 + 用法 + 模型卡。对比页和 API reference 先不抓。
DEFAULT_PREFIXES = ["modes", "tasks", "usage", "models"]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
}


def sitemap_urls() -> list[str]:
    css = SITEMAP.read_text(encoding="utf-8")
    return re.findall(r"<loc>([^<]+)</loc>", css)


def slug_of(url: str) -> str:
    p = urlparse(url).path.strip("/")
    return p or "index"


def wanted(url: str, prefixes: list[str]) -> bool:
    path = urlparse(url).path.strip("/")
    if not path:
        return False
    return path.split("/")[0] in prefixes


def extract(url: str) -> tuple[str, str]:
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    for bad in soup.select("script, style, nav, footer, .theme-doc-toc-desktop, .pagination-nav"):
        bad.decompose()
    node = soup.select_one("article") or soup.select_one(".theme-doc-markdown") or soup.body
    if node is None:
        return "", ""
    title = (soup.title.get_text(strip=True) if soup.title else slug_of(url))
    body = markdownify(str(node), heading_style="ATX", strip=["img", "svg"])
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    return title, body


def main() -> int:
    prefixes = sys.argv[1:] or DEFAULT_PREFIXES
    MD_DIR.mkdir(parents=True, exist_ok=True)
    urls = [u for u in sitemap_urls() if wanted(u, prefixes)]
    print(f"选中 {len(urls)} 页，前缀 {prefixes}")

    ok = skipped = failed = 0
    for i, url in enumerate(urls, 1):
        out = MD_DIR / f"{slug_of(url).replace('/', '__')}.md"
        if out.exists() and out.stat().st_size > 500:
            skipped += 1
            continue
        try:
            title, body = extract(url)
            if len(body) < 300:
                print(f"  [{i}/{len(urls)}] 太短，跳过 {url}")
                failed += 1
                continue
            out.write_text(
                f"---\nurl: {url}\ntitle: {title}\n---\n\n{body}\n", encoding="utf-8"
            )
            ok += 1
            print(f"  [{i}/{len(urls)}] {len(body):>6} 字  {slug_of(url)}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  [{i}/{len(urls)}] 失败 {url} :: {e}")
        time.sleep(0.8)

    print(f"\n完成：新抓 {ok}，已存在跳过 {skipped}，失败 {failed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
