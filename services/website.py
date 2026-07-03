"""Company website scraping — static fetch first, headless JS render as fallback."""

import asyncio
import logging

import httpx
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

MAX_WEBSITE_CHARS = 3000


def scrape_static(url: str) -> str | None:
    try:
        r = httpx.get(
            url,
            timeout=10,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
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
            return text
    except Exception as e:
        logger.warning(f"JS scrape failed for {url}: {e}")
        return None


def scrape_js(url: str) -> str | None:
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(_scrape_js_async(url))
    finally:
        loop.close()


def get_page_content(url: str) -> str | None:
    if not url.startswith(("http://", "https://")):
        logger.warning(f"Refusing to scrape non-HTTP URL: {url}")
        return None
    content = scrape_static(url)
    if not content:
        logger.info(f"Static scrape empty for {url}, trying JS render")
        content = scrape_js(url)
    return content[:MAX_WEBSITE_CHARS] if content else None
