import asyncio
import json
import os
from collections.abc import Sequence
from functools import cache
from typing import Annotated

from pydantic import AfterValidator, Field, create_model
from pydantic_ai import Agent
from pydantic_ai.models import ModelSettings
from sqlmodel import Session, and_, or_, select

from backend.constants import SOURCE_PRIORITY, Chain
from backend.db import Product, Translation
from backend.db.connection import use_session
from backend.db.models import Model, ProductBase, TranslationItem
from backend.services.categories import categories_get, category_validate_id
from backend.services.media import media_save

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

PRODUCT_SOURCE_PRIORITY = {src: i for i, src in enumerate(SOURCE_PRIORITY)}

PRODUCTS_IMPUTE_CHUNK_SIZE = int(os.getenv("PRODUCTS_IMPUTE_CHUNK_SIZE", "30"))

PRODUCTS_IMPUTE_SYSTEM_PROMPT_HEAD = "\n".join(
    (
        "You are an AI product data analyst. Your task is to process a list of products and enrich their data.",  # NOQA: E501
        "The input is a list of products, each with the following fields:",
        "The 'title' and 'description' fields are objects where the key is the ISO 639-1 language code (en, fi, sv).",  # NOQA: E501
        "For each product, you must perform the following actions:",
        "1. For the 'title' and 'description' fields, translate them into all missing languages (en, fi, sv). For each new translation, create an object with the translated 'content' and set 'translated' to True. If the 'description' field is empty or contains no initial translations, it should remain empty.",  # NOQA: E501
        "2. If 'category_id' is empty, assign the most relevant category ID from the provided list.",  # NOQA: E501
        "Preserve the original order of products and all originally populated fields.",  # NOQA: E501
    )
)

PRODUCTS_IMPUTE_SYSTEM_PROMPT_EXAMPLES = "\n".join(
    (
        'Example Input Product: {"id": "abc123", title": {"en": {"content": "Milk"}}, "description": {"en": {"content": "Fresh milk from Finland"}}, "category_id": null, ...}',  # NOQA: E501
        'Example Output Product: {"id": "abc123", "title": {"en": {"content": "Milk"}, "fi": {"content": "Maito", "translated": true}, "sv": {"content": "Mjölk", "translated": true}}, "description": {"en": {"content": "Fresh milk from Finland"}, "fi": {"content": "Tuoretta maitoa Suomesta", "translated": true}, "sv": {"content": "Färsk mjölk från Finland", "translated": true}}, "category_id": "dairy-eggs", ...}',  # NOQA: E501
    )
)


def _products_impute(products: list[Product]) -> list[Product]:
    """
    Impute missing data for a list of products using an AI agent.
    """
    if not products:
        return []
    # Prepare shared context once
    categories_prompt_data = {
        category.id: category.title.model_dump_json() for category in categories_get()
    }

    OutputModel = create_model("OutputModel", products=list[_product_impute_get_model()])

    system_prompt = [
        PRODUCTS_IMPUTE_SYSTEM_PROMPT_HEAD,
        "Available Categories:",
        json.dumps(categories_prompt_data),
        PRODUCTS_IMPUTE_SYSTEM_PROMPT_EXAMPLES,
    ]

    agent = Agent(
        "google-gla:gemini-2.5-flash-lite",
        output_type=OutputModel,
        system_prompt=system_prompt,
        model_settings=ModelSettings(max_tokens=65535),
    )

    imputed_chunks: list[Model] = []
    for i in range(0, len(products), PRODUCTS_IMPUTE_CHUNK_SIZE):
        chunk = products[i : i + PRODUCTS_IMPUTE_CHUNK_SIZE]
        products_prompt_data = [p.model_dump_json(include=PRODUCT_FIELDS) for p in chunk]
        result = agent.run_sync(
            [
                "Products:",
                json.dumps(products_prompt_data),
            ]
        )
        imputed_chunks.extend(result.output.products)

    products_imputed = _products_merge(products, imputed_chunks)
    return products_imputed


@cache
def _product_impute_get_model() -> type[Model]:
    TranslationOutput = _translation_impute_get_model()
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


def _products_merge(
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
        for field in ("title", "description"):
            translation_merge(product, product_imputed, field)

        # Update category if it's not set
        if product.category_id is None:
            product.category_id = product_imputed.category_id

    return products


def _products_partition(
    products: Sequence[Product], session: Session | None = None
) -> tuple[list[Product], list[Product]]:
    """
    Return tuple of existing products and products to impute
    """
    by_gtin: dict[int, Product] = {}
    by_id_external: dict[tuple[Chain, str], Product] = {}

    for product in products:
        if product.gtin:
            key = product_get_gtin_key(product)
            if key in by_gtin and (
                PRODUCT_SOURCE_PRIORITY[by_gtin[key].source]
                <= PRODUCT_SOURCE_PRIORITY[product.source]
            ):
                continue
            by_gtin[key] = product
        else:
            key = product_get_id_external_key(product)
            if key in by_id_external:
                continue
            by_id_external[key] = product

    existing: list[Product] = []
    if by_gtin or by_id_external:
        conditions = []
        if by_gtin:
            conditions.append(Product.gtin.in_(by_gtin.keys()))
        if by_id_external:
            conditions.append(
                or_(
                    *(
                        and_(Product.source == key[0], Product.id_external == key[1])
                        for key in by_id_external
                    )
                )
            )
        if conditions:
            with use_session(session) as db:
                existing = db.exec(select(Product).where(or_(*conditions))).all()

    existing_gtins = {p.gtin for p in existing if p.gtin}
    existing_ext = {(p.source, p.id_external) for p in existing if p.id_external}

    to_impute: list[Product] = []
    for gtin, product in by_gtin.items():
        if gtin not in existing_gtins:
            to_impute.append(product)
    for key, product in by_id_external.items():
        if key not in existing_ext:
            to_impute.append(product)

    return existing, to_impute


@cache
def _translation_impute_get_model() -> type[Model]:
    TranslationOutput = create_model(
        "TranslationOutput",
        **{k: TranslationItem for k in Translation.model_fields},
        __base__=(Translation,),
        __config__={"from_attributes": True},
    )

    return TranslationOutput


def product_get_gtin_key(product: Product):
    return product.gtin


def product_get_id_external_key(product: Product):
    return product.source, product.id_external


def products_save(
    products: Sequence[Product],
    session: Session | None = None,
) -> Sequence[Product]:
    """
    Deduplicate, impute and save a list of products.
    """
    db_products, products_to_impute = _products_partition(products, session=session)

    products_imputed: list[Product] = []
    if products_to_impute:
        products_imputed = _products_impute(products_to_impute)
        with use_session(session) as db:
            db.add_all(products_imputed)

            products_with_media = [p for p in products_imputed if p.media]
            if products_with_media:
                asyncio.run(media_save(products_with_media))

            # Single commit/flush capturing media key mutations
            if session is None:
                db.commit()
            else:
                db.flush()

    return db_products + products_imputed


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
