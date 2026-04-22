"""
ai_processor.py
===============
All LLM interactions for the pipeline.

Four functions map to four distinct agent roles:
    is_major_news()  - DeepSeek classifier: filter hard news from soft
    translate()      - Claude Sonnet: English to Traditional Chinese
    rewrite()        - Gemini 2.5 Pro: editorial rewrite + GEO formatting
    quality_check()  - Claude Haiku: hallucination detection

Each model was chosen for a specific reason:
    - DeepSeek: fast and cheap for a binary classification task
    - Claude Sonnet: highest accuracy for translation fidelity
    - Gemini 2.5 Pro: superior Chinese editorial prose and rhythm
    - Claude Haiku: deterministic, low-cost verification at Temperature=0.1

All models are called via OpenRouter, allowing easy model swapping
through environment variables without code changes.
"""

import json
import logging
import re
import requests
from config import (
    OPENROUTER_BASE_URL, OPENROUTER_HEADERS,
    TRANSLATION_MODEL, REWRITE_MODEL, CLASSIFIER_MODEL, QC_MODEL,
    CLASSIFIER_SYSTEM_PROMPT, TRANSLATION_SYSTEM_PROMPT,
    REWRITE_SYSTEM_PROMPT, QC_SYSTEM_PROMPT,
)

logger = logging.getLogger(__name__)


def _call_llm(model, system, user_content, max_tokens=4096, temperature=0.3):
    """
    Shared LLM call function using the OpenRouter API.
    Returns the response text, or None on failure.
    """
    payload = {
        "model":       model,
        "max_tokens":  max_tokens,
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user",   "content": user_content},
        ],
    }
    try:
        resp = requests.post(
            OPENROUTER_BASE_URL, headers=OPENROUTER_HEADERS,
            json=payload, timeout=120,
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"].strip()
    except Exception as e:
        logger.error(f"LLM call failed (model={model}): {e}")
        return None


def is_major_news(title, summary=""):
    """
    Classify whether an article is hard news worth processing.

    Uses DeepSeek at Temperature=0.1 for near-deterministic output.
    Returns True (process) or False (skip). Defaults to True on failure
    to avoid silently dropping potentially important articles.
    """
    user_msg = f"標題：{title}\n\n摘要：{summary}" if summary else f"標題：{title}"
    raw = _call_llm(
        model=CLASSIFIER_MODEL,
        system=CLASSIFIER_SYSTEM_PROMPT,
        user_content=user_msg,
        max_tokens=150,
        temperature=0.1,
    )
    if not raw:
        logger.warning("Classifier returned empty, defaulting to True")
        return True

    # Strip potential markdown code fences from the response
    raw = raw.strip().lstrip("```json").lstrip("```").rstrip("```").strip()
    try:
        result = json.loads(raw)
        is_major = result.get("is_major", True)
        logger.info(f"Classifier: is_major={is_major}, reason={result.get('reason', '')}")
        return bool(is_major)
    except json.JSONDecodeError:
        logger.warning(f"Classifier JSON parse failed, raw: {raw[:100]}")
        return "true" in raw.lower()


def translate(english_text, source_url):
    """
    Translate English article text to Traditional Chinese.

    Uses Claude Sonnet at Temperature=0.1 for high fidelity.
    The system prompt enforces strict anti-hallucination rules:
    the translator must not add any facts not present in the source.

    The translation output is passed directly to rewrite() as the
    factual ground truth for the QC stage. This design choice ensures
    QC can verify against the full article rather than a truncated excerpt.
    """
    user_msg = f"來源URL：{source_url}\n\n請翻譯以下英文新聞稿：\n\n{english_text}"
    result = _call_llm(
        model=TRANSLATION_MODEL,
        system=TRANSLATION_SYSTEM_PROMPT,
        user_content=user_msg,
        max_tokens=3000,
        temperature=0.1,
    )
    if not result:
        logger.error("Translation returned empty")
    return result


def rewrite(translated_text, original_title, source_url):
    """
    Rewrite the translated text into a GEO-optimized WordPress-ready JSON object.

    Uses Gemini 2.5 Pro at Temperature=0.3 for editorial creativity
    within strict factual constraints. The system prompt prohibits adding
    any information not present in the translated source material.

    Returns a parsed dict with fields including title_zh, body_zh,
    title_seo, meta_description, categories, etc.
    Returns None if the response cannot be parsed or confidence is too low.
    """
    user_msg = (
        f"原文標題：{original_title}\n"
        f"來源URL：{source_url}\n\n"
        f"以下是翻譯素材，請依照規格輸出JSON。"
        f"再次提醒：嚴禁添加任何原文沒有的事實。\n\n{translated_text}"
    )
    raw = _call_llm(
        model=REWRITE_MODEL,
        system=REWRITE_SYSTEM_PROMPT,
        user_content=user_msg,
        max_tokens=6000,
        temperature=0.3,
    )
    if not raw:
        return None

    # Strip markdown code fences that some models add despite instructions
    raw = re.sub(r"^```[a-z]*\n?", "", raw.strip())
    raw = raw.rstrip("`").strip()

    try:
        result = json.loads(raw)
    except json.JSONDecodeError as e:
        logger.error(f"JSON parse failed: {e}\nRaw:\n{raw[:500]}")
        return None

    # Circuit breaker: model triggered the empty-input guard
    if result.get("title_zh") == "ERROR: NO_CONTENT":
        logger.warning("AI triggered empty content circuit breaker")
        return None

    # Skip low-confidence rewrites to avoid publishing unreliable content
    if result.get("confidence", 100) < 40:
        logger.warning(f"Low confidence ({result.get('confidence')}), skipping")
        return None

    return result


def quality_check(rewritten_article, original_english, translated_text=""):
    """
    Fact-check the rewritten article against the translation source.

    Uses Claude Haiku at Temperature=0.1 for deterministic, auditable output.

    Design note: QC uses the full Chinese translation as the reference source,
    not the English original. Early versions used only the first 1000 chars of
    the English text, which caused the second half of articles to go unchecked,
    leading to false positives. The full translation solves this.

    Returns (pass: bool, issues: list).
    Defaults to (True, []) on parse failure to avoid over-blocking.
    """
    body  = rewritten_article.get("body_zh", "")
    title = rewritten_article.get("title_zh", "")

    # Use the full translation as reference if available; fall back to English excerpt
    source = translated_text if translated_text else original_english[:3000]
    source_label = "中文翻譯稿（完整原文翻譯）" if translated_text else "英文原文"

    user_msg = (
        f"【{source_label}（這是唯一事實來源）】\n{source}\n\n"
        f"【中文改寫標題】\n{title}\n\n"
        f"【中文改寫正文】\n{body[:1500]}\n\n"
        f"請判斷：改寫正文中是否有任何內容在上方來源裡完全找不到依據？"
    )

    raw = _call_llm(
        model=QC_MODEL,
        system=QC_SYSTEM_PROMPT,
        user_content=user_msg,
        max_tokens=500,
        temperature=0.1,
    )

    if not raw:
        logger.warning("QC returned empty, defaulting to pass")
        return True, []

    raw = raw.strip().lstrip("```json").lstrip("```").rstrip("```").strip()
    try:
        result = json.loads(raw)
        passed = result.get("pass", True)
        issues = result.get("issues", [])
        if not passed:
            logger.warning(f"QC FAILED: {issues}")
        else:
            logger.info("QC passed")
        return bool(passed), issues
    except json.JSONDecodeError:
        logger.warning(f"QC JSON parse failed: {raw[:200]}, defaulting to pass")
        return True, []
