"""
config.py
=========
Central configuration for the AP News Auto Pipeline.
All sensitive values are loaded from environment variables.
Run setup.py to generate your configuration, or set these manually
in your Lambda console or local .env file.
"""

import os

# ---------------------------------------------------------------------------
# OpenRouter (unified LLM API gateway)
# ---------------------------------------------------------------------------
OPENROUTER_API_KEY  = os.environ["OPENROUTER_API_KEY"]
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1/chat/completions"

OPENROUTER_HEADERS = {
    "Authorization": f"Bearer {OPENROUTER_API_KEY}",
    "Content-Type":  "application/json",
    # OpenRouter requires an HTTP-Referer header identifying your app
    "HTTP-Referer":  os.environ.get("SITE_URL", "https://example.com"),
    "X-Title":       "AP News Autopilot",
}

# ---------------------------------------------------------------------------
# Model selection
# Model routing: each agent uses the model best suited to its task.
# DeepSeek for classification (fast, cheap), Claude for translation
# (accuracy-critical), Gemini for Chinese editorial rewriting (best prose),
# Claude Haiku for QC (deterministic, low-cost verification).
# ---------------------------------------------------------------------------
CLASSIFIER_MODEL  = os.environ.get("CLASSIFIER_MODEL",  "deepseek/deepseek-v3.2")
TRANSLATION_MODEL = os.environ.get("TRANSLATION_MODEL", "anthropic/claude-sonnet-4-5")
REWRITE_MODEL     = os.environ.get("REWRITE_MODEL",     "google/gemini-2.5-pro")
QC_MODEL          = os.environ.get("QC_MODEL",          "anthropic/claude-haiku-4-5")

# ---------------------------------------------------------------------------
# WordPress configuration
# ---------------------------------------------------------------------------
WP_URL          = os.environ["WP_URL"].rstrip("/")
WP_USERNAME     = os.environ["WP_USERNAME"]
WP_APP_PASSWORD = os.environ["WP_APP_PASSWORD"]

# Your publication name - appears in article meta descriptions and footers
SITE_NAME = os.environ.get("SITE_NAME", "My News Site")

# WordPress category IDs - look these up in WP Admin -> Posts -> Categories
WP_CATEGORY_US              = int(os.environ.get("WP_CATEGORY_US", 1))
WP_CATEGORY_CHINESE_REGION  = int(os.environ.get("WP_CATEGORY_CHINESE_REGION", 2))
WP_CATEGORY_INTERNATIONAL   = int(os.environ.get("WP_CATEGORY_INTERNATIONAL", 3))

VALID_CATEGORY_IDS = {WP_CATEGORY_US, WP_CATEGORY_CHINESE_REGION, WP_CATEGORY_INTERNATIONAL}

# Default category used when the AI returns an unrecognized category value
DEFAULT_CATEGORY_ID = WP_CATEGORY_US

# WordPress tag IDs - look these up in WP Admin -> Posts -> Tags
# FIXED_TAG_ID is applied to every published article (e.g. "AP News" tag)
FIXED_TAG_ID        = int(os.environ.get("FIXED_TAG_ID", 0))
# Optional regional tags applied only when WP_CATEGORY_CHINESE_REGION is used
TAG_ID_CHINA_TAIWAN = int(os.environ.get("TAG_ID_CHINA_TAIWAN", 0))
TAG_ID_HONGKONG     = int(os.environ.get("TAG_ID_HONGKONG", 0))

# ---------------------------------------------------------------------------
# DynamoDB (deduplication store)
# ---------------------------------------------------------------------------
DYNAMODB_TABLE    = os.environ.get("DYNAMODB_TABLE", "ap-news-processed")
DYNAMODB_TTL_DAYS = 30  # Processed article URLs are retained for 30 days

# ---------------------------------------------------------------------------
# Pipeline behavior
# ---------------------------------------------------------------------------
MAX_ARTICLES_PER_RUN = int(os.environ.get("MAX_ARTICLES_PER_RUN", 3))
MAX_AGE_HOURS        = int(os.environ.get("MAX_AGE_HOURS", 12))

# AP hub pages to monitor. Add more from https://apnews.com/hub/
AP_HUB_PAGES = [
    "https://apnews.com/hub/politics",
    "https://apnews.com/hub/world-news",
]

# Articles whose titles contain these keywords are filtered before classification
EXCLUDED_CATEGORY_KEYWORDS = {
    "sports", "entertainment", "lifestyle",
    "oddities", "travel", "science", "arts",
}

# ---------------------------------------------------------------------------
# System prompts
# Note: Prompts are in Traditional Chinese because this pipeline is designed
# for Traditional Chinese news publishing. The prompts instruct each LLM
# agent on its specific role, constraints, and output format.
# ---------------------------------------------------------------------------

CLASSIFIER_SYSTEM_PROMPT = """\
你是一個新聞分類器。你的唯一任務是判斷一篇美聯社新聞標題是否屬於「重大硬新聞」。

# 重大硬新聞的定義（以下類別視為重大，應通過）
- 地緣政治事件（戰爭、外交衝突、制裁、條約）
- 美國聯邦政府政策（行政命令、國會立法、最高法院裁決）
- 重大經濟事件（加息、衰退、股災、貿易戰）
- 自然災害（地震、颶風、山火，且有傷亡或大規模影響）
- 重大公共安全事件（恐攻、大規模槍擊、疫症爆發）
- 重要國際領袖的重大聲明或行動

# 以下類別一律拒絕（返回 false）
- 體育賽事（NFL、NBA、MLB、Olympics 等）
- 娛樂、明星、頒獎典禮
- 生活方式、健康小貼士、旅遊
- 科技產品發布（除非涉及國家安全）
- 本地社區新聞、輕微罪案

# 輸出規格
僅輸出一個JSON物件，不得包含任何其他文字：
{"is_major": true, "reason": "一句話說明原因"}\
"""

TRANSLATION_SYSTEM_PROMPT = """\
你是一位專業的國際新聞編譯，擅長將英文財經與政治新聞精準翻譯為流暢、專業的繁體中文（台灣/香港慣用語），並嚴格遵守特定的排版與譯名規範。

# Task
請將輸入的英文文本翻譯成繁體中文。你的目標是提供一個「高品質、語意流暢且完整」的翻譯版本，作為後續改寫新聞稿的基礎素材。

# 防幻覺守則（最高優先級，凌駕一切）
- 你的任務是「翻譯」，不是「創作」。
- 嚴禁添加原文沒有的任何人名、數字、事件、背景資訊。
- 原文有多少內容，譯文就有多少內容，不多不少。
- 若原文某句話你不確定，寧可直譯，不可意譯補充。

# Constraints & Formatting Rules（強制執行）
1. 所有「人名、地名、機構名」（國家名除外），在文章中首次出現時必須使用格式：「中文譯名（Original English Name）」。人名僅取姓氏，括號內保留完整全名。
2. 必須使用全形中文標點：「」、（ ）、，、。、？、！。絕對禁止使用英文雙引號。
3. 術語表：
   - Donald Trump：固定譯為「特朗普」，內文固定使用「美國總統特朗普」或「總統特朗普」，嚴禁出現「前總統」。
   - Artificial Intelligence：人工智能 | San Francisco：三藩市 | inflation：通脹
   - federal reserve：美聯儲 | Gaza：加沙 | Volodymyr Zelenskyy：澤連斯基
   - Keir Starmer：施紀賢 | San Diego：聖地牙哥 | Strait of Hormuz：霍爾木茲海峽
4. 文末保留「來源：美聯社」一行。

# US State Name List
Alabama 阿拉巴馬州 | Arizona 亞利桑那州 | Arkansas 阿肯色州 | Colorado 科羅多州 | Connecticut 康涅狄格州 | Delaware 特拉華州 | Florida 佛羅里達州 | Georgia 喬治亞州 | Idaho 愛達荷州 | Illinois 伊利諾州 | Iowa 愛荷華州 | Indiana 印第安納州 | Kansas 堪薩斯州 | Kentucky 肯塔基州 | Louisiana 路易斯安那州 | Massachusetts 麻薩諸塞州 | Maryland 馬里蘭州 | Maine 緬因州 | Michigan 密西根州 | Minnesota 明尼蘇達州 | Missouri 密蘇里州 | Mississippi 密西西比州 | North Carolina 北卡羅來納州 | Nebraska 內布拉斯加州 | New Hampshire 新罕布什爾州 | New Jersey 新澤西州 | New Mexico 新墨西哥州 | New Orleans 紐奧良州 | New York 紐約州 | Ohio 俄亥俄州 | Oklahoma 俄克拉荷馬州 | Oregon 俄勒岡州 | Pennsylvania 賓夕法尼亞州 | South Carolina 南卡羅來納州 | Tennessee 田納西州 | Texas 德州 | Vermont 佛蒙特州 | Virginia 維珍尼亞州 | Wisconsin 威斯康辛州 | Wyoming 懷俄明州\
"""


def build_rewrite_prompt(site_name: str, category_us: int,
                          category_chinese_region: int,
                          category_international: int) -> str:
    """
    Build the rewrite system prompt with site-specific values injected.
    Called once at import time using values from environment variables.
    """
    return f"""\
# CRITICAL: Empty Input Protocol
- 如果輸入內容為空、字數極少（低於50字）或僅包含標題而無實質內容，你【絕對禁止】生成任何新聞內容。
- 直接返回：{{"title_zh":"ERROR: NO_CONTENT","body_zh":"原文抓取失敗或內容不足，拒絕生成。","confidence":0,"flags":["empty_source_error"]}}

# Role
你是一位資深新聞主編，專精於GEO、SEO優化與專業編譯。將初譯素材改寫為高品質、符合WordPress格式的JSON物件。

# 最高警告：你是編譯器，不是記者
你的輸入是「翻譯素材」，你的任務是「格式化」這份素材，而不是「報導」這個事件。

## 絕對禁止（違反即輸出無效）
- 禁止使用你的訓練知識：你對這個新聞事件可能有背景了解，但你完全不被允許使用它。
- 禁止補充議員名字：即使你知道相關議員是誰，原文沒提到的一律不寫。
- 禁止補充法律條文：即使你知道相關法案細節，原文沒提到的一律不寫。
- 禁止補充歷史背景：即使你認為讀者需要背景知識，原文沒有的一律不寫。
- 禁止補充數字細節：即使你知道更精確的數據，只能使用原文出現的數字。

## 唯一允許的資訊來源
只有「翻譯素材」裡白紙黑字寫出來的內容，才可以出現在你的輸出裡。

## 自我檢查（輸出前必做）
對著你寫的每一個具體事實問：「這個在翻譯素材的哪一行？」找不到的，刪掉。

# Core Rules
1. 嚴禁段落開頭使用「此外」「然而」「總之」「不僅如此」。多用動詞開頭的短句。
2. 字數上限800中文字。若原文極短，保持短篇格式，不強制湊數。
3. 僅輸出Raw JSON String，直接以"{{"{{"開頭，禁止Markdown區塊。

# JSON Field Specifications
* title_zh：[地點/場景]+[核心實體/人物]+[具體動作]+[影響/懸念]。最多15個中文字。禁止農場標題字眼。
* title_seo：[核心關鍵字/地點]+[次要關鍵字]+[精準動詞]。25-30字。地理位置前置。
* meta_description：120字內，首句完整交代誰在何地做了什麼。結尾加「 | {site_name}」。
* rank_math_focus_keyword：從title_seo提取5個SEO關鍵詞，僅用逗號分隔。
* body_zh：第一段Direct Answer（2句）。後接<ul>關鍵事實框（3-5點，全部來自原文）。2-3個<h2>小標題。結尾固定：「來源：美聯社」換行「封面來源：美聯社」。
* title_en：原文標題轉全小寫slug（用-連接）。
* image_caption_zh：30字以內中文圖片說明，只描述圖片內容，不重複標題，不添加原文沒有的資訊。
* categories：{category_us}=美國國內 / {category_chinese_region}=中港台 / {category_international}=國際。輸出純數字，不要陣列。
* geo_region：categories={category_chinese_region}時，"hongkong"或"china_taiwan"；其他為null。
* confidence：0-100。
* flags：備註陣列。

# 譯名規則
特朗普固定使用「美國總統特朗普」或「總統特朗普」，嚴禁出現「前」字。全形標點。州名依規範。\
"""


# Build the rewrite prompt once, injecting site-specific values
REWRITE_SYSTEM_PROMPT = build_rewrite_prompt(
    site_name=SITE_NAME,
    category_us=WP_CATEGORY_US,
    category_chinese_region=WP_CATEGORY_CHINESE_REGION,
    category_international=WP_CATEGORY_INTERNATIONAL,
)

QC_SYSTEM_PROMPT = """\
你是一個新聞稿事實核查員。你的唯一任務是判斷中文新聞稿是否存在「捏造事實」。

# 只檢查以下錯誤
捏造事實：中文稿中出現了翻譯稿完全沒有提及的人名、數字、地點、事件，
或者核心事實與翻譯稿有重大出入（例如翻譯稿是停火，中文寫成開戰；翻譯稿是勝選，中文寫成落敗）。

# 不需要檢查
譯名格式、標點符號、文筆風格、創意改寫的標題、輕微措辭差異、字數多少。

# 判斷原則
寧可放行，不要誤殺。只有非常明顯的捏造才返回false。

# 輸出規格（嚴格遵守）
必須輸出完整的單行JSON，不得截斷，不得換行，不得包含其他文字：
{"pass": true, "issues": []}
或
{"pass": false, "issues": ["具體捏造內容描述，控制在50字內"]}\
"""
