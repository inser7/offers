from sqlmodel import Session, or_, select

from backend.db.connection import use_session
from backend.db.models import Shop


def shop_get_key(shop: Shop):
    return (shop.brand, shop.id_external)


def shops_save(
    shops: list[Shop], session: Session | None = None, detect_only: bool = False
) -> list[Shop]:
    """Save shops, optionally using the provided Session.

    If `session` is None the function creates its own sessions
    and commits. If a `session` is provided, it will use that session and will
    not commit (it will flush when new objects are added).
    """
    if not shops:
        return []

    shops_by_key = {shop_get_key(s): s for s in shops}

    with use_session(session) as db:
        db_shops = db.exec(
            select(Shop).where(
                or_(
                    *(
                        (Shop.brand == sh.brand) & (Shop.id_external == sh.id_external)
                        for sh in shops_by_key.values()
                    )
                )
            )
        ).all()

        if detect_only:
            return db_shops

        db_shop_keys = {shop_get_key(sh) for sh in db_shops}
        shops_to_save = [shop for key, shop in shops_by_key.items() if key not in db_shop_keys]

        if shops_to_save:
            db.add_all(shops_to_save)
            if session is None:
                db.commit()
            else:
                db.flush()

        return db_shops + shops_to_save
