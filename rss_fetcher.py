"""
rss_fetcher.py
==============
Fetches new article links from AP News hub pages.

Note: AP discontinued RSS feeds. This module scrapes the hub page HTML
directly and extracts article links using BeautifulSoup. Date filtering
is done via URL pattern parsing — no additional HTTP requests needed.
"""

import logging
import os
import re
import requests
from bs4 import BeautifulSoup
from urllib.parse import urlparse, urlunparse
from datetime import datetime, timezone, timedelta
from config import EXCLUDED_CATEGORY_KEYWORDS, AP_HUB_PAGES, MAX_AGE_HOURS

logger = logging.getLogger(__name__)

# Browser-like headers to avoid being blocked by AP's CDN
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _normalize_url(url):
    """Strip query strings and trailing slashes for consistent deduplication."""
    parsed = urlparse(url)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", "", ""))


def _is_excluded(title):
    """Return True if the article title matches a soft-filtered category."""
    title_lower = title.lower()
    for kw in EXCLUDED_CATEGORY_KEYWORDS:
        if kw in title_lower:
            return True
    soft_excludes = [
        "nfl", "nba", "mlb", "nhl", "soccer", "olympic", "movie", "oscar",
        "grammy", "celebrity", "box office", "recipe", "travel guide", "horoscope",
    ]
    return any(kw in title_lower for kw in soft_excludes)


def _date_from_url(url):
    """
    Extract the publication date from an AP article URL without making an HTTP request.

    AP's newer URL format embeds the date:
        /article/topic-DD-month-YYYY-xxxxx
        e.g. /article/us-iran-war-16-april-2026-xxxxx -> 2026-04-16

    Older AP URLs do not contain a date; this function returns None for those,
    and the caller treats them as recent enough to process.

    This approach was chosen over fetching each article's <meta> tag because
    in a Lambda environment, making one HTTP request per candidate article
    caused frequent silent failures under load.
    """
    months = {
        "january": 1, "february": 2, "march": 3, "april": 4,
        "may": 5, "june": 6, "july": 7, "august": 8,
        "september": 9, "october": 10, "november": 11, "december": 12,
    }
    pattern = r'(\d{1,2})-(' + '|'.join(months.keys()) + r')-(\d{4})'
    match = re.search(pattern, url.lower())
    if match:
        day   = int(match.group(1))
        month = months[match.group(2)]
        year  = int(match.group(3))
        try:
            return datetime(year, month, day, tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def _scrape_hub(hub_url):
    """
    Scrape a single AP hub page and return a list of article dicts.

    AP hub pages render multiple <a> tags per article (media, title, byline, etc.).
    We skip the non-title anchor classes to avoid duplicates, keeping only
    the empty-class and PagePromo-title anchors.
    """
    try:
        resp = requests.get(hub_url, headers=HEADERS, timeout=15)
        logger.info(f"Hub {hub_url} -> status={resp.status_code}")
        if resp.status_code != 200:
            return []

        soup = BeautifulSoup(resp.text, "html.parser")
        articles = []
        seen_paths = set()

        # These anchor classes are duplicates of the title link; skip them
        skip_classes = {
            "PagePromo-media", "PagePromo-byline-container",
            "PagePromo-description", "PagePromo-caption",
        }

        for a_tag in soup.find_all("a", href=True):
            href = a_tag["href"]
            if "/article/" not in href:
                continue
            if href.startswith("/"):
                href = "https://apnews.com" + href

            normalized = _normalize_url(href)
            if normalized in seen_paths:
                continue

            parent_classes = a_tag.parent.get("class", [])
            if any(c in skip_classes for c in parent_classes):
                continue

            seen_paths.add(normalized)

            title = a_tag.get_text(strip=True)
            if not title or len(title) < 10:
                # Fall back to slug-based title for articles with no visible text
                url_slug = normalized.rstrip("/").split("/")[-1]
                title = url_slug.replace("-", " ")[:100]
            if not title or len(title) < 5:
                continue

            articles.append({"url": normalized, "title": title, "summary": ""})

        logger.info(f"Found {len(articles)} unique article links from {hub_url}")
        return articles

    except Exception as e:
        logger.error(f"Hub scrape failed for {hub_url}: {e}")
        return []


def fetch_new_articles(seen_urls):
    """
    Fetch candidate articles from all configured AP hub pages,
    filtering out already-processed URLs and articles older than MAX_AGE_HOURS.

    Returns a list of article dicts with keys: url, title, summary, published_time.
    """
    normalized_seen = {_normalize_url(u) for u in seen_urls}
    candidates = []
    seen_in_batch = set()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=MAX_AGE_HOURS)
    now    = datetime.now(timezone.utc)

    for hub_url in AP_HUB_PAGES:
        articles = _scrape_hub(hub_url)
        for article in articles:
            url   = article["url"]
            title = article["title"]

            if url in normalized_seen or url in seen_in_batch:
                continue
            if _is_excluded(title):
                continue

            pub_date = _date_from_url(url)
            if pub_date is None:
                # No date in URL: pass through (old-format AP URLs)
                logger.debug(f"No date in URL, passing: {title[:50]}")
            elif pub_date > now:
                # Future date likely means a timezone parsing edge case; pass through
                logger.warning(f"Future date in URL, passing: {title[:50]}")
            elif pub_date < cutoff:
                logger.info(f"Too old ({pub_date.strftime('%m-%d')}), skipped: {title[:50]}")
                continue
            else:
                logger.info(f"Recent ({pub_date.strftime('%m-%d')}), keep: {title[:50]}")

            article["published_time"] = pub_date.isoformat() if pub_date else None
            candidates.append(article)
            seen_in_batch.add(url)

    logger.info(f"Total new candidates after date filter: {len(candidates)}")
    return candidates
