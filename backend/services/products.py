import asyncio
import json
from collections.abc import Sequence
from functools import cache
from typing import Annotated

from pydantic import AfterValidator, Field, create_model
from pydantic_ai import Agent
from sqlmodel import Session, and_, or_, select

from backend.constants import SOURCE_PRIORITY, Chain
from backend.db import Product, Translation
from backend.db.connection import use_session
from backend.db.models import Model, ProductBase, TranslationItem
from backend.services.categories import categories_get, category_validate_id
from backend.services.media import media_clean, media_save

PRODUCT_FIELDS = {
    "approximate",
    "category_id",
    "description",
    "gtin",
    "id",
    "size_max",
    "size",
    "title",
    "unit",
}


def _products_deduplicate(
    products: Sequence[Product],
) -> tuple[dict[int, Product], dict[tuple[Chain, str], Product]]:
    """
    Deduplicate products by GTIN and external ID.
    Returns (products_by_gtin, products_by_id_external).
    """
    products_by_gtin: dict[int, Product] = {}
    products_by_id_external: dict[tuple[Chain, str], Product] = {}

    for product in products:
        if product.gtin:
            key = product_get_gtin_key(product)

            if key in products_by_gtin:  # NOQA: SIM102
                if SOURCE_PRIORITY.index(products_by_gtin[key].source) <= SOURCE_PRIORITY.index(
                    product.source
                ):
                    continue
            products_by_gtin[key] = product
        else:
            key = product_get_id_external_key(product)
            if key in products_by_id_external:
                continue
            products_by_id_external[key] = product

    return products_by_gtin, products_by_id_external


def _products_detect_existing(
    products_by_gtin: dict[int, Product],
    products_by_id_external: dict[tuple[Chain, str], Product],
    session: Session | None = None,
) -> tuple[list[Product], dict[int, Product], dict[tuple[Chain, str], Product]]:
    """
    Detect which products already exist in DB.
    Returns (db_products, db_products_by_gtin, db_products_by_id_external).
    """
    db_products: list[Product] = []
    db_products_by_gtin: dict[int, Product] = {}
    db_products_by_id_external: dict[tuple[Chain, str], Product] = {}

    if products_by_gtin or products_by_id_external:
        conditions = []
        if products_by_gtin:
            conditions.append(Product.gtin.in_(products_by_gtin.keys()))
        if products_by_id_external:
            conditions.append(
                or_(
                    *(
                        and_(Product.source == key[0], Product.id_external == key[1])
                        for key in products_by_id_external
                    )
                )
            )

        if conditions:
            with use_session(session) as db:
                db_products = db.exec(select(Product).where(or_(*conditions))).all()

    if db_products:
        for db_product in db_products:
            if db_product.gtin:
                db_products_by_gtin[product_get_gtin_key(db_product)] = db_product
            if db_product.id_external:
                db_products_by_id_external[product_get_id_external_key(db_product)] = db_product

    return db_products, db_products_by_gtin, db_products_by_id_external


def _products_find_new(
    products_by_gtin: dict[int, Product],
    products_by_id_external: dict[tuple[Chain, str], Product],
    db_products_by_gtin: dict[int, Product],
    db_products_by_id_external: dict[tuple[Chain, str], Product],
) -> list[Product]:
    """Find products that don't exist in DB and need to be imputed."""
    products_to_impute: list[Product] = []
    for gtin, product in products_by_gtin.items():
        if gtin not in db_products_by_gtin:
            products_to_impute.append(product)

    for key, product in products_by_id_external.items():
        if key not in db_products_by_id_external:
            products_to_impute.append(product)

    return products_to_impute


def product_get_gtin_key(product: Product):
    return product.gtin


def product_get_id_external_key(product: Product):
    return product.source, product.id_external


@cache
def product_impute_get_model() -> type[Model]:
    TranslationOutput = translation_impute_get_model()
    overrides = {
        "category_id": Annotated[str, AfterValidator(category_validate_id)],
        "description": (TranslationOutput | None, None),
        "title": TranslationOutput,
    }
    fields = {
        k: (
            f.annotation,
            Field(
                **{
                    a: v
                    for a, v in f._attributes_set.items()
                    if a not in {"annotation", "default_factory"}
                }
            ),
        )
        for k, f in ProductBase.model_fields.items()
        if k in PRODUCT_FIELDS and k not in overrides
    }

    ProductOutput = create_model("ProductOutput", **fields, **overrides, __base__=(Model,))

    return ProductOutput


def products_impute(products: list[Product]) -> list[Product]:
    """
    Impute missing data for a list of products using an AI agent.
    """
    if not products:
        return []

    categories_prompt_data = {
        category.id: category.title.model_dump_json() for category in categories_get()
    }
    products_prompt_data = (
        product.model_dump_json(include=PRODUCT_FIELDS) for product in products
    )
    products_len = len(products)

    OutputModel = create_model(
        "OutputModel",
        products=Annotated[
            list[product_impute_get_model()],
            Field(min_length=products_len, max_length=products_len),
        ],
    )

    agent = Agent(
        "google-gla:gemini-2.5-flash-lite",
        output_type=OutputModel,
        system_prompt="\n".join(
            [
                "You are an AI product data analyst. Your task is to process a list of products and enrich their data.",  # NOQA: E501
                "The input is a list of products, each with the following fields:",
                "The 'title' and 'description' fields are objects where the key is the ISO 639-1 language code (en, fi, sv).",  # NOQA: E501
                "For each product, you must perform the following actions:",
                "1. For the 'title' and 'description' fields, translate them into all missing languages (en, fi, sv). For each new translation, create an object with the translated 'content' and set 'translated' to True. If the 'description' field is empty or contains no initial translations, it should remain empty.",  # NOQA: E501
                "2. If 'category_id' is empty, assign the most relevant category ID from the provided list.",  # NOQA: E501
                "Preserve the original order of products and all originally populated fields.",  # NOQA: E501
                "---",
                f"Available Categories: {categories_prompt_data}",
                "---",
                'Example Input Product: {"id": "abc123", title": {"en": {"content": "Milk"}}, "description": {"en": {"content": "Fresh milk from Finland"}}, "category_id": null, ...}',  # NOQA: E501
                'Example Output Product: {"id": "abc123", "title": {"en": {"content": "Milk"}, "fi": {"content": "Maito", "translated": true}, "sv": {"content": "Mjölk", "translated": true}}, "description": {"en": {"content": "Fresh milk from Finland"}, "fi": {"content": "Tuoretta maitoa Suomesta", "translated": true}, "sv": {"content": "Färsk mjölk från Finland", "translated": true}}, "category_id": "dairy-eggs", ...}',  # NOQA: E501
            ]
        ),
    )
    result = agent.run_sync(f"Product list: {json.dumps(list(products_prompt_data))}")

    products_imputed = products_merge(products, result.products)

    return products_imputed


def products_merge(
    products: Sequence[Product],
    products_imputed: Sequence[Model],
) -> list[Product]:
    """
    Merge imputed product data into the original product list.
    """
    product_by_id = {p.id: p for p in products}
    product_imputed_by_id = {p.id: p for p in products_imputed}

    ids = set(product_by_id.keys())
    ids_imputed = set(product_imputed_by_id.keys())

    if ids != ids_imputed:
        missing_ids = ids - ids_imputed
        extra_ids = ids_imputed - ids
        error_parts = []
        if missing_ids:
            error_parts.append(f"Missing products in imputed data: {missing_ids}")
        if extra_ids:
            error_parts.append(f"Extra products in imputed data: {extra_ids}")
        raise ValueError(", ".join(error_parts))

    for product_id, product_imputed in product_imputed_by_id.items():
        product = product_by_id[product_id]

        # Merge translatable fields
        translation_merge(product, product_imputed, "title")
        translation_merge(product, product_imputed, "description")

        # Update category if it's not set
        if product.category_id is None:
            product.category_id = product_imputed.category_id

    return products


def products_save(
    products: Sequence[Product],
    session: Session | None = None,
) -> Sequence[Product]:
    """
    Deduplicate, impute and save a list of products.
    """
    products_by_gtin, products_by_id_external = _products_deduplicate(products)
    db_products, db_products_by_gtin, db_products_by_id_external = _products_detect_existing(
        products_by_gtin, products_by_id_external, session
    )
    products_to_impute = _products_find_new(
        products_by_gtin,
        products_by_id_external,
        db_products_by_gtin,
        db_products_by_id_external,
    )

    products_imputed: list[Product] = []
    if products_to_impute:
        products_imputed = products_impute(products_to_impute)
        with use_session(session) as db:
            db.add_all(products_imputed)

            media_products = [p for p in products_imputed if p.media]

            if media_products:

                async def handle_media():
                    await asyncio.gather(*(media_save(p) for p in media_products))

                asyncio.run(handle_media())

            # Single commit/flush capturing media key mutations
            if session is None:
                db.commit()
            else:
                db.flush()

        # Run media cleaning after commit/flush so DB state is durable
        if products_imputed:
            media_products = [p for p in products_imputed if p.media]

            if media_products:

                async def clean():
                    await asyncio.gather(*(media_clean(p) for p in media_products))

                asyncio.run(clean())

    return db_products + products_imputed


def products_detect(
    products: Sequence[Product],
    session: Session | None = None,
) -> tuple[list[Product], list[Product]]:
    """Detect which products already exist in DB and which need imputation.

    Returns (db_products, products_to_impute).
    This function performs only read queries and does not persist anything.
    """
    products_by_gtin, products_by_id_external = _products_deduplicate(products)
    db_products, db_products_by_gtin, db_products_by_id_external = _products_detect_existing(
        products_by_gtin, products_by_id_external, session
    )
    products_to_impute = _products_find_new(
        products_by_gtin,
        products_by_id_external,
        db_products_by_gtin,
        db_products_by_id_external,
    )

    return db_products, products_to_impute


@cache
def translation_impute_get_model() -> type[Model]:
    TranslationOutput = create_model(
        "TranslationOutput",
        **{k: TranslationItem for k in Translation.model_fields},
        __base__=(Translation,),
        __config__={"from_attributes": True},
    )

    return TranslationOutput


def translation_merge(
    model: Model,
    model_imputed: Model,
    field_name: str,
):
    """Helper to merge translatable fields (title, description)."""
    field = getattr(model, field_name)
    field_imputed = getattr(model_imputed, field_name)

    # if field is not required, then do not populate even if imputed
    if field is None:
        return

    if field_imputed:
        for lang, item_imputed in field_imputed:
            # only impute if not already populated
            if getattr(field, lang) is not None:
                continue
            setattr(
                field,
                lang,
                TranslationItem(content=item_imputed.content, translated=True),
            )
