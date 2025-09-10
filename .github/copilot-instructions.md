## Overview

This project is a Python backend using SQLModel (Pydantic + SQLAlchemy) for data modeling and database interaction with a PostgreSQL database. It utilizes Alembic for database migrations.

## Key Technologies

- **Python**: The core language.
- **Pydantic**: For data validation.
- **Pydantic AI**: For AI-related features.
- **SQLModel**: For ORM and data validation. It's built on top of Pydantic and SQLAlchemy.
- **Alembic**: For database migrations.
- **PostgreSQL**: The database.
- **GeoAlchemy2**: For spatial data support in PostgreSQL.
- **uv**: For dependency management.
- **poethepoet**: For running tasks.
- **pytest**: For testing.

## Project Structure

- `backend/db/models.py`: Contains all SQLModel data models. This is the schema for the database.
- `migrations/`: Contains Alembic migration scripts.
- `tests/`: Contains pytest tests.
- `pyproject.toml`: Defines project dependencies and scripts.

## Development Guidelines

- This project uses modern versions of its frameworks (e.g., Pydantic > 2.0). When writing code, prioritize using the latest features and APIs available. Do not write code for backward compatibility with older versions.
- Prefer naming functions, methods and variables with the pattern `<entity>_<action>`, e.g., `products_save()`, `products_imputed`, etc.
- Keep comments minimal: only add short, essential comments when intent isn't obvious; avoid redundant commentary.

## Developer Workflows

### Setup

1.  Install dependencies:
    ```bash
    uv sync
    ```

### Database Migrations

-   To create a new migration script:
    ```bash
    uv run poe makemigration "Your migration message"
    ```
-   To apply migrations to the database:
    ```bash
    uv run poe migrate
    ```
- To downgrade migration to the database:
    ```bash
    uv run poe downgrade
    ```
- To format the project:
    ```bash
    uv run poe format
    ```

### Tests

-   When asked to run tests, or when creating or modifying tests, you must use the available agent tools to run the test suite.
-   If asked to fix a failing test and no recent test results are available, run the tests first to understand the failure.
