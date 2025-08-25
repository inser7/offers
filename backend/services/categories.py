from functools import cache

from sqlmodel import select

from backend.db import Category
from backend.db.connection import use_session


@cache
def categories_get() -> list[Category]:
    with use_session() as session:
        statement = select(Category)
        categories = session.exec(statement).all()
        session.expunge_all()
        return categories


@cache
def categories_get_by_id() -> dict[str, Category]:
    return {c.id: c for c in categories_get()}


def category_validate_id(value: str) -> str:
    categories_by_id = categories_get_by_id()
    if value not in categories_by_id:
        en = {k: c.title.en for k, c in categories_by_id.items()}
        raise ValueError(f"Unexpected category id: {value} - expected one of {en}")
    return value
