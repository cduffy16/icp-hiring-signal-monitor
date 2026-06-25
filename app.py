import os
import asyncio
import logging
import httpx
from urllib.parse import urlparse
from flask import Flask, request, jsonify
from bs4 import BeautifulSoup
from anthropic import Anthropic
from dotenv import load_dotenv
from hiring_signals import run_hiring_signal_check
from hiring_signals_mntn import run_hiring_signal_check as run_mntn_signal_check

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__)
client = Anthropic()

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


def scrape_static(url: str) -> str | None:
    try:
        r = httpx.get(
            url,
            timeout=10,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT}
        )
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        for tag in soup(["nav", "footer", "script", "style", "header"]):
            tag.decompose()
        text = soup.get_text(separator=" ", strip=True)
        return text if len(text) > 500 else None
    except Exception as e:
        logger.warning(f"Static scrape failed for {url}: {e}")
        return None


async def _scrape_js_async(url: str) -> str | None:
    try:
        from playwright.async_api import async_playwright
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            await page.goto(url, wait_until="networkidle", timeout=15000)
            text = await page.inner_text("body")
            await browser.close()
            return text[:8000]
    except Exception as e:
        logger.warning(f"JS scrape failed for {url}: {e}")
        return None


def scrape_js(url: str) -> str | None:
    # Flask is sync so we can't reuse an existing event loop
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(_scrape_js_async(url))
    finally:
        loop.close()


def get_page_content(url: str) -> str | None:
    content = scrape_static(url)
    if content:
        return content
    logger.info(f"Static scrape empty for {url}, trying JS render")
    return scrape_js(url)


@app.route("/enrich", methods=["POST"])
def enrich():
    data = request.json or {}
    url = data.get("website_url", "").strip()
    name = data.get("company_name", "this company").strip()[:200]

    if not url:
        return jsonify({"error": "website_url required"}), 400

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return jsonify({"error": "website_url must be a valid http or https URL"}), 400

    raw = get_page_content(url)
    if not raw:
        return jsonify({"website_summary": "Could not retrieve website content."}), 200

    prompt = f"""You are researching {name} for a B2B sales rep.

From this website content extract:
1. What the company does (2 sentences max)
2. Their primary customers or target market
3. Key products or services
4. Any AI, data, or ML signals (do they mention AI initiatives, data pipelines, model training?)
5. Company size or growth signals visible on the site
6. Any named technology partners or integrations

Website content:
{raw[:7000]}

Write a concise 4-5 sentence briefing. Flag AI/data signals prominently as they are high priority."""

    try:
        msg = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=600,
            messages=[{"role": "user", "content": prompt}]
        )
        return jsonify({"website_summary": msg.content[0].text})
    except Exception as e:
        logger.error(f"Claude API error for {name}: {e}")
        return jsonify({"error": "AI analysis failed — check your API key"}), 500


@app.route("/check-hiring", methods=["POST"])
def check_hiring():
    data = request.json or {}
    company_name = data.get("company_name", "").strip()
    account_id = data.get("account_id", "").strip()

    if not company_name or not account_id:
        return jsonify({"error": "company_name and account_id required"}), 400

    try:
        result = run_hiring_signal_check(company_name, account_id)
        return jsonify(result)
    except Exception as e:
        logger.error(f"check-hiring failed for {company_name}: {e}")
        return jsonify({"error": "Signal check failed — see server logs"}), 500


@app.route("/check-hiring-mntn", methods=["POST"])
def check_hiring_mntn():
    data = request.json or {}
    company_name = data.get("company_name", "").strip()
    account_id = data.get("account_id", "").strip()

    if not company_name or not account_id:
        return jsonify({"error": "company_name and account_id required"}), 400

    try:
        result = run_mntn_signal_check(company_name, account_id)
        return jsonify(result)
    except Exception as e:
        logger.error(f"check-hiring-mntn failed for {company_name}: {e}")
        return jsonify({"error": "Signal check failed — see server logs"}), 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5001))
    app.run(host="0.0.0.0", port=port)
