import json
from pathlib import Path

from sqlalchemy.dialects.postgresql import insert
from sqlmodel import func

from backend.db.connection import use_session
from backend.db.models import Category

if __name__ == "__main__":
    # https://www.k-ruoka.fi/kauppa/tuotteet/suosittelemme, select Ruoholahti Citymarket,
    # see response https://www.k-ruoka.fi/kr-api/product-categories/N137?ignoreAvailability=true

    with open(Path(__file__).parent / "categories.json") as file:
        data = json.load(file)

    exclude = set(("suosittelemme",))

    categories: list[Category] = []

    for category in data:
        if category["kind"] == "product" and category["slug"] not in exclude:
            categories.append(
                Category(
                    id_external=category["slug"],
                    title={
                        "en": category["name"]["english"].capitalize(),
                        "fi": category["name"]["finnish"].capitalize(),
                        "sv": category["name"]["swedish"].capitalize(),
                    },
                )
            )

    with use_session() as session:
        stmt = insert(Category).values([c.model_dump(exclude_unset=True) for c in categories])

        stmt = stmt.on_conflict_do_update(
            index_elements=(Category.id_external,),
            set_={
                "title": stmt.excluded.title,
                "updated_at": func.now(),
            },
        )

        session.exec(stmt)
        session.commit()
