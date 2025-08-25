from geojson_pydantic import Point
from sqlmodel import select

from backend.constants import Brand
from backend.db.models import Shop
from backend.services.shops import shops_save


def test_shops_save_new(session, shops):
    result = shops_save(shops)
    assert len(result) == 2
    assert {s.id_external for s in result} == {"123", "456"}

    db_shops = session.exec(select(Shop)).all()
    assert len(db_shops) == 2
    assert {s.id_external for s in db_shops} == {"123", "456"}
    for shop in db_shops:
        assert isinstance(shop.location, Point)
        assert shop.location.coordinates in [(1, 2), (3, 4)]


def test_shops_save_existing(session):
    existing_shop = Shop(
        brand=Brand.k_supermarket,
        id_external="123",
        title="KSM Foo",
        locality="Espoo",
        location=Point(type="Point", coordinates=(1, 2)),
    )
    session.add(existing_shop)
    session.commit()

    shops = [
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
            location=Point(type="Point", coordinates=(1, 2)),
        ),
    ]
    result = shops_save(shops)
    assert len(result) == 2
    assert {s.id_external for s in result} == {"123", "456"}

    db_shops = session.exec(select(Shop)).all()
    assert len(db_shops) == 2
    assert {s.id_external for s in db_shops} == {"123", "456"}
    for shop in db_shops:
        assert isinstance(shop.location, Point)
        assert shop.location.coordinates == (1, 2)


def test_shops_save_only_existing(session):
    existing_shop1 = Shop(
        brand=Brand.k_supermarket,
        id_external="123",
        title="KSM Foo",
        locality="Espoo",
        location=Point(type="Point", coordinates=(1, 2)),
    )
    existing_shop2 = Shop(
        brand=Brand.k_supermarket,
        id_external="456",
        title="KSM Bar",
        locality="Espoo",
        location=Point(type="Point", coordinates=(1, 2)),
    )
    session.add_all([existing_shop1, existing_shop2])
    session.commit()

    shops = [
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
            location=Point(type="Point", coordinates=(1, 2)),
        ),
    ]
    result = shops_save(shops)
    assert len(result) == 2
    assert {s.id_external for s in result} == {"123", "456"}

    db_shops = session.exec(select(Shop)).all()
    assert len(db_shops) == 2
    for shop in db_shops:
        assert isinstance(shop.location, Point)
        assert shop.location.coordinates == (1, 2)


def test_shops_save_empty_list():
    result = shops_save([])
    assert result == []


def test_shops_save_same_id_external_different_brands(session):
    shops = [
        Shop(
            brand=Brand.k_supermarket,
            id_external="123",
            title="KSM Foo",
            locality="Espoo",
            location=Point(type="Point", coordinates=(1, 2)),
        ),
        Shop(
            brand=Brand.lidl,
            id_external="123",
            title="Lidl Foo",
            locality="Helsinki",
            location=Point(type="Point", coordinates=(3, 4)),
        ),
    ]
    result = shops_save(shops)
    assert len(result) == 2
    assert {s.brand for s in result} == {Brand.k_supermarket, Brand.lidl}
    assert {s.id_external for s in result} == {"123"}

    db_shops = session.exec(select(Shop)).all()
    assert len(db_shops) == 2
    assert {s.brand for s in db_shops} == {Brand.k_supermarket, Brand.lidl}
    assert {s.id_external for s in db_shops} == {"123"}


def test_shops_save_same_id_external_same_brand(session):
    shops = [
        Shop(
            brand=Brand.k_supermarket,
            id_external="123",
            title="KSM Foo",
            locality="Espoo",
            location=Point(type="Point", coordinates=(1, 2)),
        ),
        Shop(
            brand=Brand.k_supermarket,
            id_external="123",
            title="KSM Foo Updated",
            locality="Helsinki",
            location=Point(type="Point", coordinates=(3, 4)),
        ),
    ]
    result = shops_save(shops)
    assert len(result) == 1
    assert result[0].id_external == "123"
    assert result[0].brand == Brand.k_supermarket
    assert result[0].locality == "Helsinki"

    db_shops = session.exec(select(Shop)).all()
    assert len(db_shops) == 1
    assert db_shops[0].id_external == "123"
    assert db_shops[0].brand == Brand.k_supermarket
    assert db_shops[0].locality == "Helsinki"
