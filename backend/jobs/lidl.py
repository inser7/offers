import asyncio
import logging
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urljoin

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

from backend.constants import Chain, Unit
from backend.db.models import Pricing, Product, Translation, TranslationItem, MediaItem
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

            # 1) принять cookies и дождаться, когда баннер точно исчезнет
            await page.wait_for_selector("#onetrust-accept-btn-handler", timeout=20000)
            await page.locator("#onetrust-accept-btn-handler").click()
            # баннер
            try:
                await page.locator("#onetrust-banner-sdk").wait_for(state="hidden", timeout=15000)
            except PlaywrightTimeoutError:
                pass
            # затемнение
            try:
                await page.locator(".onetrust-pc-dark-filter").wait_for(state="hidden", timeout=15000)
            except PlaywrightTimeoutError:
                pass

            # 2) найти ссылку на акции и явно перейти через page.goto (без клика)
            await page.wait_for_selector(
                'a.AHeroStageItems__Item--Wrapper[href*="lidl-plus-tarjoukset"]',
                timeout=20000,
            )
            lidl_plus_link = page.locator(
                'a.AHeroStageItems__Item--Wrapper[href*="lidl-plus-tarjoukset"]'
            ).first
            href = await lidl_plus_link.get_attribute("href")
            if not href:
                logger.error("Не удалось получить href для ссылки Lidl Plus -tarjoukset")
                return []

            target_url = urljoin(LIDL_URL, href)
            logger.info(f"Навигация на страницу акций: {target_url}")
            await page.goto(target_url, wait_until="load", timeout=30000)

            # иногда активный таб подставляется через tabCode — убедимся, что контент прогрузился
            # 3) скроллим ТОЛЬКО теперь
            await auto_scroll(page)

            # 4) ждём появления карточек товаров
            # сначала ждём появления в DOM...
            await page.wait_for_selector("div.product-grid-box", state="attached", timeout=60000)
            # ...и чтобы их стало хотя бы несколько
            await page.wait_for_function(
                "(() => document.querySelectorAll('div.product-grid-box').length > 0)()",
                timeout=60000,
            )

            offers = await page.query_selector_all("div.product-grid-box")
            logger.info(f"Найдено товаров: {len(offers)}")
            return await parse_offers(offers)

    finally:
        if browser:
            await browser.close()


async def auto_scroll(page, step=400, delay=0.3, stable_rounds=3):
    """
    Плавный скролл до конца страницы.
    Останавливается, когда высота страницы не меняется stable_rounds раз подряд.
    """
    last_height = await page.evaluate("document.body.scrollHeight")
    same_height_count = 0

    while same_height_count < stable_rounds:
        # Прокручиваем вниз на step
        await page.evaluate(f"window.scrollBy(0, {step});")
        await asyncio.sleep(delay)

        # Проверяем новую высоту
        new_height = await page.evaluate("document.body.scrollHeight")
        if new_height == last_height:
            same_height_count += 1
        else:
            same_height_count = 0  # сбрасываем счётчик, если высота изменилась
        last_height = new_height

async def parse_offers(offers):
    """Парсим товары и формируем Pricing объекты"""
    pricings = []
    current_year = datetime.now().year

    for offer in offers:
        try:
            # Получаем название товара
            title_fi = await offer.eval_on_selector(
                "div.product-grid-box__title",
                "el => (el.firstChild ? el.firstChild.textContent : el.textContent).trim()"
            )

            if not title_fi:
                logger.warning("Поле fulltitle не найдено, пропускаем товар")
                continue
            
            title_translation = Translation(
                fi=TranslationItem(content=title_fi, translated=False),
                en=None,
                sv=None,
            )
            
            # Картинка
            img = await offer.query_selector("img")
            img_url = None
            if img:
                img_url = await img.get_attribute("src") or await img.get_attribute("data-src")
            if not img_url:
                logger.warning(f"Картинка не найдена для {title_fi}")

            # Дата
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
                    logger.warning(f"Неожиданный формат даты: {date_text}")
                    start_date = end_date = None
            else:
                start_date = end_date = None

            # Описание
            description_el = await offer.query_selector("div.product-grid-box__desc")
            description_fi = await description_el.inner_text() if description_el else None
            description_translation = (
                Translation(
                    fi=TranslationItem(content=description_fi or "", translated=False),
                    en=None,
                    sv=None,
                )
                if description_fi else None
            )

            # Ссылка на товар и item_id
            link_el = await offer.query_selector("a.odsc-tile__link")
            href_value = await link_el.get_attribute("href") if link_el else None
            if not href_value:
                logger.warning(f"Ссылка не найдена для {title_fi}")
                continue
            item_id_match = re.search(r'/p/[\w-]+/(p\d+)', href_value)
            if not item_id_match:
                logger.warning(f"item_id не найден в {href_value}")
                continue
            item_id = item_id_match.group(1)
            url_product = LIDL_URL + href_value.split("&tabCode")[0]

            # Цена
            price_el = await offer.query_selector("div.ods-price__value")
            price_text = await price_el.inner_text() if price_el else None
            if price_text:
                # Очищаем: убираем €, пробелы, неразрывные пробелы
                cleaned_price = price_text.replace("€", "").replace("\u00a0", "").strip()
                price = float(cleaned_price.replace(",", "."))
            else:
                price = None

            # Скидка
            # --- Скидка и кол-во ---
            discount_el = await offer.query_selector("span.ods-price__box-content-text-el")
            discount_text = await discount_el.inner_text() if discount_el else None

            discount_percent = None
            unit = Unit.pc  # по умолчанию "штука" (kpl)
            
            if discount_text:
                # Ищем KPL (кол-во единиц)
                kpl_match = re.search(r'(\d+)\s*KPL', discount_text, re.IGNORECASE)
                # if kpl_match:
                #     units_in_package = int(kpl_match.group(1))

                # Ищем процент скидки
                discount_match = re.search(r'(\d+)\s*%', discount_text)
                if discount_match:
                    discount_percent = int(discount_match.group(1))


            unit_price = price
            
            # --- Старая цена ---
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

            # Продукт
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
            logger.error(f"Ошибка при обработке товара: {e}", exc_info=True)
            continue

    logger.info(f"Обработано {len(pricings)} товаров")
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
