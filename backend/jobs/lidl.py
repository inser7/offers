import asyncio
import logging
import re
import hashlib
import os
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
    day, month = date_str.rstrip(".").split(".")
    return datetime(year, int(month), int(day), tzinfo=TZ_HELSINKI)


def extract_dates(date_text: str, year: int) -> tuple[datetime | None, datetime | None]:
    matches = re.findall(r"(\d{1,2}\.\d{1,2}\.?)", date_text)
    if not matches:
        return None, None

    try:
        start_date = parse_date(matches[0], year)
        end_date = parse_date(matches[-1], year)
        if end_date:
            end_date = end_date.replace(hour=23, minute=59, second=59, microsecond=999999)
        return start_date, end_date
    except Exception as e:
        logger.warning(f"Error parsing date {date_text!r}: {e}")
        return None, None


async def get_offer_dates(offer_element, page) -> tuple[datetime, datetime]:
    current_year = datetime.now().year

    badge = await offer_element.query_selector("span.ods-badge__label")
    date_text = await badge.inner_text() if badge else None
    start_date, end_date = extract_dates(date_text or "", current_year)
    if start_date and end_date:
        return start_date, end_date

    try:
        legal_text = await page.query_selector("section.ATheLegalText strong")
        if legal_text:
            date_text = await legal_text.inner_text()
            start_date, end_date = extract_dates(date_text or "", current_year)
            if start_date and end_date:
                return start_date, end_date
    except Exception as e:
        logger.warning(f"Could not get date from the legal text section: {e}")

    start_date = datetime.now(tz=TZ_HELSINKI)
    days_until_sunday = 6 - start_date.weekday()
    end_date = start_date + timedelta(days=days_until_sunday)
    end_date = end_date.replace(hour=23, minute=59, second=59, microsecond=999999)
    return start_date, end_date


def make_item_id(title: str, price: float, url: str) -> str:
    base = f"{title.strip().lower()}|{price}|{url.split('?')[0]}"
    return hashlib.md5(base.encode("utf-8")).hexdigest()


async def fetch_offers():
    logger.info("Starting Lidl parser...")
    async with async_playwright() as p:
        headless = os.getenv("PLAYWRIGHT_HEADLESS", "1") != "0"
        launch_args = ["--no-sandbox", "--disable-dev-shm-usage"]
        browser = await p.chromium.launch(headless=headless, args=launch_args)
        context = await browser.new_context(viewport={"width": 1920, "height": 1080})
        page = await context.new_page()
        await safe_goto(page, LIDL_URL, wait="domcontentloaded", timeout=30000)

        # Accept cookies
        try:
            await page.wait_for_selector("#onetrust-reject-all-handler", timeout=10000)
            await page.locator("#onetrust-reject-all-handler").click()
            await page.locator("#onetrust-banner-sdk").wait_for(state="hidden", timeout=10000)
            await page.locator(".onetrust-pc-dark-filter").wait_for(state="hidden", timeout=10000)
        except PlaywrightTimeoutError:
            logger.info("Cookie banner not found or already dismissed")

        all_pricings = []

        # Collect all offer links from all panels at once
        offer_link_elements = await page.query_selector_all(
            "div.ANewHeroStage__Body li.ux-masonry-grid__item a.ABaseContentTile__content"
        )
        raw_links = [
            urljoin(LIDL_URL, await el.get_attribute("href"))
            for el in offer_link_elements
            if await el.get_attribute("href")
        ]
        # Deduplicate while preserving order
        all_links = list(dict.fromkeys(raw_links))
        logger.info(f"Found {len(all_links)} offer links in all panels")

        for target_url in all_links:
            logger.info(f"Navigating to offer page: {target_url}")
            try:
                ok = await safe_goto(page, target_url, wait="load", timeout=30000)
                if not ok:
                    logger.warning(f"Failed to load {target_url}, skipping")
                    continue
                await auto_scroll(page)

                offers = await page.query_selector_all("div.product-grid-box")
                if not offers:
                    logger.warning(f"No products found on {target_url}, skipping")
                    continue

                pricings = await parse_offers(offers, page, target_url)
                all_pricings.extend(pricings)

            except PlaywrightTimeoutError:
                logger.warning(f"Timeout while loading page {target_url}, skipping")
                continue
            except Exception as e:
                logger.exception(f"Error parsing page {target_url}: {e}")
                continue

        try:
            await browser.close()
        except Exception:
            logger.exception("Error closing browser")
        return all_pricings

async def auto_scroll(page, step=400, delay=0.3, stable_rounds=3):
    last_height = await page.evaluate("document.body.scrollHeight")
    same_height_count = 0

    while same_height_count < stable_rounds:
        await page.evaluate(f"window.scrollBy(0, {step});")
        await asyncio.sleep(delay)

        new_height = await page.evaluate("document.body.scrollHeight")
        if new_height == last_height:
            same_height_count += 1
        else:
            same_height_count = 0
        last_height = new_height


async def safe_goto(page, url: str, wait: str = "load", timeout: int = 30000, retries: int = 3) -> bool:
    delay = 1
    for attempt in range(1, retries + 1):
        try:
            await page.goto(url, wait_until=wait, timeout=timeout)
            return True
        except PlaywrightTimeoutError:
            logger.warning(f"Timeout loading {url}, attempt {attempt}/{retries}")
            if attempt == retries:
                return False
            await asyncio.sleep(delay)
            delay *= 2
        except Exception as e:
            logger.exception(f"Error loading {url}: {e}")
            return False


async def parse_offers(offers, page, target_url: str):
    pricings = []

    for offer in offers:
        title_fi = await offer.eval_on_selector(
            "div.product-grid-box__title",
            "el => (el.firstChild ? el.firstChild.textContent : el.textContent).trim()",
        )
        if not title_fi:
            continue

        title_translation = Translation(
            fi=TranslationItem(content=title_fi, translated=False),
            en=None,
            sv=None,
        )

        img = await offer.query_selector("img")
        img_url = None
        if img:
            for attr in ("src", "data-src", "data-srcset", "srcset"):
                val = await img.get_attribute(attr)
                if not val:
                    continue
                if attr in ("srcset", "data-srcset"):
                    val = val.split(",")[0].strip().split(" ")[0]
                img_url = urljoin(LIDL_URL, val)
                break

        start_date, end_date = await get_offer_dates(offer, page)

        description_el = await offer.query_selector("div.product-grid-box__desc")
        description_fi = await description_el.inner_text() if description_el else None
        description_translation = (
            Translation(fi=TranslationItem(content=description_fi or "", translated=False))
            if description_fi
            else None
        )

        link_el = await offer.query_selector("a.odsc-tile__link")
        href_value = await link_el.get_attribute("href") if link_el else None
        url_product = LIDL_URL + href_value.split("&tabCode")[0] if href_value else target_url

        price_el = await offer.query_selector("div.ods-price__value")
        price_text = await price_el.inner_text() if price_el else None
        price = None
        if price_text:
            cleaned_price = price_text.replace("€", "").replace("\u00a0", "").strip()
            try:
                price = float(cleaned_price.replace(",", "."))
            except ValueError:
                price = None

        discount_percent = None
        discount_els = await offer.query_selector_all(
            "span.ods-price__box-content-text-el, div.ods-price__lidl-plus-hint, div.ods-price__box-content"
        )
        for d_el in discount_els:
            d_text = (await d_el.inner_text() or "").strip()
            if not d_text:
                continue
            cleaned = d_text.replace("–", "-").replace("\u2212", "-")
            match = re.search(r"-?(\d+)\s*%", cleaned)
            if match:
                discount_percent = int(match.group(1))
                break

        old_price = None
        old_price_el = await offer.query_selector("div.ods-price__stroke-price s")
        old_price_text = await old_price_el.inner_text() if old_price_el else None
        if old_price_text:
            old_price_clean = old_price_text.replace("€", "").replace(",", ".").strip()
            try:
                old_price = float(old_price_clean)
            except ValueError:
                old_price = None

        item_id = make_item_id(title_fi, price or 0.0, url_product)

        product = Product(
            id_external=item_id,
            source=Chain.lidl,
            title=title_translation,
            description=description_translation,
            unit=Unit.pc,
            category_id=None,
            media=Media(items=[MediaItem(url=img_url)]) if img_url else None,
        )

        pricing = Pricing(
            product_id=product.id,
            id_external=item_id,
            price=price,
            price_original=old_price,
            chain=Chain.lidl,
            valid_from=start_date,
            valid_to=end_date,
            unit=Unit.pc,
            unit_price=price,
            unit_price_measure=Unit.pc,
            units_per_customer=None,
            price_per_unit=None,
            discount_percent=discount_percent,
            product=product,
            url_external=url_product,
        )

        pricings.append(pricing)

    logger.info(f"Processed {len(pricings)} products from {target_url}")
    return pricings


def main():
    offers = asyncio.run(fetch_offers())
    if offers:
        saved_pricings = pricings_save(offers)
        logger.info(f"Saved {len(saved_pricings)} records")
    else:
        logger.info("No data to save")


if __name__ == "__main__":
    main()
