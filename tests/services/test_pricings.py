import contextlib
from unittest.mock import MagicMock, patch

from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import select

from backend.constants import Chain, Unit
from backend.db.models import (
    MediaItem,
    Pricing,
    Product,
    ShopToPricing,
    Translation,
    TranslationItem,
)
from backend.services.pricings import pricings_save


# This test is more of an integration test that ensures pricings_save
# correctly triggers the product imputation logic. The detailed tests for
# imputation are in test_products.py.
def test_pricings_save_imputes_new_product(session, products_partial, products_imputed):
    """
    Tests that pricings_save correctly triggers imputation for a new product
    and saves the pricing correctly.
    """
    product_to_impute = products_partial[1]  # This one has no category_id
    imputed_product_mock = products_imputed[1]  # This one has category_id="bakery-bread"

    # Create a pricing with a product that needs imputation
    pricing = Pricing(
        id="pricing-new-1",
        price=1.5,
        product=product_to_impute,
        shop_id="1",
        id_external=product_to_impute.id_external,
        unit=product_to_impute.unit,
        unit_price=1.5,
        unit_price_measure=Unit.kg,
        chain=product_to_impute.source,
        url_external="http://example.com",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
        product_id=product_to_impute.id,
    )

    mock_output = MagicMock()
    mock_output.products = [imputed_product_mock]

    with patch("backend.services.products.Agent") as mock_agent_class:
        mock_agent_instance = MagicMock()
        mock_agent_instance.run_sync.return_value = mock_output
        mock_agent_class.return_value = mock_agent_instance

        # Act
        saved_pricings = pricings_save([pricing])

        # Assert
        # 1. Check imputation was called
        mock_agent_class.assert_called_once()

        # 2. Check the returned pricing and product
        assert len(saved_pricings) == 1
        saved_pricing = saved_pricings[0]
        assert saved_pricing.id == "pricing-new-1"
        assert saved_pricing.price == 1.5

        imputed_product = saved_pricing.product
        assert imputed_product.id == product_to_impute.id
        assert imputed_product.category_id == "bakery-bread"  # Check imputation happened

        # 3. Check the database state
        db_pricing = session.get(Pricing, "pricing-new-1")
        assert db_pricing is not None
        assert db_pricing.price == 1.5

        # The product should also be saved and updated
        db_product = session.get(Product, product_to_impute.id)
        assert db_product is not None
        assert db_product.category_id == "bakery-bread"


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
    product1_for_pricing = Product(
        id="p1-prod",
        id_external="p1-ext",
        source=Chain.k_ruoka,
        title=Translation(en=TranslationItem(content="Slightly different milk")),
        unit=Unit.l,
        gtin=existing_product.gtin,
    )
    pricing1 = Pricing(
        id="pricing-link-1",
        price=1.0,
        product=product1_for_pricing,
        shop_id="1",
        id_external=product1_for_pricing.id_external,
        unit=Unit.l,
        unit_price=1.0,
        unit_price_measure=Unit.l,
        chain=Chain.k_ruoka,
        url_external="http://example.com/1",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
        product_id=product1_for_pricing.id,  # This will be ignored and re-linked
    )

    product2_for_pricing = Product(
        id="p2-prod",
        id_external="p2-ext",
        source=Chain.lidl,
        title=Translation(en=TranslationItem(content="Another milk")),
        unit=Unit.l,
        gtin=existing_product.gtin,
    )
    pricing2 = Pricing(
        id="pricing-link-2",
        price=1.1,
        product=product2_for_pricing,
        shop_id="2",
        id_external=product2_for_pricing.id_external,
        unit=Unit.l,
        unit_price=1.1,
        unit_price_measure=Unit.l,
        chain=Chain.tokmanni,
        url_external="http://example.com/2",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
        product_id=product2_for_pricing.id,  # This will be ignored and re-linked
    )

    # Act
    with patch("backend.services.products.Agent") as mock_agent_class:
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

    pricing1 = Pricing(
        id="p-order-1",
        price=1.0,
        product=new_product,
        shop_id="1",
        id_external=new_product.id_external,
        unit=Unit.kg,
        unit_price=1.0,
        unit_price_measure=Unit.kg,
        chain=new_product.source,
        url_external="http://example.com/1",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
        product_id=new_product.id,
    )
    pricing2 = Pricing(
        id="p-order-2",
        price=2.0,
        product=existing_product,
        shop_id="2",
        id_external=existing_product.id_external,
        unit=Unit.l,
        unit_price=2.0,
        unit_price_measure=Unit.l,
        chain=existing_product.source,
        url_external="http://example.com/2",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
        product_id=existing_product.id,
    )
    pricing3 = Pricing(
        id="p-order-3",
        price=3.0,
        product=new_product,  # Same product as pricing1
        shop_id="3",
        id_external=new_product.id_external,
        unit=Unit.kg,
        unit_price=3.0,
        unit_price_measure=Unit.kg,
        chain=new_product.source,
        url_external="http://example.com/3",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
        product_id=new_product.id,
    )

    input_pricings = [pricing1, pricing2, pricing3]
    expected_order = ["p-order-1", "p-order-2", "p-order-3"]

    # Mock imputation call to return the new product imputed
    mock_imputed_product = products_partial[2]
    mock_imputed_product.category_id = "beverages"  # Simulate imputation
    mock_output = MagicMock()
    mock_output.products = [mock_imputed_product]

    with patch("backend.services.products.Agent") as mock_agent_class:
        mock_agent_instance = MagicMock()
        mock_agent_instance.run_sync.return_value = mock_output
        mock_agent_class.return_value = mock_agent_instance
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

    pricing1 = Pricing(
        id="pricing-shop-1",
        price=10.0,
        product=product,
        product_id=product.id,
        shops=[shop1],
        id_external="pricing-shop-1-ext",
        unit=Unit.kg,
        unit_price=10.0,
        unit_price_measure=Unit.kg,
        chain=product.source,
        url_external="http://example.com/1",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
    )

    pricing2 = Pricing(
        id="pricing-shop-2",
        price=20.0,
        product=product,
        product_id=product.id,
        shops=[shop1, shop2],
        id_external="pricing-shop-2-ext",
        unit=Unit.kg,
        unit_price=20.0,
        unit_price_measure=Unit.kg,
        chain=product.source,
        url_external="http://example.com/2",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
    )

    # Ensure the AI agent is mocked like other tests so it doesn't break the run
    mock_output = MagicMock()
    # Agent should return a .products attribute; return the same product(s) unchanged
    mock_output.products = [product]

    with patch("backend.services.products.Agent") as mock_agent_class:
        mock_agent_instance = MagicMock()
        mock_agent_instance.run_sync.return_value = mock_output
        mock_agent_class.return_value = mock_agent_instance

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

    pricing = Pricing(
        id="pricing-link-records",
        price=5.0,
        product=product,
        product_id=product.id,
        shops=[shop1, shop2],
        id_external="pricing-link-records-ext",
        unit=Unit.kg,
        unit_price=5.0,
        unit_price_measure=Unit.kg,
        chain=product.source,
        url_external="http://example.com/link",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
    )

    mock_output = MagicMock()
    mock_output.products = [product]

    with patch("backend.services.products.Agent") as mock_agent_class:
        mock_agent_instance = MagicMock()
        mock_agent_instance.run_sync.return_value = mock_output
        mock_agent_class.return_value = mock_agent_instance

        pricings_save([pricing])

    # Check link table rows
    links = session.exec(select(ShopToPricing)).all()
    assert len(links) == 2
    assert {link.shop_id for link in links} == {shop1.id, shop2.id}
    assert {link.pricing_id for link in links} == {"pricing-link-records"}


def test_products_detect_and_shops_detect_only(session, products_partial, shops):
    """Ensure products_detect returns DB products and products needing imputation,
    and shops_save(..., detect_only=True) returns only existing shops without creating new ones."""
    from backend.db.models import Product as DBProduct
    from backend.services.products import products_detect
    from backend.services.shops import shops_save

    # Make the first product exist in DB
    existing = products_partial[0]
    session.add(existing)
    session.commit()

    # Run detect
    db_products, to_impute = products_detect(
        [products_partial[0], products_partial[1]], session=session
    )
    assert any(isinstance(p, DBProduct) for p in db_products)
    assert len(to_impute) == 1

    # Shops: make first shop exist, then detect_only should return it without creating the second
    shop1, shop2 = shops[:2]
    session.add(shop1)
    session.commit()

    detected = shops_save([shop1, shop2], session=session, detect_only=True)
    # Only existing shop should be returned
    assert len(detected) == 1
    assert detected[0].id == shop1.id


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

    pricing = Pricing(
        id="pricing-session-1",
        price=7.0,
        product=product,
        product_id=product.id,
        shops=[shop],
        id_external="pricing-session-1-ext",
        unit=product.unit,
        unit_price=7.0,
        unit_price_measure=product.unit,
        chain=product.source,
        url_external="http://example.com/session",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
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


def test_pricings_save_with_media_product():
    """
    Tests that pricings_save can handle products with media by verifying
    the products_impute function receives products with media.
    """
    # Arrange - create a simple product with media for testing the interface
    product = Product(
        id="test-product",
        id_external="test-external",
        source=Chain.k_ruoka,
        unit=Unit.l,
        title=Translation(en=TranslationItem(content="Test Product")),
    )
    # Add media using assignment (avoiding constructor validation)
    product.media = [MediaItem(url="http://example.com/test.jpg")]

    # Mock products_impute to verify it receives products with media
    with (
        patch("backend.services.pricings.products_impute") as mock_products_impute,
        patch("backend.services.pricings.products_detect") as mock_products_detect,
    ):
        # Set up mocks to return expected values
        mock_products_detect.return_value = ([], [product])  # no existing, one to impute
        mock_products_impute.return_value = [product]

        pricing = Pricing(
            id="test-pricing",
            price=2.5,
            product=product,
            shop_id="1",
            id_external="test-external",
            unit=Unit.l,
            unit_price=2.5,
            unit_price_measure=Unit.l,
            chain=Chain.k_ruoka,
            url_external="http://example.com/test",
            valid_from="2025-08-04T00:00:00Z",
            valid_to="2025-08-04T23:59:59Z",
            product_id="test-product",
        )

        # Expecting this to fail in database operations, but want to verify the mock calls
        with contextlib.suppress(SQLAlchemyError):
            pricings_save([pricing])

        # Assert that products_impute was called with products that have media
        mock_products_impute.assert_called_once()
        called_products = mock_products_impute.call_args[0][0]
        assert len(called_products) == 1
        assert called_products[0].media is not None
        assert len(called_products[0].media) == 1

        # Verify the media item properties
        media_item = called_products[0].media[0]
        assert media_item.url is not None
        assert str(media_item.url) == "http://example.com/test.jpg"

        # Verify products_detect was also called
        mock_products_detect.assert_called_once()
        detect_call_products = mock_products_detect.call_args[0][0]
        assert len(detect_call_products) == 1
        assert detect_call_products[0].id == product.id
