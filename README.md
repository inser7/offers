# Offers Backend

## Setup

### Pre-requirements

#### PostgreSQL

```
docker run \
  --name supabase-17 \
  --detach \
  --publish 127.0.0.1:5432:5432 \
  --env POSTGRES_PASSWORD=<PASSWORD> \
  --volume $HOME/Workspace/volumes/supabase-17:/var/lib/postgresql/data \
  supabase/postgres:17.4.1.067
```

Create database, e.g.:

```
CREATE DATABASE offers;
```

For newly-created database add required extensions:

```
CREATE EXTENSION postgis;
```

#### Minio

```
docker run \
  --name minio \
  --publish 127.0.0.1:9000:9000 \
	--publish 127.0.0.1:9001:9001 \
	--volume $HOME/Workspace/volumes/minio:/data \
  quay.io/minio/minio server /data --console-address ":9001"
```

#### Dependencies and variables

Install `uv` if not installed:

```
brew install uv
```

Install project dependencies:
```
uv sync
```

Copy `.env.example` to `.env` and update variables

### Project

Sync database:
```
uv run poe migrate
```

Run job:
```
uv run poe job <JOB>
```

Run tests:
```
uv run poe test
```
