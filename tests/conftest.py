import contextlib
import importlib
import os
import pkgutil
from collections.abc import Generator
from typing import Any
from unittest.mock import patch

import pytest
from dotenv import dotenv_values
from geojson_pydantic import Point
from sqlalchemy_utils import create_database, database_exists, drop_database
from sqlmodel import Session

import backend
from backend.constants import Brand, Chain, Unit
from backend.db.connection import get_engine
from backend.db.models import Category, Product, Shop, Translation, TranslationItem
from backend.services.products import _product_impute_get_model, _products_merge

os.environ.update(
    {
        **dotenv_values(".env.test"),
        **dotenv_values(".env.test.local"),
    }
)


@pytest.fixture(scope="session")
def db_url() -> Generator[str, Any]:
    """
    Create a test database for the test session.
    """

    url = os.environ["DATABASE_URL"]
    if database_exists(url):
        drop_database(url)

    create_database(url)

    try:
        yield url
    finally:
        if database_exists(url):
            drop_database(url)


@pytest.fixture(scope="session", autouse=True)
def migrations(db_url: str) -> None:
    """
    Apply migrations to the test database.
    """
    import alembic.command
    from alembic.config import Config

    alembic_cfg = Config(toml_file="pyproject.toml", ini_section="tool.alembic")
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    alembic.command.upgrade(alembic_cfg, "head")


@pytest.fixture(scope="session")
def engine(db_url: str):
    """
    Create a test engine for the test session.
    """
    engine = get_engine(db_url)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def seed_categories(engine) -> None:
    """
    Seed the database with categories.
    """
    from backend.db.models import Localization

    categories = [
        Category(
            id="bakery-bread",
            id_external="bakery-bread",
            title=Localization(en="Bakery & Bread", fi="Leipomo & Leivät", sv="Bageri & Bröd"),
        ),
        Category(
            id="beverages",
            id_external="beverages",
            title=Localization(en="Beverages", fi="Juomat", sv="Drycker"),
        ),
        Category(
            id="dairy-eggs",
            id_external="dairy-eggs",
            title=Localization(
                en="Dairy & Eggs", fi="Maitotuotteet & Munat", sv="Mjölkprodukter & Ägg"
            ),
        ),
        Category(
            id="fruits-vegetables",
            id_external="fruits-vegetables",
            title=Localization(
                en="Fruits & Vegetables", fi="Hedelmät & Vihannekset", sv="Frukt & Grönsaker"
            ),
        ),
    ]

    with Session(engine) as session:
        session.add_all(categories)
        session.commit()


@pytest.fixture
def session(engine) -> Generator[Session, Any]:
    """
    Create a new database session for a test.
    This fixture also dynamically patches `get_session` in all relevant modules
    to return this session, reducing boilerplate.
    """
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection)

    @contextlib.contextmanager
    def test_use_session(session_arg=None, *args, **kwargs):
        """A context manager that yields the test session."""
        yield session

    # Dynamically patch `use_session` in all relevant modules
    patches = []
    for module_info in pkgutil.walk_packages(path=backend.__path__, prefix="backend."):
        try:
            module = importlib.import_module(module_info.name)
            if hasattr(module, "use_session"):
                patcher = patch(f"{module_info.name}.use_session", new=test_use_session)
                patches.append(patcher)
                patcher.start()
        except ImportError:
            continue

    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()
        for patcher in patches:
            patcher.stop()


@pytest.fixture
def products_imputed() -> list[Product]:
    """Provides a sample list of imputed products for testing."""
    ProductOutputType = _product_impute_get_model()
    return [
        ProductOutputType(
            id="1",
            unit=Unit.pc,
            title=Translation(
                en=TranslationItem(content="Milk"),
                fi=TranslationItem(content="Maito"),
                sv=TranslationItem(content="Mjölk"),
            ),
            description=Translation(
                en=TranslationItem(content="Fresh milk"),
                fi=TranslationItem(content="Tuore maito"),
                sv=TranslationItem(content="Färsk mjölk"),
            ),
            category_id="dairy-eggs",
        ),
        ProductOutputType(
            id="2",
            unit=Unit.pc,
            title=Translation(
                en=TranslationItem(content="Bread"),
                fi=TranslationItem(content="Leipä"),
                sv=TranslationItem(content="Bröd"),
            ),
            description=None,
            category_id="bakery-bread",
        ),
        ProductOutputType(
            id="3",
            unit=Unit.pc,
            title=Translation(
                en=TranslationItem(content="Coffee"),
                fi=TranslationItem(content="Kahvi"),
                sv=TranslationItem(content="Kaffe"),
            ),
            description=Translation(
                en=TranslationItem(content="Dark roast"),
                fi=TranslationItem(content="Tumma paahto"),
                sv=TranslationItem(content="Mörkrost"),
            ),
            category_id="beverages",
        ),
    ]


@pytest.fixture
def products_partial() -> list[Product]:
    """Provides a sample list of products for testing."""
    return [
        Product(
            id="1",
            id_external="1",
            source=Chain.k_ruoka,
            unit=Unit.l,
            size=1,
            title=Translation(en=TranslationItem(content="Milk")),
            description=Translation(en=TranslationItem(content="Fresh milk")),
            category_id="dairy-eggs",
            gtin="12345678901234",
        ),
        Product(
            id="2",
            id_external="2",
            source=Chain.lidl,
            unit=Unit.kg,
            size=0.25,
            title=Translation(fi=TranslationItem(content="Leipä")),
            description=None,
            gtin="99999999999999",
        ),
        Product(
            id="3",
            id_external="3",
            source=Chain.tokmanni,
            unit=Unit.kg,
            size=0.5,
            title=Translation(en=TranslationItem(content="Coffee")),
            description=Translation(en=TranslationItem(content="Dark roast")),
        ),
    ]


@pytest.fixture
def products(products_partial: list[Product], products_imputed: list[Product]) -> list[Product]:
    """
    Provides a list of fully merged and imputed products.
    """
    return _products_merge(products_partial, products_imputed)


@pytest.fixture
def shops():
    return [
        Shop(
            brand=Brand.k_supermarket,
            id_external="123",
            title="KSM Foo",
            locality="Espoo",
            location=Point(type="Point", coordinates=(1, 2)),
        ),
        Shop(
            brand=Brand.k_supermarket,
            id_external="456",
            title="KSM Bar",
            locality="Espoo",
            location=Point(type="Point", coordinates=(3, 4)),
        ),
    ]
