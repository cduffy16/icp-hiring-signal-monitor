import os
import httpx
from flask import Flask, request, jsonify
from bs4 import BeautifulSoup
from anthropic import Anthropic
from dotenv import load_dotenv

load_dotenv()
app = Flask(__name__)
client = Anthropic()

def scrape_static(url):
    try:
        r = httpx.get(url, timeout=10, follow_redirects=True,
                      headers={"User-Agent": "Mozilla/5.0"})
        soup = BeautifulSoup(r.text, "html.parser")
        for tag in soup(["nav","footer","script","style","header"]):
            tag.decompose()
        text = soup.get_text(separator=" ", strip=True)
        return text if len(text) > 500 else None
    except Exception:
        return None

async def scrape_js(url):
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        await page.goto(url, wait_until="networkidle", timeout=15000)
        text = await page.inner_text("body")
        await browser.close()
        return text[:8000]

@app.route("/enrich", methods=["POST"])
def enrich():
    data = request.json
    url = data.get("website_url", "").strip()
    name = data.get("company_name", "this company")

    if not url:
        return jsonify({"error": "website_url required"}), 400

    # Try static first, fall back to JS rendering
    raw = scrape_static(url)
    if not raw:
        import asyncio
        raw = asyncio.run(scrape_js(url))

    if not raw:
        return jsonify({"website_summary": "Could not retrieve website content."}), 200

    # Summarize with Claude
    msg = client.messages.create(
        model="claude-opus-4-5",
        max_tokens=600,
        messages=[{
            "role": "user",
            "content": f"""You are researching {name} for a B2B sales rep at a data/AI company.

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
        }]
    )
    return jsonify({"website_summary": msg.content[0].text})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5001))
    app.run(host="0.0.0.0", port=port)
