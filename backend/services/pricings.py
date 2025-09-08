import asyncio
import logging
from collections.abc import Sequence

from sqlalchemy.orm import selectinload
from sqlmodel import Session, func, select

from backend.db import Pricing
from backend.db.connection import use_session
from backend.services.media import media_clean
from backend.services.products import (
    product_get_gtin_key,
    product_get_id_external_key,
    products_save,
)
from backend.services.shops import shop_get_key, shops_save


def pricings_save(
    pricings: Sequence[Pricing], session: Session | None = None
) -> Sequence[Pricing]:
    if not pricings:
        return []

    products = [p.product for p in pricings]

    shops: list = []
    for pricing in pricings:
        if pricing.shops:
            shops.extend(pricing.shops)

    with use_session(session) as db:
        # Save / deduplicate / impute products within the same transaction.
        products_saved = products_save(products, session=db)

        products_by_gtin = {product_get_gtin_key(p): p for p in products_saved if p.gtin}
        products_by_id_external = {
            product_get_id_external_key(p): p for p in products_saved if p.id_external
        }

        for pricing in pricings:
            product = pricing.product
            if product.gtin:
                pricing.product = products_by_gtin[product_get_gtin_key(product)]
            else:
                pricing.product = products_by_id_external[product_get_id_external_key(product)]

        if shops:
            saved_shops = shops_save(shops, session=db)
            saved_shops_by_key = {shop_get_key(s): s for s in saved_shops}
            for pricing in pricings:
                if pricing.shops:
                    pricing.shops = [saved_shops_by_key[shop_get_key(s)] for s in pricing.shops]

        db.add_all(pricings)

        if session is None:
            db.commit()
        else:
            db.flush()

        # After commit (or flush, though real commit only when session is None) clean media
        # to remove stale objects.
        if session is None:
            # TODO: Should it be called on all products or only those with media?
            products_with_media = [p for p in products_saved if p.media]
            if products_with_media:
                asyncio.run(media_clean(products_saved))
        else:
            logging.getLogger(__name__).warning(
                "function called with external session: media cleanup not performed "
                "automatically; call media_clean after committing."
            )

        pricing_ids = [p.id for p in pricings]
        pricings = db.exec(
            select(Pricing)
            .where(Pricing.id.in_(pricing_ids))
            .options(
                selectinload(Pricing.product),
                selectinload(Pricing.shops),
            )
            .order_by(func.array_position(pricing_ids, Pricing.id))
        ).all()

        assert [p.id for p in pricings] == pricing_ids, (
            "Pricing IDs do not match with expected IDs"
        )

        return pricings
