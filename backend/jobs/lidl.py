import asyncio
import contextlib
import logging
import re
from datetime import datetime, timedelta
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright

from backend.constants import Chain, Unit
from backend.db.models import Pricing, Product, Translation, TranslationItem
from backend.services.pricings import pricings_save

LIDL_URL = "https://www.lidl.fi"
TZ_HELSINKI = ZoneInfo("Europe/Helsinki")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def parse_date(date_str, year):
    day, month = date_str.rstrip(".").split(".")
    return datetime(year, int(month), int(day), tzinfo=TZ_HELSINKI)


async def fetch_offers():
    logger.info("Starting Lidl parser...")
    browser = None
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=False)
            context = await browser.new_context(viewport={"width": 1920, "height": 1080})
            page = await context.new_page()
            await page.goto(LIDL_URL, wait_until="domcontentloaded")

            # 1) accept cookies and wait until the banner is definitely gone
            await page.wait_for_selector("#onetrust-reject-all-handler", timeout=20000)
            await page.locator("#onetrust-reject-all-handler").click()
            # banner
            with contextlib.suppress(PlaywrightTimeoutError):
                await page.locator("#onetrust-banner-sdk").wait_for(state="hidden", timeout=15000)
            # dark overlay
            with contextlib.suppress(PlaywrightTimeoutError):
                await page.locator(".onetrust-pc-dark-filter").wait_for(
                    state="hidden", timeout=15000
                )

            # 2) find the offers link and navigate to it explicitly via page.goto (no click)
            await page.wait_for_selector(
                'a.AHeroStageItems__Item--Wrapper[href*="lidl-plus-tarjoukset"]',
                timeout=20000,
            )
            lidl_plus_link = page.locator(
                'a.AHeroStageItems__Item--Wrapper[href*="lidl-plus-tarjoukset"]'
            ).first
            href = await lidl_plus_link.get_attribute("href")
            if not href:
                logger.error("Failed to get href for Lidl Plus-tarjoukset link")
                return []

            target_url = urljoin(LIDL_URL, href)
            logger.info(f"Navigating to offers page: {target_url}")
            await page.goto(target_url, wait_until="load", timeout=30000)

            # sometimes the active tab is applied via tabCode — make sure content is loaded
            # 3) scroll ONLY now
            await auto_scroll(page)

            # 4) wait for product cards to appear
            # first wait for them to be attached to the DOM...
            await page.wait_for_selector("div.product-grid-box", state="attached", timeout=60000)
            # ...and ensure there are at least some
            await page.wait_for_function(
                "(() => document.querySelectorAll('div.product-grid-box').length > 0)()",
                timeout=60000,
            )

            offers = await page.query_selector_all("div.product-grid-box")
            logger.info(f"Found products: {len(offers)}")
            return await parse_offers(offers)

    finally:
        if browser:
            await browser.close()


async def auto_scroll(page, step=400, delay=0.3, stable_rounds=3):
    """
    Smooth scroll to the bottom of the page.
    Stops when the page height doesn't change for stable_rounds consecutive times.
    """
    last_height = await page.evaluate("document.body.scrollHeight")
    same_height_count = 0

    while same_height_count < stable_rounds:
        # Scroll down by step
        await page.evaluate(f"window.scrollBy(0, {step});")
        await asyncio.sleep(delay)

        # Check new height
        new_height = await page.evaluate("document.body.scrollHeight")
        if new_height == last_height:
            same_height_count += 1
        else:
            same_height_count = 0  # reset counter if height changed
        last_height = new_height


async def parse_offers(offers):
    """Parse products and build Pricing objects"""
    pricings = []
    current_year = datetime.now().year

    for offer in offers:
        try:
            # Get product title
            title_fi = await offer.eval_on_selector(
                "div.product-grid-box__title",
                "el => (el.firstChild ? el.firstChild.textContent : el.textContent).trim()",
            )

            if not title_fi:
                logger.warning("Title field not found, skipping product")
                continue

            title_translation = Translation(
                fi=TranslationItem(content=title_fi, translated=False),
                en=None,
                sv=None,
            )

            # Image
            img = await offer.query_selector("img")
            img_url = None
            if img:
                img_url = await img.get_attribute("src") or await img.get_attribute("data-src")
            if not img_url:
                logger.warning(f"Image not found for {title_fi}")

            # Date
            badge = await offer.query_selector("span.ods-badge__label")
            date_text = await badge.inner_text() if badge else None
            if date_text:
                if " - " in date_text:
                    parts = date_text.split()
                    start_date = parse_date(parts[1], current_year)
                    end_date = parse_date(parts[3], current_year)
                elif "alkaen" in date_text:
                    parts = date_text.split()
                    start_date = parse_date(parts[1], current_year)
                    end_date = start_date + timedelta(days=7)
                else:
                    logger.warning(f"Unexpected date format: {date_text}")
                    start_date = end_date = None
            else:
                start_date = end_date = None

            # Description
            description_el = await offer.query_selector("div.product-grid-box__desc")
            description_fi = await description_el.inner_text() if description_el else None
            description_translation = (
                Translation(
                    fi=TranslationItem(content=description_fi or "", translated=False),
                    en=None,
                    sv=None,
                )
                if description_fi
                else None
            )

            # Product link and item_id
            link_el = await offer.query_selector("a.odsc-tile__link")
            href_value = await link_el.get_attribute("href") if link_el else None
            if not href_value:
                logger.warning(f"Link not found for {title_fi}")
                continue
            item_id_match = re.search(r"/p/[\w-]+/(p\d+)", href_value)
            if not item_id_match:
                logger.warning(f"item_id not found in {href_value}")
                continue
            item_id = item_id_match.group(1)
            url_product = LIDL_URL + href_value.split("&tabCode")[0]

            # Price
            price_el = await offer.query_selector("div.ods-price__value")
            price_text = await price_el.inner_text() if price_el else None
            if price_text:
                # Clean: remove €, spaces, non-breaking spaces
                cleaned_price = price_text.replace("€", "").replace("\u00a0", "").strip()
                price = float(cleaned_price.replace(",", "."))
            else:
                price = None

            # Discount
            # --- Discount and quantity ---
            discount_el = await offer.query_selector("span.ods-price__box-content-text-el")
            discount_text = await discount_el.inner_text() if discount_el else None

            discount_percent = None
            unit = Unit.pc  # default 'piece' (kpl)

            if discount_text:
                # Find KPL (units count)
                # kpl_match = re.search(r"(\d+)\s*KPL", discount_text, re.IGNORECASE)
                # if kpl_match:
                #     units_in_package = int(kpl_match.group(1))

                # Find discount percent
                discount_match = re.search(r"(\d+)\s*%", discount_text)
                if discount_match:
                    discount_percent = int(discount_match.group(1))

            unit_price = price

            # --- Old price ---
            old_price_el = await offer.query_selector("div.ods-price__stroke-price s")
            old_price_text = await old_price_el.inner_text() if old_price_el else None
            old_price = None
            if old_price_text:
                old_price_clean = old_price_text.replace("€", "").replace(",", ".").strip()
                try:
                    old_price = float(old_price_clean)
                except ValueError:
                    old_price = None

            units_per_customer = None
            price_per_unit = None

            # Product
            product = Product(
                id_external=item_id,
                source=Chain.lidl,
                title=title_translation,
                description=description_translation,
                unit=unit,
                category_id=None,
                # media=[MediaItem(url=img_url)] if img_url else [],
            )

            # Pricing
            pricing = Pricing(
                product_id=product.id,
                id_external=product.id_external,
                price=price,
                price_original=old_price,
                chain=Chain.lidl,
                valid_from=start_date,
                valid_to=end_date,
                unit=unit,
                unit_price=unit_price,
                unit_price_measure=unit,
                units_per_customer=units_per_customer,
                price_per_unit=price_per_unit,
                discount_percent=discount_percent,
                product=product,
                url_external=url_product,
            )

            pricings.append(pricing)

        except Exception as e:
            logger.error(f"Error while processing product: {e}", exc_info=True)
            continue

    logger.info(f"Processed {len(pricings)} products")
    return pricings


def main():
    offers = asyncio.run(fetch_offers())  # run coroutine manually
    if offers:
        saved_pricings = pricings_save(offers)
        logger.info(f"Saved {len(saved_pricings)} records")
    else:
        logger.info("No data to save")


if __name__ == "__main__":
    main()
