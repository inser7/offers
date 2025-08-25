from collections.abc import Sequence

from sqlalchemy.orm import selectinload
from sqlmodel import Session, func, select

from backend.db import Pricing
from backend.db.connection import use_session
from backend.services.products import (
    product_get_gtin_key,
    product_get_id_external_key,
    products_detect,
    products_impute,
)
from backend.services.shops import shop_get_key, shops_save


def pricings_save(
    pricings: Sequence[Pricing], session: Session | None = None
) -> Sequence[Pricing]:
    # Phase A: detect existing products and which need imputation
    input_products = [p.product for p in pricings]
    db_products, products_to_impute = products_detect(input_products, session=session)

    products_by_gtin = {product_get_gtin_key(p): p for p in db_products if p.gtin}
    products_by_id_external = {
        product_get_id_external_key(p): p for p in db_products if p.id_external
    }

    # Phase B: run imputation outside DB/transaction
    products_imputed = []
    if products_to_impute:
        products_imputed = products_impute(products_to_impute)

    # Add imputed products to the maps (do not overwrite DB ones)
    for p in products_imputed:
        if p.gtin:
            products_by_gtin.setdefault(p.gtin, p)
        else:
            products_by_id_external.setdefault(product_get_id_external_key(p), p)

    # Attach product objects (DB or imputed) to pricings
    for pricing in pricings:
        if pricing.product.gtin:
            pricing.product = products_by_gtin[product_get_gtin_key(pricing.product)]
        else:
            pricing.product = products_by_id_external[product_get_id_external_key(pricing.product)]

    # Shops
    shops = []
    for pricing in pricings:
        if pricing.shops:
            shops.extend(pricing.shops)

    if shops:
        # detect existing shops without creating new ones
        db_shops = shops_save(shops, session=session, detect_only=True)
        db_shops_by_key = {shop_get_key(s): s for s in db_shops}
        for pricing in pricings:
            if pricing.shops:
                pricing.shops = [db_shops_by_key.get(shop_get_key(s), s) for s in pricing.shops]

    with use_session(session) as db:
        # persist imputed products first
        if products_imputed:
            db.add_all(products_imputed)

        # persist shops and replace shop instances on pricings with DB instances
        if shops:
            saved_shops = shops_save(shops, session=db)
            saved_shops_by_key = {shop_get_key(s): s for s in saved_shops}
            for pricing in pricings:
                if pricing.shops:
                    pricing.shops = [saved_shops_by_key[shop_get_key(s)] for s in pricing.shops]

        # persist pricings
        db.add_all(pricings)

        if session is None:
            db.commit()
        else:
            db.flush()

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
