import os
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache

from sqlalchemy import URL, Engine
from sqlmodel import Session, create_engine


@cache
def get_engine(db_url: str | URL | None = None) -> Engine:
    return create_engine(
        db_url or os.environ["DATABASE_URL"],
        echo=True,  # , json_serializer=json_serializer
    )


@contextmanager
def get_session() -> Iterator[Session]:
    with Session(get_engine()) as session:
        yield session


@contextmanager
def use_session(session: Session | None = None) -> Iterator[Session]:
    """Context manager that yields the provided session or a new one from get_session().

    Use this in functions that optionally accept a Session so calling code can do:
        with use_session(session) as s:
            s.exec(...)

    This helper does not commit or close a provided session.
    """
    if session is None:
        with get_session() as _session:
            yield _session
    else:
        yield session
