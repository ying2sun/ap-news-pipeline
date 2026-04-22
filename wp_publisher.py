"""
wp_publisher.py
===============
Publishes processed articles to WordPress via the REST API.

Handles:
    - Image download from AP's CDN and upload to WP Media Library
    - RankMath SEO meta field injection
    - Category and tag resolution based on the AI's classification output
    - Post creation as draft (switch to "publish" when ready for production)
"""

import logging
import mimetypes
import requests
from requests.auth import HTTPBasicAuth
from config import (
    WP_URL, WP_USERNAME, WP_APP_PASSWORD,
    DEFAULT_CATEGORY_ID, VALID_CATEGORY_IDS,
    FIXED_TAG_ID, TAG_ID_CHINA_TAIWAN, TAG_ID_HONGKONG,
    WP_CATEGORY_CHINESE_REGION,
)

logger = logging.getLogger(__name__)
AUTH  = HTTPBasicAuth(WP_USERNAME, WP_APP_PASSWORD)
HEADS = {"Accept": "application/json"}


def _resolve_tags(article):
    """
    Build the list of WordPress tag IDs for this article.

    Every article gets the FIXED_TAG_ID (e.g. an "AP News" tag).
    Regional tags are added only when the article is classified as
    Chinese-region content (WP_CATEGORY_CHINESE_REGION) and a
    geo_region field is present in the rewritten output.
    """
    tags = [FIXED_TAG_ID] if FIXED_TAG_ID else []
    if article.get("categories") == WP_CATEGORY_CHINESE_REGION:
        geo = article.get("geo_region", "")
        if geo == "hongkong" and TAG_ID_HONGKONG:
            tags.append(TAG_ID_HONGKONG)
        elif geo == "china_taiwan" and TAG_ID_CHINA_TAIWAN:
            tags.append(TAG_ID_CHINA_TAIWAN)
    return tags


def _resolve_category(article):
    """
    Resolve the WordPress category ID from the AI's output.

    The AI returns one of the three configured category IDs.
    Falls back to DEFAULT_CATEGORY_ID if the value is unrecognized.
    """
    cat = article.get("categories")
    if isinstance(cat, list) and len(cat) > 0:
        cat = cat[0]
    try:
        cat = int(cat)
    except (TypeError, ValueError):
        logger.warning(f"Cannot parse categories '{cat}', using default {DEFAULT_CATEGORY_ID}")
        return DEFAULT_CATEGORY_ID
    if cat in VALID_CATEGORY_IDS:
        return cat
    logger.warning(f"Invalid categories '{cat}', using default {DEFAULT_CATEGORY_ID}")
    return DEFAULT_CATEGORY_ID


def _upload_image(image_url, caption_zh):
    """
    Download an image from AP's CDN and upload it to the WordPress Media Library.

    Returns the WordPress media_id on success, or None on failure.
    Image upload failure is non-fatal: the article is still published without a cover image.
    """
    try:
        img_resp = requests.get(image_url, timeout=20)
        img_resp.raise_for_status()
        img_bytes = img_resp.content
    except Exception as e:
        logger.error(f"Image download failed: {e}")
        return None

    content_type = img_resp.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
    ext      = mimetypes.guess_extension(content_type) or ".jpg"
    filename = f"ap-{abs(hash(image_url))}{ext}"

    try:
        upload_resp = requests.post(
            f"{WP_URL}/wp-json/wp/v2/media",
            auth=AUTH,
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Content-Type": content_type,
            },
            data=img_bytes,
            timeout=60,
        )
        upload_resp.raise_for_status()
        media_id = upload_resp.json()["id"]
        logger.info(f"Image uploaded: media_id={media_id}")
    except Exception as e:
        logger.error(f"Image upload failed: {e}")
        return None

    # Set caption and alt text (non-fatal if this fails)
    try:
        requests.post(
            f"{WP_URL}/wp-json/wp/v2/media/{media_id}",
            auth=AUTH,
            headers=HEADS,
            json={
                "caption":     caption_zh,
                "alt_text":    "AP Photo",
                "description": "Cover image via AP",
            },
            timeout=30,
        )
    except Exception as e:
        logger.warning(f"Media meta update failed (non-fatal): {e}")

    return media_id


def publish_post(article, media_id):
    """
    Create a WordPress post from the rewritten article dict.

    Posts are created as "draft" by default. Change status to "publish"
    once you have reviewed the pipeline output and are ready for production.

    RankMath SEO fields (title, description, focus keyword) are injected
    via the WordPress REST API meta fields. Requires RankMath REST API
    to be enabled: RankMath -> General Settings -> Others -> REST API.
    """
    category_id = _resolve_category(article)
    tags        = _resolve_tags(article)

    post_body = {
        "title":      article["title_zh"],
        "slug":       article.get("title_en", ""),
        "content":    article["body_zh"],
        "status":     "draft",   # Change to "publish" for production
        "categories": [category_id],
        "tags":       tags,
        "meta": {
            "rank_math_title":         article.get("title_seo", ""),
            "rank_math_description":   article.get("meta_description", ""),
            "rank_math_focus_keyword": article.get("rank_math_focus_keyword", ""),
        },
    }
    if media_id:
        post_body["featured_media"] = media_id

    try:
        resp = requests.post(
            f"{WP_URL}/wp-json/wp/v2/posts",
            auth=AUTH, headers=HEADS, json=post_body, timeout=30,
        )
        resp.raise_for_status()
        post_id = resp.json()["id"]
        logger.info(f"Draft created: post_id={post_id}, category={category_id}, tags={tags}")
        return post_id
    except Exception as e:
        logger.error(f"Post creation failed: {e}")
        if hasattr(e, "response") and e.response is not None:
            logger.error(f"WP response: {e.response.text[:500]}")
        return None


def upload_and_publish(article, image_info):
    """
    Orchestrate image upload and post creation.
    Image upload is attempted first; post is created regardless of image outcome.
    """
    media_id = None
    if image_info and image_info.get("url"):
        media_id = _upload_image(image_info["url"], article.get("image_caption_zh", ""))
    return publish_post(article, media_id)
