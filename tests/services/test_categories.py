import pytest

from backend.services.categories import (
    categories_get,
    categories_get_by_id,
    category_validate_id,
)


def test_categories_get(session):
    """
    Tests that categories_get returns a list of all categories.
    """
    # Clear cache before test
    categories_get.cache_clear()
    categories_get_by_id.cache_clear()

    result = categories_get()
    assert isinstance(result, list)
    assert len(result) == 4  # Based on seed_categories fixture
    expected_ids = {"bakery-bread", "beverages", "dairy-eggs", "fruits-vegetables"}
    assert {c.id for c in result} == expected_ids


def test_categories_get_by_id(session):
    """
    Tests that categories_get_by_id returns a dictionary of categories keyed by ID.
    """
    # Clear cache before test
    categories_get.cache_clear()
    categories_get_by_id.cache_clear()

    result = categories_get_by_id()
    assert isinstance(result, dict)
    assert len(result) == 4  # Based on seed_categories fixture
    expected_ids = {"bakery-bread", "beverages", "dairy-eggs", "fruits-vegetables"}
    assert set(result.keys()) == expected_ids
    assert result["bakery-bread"].title.en == "Bakery & Bread"


def test_category_validate_id_success(session):
    """
    Tests that category_validate_id returns the ID when it is valid.
    """
    # Clear cache before test
    categories_get.cache_clear()
    categories_get_by_id.cache_clear()

    valid_id = "bakery-bread"
    result = category_validate_id(valid_id)
    assert result == valid_id


def test_category_validate_id_failure(session):
    """
    Tests that category_validate_id raises a ValueError for an invalid ID.
    """
    # Clear cache before test
    categories_get.cache_clear()
    categories_get_by_id.cache_clear()

    invalid_id = "non-existent-category"
    with pytest.raises(ValueError, match=f"Unexpected category id: {invalid_id}"):
        category_validate_id(invalid_id)
