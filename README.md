# AP News Auto Pipeline

A serverless, multi-model AI pipeline that automatically monitors AP News, classifies breaking stories, translates them into Traditional Chinese, rewrites them in GEO-optimized format, fact-checks for hallucinations, and publishes draft posts to WordPress — fully automated on AWS Lambda.

---

## Pipeline Architecture

```
EventBridge (every 10 minutes)
    |
    v
Lambda: AP Hub Scraper
    |-- Scrapes AP hub page HTML (AP discontinued RSS in 2023)
    |-- Extracts publication date from URL pattern (zero extra HTTP requests)
    +-- DynamoDB deduplication check
        |
        v  (new articles only)
DeepSeek Classifier  [Temperature=0.1]
    +-- Binary classification: major hard news? (true/false)
        |
        v  (pass only, max 3 per run)
Claude Sonnet: Translation  [Temperature=0.1]
    +-- English full text -> Traditional Chinese draft
        |
        v
Gemini 2.5 Pro: GEO Rewrite  [Temperature=0.3]
    +-- Chinese draft -> GEO-formatted JSON (title, body, SEO meta, categories)
        |
        v
Claude Haiku: QC Fact-Check  [Temperature=0.1]
    +-- Cross-reference rewrite against full translation for hallucinated facts
        |
        v  (pass only, max 2 retries before permanent skip)
WordPress Publisher
    |-- Upload AP cover image to Media Library
    +-- Create draft post with RankMath SEO meta fields
```

---

## Key Design Decisions

**Why scrape HTML instead of using RSS?**
AP discontinued their RSS service in 2023. All old RSS URLs now redirect to HTML hub pages. This module scrapes the hub HTML directly and extracts article links using BeautifulSoup.

**Why extract the date from the URL instead of fetching each article's meta tag?**
Early versions called `_get_published_time()` to fetch the `article:published_time` meta tag per article. Under Lambda's network constraints, this caused frequent silent failures where articles were quietly skipped. Extracting the date from AP's URL pattern (e.g. `us-iran-16-april-2026-xxxxx`) requires zero additional HTTP requests and is more reliable.

**Why use four different models instead of one?**
Each agent has a different priority. DeepSeek is fast and cheap for binary classification. Claude Sonnet has the highest translation fidelity. Gemini 2.5 Pro produces superior Chinese editorial prose and rhythm. Claude Haiku is deterministic and low-cost for structured verification. All models are accessed via OpenRouter, so swapping any model requires only an environment variable change.

**Why does QC use the Chinese translation instead of the English original?**
Early QC compared the rewrite against only the first 1,000 chars of the English source. This left the second half of most articles unchecked, causing the QC agent to misclassify legitimate content as hallucinated. Using the full Chinese translation as the reference source gives the QC agent complete visibility into all facts.

**Why Temperature=0.1 for translation and QC?**
These are precision tasks, not creative ones. Near-deterministic output ensures the translation is faithful and the QC decision is reproducible and auditable.

---

## Technology Stack

| Layer | Technology |
|---|---|
| Trigger | AWS EventBridge (scheduled) |
| Runtime | AWS Lambda, Python 3.12 |
| Deduplication | AWS DynamoDB (TTL: 30 days) |
| Deployment storage | AWS S3 |
| LLM gateway | OpenRouter |
| Classifier | DeepSeek V3.2 |
| Translator | Claude Sonnet (Anthropic) |
| Rewriter | Gemini 2.5 Pro (Google) |
| QC / Fact-checker | Claude Haiku (Anthropic) |
| SEO plugin | RankMath (WordPress) |
| Content extraction | trafilatura + BeautifulSoup |

---

## Project Structure

```
ap_news_pipeline/
|-- setup.py              # Interactive configuration wizard
|-- config.py             # All settings loaded from environment variables
|-- lambda_function.py    # Lambda handler and orchestration logic
|-- rss_fetcher.py        # AP hub scraper and date filtering
|-- content_extractor.py  # Article text and image extraction
|-- ai_processor.py       # All LLM calls (classify, translate, rewrite, QC)
|-- wp_publisher.py       # WordPress REST API integration
|-- .env.example          # Environment variable template
|-- requirements.txt      # Python dependencies
```

---

## Setup

### Prerequisites

- AWS account with Lambda, DynamoDB, S3, EventBridge, and IAM access
- OpenRouter API key: https://openrouter.ai
- WordPress site with Application Passwords enabled
- RankMath plugin with REST API enabled (RankMath -> General Settings -> Others -> REST API)

### 1. Configure environment variables

```bash
python setup.py
```

This walks you through all required settings and generates a `.env` file for local testing and a formatted list of variables to paste into your Lambda console.

Alternatively, copy `.env.example` to `.env` and fill in values manually.

### 2. Create DynamoDB table

In AWS Console or CLI:
```bash
aws dynamodb create-table \
  --table-name ap-news-processed \
  --attribute-definitions AttributeName=article_url,AttributeType=S \
  --key-schema AttributeName=article_url,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST \
  --region us-east-2
```

Enable TTL on the `ttl` attribute in the DynamoDB console after creation.

### 3. Deploy to Lambda

**Install dependencies for Lambda (Linux x86_64 target):**
```bash
mkdir package
pip install trafilatura requests beautifulsoup4 lxml lxml_html_clean \
  --platform manylinux2014_x86_64 \
  --target ./package \
  --implementation cp \
  --python-version 3.12 \
  --only-binary=:all: \
  --quiet
pip install feedparser --target ./package --quiet
```

**Package and deploy:**
```bash
cp *.py package/
cd package
zip -r ../ap_news_pipeline.zip . -q
cd ..
aws s3 cp ap_news_pipeline.zip s3://your-s3-bucket/
aws lambda update-function-code \
  --function-name ap-news-pipeline \
  --s3-bucket your-s3-bucket \
  --s3-key ap_news_pipeline.zip \
  --region us-east-2
```

**Lambda configuration:**
- Runtime: Python 3.12
- Memory: 512 MB
- Timeout: 8 minutes
- Handler: `lambda_function.handler`
- IAM role: needs DynamoDB read/write and CloudWatch Logs permissions

### 4. Add environment variables to Lambda

Paste the output from `setup.py` into Lambda -> Configuration -> Environment Variables.

### 5. Create EventBridge trigger

In Lambda -> Configuration -> Triggers, add an EventBridge rule:
- Schedule expression: `rate(10 minutes)`

### 6. Switch from draft to publish

Once you have reviewed the pipeline output and are satisfied with quality, change one line in `wp_publisher.py`:
```python
"status": "draft",   # Change to "publish" for production
```

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `Total new candidates: 0` | All articles already in DB or older than MAX_AGE_HOURS | Normal behavior, wait for new articles |
| `QC FAILED` repeatedly | Rewrite model adding facts not in source | Auto-retries up to 2 times, then permanently skips |
| `JSON parse failed` | Rewrite model output truncated | Increase `max_tokens` in `rewrite()` call |
| Lambda timeout | Processing taking over 8 minutes | Reduce `MAX_ARTICLES_PER_RUN` or `MAX_CLASSIFY` |
| WordPress 401 error | App Password expired or incorrect | Regenerate WordPress Application Password |
| DynamoDB AccessDenied | IAM permissions missing | Add DynamoDB read/write to the Lambda IAM role |

---

## Notes on System Prompts

The system prompts in `config.py` are written in Traditional Chinese. This is intentional: the pipeline is designed for Traditional Chinese news publishing, and prompts written in the target language produce more consistent results. The prompts enforce strict anti-hallucination rules, terminology standards, and output format requirements for each agent.

---

## License

MIT License. See LICENSE file.
