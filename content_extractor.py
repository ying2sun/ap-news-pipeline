"""
content_extractor.py
====================
Extracts article text and cover image from an AP News article URL.

Primary extraction uses trafilatura (precision mode).
Falls back to BeautifulSoup paragraph extraction if trafilatura fails.
Image extraction uses Open Graph meta tags with an img tag fallback.
"""

import logging
import re
import requests
from bs4 import BeautifulSoup
import trafilatura

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


def _fetch_html(url):
    """Fetch raw HTML from the article URL."""
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        return resp.text
    except Exception as e:
        logger.error(f"HTML fetch failed for {url}: {e}")
        return None


def _extract_text(html, url):
    """
    Extract article body text from HTML.

    trafilatura is tried first with favor_precision=True to minimize
    boilerplate. If it returns less than 100 chars, we fall back to a
    BeautifulSoup scrape targeting AP's known article container classes.
    """
    text = trafilatura.extract(
        html, url=url,
        include_comments=False, include_tables=False, favor_precision=True,
    )
    if text and len(text) > 100:
        return text

    logger.warning(f"trafilatura failed, using BS4 fallback for {url}")
    soup = BeautifulSoup(html, "lxml")
    for container_class in ["RichTextStoryBody", "Article", "article-body"]:
        container = soup.find(class_=re.compile(container_class, re.I))
        if container:
            paragraphs = container.find_all("p")
            text = "\n\n".join(
                p.get_text(strip=True) for p in paragraphs if p.get_text(strip=True)
            )
            if len(text) > 100:
                return text
    return None


def _extract_image(html):
    """
    Extract the article cover image from Open Graph meta tags.
    Falls back to the first non-icon <img> tag if OG tags are absent.
    Returns a dict with 'url' and 'alt', or None if no image is found.
    """
    soup = BeautifulSoup(html, "lxml")

    # Prefer Open Graph image (highest quality, editorially chosen)
    og_image = soup.find("meta", property="og:image")
    if og_image and og_image.get("content"):
        og_alt = soup.find("meta", property="og:image:alt")
        return {
            "url": og_image["content"],
            "alt": og_alt["content"] if og_alt and og_alt.get("content") else "",
        }

    # Twitter card image as secondary fallback
    tw_image = soup.find("meta", attrs={"name": "twitter:image"})
    if tw_image and tw_image.get("content"):
        return {"url": tw_image["content"], "alt": ""}

    # Last resort: first content image in the page body
    for img in soup.find_all("img", src=True):
        src = img["src"]
        if any(skip in src.lower() for skip in ["logo", "icon", "avatar", "pixel", "1x1"]):
            continue
        if src.startswith("http") and any(
            ext in src.lower() for ext in [".jpg", ".jpeg", ".png", ".webp"]
        ):
            return {"url": src, "alt": img.get("alt", "")}

    return None


def extract(url):
    """
    Main entry point. Fetches the article page and returns a dict with:
        text  - article body as plain text
        image - dict with 'url' and 'alt', or None

    Returns None if text extraction fails (article is skipped by the caller).
    """
    html = _fetch_html(url)
    if not html:
        return None

    text  = _extract_text(html, url)
    image = _extract_image(html)

    if not text:
        logger.warning(f"No text extracted from {url}")
        return None

    return {"text": text, "image": image}
