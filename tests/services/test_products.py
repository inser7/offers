from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.constants import Chain, Unit
from backend.db.models import MediaItem, Pricing, Product, Translation, TranslationItem
from backend.services.pricings import pricings_save
from backend.services.products import product_impute_get_model, products_merge, products_save


def test_impute_new_product(session, products_partial, products_imputed):
    """
    Tests that a single new product is correctly imputed and saved.
    """
    product_to_impute = products_partial[1]
    imputed_product_mock = products_imputed[1]

    pricing_product = Product(
        id=product_to_impute.id,
        id_external=product_to_impute.id_external,
        source=product_to_impute.source,
        title=product_to_impute.title,
        description=None,
        category_id=None,
        unit=product_to_impute.unit,
        size=product_to_impute.size,
    )
    pricing = Pricing(
        id="pricing-1",
        price=1.5,
        product=pricing_product,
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
        imputed_pricings = pricings_save([pricing])

        # Assert
        mock_agent_class.assert_called_once()
        mock_agent_instance.run_sync.assert_called_once()

        assert len(imputed_pricings) == 1
        imputed_product = imputed_pricings[0].product

        assert imputed_product.category_id == imputed_product_mock.category_id
        assert imputed_product.title.fi.content == "Leipä"
        assert imputed_product.title.fi.translated is None
        assert imputed_product.title.en.content == "Bread"
        assert imputed_product.title.en.translated is True
        assert imputed_product.title.sv.content == "Bröd"
        assert imputed_product.title.sv.translated is True
        assert imputed_product.description is None
        assert imputed_product.source == product_to_impute.source

        db_product = session.get(Product, product_to_impute.id)

        assert db_product is not None
        assert db_product.category_id == imputed_product_mock.category_id


def test_impute_existing_product(session, products):
    """
    Tests that if a product already exists in the database, it is used
    and the AI agent is not called.
    """
    # Arrange
    product = products[0]
    session.add(product)
    session.commit()

    pricing_product = Product(
        id_external=product.id_external,
        source=product.source,
        title=product.title,
        unit=product.unit,
    )

    pricing = Pricing(
        id="pricing-2",
        price=5.0,
        product=pricing_product,
        shop_id="1",
        id_external=product.id_external,
        unit=product.unit,
        unit_price=10.0,
        unit_price_measure=Unit.l,
        chain=product.source,
        url_external="http://example.com",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
        product_id=product.id,
    )

    with patch("backend.services.products.Agent") as mock_agent_class:
        # Act
        imputed_pricings = pricings_save([pricing])

        # Assert
        mock_agent_class.assert_not_called()

        assert len(imputed_pricings) == 1
        final_product = imputed_pricings[0].product

        assert final_product.id == product.id
        assert final_product.description.en.content == product.description.en.content
        assert final_product.category_id == product.category_id
        assert pricing.product is final_product


def test_impute_mixed_new_and_existing(session, products, products_partial, products_imputed):
    """
    Tests the imputation process with a mix of new and existing products.
    """
    # Arrange
    product = products[0]
    session.add(product)
    session.commit()

    pricing1_product = Product(
        id_external=product.id_external,
        source=product.source,
        unit=product.unit,
        title=product.title,
    )
    pricing1 = Pricing(
        id="p1",
        price=2.0,
        product=pricing1_product,
        shop_id="1",
        id_external=product.id_external,
        unit=product.unit,
        unit_price=2.0,
        unit_price_measure=Unit.kg,
        chain=product.source,
        url_external="http://example.com",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
        product_id=product.id,
    )

    product_new = products_partial[1]
    pricing2_product = Product(
        id=product_new.id,
        id_external=product_new.id_external,
        source=product_new.source,
        title=product_new.title,
        unit=product_new.unit,
    )
    pricing2 = Pricing(
        id="p2",
        price=4.5,
        product=pricing2_product,
        shop_id="1",
        id_external=product_new.id_external,
        unit=product_new.unit,
        unit_price=4.5,
        unit_price_measure=Unit.pc,
        chain=product_new.source,
        url_external="http://example.com",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
        product_id=product_new.id,
    )

    mock_imputed_product = products_imputed[1]
    mock_output = MagicMock()
    mock_output.products = [mock_imputed_product]

    with patch("backend.services.products.Agent") as mock_agent_class:
        mock_agent_instance = MagicMock()
        mock_agent_instance.run_sync.return_value = mock_output
        mock_agent_class.return_value = mock_agent_instance

        # Act
        imputed_pricings = pricings_save([pricing1, pricing2])

        # Assert
        mock_agent_class.assert_called_once()
        run_sync_call_args = mock_agent_instance.run_sync.call_args[0][0]
        assert f'"id":"{product_new.id}"'.replace('"', '\\"') in run_sync_call_args
        assert f'"id":"{product.id}"'.replace('"', '\\"') not in run_sync_call_args

        assert len(imputed_pricings) == 2
        p1_final = next(p for p in imputed_pricings if p.id == "p1")
        p2_final = next(p for p in imputed_pricings if p.id == "p2")

        assert p1_final.product.id == product.id
        assert p1_final.product.title.en.content == "Milk"

        assert p2_final.product.id == product_new.id
        assert p2_final.product.category_id == "bakery-bread"
        assert p2_final.product.title.fi.content == "Leipä"


def test_impute_deduplicates_by_gtin_and_source_priority(
    session, products_partial, products_imputed
):
    """
    Tests that when multiple pricings point to the same new product
    (by gtin), only the one from the highest priority source is
    sent for imputation.
    """
    # Arrange
    product_kruoka_base = products_partial[0]  # Milk from K-ruoka
    product_tokmanni_base = products_partial[2]  # Coffee from Tokmanni
    shared_gtin = "1112223334445"

    # Product from a lower-priority source
    product1 = Product(
        id="product-tokmanni-milk",
        id_external="ext-tokmanni-1",
        source=Chain.tokmanni,  # Lower priority
        title=Translation(en=TranslationItem(content="Tokmanni Milk")),
        unit=product_tokmanni_base.unit,
        gtin=shared_gtin,
    )
    pricing1 = Pricing(
        id="pricing-tokmanni",
        price=1.0,
        product=product1,
        shop_id="2",
        id_external=product1.id_external,
        unit=Unit.pc,
        unit_price=1.0,
        unit_price_measure=Unit.pc,
        chain=product1.source,
        url_external="http://example.com/tokmanni",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
        product_id=product1.id,
    )

    # Product from a higher-priority source with the same GTIN
    product2 = Product(
        id="product-kruoka-milk",
        id_external="ext-kruoka-1",
        source=Chain.k_ruoka,  # Higher priority
        title=product_kruoka_base.title,
        unit=product_kruoka_base.unit,
        gtin=shared_gtin,
    )
    pricing2 = Pricing(
        id="pricing-kruoka",
        price=1.2,
        product=product2,
        shop_id="1",
        id_external=product2.id_external,
        unit=Unit.pc,
        unit_price=1.2,
        unit_price_measure=Unit.pc,
        chain=product2.source,
        url_external="http://example.com/kruoka",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
        product_id=product2.id,
    )

    # The imputed product should match the one from the higher-priority source
    mock_imputed_product = products_imputed[0]
    mock_imputed_product.id = product2.id  # Match the ID of the chosen product

    mock_output = MagicMock()
    mock_output.products = [mock_imputed_product]

    with patch("backend.services.products.Agent") as mock_agent_class:
        mock_agent_instance = MagicMock()
        mock_agent_instance.run_sync.return_value = mock_output
        mock_agent_class.return_value = mock_agent_instance

        # Act
        imputed_pricings = pricings_save([pricing1, pricing2])

        # Assert
        mock_agent_class.assert_called_once()
        run_sync_call_args = mock_agent_instance.run_sync.call_args[0][0]

        # Check that the product from the higher-priority source was sent
        assert f'"id":"{product2.id}"'.replace('"', '\\"') in run_sync_call_args
        assert f'"gtin":{shared_gtin}'.replace('"', '\\"') in run_sync_call_args
        # Check that the product from the lower-priority source was NOT sent
        assert f'"id":"{product1.id}"'.replace('"', '\\"') not in run_sync_call_args

        assert len(imputed_pricings) == 2
        final_product = imputed_pricings[0].product
        assert imputed_pricings[1].product is final_product

        assert final_product.id == product2.id
        assert final_product.title.fi.content == mock_imputed_product.title.fi.content
        assert final_product.source == Chain.k_ruoka


def test_impute_treats_same_id_external_different_source_as_separate(
    session, products_partial, products_imputed
):
    """
    Tests that two new products with the same id_external but different
    sources are treated as separate products and both are imputed.
    """
    # Arrange
    product_kruoka_base = products_partial[0]
    product_tokmanni_base = products_partial[2]
    shared_external_id = "shared-ext-id-123"

    # Product 1 from Tokmanni
    product1 = Product(
        id="product-tokmanni-item",
        id_external=shared_external_id,
        source=Chain.tokmanni,
        title=product_tokmanni_base.title,
        unit=product_tokmanni_base.unit,
        gtin=None,  # Ensure no GTIN
    )
    pricing1 = Pricing(
        id="pricing-tokmanni",
        price=1.0,
        product=product1,
        shop_id="2",
        id_external=shared_external_id,
        unit=Unit.pc,
        unit_price=1.0,
        unit_price_measure=Unit.pc,
        chain=product1.source,
        url_external="http://example.com/tokmanni",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
        product_id=product1.id,
    )

    # Product 2 from K-ruoka
    product2 = Product(
        id="product-kruoka-item",
        id_external=shared_external_id,
        source=Chain.k_ruoka,
        title=product_kruoka_base.title,
        unit=product_kruoka_base.unit,
        gtin=None,  # Ensure no GTIN
    )
    pricing2 = Pricing(
        id="pricing-kruoka",
        price=1.2,
        product=product2,
        shop_id="1",
        id_external=shared_external_id,
        unit=Unit.pc,
        unit_price=1.2,
        unit_price_measure=Unit.pc,
        chain=product2.source,
        url_external="http://example.com/kruoka",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
        product_id=product2.id,
    )

    # Mock imputed products for both
    mock_imputed_product1 = products_imputed[2]
    mock_imputed_product1.id = product1.id
    mock_imputed_product2 = products_imputed[0]
    mock_imputed_product2.id = product2.id

    mock_output = MagicMock()
    mock_output.products = [mock_imputed_product1, mock_imputed_product2]

    with patch("backend.services.products.Agent") as mock_agent_class:
        mock_agent_instance = MagicMock()
        mock_agent_instance.run_sync.return_value = mock_output
        mock_agent_class.return_value = mock_agent_instance

        # Act
        imputed_pricings = pricings_save([pricing1, pricing2])

        # Assert
        mock_agent_class.assert_called_once()
        run_sync_call_args = mock_agent_instance.run_sync.call_args[0][0]

        # Check that both products were sent for imputation
        assert f'"id":"{product1.id}"'.replace('"', '\\"') in run_sync_call_args
        assert f'"id":"{product2.id}"'.replace('"', '\\"') in run_sync_call_args

        assert len(imputed_pricings) == 2
        p1_final = next(p for p in imputed_pricings if p.id == "pricing-tokmanni")
        p2_final = next(p for p in imputed_pricings if p.id == "pricing-kruoka")

        assert p1_final.product.id == product1.id
        assert p2_final.product.id == product2.id
        assert p1_final.product.source == Chain.tokmanni
        assert p2_final.product.source == Chain.k_ruoka


def test_impute_no_new_products(session, products):
    """
    Tests that the AI agent is not called when all products already exist.
    """
    # Arrange
    existing_product = products[0]
    session.add(existing_product)
    session.commit()

    pricing_product = Product(
        id_external=existing_product.id_external,
        source=existing_product.source,
        title=existing_product.title,
        unit=existing_product.unit,
    )
    pricing = Pricing(
        id="p1",
        price=1.0,
        product=pricing_product,
        shop_id="1",
        id_external=existing_product.id_external,
        unit=Unit.pc,
        unit_price=1.0,
        unit_price_measure=Unit.pc,
        chain=existing_product.source,
        url_external="http://example.com",
        valid_from="2025-08-04T00:00:00Z",
        valid_to="2025-08-04T23:59:59Z",
        product_id=existing_product.id,
    )

    with patch("backend.services.products.Agent") as mock_agent_class:
        # Act
        imputed_pricings = pricings_save([pricing])

        # Assert
        mock_agent_class.assert_not_called()
        assert len(imputed_pricings) == 1
        assert imputed_pricings[0].product.id == existing_product.id


def test_merge_products_adds_new_translations(
    products: list[Product],
    products_imputed: list[Product],
):
    """Tests that new translations from the LLM are added to the product."""
    products_imputed = products_imputed
    products_imputed[0].title.fi.content = "Maito"  # New translation

    merged = products_merge(products, products_imputed)
    product1 = next(p for p in merged if p.id == "1")

    assert product1.title.fi.content == "Maito"
    assert product1.title.fi.translated is True
    assert product1.title.en.content == "Milk"  # Unchanged
    assert product1.title.en.translated is None  # From original


def test_merge_products_description_none_is_kept(
    products: list[Product],
    products_imputed: list[Product],
):
    """
    Tests that if the original description is None, it remains None
    even if the LLM provides one.
    """
    products_imputed = products_imputed
    products_imputed[1].description = Translation(
        en=TranslationItem(content="dummy"),
        sv=TranslationItem(content="dummy"),
        fi=TranslationItem(content="dummy"),
    )

    merged = products_merge(products, products_imputed)
    product2 = next(p for p in merged if p.id == "2")

    assert product2.description is None


def test_merge_products_enforces_translated_true(
    products: list[Product],
    products_imputed: list[Product],
):
    """Tests that the 'translated' flag is enforced to True for new translations."""
    products_imputed = products_imputed
    products_imputed[0].title.fi.translated = False

    merged = products_merge(products, products_imputed)
    product1 = next(p for p in merged if p.id == "1")

    assert product1.title.fi.translated is True


def test_merge_products_keeps_original_translations(
    products: list[Product],
    products_imputed: list[Product],
):
    """Tests that existing translations are not overwritten by the LLM."""
    products_imputed = products_imputed
    products_imputed[0].title.en.content = "Changed Milk"

    merged = products_merge(products, products_imputed)
    product1 = next(p for p in merged if p.id == "1")

    assert product1.title.en.content == "Milk"


def test_merge_products_updates_category_id_if_none(
    products: list[Product],
    products_imputed: list[Product],
):
    """Tests that category_id is updated if it was originally None."""
    merged = products_merge(products, products_imputed)
    product2 = next(p for p in merged if p.id == "2")

    assert product2.category_id == "bakery-bread"


def test_merge_products_does_not_update_existing_category_id(
    products: list[Product],
    products_imputed: list[Product],
):
    """Tests that an existing category_id is not overwritten."""
    products_imputed = products_imputed
    products_imputed[0].category_id = "bakery-bread"

    merged = products_merge(products, products_imputed)
    product1 = next(p for p in merged if p.id == "1")

    assert product1.category_id == "dairy-eggs"


def test_merge_products_raises_error_for_unknown_id(
    products: list[Product],
    products_imputed: list[Product],
):
    """Tests that a ValueError is raised for a product ID that doesn't exist."""
    ProductOutputType = product_impute_get_model()
    products_imputed = products_imputed
    products_imputed.append(
        ProductOutputType(
            id="4",
            unit=Unit.pc,
            title=Translation(
                en=TranslationItem(content="Cheese"),
                fi=TranslationItem(content="Juusto"),
                sv=TranslationItem(content="Ost"),
            ),
            description=None,
            category_id="dairy-eggs",
        )
    )

    with pytest.raises(ValueError, match="Extra products in imputed data: {'4'}"):
        products_merge(products, products_imputed)


def test_merge_products_raises_error_on_mismatched_ids(
    products: list[Product],
    products_imputed,
):
    """
    Tests that merge_products raises a ValueError if the product IDs
    in the original and imputed lists do not match.
    """
    ProductOutputType = product_impute_get_model()
    products_imputed = [
        products_imputed[0],
        ProductOutputType(
            id="4",
            unit=Unit.pc,
            title=Translation(
                en=TranslationItem(content="Cheese"),
                fi=TranslationItem(content="Juusto"),
                sv=TranslationItem(content="Ost"),
            ),
            description=None,
            category_id="dairy-eggs",
        ),
    ]

    with pytest.raises(ValueError) as excinfo:
        products_merge(products, products_imputed)

    error_str = str(excinfo.value)
    assert "Missing products in imputed data" in error_str
    assert "Extra products in imputed data" in error_str


def test_merge_products_successful_merge_order_agnostic(
    products: list[Product],
    products_imputed: list[Product],
):
    """
    Tests that merge_products successfully merges data regardless of the order
    of the imputed list.
    """
    products_imputed = products_imputed
    products_imputed.sort(key=lambda p: p.id, reverse=True)

    assert [p.id for p in products_imputed] != ["1", "2", "3"]
    merged = products_merge(products, products_imputed)
    assert {p.id for p in merged} == {"1", "2", "3"}
    assert next(p for p in merged if p.id == "1").category_id == "dairy-eggs"
    assert next(p for p in merged if p.id == "2").category_id == "bakery-bread"
    assert next(p for p in merged if p.id == "3").category_id == "beverages"


def test_products_save_with_media_processing(session, products_partial, products_imputed):
    """
    Tests that products_save correctly processes media for products with media.
    """
    # Arrange - add media to an existing product
    product = products_partial[0]
    product.media = [MediaItem(url="http://example.com/test.jpg")]

    imputed_product_mock = products_imputed[0]
    imputed_product_mock.id = product.id

    mock_output = MagicMock()
    mock_output.products = [imputed_product_mock]

    with (
        patch("backend.services.products.Agent") as mock_agent_class,
        patch("backend.services.products.media_save", new_callable=AsyncMock) as mock_media_save,
        patch("backend.services.products.media_clean", new_callable=AsyncMock) as mock_media_clean,
    ):
        mock_agent_instance = MagicMock()
        mock_agent_instance.run_sync.return_value = mock_output
        mock_agent_class.return_value = mock_agent_instance

        # Act
        saved_products = products_save([product], session)

        # Assert
        assert len(saved_products) == 1

        # Verify media functions were called correctly
        assert mock_media_save.call_count == 1
        assert mock_media_clean.call_count == 1

        # Verify the correct product was passed to media functions
        media_save_call_args = mock_media_save.call_args[0]
        assert len(media_save_call_args) == 1
        called_product = media_save_call_args[0]
        assert called_product.id == product.id
        assert called_product.media is not None
        assert len(called_product.media) == 1

        # Verify media item has URL initially (before processing)
        media_item = called_product.media[0]
        assert media_item.url is not None
        assert str(media_item.url) == "http://example.com/test.jpg"

        # Verify media_clean was called with the same product
        media_clean_call_args = mock_media_clean.call_args[0]
        assert len(media_clean_call_args) == 1
        clean_product = media_clean_call_args[0]
        assert clean_product.id == product.id

        # Verify the saved product is returned
        assert saved_products[0].id == product.id
