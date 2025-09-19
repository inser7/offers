import asyncio
import logging
import re
from datetime import datetime, timedelta
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright

from backend.constants import Chain, Unit
from backend.db.models import Media, MediaItem, Pricing, Product, Translation, TranslationItem
from backend.services.pricings import pricings_save

LIDL_URL = "https://www.lidl.fi"
TZ_HELSINKI = ZoneInfo("Europe/Helsinki")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def parse_date(date_str: str, year: int) -> datetime:
    """Parse a string like '8.9.' into a datetime with timezone."""
    day, month = date_str.rstrip(".").split(".")
    return datetime(year, int(month), int(day), tzinfo=TZ_HELSINKI)

def extract_dates(date_text: str, year: int) -> tuple[datetime | None, datetime | None]:
    """
    Search for dates like '8.9.' or '10.9.' in a string.
    Returns start_date, end_date (both datetime or None).
    """
    matches = re.findall(r"(\d{1,2}\.\d{1,2}\.?)", date_text)
    if not matches:
        logger.warning(f"Could not find dates in string: {date_text!r}")
        return None, None

    try:
        start_date = parse_date(matches[0], year)
        end_date = parse_date(matches[-1], year)
        if end_date:
            # End date is always set to the end of the day
            end_date = end_date.replace(hour=23, minute=59, second=59, microsecond=999999)
        return start_date, end_date
    except Exception as e:
        logger.warning(f"Error parsing date {date_text!r}: {e}")
        return None, None

async def get_offer_dates(offer_element, page) -> tuple[datetime, datetime]:
    """
    Get the offer dates for a product.
    1) Try to get date from the product badge.
    2) If no date or 'Myymälässä', get date from the currently active offer at the top of the page.
    3) If still no date, use today + 6 days 23:59:59.
    """
    current_year = datetime.now().year

    # 1) Try to get date from the product badge
    badge = await offer_element.query_selector("span.ods-badge__label")
    date_text = await badge.inner_text() if badge else None
    start_date, end_date = extract_dates(date_text or "", current_year)
    if start_date and end_date:
        return start_date, end_date

    # 2) Try to get date from the legal text section
    try:
        legal_text = await page.query_selector("section.ATheLegalText strong")
        if legal_text:
            date_text = await legal_text.inner_text()
            start_date, end_date = extract_dates(date_text or "", current_year)
            if start_date and end_date:
                return start_date, end_date
    except Exception as e:
        logger.warning(f"Could not get date from the legal text section: {e}")

    # 3) If still no date, set to end of current week (Sunday)
    start_date = datetime.now(tz=TZ_HELSINKI)
    # weekday(): Monday=0, Sunday=6
    days_until_sunday = 6 - start_date.weekday()
    end_date = start_date + timedelta(days=days_until_sunday)
    end_date = end_date.replace(hour=23, minute=59, second=59, microsecond=999999)
    return start_date, end_date

async def fetch_offers():
    logger.info("Starting Lidl parser...")
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context(viewport={"width": 1920, "height": 1080})
        page = await context.new_page()
        await page.goto(LIDL_URL, wait_until="domcontentloaded")

        # Accept cookies
        try:
            await page.wait_for_selector("#onetrust-reject-all-handler", timeout=10000)
            await page.locator("#onetrust-reject-all-handler").click()
            await page.locator("#onetrust-banner-sdk").wait_for(state="hidden", timeout=10000)
            await page.locator(".onetrust-pc-dark-filter").wait_for(state="hidden", timeout=10000)
        except PlaywrightTimeoutError:
            logger.info("Cookie banner not found or already dismissed")

        all_pricings = []

        # --- Collect all week panels ---
        panels = await page.query_selector_all("div.ANewHeroStage__Body")
        logger.info(f"Found {len(panels)} week panels")

        # --- Collect offer links from all panels ---
        all_links = []
        for idx, panel in enumerate(panels):
            offer_link_elements = await panel.query_selector_all("li.ux-masonry-grid__item a.ABaseContentTile__content")
            links = [
                urljoin(LIDL_URL, await el.get_attribute("href"))
                for el in offer_link_elements
                if await el.get_attribute("href")
            ]
            logger.info(f"Panel {idx}: found {len(links)} offers")
            all_links.extend(links)

        # --- Navigate and parse each offer page ---
        for target_url in all_links:
            logger.info(f"Navigating to offer page: {target_url}")
            await page.goto(target_url, wait_until="load", timeout=30000)
            await auto_scroll(page)
            await page.wait_for_selector("div.product-grid-box", state="attached", timeout=60000)
            await page.wait_for_function(
                "(() => document.querySelectorAll('div.product-grid-box').length > 0)()",
                timeout=60000,
            )
            offers = await page.query_selector_all("div.product-grid-box")
            logger.info(f"Found {len(offers)} products on this offer page")
            pricings = await parse_offers(offers, page)
            all_pricings.extend(pricings)

        await browser.close()
        return all_pricings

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


async def parse_offers(offers, page):
    """Parse products and build Pricing objects"""
    pricings = []

    for offer in offers:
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
        start_date, end_date = await get_offer_dates(offer, page)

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
            media=Media(items=[MediaItem(url=img_url)]) if img_url else None,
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

    logger.info(f"Processed {len(pricings)} products")
    return pricings


def main():
    offers = asyncio.run(fetch_offers())  # вручную запускаем корутину
    if offers:
        saved_pricings = pricings_save(offers)
        logger.info(f"Сохранено {len(saved_pricings)} записей")
    else:
        logger.info("Нет данных для сохранения")
        
if __name__ == "__main__":
    main()
