"""Live Web Search & Webpage Reader for FRIDAY (zero API key required)."""

import re
from urllib.parse import quote_plus
import xml.etree.ElementTree as ET
import requests

try:
    from bs4 import BeautifulSoup
except Exception:
    BeautifulSoup = None

try:
    from ddgs import DDGS
except Exception:
    DDGS = None

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
}


def web_search(query: str, max_results: int = 6) -> dict:
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "Empty search query", "results": []}

    results = []
    # 1. Primary: DuckDuckGo Search via ddgs
    if DDGS is not None:
        try:
            with DDGS() as ddgs:
                for r in ddgs.text(q, max_results=max_results):
                    results.append({
                        "title": r.get("title", ""),
                        "snippet": r.get("body", ""),
                        "url": r.get("href", ""),
                    })
        except Exception:
            pass

    # 2. Supplement/Fallback: Google News RSS for real-time news & headlines
    if len(results) < 3 or any(k in q.lower() for k in ("news", "latest", "today", "current", "update", "2025", "2026")):
        try:
            rss_url = f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=en-US&gl=US&ceid=US:en"
            resp = requests.get(rss_url, headers=HEADERS, timeout=7)
            if resp.status_code == 200:
                root = ET.fromstring(resp.content)
                for item in root.findall(".//item")[:max_results]:
                    title = (item.findtext("title") or "").strip()
                    pub = (item.findtext("pubDate") or "").strip()
                    link = (item.findtext("link") or "").strip()
                    if title:
                        results.append({
                            "title": title,
                            "snippet": f"Published: {pub}" if pub else "",
                            "url": link,
                        })
        except Exception:
            pass

    # Deduplicate by title
    dedup = []
    seen = set()
    for r in results:
        k = r["title"].lower()[:60]
        if k and k not in seen:
            seen.add(k)
            dedup.append(r)
        if len(dedup) >= max_results:
            break

    return {"ok": bool(dedup), "query": q, "count": len(dedup), "results": dedup}


def read_webpage(url: str, max_chars: int = 5000) -> dict:
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return {"ok": False, "error": "URL must start with http:// or https://"}
    try:
        r = requests.get(u, headers=HEADERS, timeout=10)
        r.raise_for_status()
        html = r.text
        if BeautifulSoup is not None:
            soup = BeautifulSoup(html, "html.parser")
            for tag in soup(["script", "style", "noscript", "header", "footer", "nav", "aside"]):
                tag.decompose()
            title = (soup.title.string or "").strip() if soup.title else ""
            text = re.sub(r"\s+", " ", soup.get_text(" ")).strip()
        else:
            title = ""
            text = re.sub(r"<[^>]+>", " ", html)
            text = re.sub(r"\s+", " ", text).strip()
        return {"ok": True, "url": u, "title": title, "content": text[:max_chars]}
    except Exception as e:
        return {"ok": False, "error": f"Failed to load webpage: {e}"}
