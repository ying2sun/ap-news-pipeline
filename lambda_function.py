"""
lambda_function.py
==================
AWS Lambda entry point for the AP News Auto Pipeline.

Triggered by EventBridge on a schedule (every 10 minutes by default).
Orchestrates the full pipeline:
    1. Fetch new AP article candidates
    2. Classify each candidate (DeepSeek)
    3. For each major article: extract, translate, rewrite, QC, publish
    4. Record all outcomes in DynamoDB for deduplication

DynamoDB deduplication logic:
    - "published", "filtered_by_classifier", "extraction_failed" etc.
      are treated as permanently seen: skip on next run.
    - "qc_failed" articles are retried up to MAX_QC_RETRIES times,
      then permanently skipped as "qc_failed_permanent".
"""

import json
import logging
import time
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse, urlunparse

import boto3
from botocore.exceptions import ClientError

from config import DYNAMODB_TABLE, DYNAMODB_TTL_DAYS, MAX_ARTICLES_PER_RUN
from rss_fetcher import fetch_new_articles
from content_extractor import extract
from ai_processor import is_major_news, translate, rewrite, quality_check
from wp_publisher import upload_and_publish

logger = logging.getLogger()
logger.setLevel(logging.INFO)

dynamodb = boto3.resource("dynamodb")
table    = dynamodb.Table(DYNAMODB_TABLE)

# Maximum number of QC failures before an article is permanently skipped
MAX_QC_RETRIES = 2


def _normalize_url(url):
    """Normalize URL for consistent DynamoDB key storage."""
    parsed = urlparse(url)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", "", ""))


def get_seen_urls():
    """
    Scan DynamoDB for all previously processed article URLs.

    Articles with status "qc_failed" and retry count below MAX_QC_RETRIES
    are excluded from the seen set so they can be retried on the next run.
    """
    try:
        resp = table.scan(
            ProjectionExpression="article_url, #s, qc_retries",
            ExpressionAttributeNames={"#s": "status"},
        )
        seen = set()
        for item in resp.get("Items", []):
            status  = item.get("status", "")
            retries = int(item.get("qc_retries", 0))
            if status == "qc_failed" and retries < MAX_QC_RETRIES:
                # Allow retry: do not add to seen set
                continue
            seen.add(_normalize_url(item["article_url"]))
        return seen
    except ClientError as e:
        logger.error(f"DynamoDB scan failed: {e}")
        return set()


def get_qc_retries(url):
    """Return current QC retry count for a URL, or 0 if not found."""
    normalized = _normalize_url(url)
    try:
        resp = table.get_item(Key={"article_url": normalized})
        return int(resp.get("Item", {}).get("qc_retries", 0))
    except ClientError:
        return 0


def mark_processed(url, status, wp_post_id=None, qc_retries=None):
    """
    Write or update the processing record for an article URL in DynamoDB.

    TTL is set to DYNAMODB_TTL_DAYS days from now so old records are
    automatically deleted and do not accumulate indefinitely.
    """
    normalized = _normalize_url(url)
    ttl = int(
        (datetime.now(timezone.utc) + timedelta(days=DYNAMODB_TTL_DAYS)).timestamp()
    )
    item = {
        "article_url":  normalized,
        "status":       status,
        "processed_at": datetime.now(timezone.utc).isoformat(),
        "ttl":          ttl,
    }
    if wp_post_id:
        item["wp_post_id"] = wp_post_id
    if qc_retries is not None:
        item["qc_retries"] = qc_retries
    try:
        table.put_item(Item=item)
    except ClientError as e:
        logger.error(f"DynamoDB write failed for {normalized}: {e}")


def handler(event, context):
    """
    Lambda handler. Called by EventBridge on each scheduled trigger.

    Processing cap: MAX_ARTICLES_PER_RUN articles per invocation to stay
    within the Lambda timeout (8 minutes). Classifier scans up to
    MAX_CLASSIFY candidates to find enough major articles.
    """
    logger.info("=== AP News Pipeline triggered ===")
    results = {
        "processed":           0,
        "skipped_classifier":  0,
        "qc_failed":           0,
        "failed":              0,
    }

    seen_urls  = get_seen_urls()
    logger.info(f"Seen URLs in DB: {len(seen_urls)}")
    candidates = fetch_new_articles(seen_urls)

    if not candidates:
        logger.info("No new articles found.")
        return {"statusCode": 200, "body": json.dumps(results)}

    logger.info(f"Total candidates: {len(candidates)}, classifying to find {MAX_ARTICLES_PER_RUN}")

    major_articles = []
    MAX_CLASSIFY   = 20  # Scan at most 20 candidates per run to control cost

    for meta in candidates[:MAX_CLASSIFY]:
        if len(major_articles) >= MAX_ARTICLES_PER_RUN:
            logger.info(f"Found enough ({MAX_ARTICLES_PER_RUN}), stopping classifier")
            break
        if is_major_news(meta["title"], meta.get("summary", "")):
            major_articles.append(meta)
        else:
            logger.info(f"Filtered out: {meta['title']}")
            mark_processed(meta["url"], "filtered_by_classifier")
            results["skipped_classifier"] += 1

    logger.info(f"Major articles to process: {len(major_articles)}")

    for article_meta in major_articles:
        url, title = article_meta["url"], article_meta["title"]
        logger.info(f"Processing: {title}")
        try:
            # Step 1: Extract article text and cover image
            extracted = extract(url)
            if not extracted:
                mark_processed(url, "extraction_failed")
                results["failed"] += 1
                continue

            # Step 2: Translate English -> Traditional Chinese
            translated = translate(extracted["text"], url)
            if not translated:
                mark_processed(url, "translation_failed")
                results["failed"] += 1
                continue

            # Step 3: Rewrite translation into GEO-formatted WordPress JSON
            rewritten = rewrite(translated, title, url)
            if not rewritten:
                mark_processed(url, "rewrite_failed")
                results["failed"] += 1
                continue

            # Step 4: QC fact-check against the full translation
            qc_pass, qc_issues = quality_check(rewritten, extracted["text"], translated)
            if not qc_pass:
                retries = get_qc_retries(url) + 1
                logger.warning(f"QC FAILED (attempt {retries}/{MAX_QC_RETRIES}): {qc_issues}")
                if retries >= MAX_QC_RETRIES:
                    logger.warning(f"Max QC retries reached, permanently skipping: {title}")
                    mark_processed(url, "qc_failed_permanent", qc_retries=retries)
                else:
                    mark_processed(url, "qc_failed", qc_retries=retries)
                results["qc_failed"] += 1
                continue

            # Step 5: Upload image and publish draft to WordPress
            wp_post_id = upload_and_publish(rewritten, extracted.get("image"))
            if not wp_post_id:
                mark_processed(url, "publish_failed")
                results["failed"] += 1
                continue

            mark_processed(url, "published", wp_post_id)
            results["processed"] += 1
            logger.info(f"Draft created: post_id={wp_post_id}")

        except Exception as e:
            logger.exception(f"Unhandled error for {url}: {e}")
            mark_processed(url, "error")
            results["failed"] += 1

        # Brief pause between articles to avoid rate limit bursts
        time.sleep(2)

    logger.info(f"=== Done: {results} ===")
    return {"statusCode": 200, "body": json.dumps(results)}
