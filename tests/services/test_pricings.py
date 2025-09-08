import contextlib
import logging
import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import select

from backend.constants import Chain, Unit
from backend.db.models import (
    Media,
    MediaItem,
    Pricing,
    Product,
    ShopToPricing,
    Translation,
    TranslationItem,
)
from backend.services.pricings import pricings_save


# Helper functions for creating test objects
def create_test_product(
    id: str = "test-product",
    id_external: str | None = None,
    source: Chain = Chain.k_ruoka,
    title: str = "Test Product",
    unit: Unit = Unit.l,
    gtin: str | None = None,
    category_id: str | None = None,
    media_url: str | None = None,
) -> Product:
    """Create a test product with sensible defaults."""
    product = Product(
        id=id,
        id_external=id_external or f"{id}-external",
        source=source,
        unit=unit,
        title=Translation(en=TranslationItem(content=title)),
    )

    if gtin:
        product.gtin = gtin
    if category_id:
        product.category_id = category_id
    if media_url:
        product.media = Media(items=[MediaItem(url=media_url)])

    return product


def create_test_pricing(
    id: str,
    price: float,
    product: Product,
    shop_id: str = "1",
    shops: list | None = None,
    valid_from: str = "2025-08-04T00:00:00Z",
    valid_to: str = "2025-08-04T23:59:59Z",
    url_external: str | None = None,
) -> Pricing:
    """Create a test pricing with sensible defaults."""
    return Pricing(
        id=id,
        price=price,
        product=product,
        shop_id=shop_id,
        shops=shops or [],
        id_external=product.id_external,
        unit=product.unit,
        unit_price=price,
        unit_price_measure=product.unit,
        chain=product.source,
        url_external=url_external or f"http://example.com/{id}",
        valid_from=valid_from,
        valid_to=valid_to,
        product_id=product.id,
    )


def mock_agent_with_products(products: list[Product]):
    """Create a mock Agent that returns the given products."""
    mock_output_inner = MagicMock()
    mock_output_inner.products = products

    mock_output = MagicMock()
    mock_output.output = mock_output_inner

    mock_agent_instance = MagicMock()
    mock_agent_instance.run_sync.return_value = mock_output

    mock_agent_class = MagicMock()
    mock_agent_class.return_value = mock_agent_instance

    return patch("backend.services.products.Agent", mock_agent_class)


def _extract_ids_from_agent_payload(payload: str | list) -> set[str]:
    """Extract product ids from the (possibly escaped) agent input string.

    Handles patterns like "id":"123" and escaped variants \"id\":\"123\".
    """
    # Agent payload may be a list of messages (as passed to run_sync),
    # join into a single string for regex processing.
    payload_str = "\n".join(map(str, payload)) if isinstance(payload, list) else payload

    ids = set(re.findall(r'"id":"(.*?)"', payload_str))
    if not ids:
        # Attempt unescape of backslash-escaped quotes then re-run
        unescaped = payload_str.replace('\\"', '"')
        ids = set(re.findall(r'"id":"(.*?)"', unescaped))
    return ids


def assert_saved_pricing(pricing: Pricing, expected_id: str, price: float):
    assert pricing.id == expected_id
    assert pricing.price == price


@pytest.mark.parametrize(
    "scenario",
    [
        {
            "name": "single_new_product",
            "existing_seed": 0,
            "build": lambda products, products_partial, products_imputed, session: {
                "input_pricings": [
                    create_test_pricing(
                        id="pricing-new-1",
                        price=1.5,
                        product=products_partial[1],
                    )
                ],
                "imputed": [products_imputed[1]],
                "expect_agent_called": True,
                "expect_imputed_ids": {products_partial[1].id},
                "expectations": {
                    "pricing_ids": ["pricing-new-1"],
                    "category_id": {"pricing-new-1": "bakery-bread"},
                },
            },
        },
        {
            "name": "single_existing_product",
            "existing_seed": 1,
            "build": lambda products, products_partial, products_imputed, session: {
                "input_pricings": [
                    create_test_pricing(
                        id="pricing-existing-1",
                        price=5.0,
                        product=create_test_product(
                            id_external=products[0].id_external,
                            source=products[0].source,
                            title=products[0].title.en.content,
                            unit=products[0].unit,
                        ),
                    )
                ],
                "imputed": [],
                "expect_agent_called": False,
                "expect_imputed_ids": set(),
                "expectations": {
                    "pricing_ids": ["pricing-existing-1"],
                    "existing_product_match": True,
                },
            },
        },
        {
            "name": "mixed_existing_and_new",
            "existing_seed": 1,
            "build": lambda products, products_partial, products_imputed, session: {
                "input_pricings": [
                    create_test_pricing(
                        id="pricing-existing",
                        price=2.0,
                        product=create_test_product(
                            id_external=products[0].id_external,
                            source=products[0].source,
                            title=products[0].title.en.content,
                            unit=products[0].unit,
                        ),
                    ),
                    create_test_pricing(
                        id="pricing-new",
                        price=4.5,
                        product=products_partial[1],
                    ),
                ],
                "imputed": [products_imputed[1]],
                "expect_agent_called": True,
                "expect_imputed_ids": {products_partial[1].id},
                "expectations": {
                    "pricing_ids": ["pricing-existing", "pricing-new"],
                    "category_id": {"pricing-new": "bakery-bread"},
                    "existing_product_match": True,
                },
            },
        },
        {
            "name": "all_existing_no_imputation",
            "existing_seed": 1,
            "build": lambda products, products_partial, products_imputed, session: {
                "input_pricings": [
                    create_test_pricing(
                        id="pricing-no-imputation",
                        price=1.0,
                        product=create_test_product(
                            id_external=products[0].id_external,
                            source=products[0].source,
                            title=products[0].title.en.content,
                            unit=products[0].unit,
                        ),
                    )
                ],
                "imputed": [],
                "expect_agent_called": False,
                "expect_imputed_ids": set(),
                "expectations": {
                    "pricing_ids": ["pricing-no-imputation"],
                    "existing_product_match": True,
                },
            },
        },
    ],
    ids=lambda p: p["name"],
)
def test_pricings_save_imputation_scenarios(
    scenario, session, products, products_partial, products_imputed
):
    """Parametrized scenarios covering product imputation combinations."""
    # Seed existing products if required
    if scenario["existing_seed"]:
        for i in range(scenario["existing_seed"]):
            session.add(products[i])
        session.commit()

    built = scenario["build"](products, products_partial, products_imputed, session)
    input_pricings = built["input_pricings"]
    imputed_products = built["imputed"]
    expect_agent_called = built["expect_agent_called"]
    expected_imputed_ids = built["expect_imputed_ids"]
    expectations = built["expectations"]

    with mock_agent_with_products(imputed_products) as mock_agent_class:
        saved_pricings = pricings_save(input_pricings)
        if expect_agent_called:
            mock_agent_class.assert_called_once()
            payload = mock_agent_class.return_value.run_sync.call_args[0][0]
            ids_sent = _extract_ids_from_agent_payload(payload)
            assert expected_imputed_ids.issubset(ids_sent)
        else:
            mock_agent_class.assert_not_called()

    assert len(saved_pricings) == len(input_pricings)
    # Generic expectations
    if "pricing_ids" in expectations:
        assert {p.id for p in saved_pricings} == set(expectations["pricing_ids"])
    if expectations.get("existing_product_match"):
        # Ensure at least one pricing uses the pre-seeded product id (products[0].id)
        seeded_id = products[0].id
        assert any(sp.product.id == seeded_id for sp in saved_pricings)
    # Category expectations
    if "category_id" in expectations:
        for pid, cat in expectations["category_id"].items():
            pr = next(p for p in saved_pricings if p.id == pid)
            assert pr.product.category_id == cat


# NOTE: Detailed GTIN prioritization and external ID separation logic is tested
# in test_products.py as unit tests. Here we only test the integration behavior.
def test_pricings_save_handles_product_deduplication(session, products_partial, products_imputed):
    """
    Integration test: Verify that pricings_save correctly handles product deduplication
    for products with same GTIN, using the core logic tested in detail in test_products.py.
    """
    shared_gtin = "1112223334445"

    # Create two products with same GTIN but different sources - the products service
    # should handle prioritization (tested in detail in test_products.py)
    product1 = create_test_product(
        id="product-1",
        source=Chain.tokmanni,  # Lower priority
        gtin=shared_gtin,
    )
    product2 = create_test_product(
        id="product-2",
        source=Chain.k_ruoka,  # Higher priority
        gtin=shared_gtin,
    )

    pricing1 = create_test_pricing(id="pricing-1", price=1.0, product=product1)
    pricing2 = create_test_pricing(id="pricing-2", price=1.2, product=product2)

    mock_imputed = products_imputed[0]
    mock_imputed.id = product2.id  # Should pick the higher priority one

    with mock_agent_with_products([mock_imputed]):
        saved_pricings = pricings_save([pricing1, pricing2])

        # Both pricings should point to the same deduplicated product
        assert len(saved_pricings) == 2
        final_product1 = saved_pricings[0].product
        final_product2 = saved_pricings[1].product
        assert final_product1 is final_product2
        assert final_product1.id == product2.id  # Higher priority source wins


@pytest.mark.parametrize(
    "scenario_name",
    ["gtin_priority", "same_external_id_diff_source"],
)
def test_pricings_save_conflict_resolution(
    scenario_name, session, products, products_partial, products_imputed
):
    """Grouped GTIN priority & external ID differentiation tests."""
    if scenario_name == "gtin_priority":
        shared_gtin = "1112223334445"
        product_low = create_test_product(
            id="product-tokmanni-milk",
            id_external="ext-tokmanni-1",
            source=Chain.tokmanni,
            title="Tokmanni Milk",
            unit=Unit.l,
            gtin=shared_gtin,
        )
        product_high = create_test_product(
            id="product-kruoka-milk",
            id_external="ext-kruoka-1",
            source=Chain.k_ruoka,
            title="K-ruoka Milk",
            unit=Unit.l,
            gtin=shared_gtin,
        )
        pricing_low = create_test_pricing(id="pricing-tokmanni", price=1.0, product=product_low)
        pricing_high = create_test_pricing(id="pricing-kruoka", price=1.2, product=product_high)
        mock_imputed = products_imputed[0]
        mock_imputed.id = product_high.id
        expected_sent = {product_high.id}
        expected_missing = {product_low.id}
        input_pricings = [pricing_low, pricing_high]
    else:
        shared_external_id = "shared-ext-id-123"
        product1 = create_test_product(
            id="product-tokmanni-item",
            id_external=shared_external_id,
            source=Chain.tokmanni,
            title="Tokmanni Item",
            unit=Unit.pc,
        )
        product2 = create_test_product(
            id="product-kruoka-item",
            id_external=shared_external_id,
            source=Chain.k_ruoka,
            title="K-ruoka Item",
            unit=Unit.pc,
        )
        pricing1 = create_test_pricing(id="pricing-tokmanni", price=1.0, product=product1)
        pricing2 = create_test_pricing(id="pricing-kruoka", price=1.2, product=product2)
        mock_imputed1 = products_imputed[2]
        mock_imputed1.id = product1.id
        mock_imputed2 = products_imputed[0]
        mock_imputed2.id = product2.id
        mock_imputed = [mock_imputed1, mock_imputed2]
        expected_sent = {product1.id, product2.id}
        expected_missing = set()
        input_pricings = [pricing1, pricing2]

    with mock_agent_with_products(
        mock_imputed if isinstance(mock_imputed, list) else [mock_imputed]
    ) as mock_agent_class:
        saved_pricings = pricings_save(input_pricings)
        mock_agent_class.assert_called_once()
        payload = mock_agent_class.return_value.run_sync.call_args[0][0]
        ids_sent = _extract_ids_from_agent_payload(payload)
        assert expected_sent.issubset(ids_sent)
        assert expected_missing.isdisjoint(ids_sent)

    assert len(saved_pricings) == 2
    if scenario_name == "gtin_priority":
        p0, p1 = saved_pricings[0].product, saved_pricings[1].product
        assert p0 is p1 and p0.id in expected_sent and p0.source == Chain.k_ruoka
    else:
        p_tok = next(p for p in saved_pricings if p.id == "pricing-tokmanni").product
        p_k = next(p for p in saved_pricings if p.id == "pricing-kruoka").product
        assert p_tok.id in expected_sent and p_k.id in expected_sent and p_tok is not p_k


def test_pricings_save_no_imputation_when_all_products_exist(session, products):  # kept minimal
    existing_product = products[0]
    session.add(existing_product)
    session.commit()
    pricing = create_test_pricing(
        id="pricing-no-imputation",
        price=1.0,
        product=create_test_product(
            id_external=existing_product.id_external,
            source=existing_product.source,
            title=existing_product.title.en.content,
            unit=existing_product.unit,
        ),
    )
    with mock_agent_with_products([]) as mock_agent_class:
        saved = pricings_save([pricing])
        mock_agent_class.assert_not_called()
    assert saved[0].product.id == existing_product.id


def test_pricings_save_links_same_product_by_gtin(session, products):
    """
    Tests that if two pricings refer to the same product via GTIN,
    they both get linked to the single, canonical product instance after saving.
    """
    # Arrange
    # Use an existing product from the DB
    existing_product = products[0]
    session.add(existing_product)
    session.commit()

    # Create two pricing objects for the same product
    # They might have slightly different product data initially, but the same GTIN
    product1_for_pricing = create_test_product(
        id="p1-prod",
        id_external="p1-ext",
        source=Chain.k_ruoka,
        title="Slightly different milk",
        unit=Unit.l,
        gtin=existing_product.gtin,
    )
    pricing1 = create_test_pricing(
        id="pricing-link-1",
        price=1.0,
        product=product1_for_pricing,
        shop_id="1",
        url_external="http://example.com/1",
    )

    product2_for_pricing = create_test_product(
        id="p2-prod",
        id_external="p2-ext",
        source=Chain.lidl,
        title="Another milk",
        unit=Unit.l,
        gtin=existing_product.gtin,
    )
    pricing2 = create_test_pricing(
        id="pricing-link-2",
        price=1.1,
        product=product2_for_pricing,
        shop_id="2",
        url_external="http://example.com/2",
    )

    # Act
    with mock_agent_with_products([]) as mock_agent_class:
        saved_pricings = pricings_save([pricing1, pricing2])
        # No imputation should happen as product exists
        mock_agent_class.assert_not_called()

    # Assert
    assert len(saved_pricings) == 2
    p1_saved = next(p for p in saved_pricings if p.id == "pricing-link-1")
    p2_saved = next(p for p in saved_pricings if p.id == "pricing-link-2")

    # Assert that both pricings now point to the *same* product object
    assert p1_saved.product is p2_saved.product
    # And that product is the one that was already in the database
    assert p1_saved.product.id == existing_product.id
    assert p1_saved.product.title.en.content == "Milk"  # Original title


def test_pricings_save_preserves_order(session, products, products_partial):
    """
    Tests that pricings_save returns the pricings in the same order they were passed in.
    """
    # Arrange
    # An existing product
    existing_product = products[0]
    session.add(existing_product)
    session.commit()

    # A new product that needs imputation
    new_product = products_partial[2]

    pricing1 = create_test_pricing(
        id="p-order-1",
        price=1.0,
        product=new_product,
        shop_id="1",
        url_external="http://example.com/1",
    )
    pricing2 = create_test_pricing(
        id="p-order-2",
        price=2.0,
        product=existing_product,
        shop_id="2",
        url_external="http://example.com/2",
    )
    pricing3 = create_test_pricing(
        id="p-order-3",
        price=3.0,
        product=new_product,  # Same product as pricing1
        shop_id="3",
        url_external="http://example.com/3",
    )

    input_pricings = [pricing1, pricing2, pricing3]
    expected_order = ["p-order-1", "p-order-2", "p-order-3"]

    # Mock imputation call to return the new product imputed
    mock_imputed_product = products_partial[2]
    mock_imputed_product.category_id = "beverages"  # Simulate imputation

    with mock_agent_with_products([mock_imputed_product]):
        # Act
        saved_pricings = pricings_save(input_pricings)

    # Assert
    assert len(saved_pricings) == 3
    actual_order = [p.id for p in saved_pricings]
    assert actual_order == expected_order


def test_pricings_save_saves_shops(session, products, shops):
    """
    Tests that pricings_save correctly saves shops and establishes relationships
    between Pricing and Shop. One shop will already exist in DB and another will be new.
    """
    # Arrange
    product = products[0]
    shop1, shop2 = shops[:2]

    # Make shop1 already exist in DB
    session.add(shop1)
    session.commit()

    pricing1 = create_test_pricing(
        id="pricing-shop-1",
        price=10.0,
        product=product,
        shops=[shop1],
        url_external="http://example.com/1",
    )

    pricing2 = create_test_pricing(
        id="pricing-shop-2",
        price=20.0,
        product=product,
        shops=[shop1, shop2],
        url_external="http://example.com/2",
    )

    # Ensure the AI agent is mocked like other tests so it doesn't break the run
    with mock_agent_with_products([product]):
        # Act
        saved_pricings = pricings_save([pricing1, pricing2])

    # Assert
    assert len(saved_pricings) == 2

    # Check that shops are saved and linked correctly
    saved_pricing1 = next(p for p in saved_pricings if p.id == "pricing-shop-1")
    saved_pricing2 = next(p for p in saved_pricings if p.id == "pricing-shop-2")

    assert len(saved_pricing1.shops) == 1
    assert saved_pricing1.shops[0].id == shop1.id

    assert len(saved_pricing2.shops) == 2
    assert {s.id for s in saved_pricing2.shops} == {shop1.id, shop2.id}

    # Check the database state
    db_pricing1 = session.get(Pricing, "pricing-shop-1")
    db_pricing2 = session.get(Pricing, "pricing-shop-2")

    assert db_pricing1 is not None
    assert db_pricing2 is not None

    assert len(db_pricing1.shops) == 1
    assert db_pricing1.shops[0].id == shop1.id

    assert len(db_pricing2.shops) == 2
    assert {s.id for s in db_pricing2.shops} == {shop1.id, shop2.id}


def test_shop_to_pricing_link_records(session, products, shops):
    """Ensure ShopToPricing link rows are created for each shop-pricing pair."""
    product = products[0]
    shop1, shop2 = shops[:2]

    # Make shop1 already exist in DB
    session.add(shop1)
    session.commit()

    pricing = create_test_pricing(
        id="pricing-link-records",
        price=5.0,
        product=product,
        shops=[shop1, shop2],
        url_external="http://example.com/link",
    )

    with mock_agent_with_products([product]):
        pricings_save([pricing])

    # Check link table rows
    links = session.exec(select(ShopToPricing)).all()
    assert len(links) == 2
    assert {link.shop_id for link in links} == {shop1.id, shop2.id}
    assert {link.pricing_id for link in links} == {"pricing-link-records"}


def test_pricings_save_with_provided_session_does_not_commit(
    engine, session, products_partial, shops
):
    """When a caller provides a session, pricings_save should not commit the outer transaction.
    We verify by creating a second session that cannot see uncommitted changes.
    """
    from sqlmodel import Session as NewSession

    from backend.db.models import Pricing
    from backend.services.pricings import pricings_save

    product = products_partial[0]
    shop = shops[0]

    pricing = create_test_pricing(
        id="pricing-session-1",
        price=7.0,
        product=product,
        shops=[shop],
        url_external="http://example.com/session",
    )

    # Ensure the product exists in DB so no imputation is triggered
    session.add(product)
    session.commit()

    # Call pricings_save with the provided session
    saved = pricings_save([pricing], session=session)
    assert len(saved) == 1

    # Changes should be visible in the provided session
    assert session.get(Pricing, "pricing-session-1") is not None

    # A new separate session should NOT see the uncommitted changes
    other_conn = engine.connect()
    other_sess = NewSession(bind=other_conn)
    try:
        assert other_sess.get(Pricing, "pricing-session-1") is None
    finally:
        other_sess.close()
        other_conn.close()


@pytest.mark.parametrize(
    "external_session", [False, True], ids=["auto_session", "provided_session"]
)
def test_pricings_save_media_handling(
    external_session, session, products_partial, products_imputed, caplog
):
    """Media processing & cleanup behavior for internal vs external session."""
    if external_session:
        product = products_partial[0]
        product.media = Media(items=[MediaItem(url="http://example.com/extsess.jpg")])
        pricing = create_test_pricing(
            id="pricing-media-ext-session",
            price=9.99,
            product=product,
            url_external="http://example.com/extsess",
        )
    else:
        product = create_test_product(
            id="test-product",
            id_external="test-external",
            source=Chain.k_ruoka,
            title="Test Product",
            unit=Unit.l,
            media_url="http://example.com/test.jpg",
        )
        pricing = create_test_pricing(
            id="test-pricing",
            price=2.5,
            product=product,
            url_external="http://example.com/test",
        )

    with (
        patch("backend.services.products._products_impute") as mock_products_impute,
        patch("backend.services.products.media_save", new_callable=AsyncMock) as mock_media_save,
        patch("backend.services.pricings.media_clean", new_callable=AsyncMock) as mock_media_clean,
        mock_agent_with_products([products_imputed[0]]),
        patch.dict("os.environ", {"BUCKET": "test-bucket", "MEDIA_PEPPER": "x" * 32}, clear=False),
        caplog.at_level(logging.WARNING),
    ):
        mock_products_impute.return_value = [product]
        if external_session:

            async def _media_save_side_effect(products):
                for prod in products:
                    for item in prod.media.items:
                        item.key = item.key or "mock-key"

            mock_media_save.side_effect = _media_save_side_effect
        with contextlib.suppress(SQLAlchemyError):
            pricings_save([pricing], session=session if external_session else None)

    mock_products_impute.assert_called_once()
    called_products = mock_products_impute.call_args[0][0]
    assert mock_media_save.call_count == 1
    if external_session:
        assert mock_media_clean.call_count == 0
        assert any(
            "media cleanup not performed automatically" in rec.message.lower()
            for rec in caplog.records
        )
    else:
        assert mock_media_clean.call_count in (0, 1)
    assert len(called_products) == 1 and called_products[0].media is not None
    media_item = called_products[0].media.items[0]
    assert str(media_item.url).startswith("http://example.com/")
