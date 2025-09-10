from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.constants import Chain, Unit
from backend.db.models import Media, MediaItem, Product, Translation, TranslationItem
from backend.services.products import (
    _product_impute_get_model,
    _products_impute,
    _products_merge,
    _products_partition,
    products_save,
    translation_merge,
)


# Unit tests for product imputation logic
def test_products_impute_calls_agent_with_correct_data(products_partial, products_imputed):
    """Tests that _products_impute calls the AI agent with the correct product data."""
    products_to_impute = products_partial[:2]  # First two products
    expected_imputed = products_imputed[:2]  # Corresponding imputed products

    mock_output = MagicMock()
    mock_output_inner = MagicMock()
    mock_output_inner.products = expected_imputed
    mock_output.output = mock_output_inner

    with patch("backend.services.products.Agent") as mock_agent_class:
        mock_agent_instance = MagicMock()
        mock_agent_instance.run_sync.return_value = mock_output
        mock_agent_class.return_value = mock_agent_instance

        # Act
        result = _products_impute(products_to_impute)

        # Assert
        mock_agent_class.assert_called_once()
        mock_agent_instance.run_sync.assert_called_once()

        # Check that the agent was called with product data. The agent is
        # invoked with a list of messages, so coerce to string for assertions.
        call_args = mock_agent_instance.run_sync.call_args[0][0]
        if isinstance(call_args, list):
            call_args_str = "\n".join(map(str, call_args))
        else:
            call_args_str = str(call_args)

        assert "Products:" in call_args_str
        assert products_to_impute[0].id in call_args_str
        assert products_to_impute[1].id in call_args_str

        # Verify return
        assert len(result) == 2
        assert result[0].id == products_to_impute[0].id
        assert result[1].id == products_to_impute[1].id


def test_products_impute_empty_list():
    """Tests that _products_impute handles empty product list correctly."""
    result = _products_impute([])
    assert result == []


def test_products_partition_separates_new_and_existing(session, products, products_partial):
    """Tests that _products_partition correctly separates existing and new products."""
    # Add one product to the database
    existing_product = products[0]
    session.add(existing_product)
    session.commit()

    # Mix of existing and new products
    test_products = [
        # This should match the existing product by id_external + source
        Product(
            id="test-1",
            id_external=existing_product.id_external,
            source=existing_product.source,
            title=Translation(en=TranslationItem(content="Test Product")),
            unit=Unit.l,
        ),
        # This is a completely new product
        products_partial[1],
    ]

    existing, to_impute = _products_partition(test_products, session)

    # Should find the existing product
    assert len(existing) == 1
    assert existing[0].id == existing_product.id

    # Should identify one product for imputation (the new one)
    assert len(to_impute) == 1
    assert to_impute[0].id == products_partial[1].id


def test_products_partition_prioritizes_source_by_gtin(session, products_partial):
    """Tests that _products_partition prioritizes higher-priority sources for GTIN conflicts."""
    shared_gtin = "1234567890123"

    # Two products with same GTIN but different sources
    product_low_priority = Product(
        id="low-priority",
        id_external="ext-low",
        source=Chain.tokmanni,  # Lower priority
        title=Translation(en=TranslationItem(content="Low Priority")),
        unit=Unit.l,
        gtin=shared_gtin,
    )

    product_high_priority = Product(
        id="high-priority",
        id_external="ext-high",
        source=Chain.k_ruoka,  # Higher priority
        title=Translation(en=TranslationItem(content="High Priority")),
        unit=Unit.l,
        gtin=shared_gtin,
    )

    # Pass both products
    test_products = [product_low_priority, product_high_priority]

    existing, to_impute = _products_partition(test_products, session)

    # No existing products in DB
    assert len(existing) == 0

    # Should only include the high-priority product for imputation
    assert len(to_impute) == 1
    assert to_impute[0].id == "high-priority"
    assert to_impute[0].source == Chain.k_ruoka


def test_products_partition_separate_sources_same_external_id(session):
    """Tests that products with same external ID but different sources are treated separately."""
    shared_external_id = "same-external-123"

    product1 = Product(
        id="prod-1",
        id_external=shared_external_id,
        source=Chain.k_ruoka,
        title=Translation(en=TranslationItem(content="Product 1")),
        unit=Unit.l,
    )

    product2 = Product(
        id="prod-2",
        id_external=shared_external_id,
        source=Chain.tokmanni,  # Different source
        title=Translation(en=TranslationItem(content="Product 2")),
        unit=Unit.l,
    )

    test_products = [product1, product2]

    existing, to_impute = _products_partition(test_products, session)

    # No existing products in DB
    assert len(existing) == 0

    # Both should be included for imputation since they have different sources
    assert len(to_impute) == 2
    assert {p.id for p in to_impute} == {"prod-1", "prod-2"}


@pytest.mark.parametrize(
    "original_trans, imputed_trans, expected",
    [
        (
            # Scenario: add new fi & sv translations, keep original en
            Translation(en=TranslationItem(content="Milk")),
            Translation(
                en=TranslationItem(content="Milk"),  # unchanged
                fi=TranslationItem(content="Maito", translated=True),
                sv=TranslationItem(content="Mjölk", translated=True),
            ),
            {
                "en": ("Milk", None),  # content, translated flag
                "fi": ("Maito", True),
                "sv": ("Mjölk", True),
            },
        ),
        (
            # Scenario: preserve existing fi & en, add new sv
            Translation(
                en=TranslationItem(content="Milk"),
                fi=TranslationItem(content="Maito", translated=False),
            ),
            Translation(
                en=TranslationItem(content="Changed Milk"),
                fi=TranslationItem(content="Changed Maito", translated=True),
                sv=TranslationItem(content="Mjölk", translated=True),
            ),
            {
                "en": ("Milk", None),  # unchanged
                "fi": ("Maito", False),  # unchanged, original flag
                "sv": ("Mjölk", True),  # newly added
            },
        ),
    ],
)
def test_translation_merge_variants(original_trans, imputed_trans, expected):
    """Grouped tests: translation_merge adds new translations and preserves existing ones."""
    original_product = Product(
        id="test",
        id_external="ext",
        source=Chain.k_ruoka,
        title=original_trans,
        unit=Unit.l,
    )
    imputed_product = MagicMock()
    imputed_product.title = imputed_trans

    translation_merge(original_product, imputed_product, "title")

    for lang, (exp_content, exp_translated) in expected.items():
        item: TranslationItem | None = getattr(original_product.title, lang)
        assert item is not None
        assert item.content == exp_content
        # Only assert translated flag if specified (None means we expect None)
        assert item.translated is exp_translated


def test_translation_merge_handles_none_field():
    """Tests that translation_merge handles None fields correctly."""
    original_product = Product(
        id="test",
        id_external="ext",
        source=Chain.k_ruoka,
        title=Translation(en=TranslationItem(content="Milk")),
        description=None,  # None field
        unit=Unit.l,
    )

    imputed_product = MagicMock()
    imputed_product.description = Translation(
        en=TranslationItem(content="New description", translated=True),
    )

    translation_merge(original_product, imputed_product, "description")

    # Should remain None even if imputed has content
    assert original_product.description is None


def test_products_save_calls_imputation_for_new_products(
    session, products_partial, products_imputed
):
    """Tests that products_save calls imputation for new products that need it."""
    new_products = products_partial[:2]
    expected_imputed = products_imputed[:2]

    mock_output = MagicMock()
    mock_output_inner = MagicMock()
    mock_output_inner.products = expected_imputed
    mock_output.output = mock_output_inner

    with patch("backend.services.products.Agent") as mock_agent_class:
        mock_agent_instance = MagicMock()
        mock_agent_instance.run_sync.return_value = mock_output
        mock_agent_class.return_value = mock_agent_instance

        # Act
        result = products_save(new_products, session)

        # Assert - imputation should be called
        mock_agent_class.assert_called_once()

        # Should return imputed products
        assert len(result) == 2
        assert result[0].id == new_products[0].id
        assert result[1].id == new_products[1].id

        # Should save to database
        db_product1 = session.get(Product, new_products[0].id)
        db_product2 = session.get(Product, new_products[1].id)
        assert db_product1 is not None
        assert db_product2 is not None


def test_products_save_skips_imputation_for_existing_products(session, products):
    """Tests that products_save skips imputation when all products already exist."""
    existing_product = products[0]
    session.add(existing_product)
    session.commit()

    # Create a product with same external ID and source (should match existing)
    duplicate_product = Product(
        id="duplicate",
        id_external=existing_product.id_external,
        source=existing_product.source,
        title=Translation(en=TranslationItem(content="Duplicate")),
        unit=existing_product.unit,
    )

    with patch("backend.services.products.Agent") as mock_agent_class:
        # Act
        result = products_save([duplicate_product], session)

        # Assert - no imputation should be called
        mock_agent_class.assert_not_called()

        # Should return the existing product
        assert len(result) == 1
        assert result[0].id == existing_product.id  # Should be the existing one, not duplicate
        assert result[0].title.en.content == "Milk"  # Original content preserved


# Unit tests for product merge logic
def test_merge_products_adds_new_translations(
    products: list[Product],
    products_imputed: list[Product],
):
    """Tests that new translations from the LLM are added to the product."""
    products_imputed = products_imputed
    products_imputed[0].title.fi.content = "Maito"  # New translation

    merged = _products_merge(products, products_imputed)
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

    merged = _products_merge(products, products_imputed)
    product2 = next(p for p in merged if p.id == "2")

    assert product2.description is None


@pytest.mark.parametrize(
    "mutate_imputed, expectations",
    [
        (
            lambda imputed: imputed[0].title.fi.__setattr__("content", "Maito"),
            {"fi.content": "Maito", "fi.translated": True, "en.content": "Milk"},
        ),
        (
            lambda imputed: imputed[0].title.fi.__setattr__("translated", False),
            {"fi.translated": True},  # should force to True
        ),
        (
            lambda imputed: imputed[0].title.en.__setattr__("content", "Changed Milk"),
            {"en.content": "Milk"},  # original preserved
        ),
    ],
)
def test_merge_products_translation_behaviour(
    products, products_imputed, mutate_imputed, expectations
):
    """Grouped translation-related merge scenarios for products."""
    mutate_imputed(products_imputed)
    merged = _products_merge(products, products_imputed)
    product1 = next(p for p in merged if p.id == "1")

    # Helper to access nested keys like 'fi.content'
    def get_val(obj, path):
        cur = obj
        for part in path.split("."):
            cur = getattr(cur, part)
        return cur

    for key, expected in expectations.items():
        assert get_val(product1.title, key) == expected
    """Tests that an existing category_id is not overwritten."""
    products_imputed = products_imputed
    products_imputed[0].category_id = "bakery-bread"

    merged = _products_merge(products, products_imputed)
    product1 = next(p for p in merged if p.id == "1")

    assert product1.category_id == "dairy-eggs"


def test_merge_products_raises_error_for_unknown_id(
    products: list[Product],
    products_imputed: list[Product],
):
    """Tests that a ValueError is raised for a product ID that doesn't exist."""
    ProductOutputType = _product_impute_get_model()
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
        _products_merge(products, products_imputed)


def test_merge_products_raises_error_on_mismatched_ids(
    products: list[Product],
    products_imputed,
):
    """
    Tests that merge_products raises a ValueError if the product IDs
    in the original and imputed lists do not match.
    """
    ProductOutputType = _product_impute_get_model()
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
        _products_merge(products, products_imputed)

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
    merged = _products_merge(products, products_imputed)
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
    product.media = Media(items=[MediaItem(url="http://example.com/test.jpg")])

    imputed_product_mock = products_imputed[0]
    imputed_product_mock.id = product.id

    mock_output = MagicMock()
    mock_output_inner = MagicMock()
    mock_output_inner.products = [imputed_product_mock]
    mock_output.output = mock_output_inner

    with (
        patch("backend.services.products.Agent") as mock_agent_class,
        patch("backend.services.products.media_save", new_callable=AsyncMock) as mock_media_save,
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

    # Verify the correct product was passed to media functions
    media_save_call_args = mock_media_save.call_args[0]
    assert len(media_save_call_args) == 1
    called_products = media_save_call_args[0]
    assert len(called_products) == 1
    called_product = called_products[0]
    assert called_product.id == product.id
    assert called_product.media is not None
    assert len(called_product.media.items) == 1

    # Verify media item has URL initially (before processing)
    media_item = called_product.media.items[0]
    assert media_item.url is not None
    assert str(media_item.url) == "http://example.com/test.jpg"

    # Verify the saved product is returned
    assert saved_products[0].id == product.id


def test_products_save_without_media(session, products_partial, products_imputed):
    """
    Tests that products_save works correctly for products without media.
    """
    # Arrange - product without media
    product = products_partial[1]
    assert product.media is None

    imputed_product_mock = products_imputed[1]
    imputed_product_mock.id = product.id

    mock_output = MagicMock()
    mock_output_inner = MagicMock()
    mock_output_inner.products = [imputed_product_mock]
    mock_output.output = mock_output_inner

    with patch("backend.services.products.Agent") as mock_agent_class:
        mock_agent_instance = MagicMock()
        mock_agent_instance.run_sync.return_value = mock_output
        mock_agent_class.return_value = mock_agent_instance

        # Act
        saved_products = products_save([product], session)

    # Assert
    assert len(saved_products) == 1
    saved_product = saved_products[0]

    # Verify the product was imputed correctly
    assert saved_product.id == product.id
    assert saved_product.category_id == "bakery-bread"  # From imputed mock
    assert saved_product.media is None  # Still no media

    # Verify the product was saved to the database
    db_product = session.get(Product, product.id)
    assert db_product is not None
    assert db_product.category_id == "bakery-bread"


def test_products_impute_chunking_multiple_batches():
    """Ensures _products_impute processes products in 30-sized chunks.

    For 65 products we expect 3 run_sync calls (30 + 30 + 5) on a single Agent instance
    and the merged output preserves ordering and assigns categories.
    """
    from backend.constants import Chain, Unit
    from backend.db.models import Product, Translation, TranslationItem
    from backend.services.products import _product_impute_get_model, _products_impute

    total = 65
    products = [
        Product(
            id=str(i),
            id_external=str(i),
            source=Chain.k_ruoka,
            unit=Unit.pc,
            title=Translation(en=TranslationItem(content=f"Item {i}")),
            description=None,
        )
        for i in range(total)
    ]

    ProductOutputType = _product_impute_get_model()

    # Side-effect to return chunk-specific imputed outputs
    def make_run_sync_side_effect():
        call_index = {"i": 0}

        def _side_effect(prompt_msgs):  # prompt_msgs is ignored for constructing outputs
            start = call_index["i"] * 30
            end = min(start + 30, total)
            call_index["i"] += 1
            chunk_outputs = []
            for j in range(start, end):
                # Provide full translation entries to satisfy model validation
                chunk_outputs.append(
                    ProductOutputType(
                        id=str(j),
                        unit=Unit.pc,
                        title=Translation(
                            en=TranslationItem(content=f"Item {j}"),
                            fi=TranslationItem(content=f"Tuote {j}", translated=True),
                            sv=TranslationItem(content=f"Produkt {j}", translated=True),
                        ),
                        description=None,
                        category_id="dairy-eggs",
                    )
                )
            mock_resp = MagicMock()
            mock_output_container = MagicMock()
            mock_output_container.products = chunk_outputs
            mock_resp.output = mock_output_container
            return mock_resp

        return _side_effect

    with patch("backend.services.products.Agent") as mock_agent_class:
        mock_agent_instance = MagicMock()
        mock_agent_instance.run_sync.side_effect = make_run_sync_side_effect()
        mock_agent_class.return_value = mock_agent_instance

        result = _products_impute(products)

    # Single agent instance
    mock_agent_class.assert_called_once()
    # 65 items => 3 chunks
    assert mock_agent_instance.run_sync.call_count == 3

    # Result is list of original Product objects mutated in-place
    assert len(result) == total
    assert [p.id for p in result] == [str(i) for i in range(total)]
    assert all(p.category_id == "dairy-eggs" for p in result)
