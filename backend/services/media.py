import asyncio
import base64
import hashlib
import hmac
import os
from collections.abc import Sequence
from pathlib import PurePosixPath
from urllib.parse import urljoin, urlparse

import aioboto3
import httpx
import pyvips
from argon2.low_level import Type, hash_secret_raw

from ..constants import MEDIA_SALT
from ..db.models import Product

MEDIA_BUCKET = os.environ["MEDIA_BUCKET"]


def _media_prefix(product: Product) -> PurePosixPath:
    """Return the S3 prefix for a product's media folder as a PurePosixPath.

    Note: callers that pass the prefix to S3 APIs should convert to string and
    add a trailing slash (S3 prefixes are string-based).
    """
    # Use PurePosixPath to guarantee forward-slash separated S3 keys across OSes
    root = PurePosixPath("media") / "products"
    if product.gtin:
        subpath = PurePosixPath("gtin") / str(product.gtin)
    else:
        subpath = PurePosixPath(str(product.source)) / str(product.id)
    return root / subpath


def _media_generate_filename_and_transform(
    raw: bytes, url: str, product: Product
) -> tuple[str, bytes]:
    """CPU-bound work: pyvips decode+encode and secure filename derivation.

    Executed in a thread via asyncio.to_thread to avoid blocking loop.
    Returns (filename_without_ext, avif_bytes).
    """
    img = pyvips.Image.new_from_buffer(raw, "", access="sequential")
    item_bytes = img.write_to_buffer(".avif", Q=80)
    filename = _generate_filename(url, product)
    return filename, item_bytes


async def media_save(products: Product | Sequence[Product]) -> None:
    """Fetch product media, convert to AVIF (via libvips/pyvips) and save to S3.

    Behaviour:
    - skip items with `key` already set
    - for items with `url`, fetch the image, convert to AVIF, upload to S3

    Args:
        products: Single product or sequence of products to process
    """
    # Normalize input to always be a sequence
    if isinstance(products, Product):
        products = [products]

    # Filter products that have media
    products_with_media = [p for p in products if p.media]

    if not products_with_media:
        return

    # Hardcode CPU concurrency to 1 (Argon2 + pyvips are heavy; keep simple)
    cpu_semaphore = asyncio.Semaphore(2)

    async with (
        httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client,
        aioboto3.Session().client("s3") as s3,
    ):

        async def _process_product(product: Product) -> None:
            """Process media for a single product with concurrency & CPU offloading."""
            if not product.media:
                return

            tasks: list[asyncio.Task] = []

            async def _pipeline(item):
                if item.key or not item.url:
                    return

                url = str(item.url)
                url_normalized = urljoin(url, urlparse(url).path)
                resp = await client.get(url_normalized)
                resp.raise_for_status()
                raw = resp.content

                # 2. CPU-bound transformation & filename derivation (limited concurrency)
                async with cpu_semaphore:
                    filename, item_bytes = await asyncio.to_thread(
                        _media_generate_filename_and_transform, raw, str(item.url), product
                    )

                prefix_path = _media_prefix(product)
                item_key = str(prefix_path / f"{filename}.avif")

                # 3. Upload (I/O)
                await s3.put_object(
                    Bucket=MEDIA_BUCKET, Key=item_key, Body=item_bytes, ContentType="image/avif"
                )

                # 4. Finalize in-memory object
                item.buffer = None
                item.key = item_key
                item.url = url_normalized

            for item in product.media.items:
                tasks.append(asyncio.create_task(_pipeline(item)))

            if tasks:
                # Gather and surface first exception (return_exceptions=False)
                await asyncio.gather(*tasks)

        # Process all products concurrently
        await asyncio.gather(*(_process_product(product) for product in products_with_media))


def _generate_hash(key: bytes | bytearray, *messages: list[bytes]) -> bytes | bytearray:
    """Generate a hash for the given key and messages using HMAC-SHA256."""
    h = hmac.new(key, digestmod=hashlib.sha256)
    for msg in messages:
        h.update(msg)
    return h.digest()


def _generate_filename(url: str, product: Product) -> str:
    """Generate a deterministic filename for a URL

    Security decisions in this function:
    - Preprocess the public URL with an HMAC-SHA256 keyed by a high-entropy
        pepper to ensure knowledge of multiple (url, key) pairs doesn't leak
        the pepper or make offline dictionary attacks easier.
    - Use Argon2id with strong parameters (higher memory/time) for
        memory-hard derivation.
    - Return a urlsafe base64 string without padding.
    """
    # Get secrets
    chain = product.source
    id_external = product.id_external

    pepper = bytearray.fromhex(os.environ["MEDIA_PEPPER"])
    chain_salt = MEDIA_SALT[chain]

    # Generate: openssl rand -hex 32; Read bytes.fromhex(os.environ["MEDIA_PEPPER_HEX"])
    if len(pepper) < 32:
        raise RuntimeError("MEDIA_PEPPER is missing or too short")
    if len(chain_salt) < 32:
        raise RuntimeError("MEDIA_SALT for chain is missing or too short")

    secret = _generate_hash(pepper, url.encode("utf-8"))
    salt = _generate_hash(chain_salt, id_external.encode("utf-8"))

    time_cost = 4  # iterations
    memory_cost = 262144  # KiB -> 256 MiB
    parallelism = 4
    hash_len = 32  # 256 bits output

    dk = hash_secret_raw(
        secret=secret,
        salt=salt,
        time_cost=time_cost,
        memory_cost=memory_cost,
        parallelism=parallelism,
        hash_len=hash_len,
        type=Type.ID,
    )

    key = base64.urlsafe_b64encode(dk).decode("ascii").rstrip("=").lower()

    return key


async def media_clean(products: Product | Sequence[Product]) -> None:
    """
    Remove all objects in the product's media folder on S3 except those
    referenced by `product.media` (items with a `key`).

    Args:
        products: Single product or sequence of products to process
    """
    # Normalize input to always be a sequence
    if isinstance(products, Product):
        products = [products]

    if not products:
        return

    async def _process_product(product: Product) -> None:
        """Clean media for a single product."""
        prefix_path = _media_prefix(product)

        to_keep = {item.key for item in product.media.items if item.key}

        to_delete: list[str] = []

        async with aioboto3.Session().client("s3") as s3:
            paginator_token: str | None = None
            while True:
                # S3 expects a string prefix; ensure trailing slash is present
                prefix = str(prefix_path) + "/"
                if paginator_token:
                    resp = await s3.list_objects_v2(
                        Bucket=MEDIA_BUCKET, Prefix=prefix, ContinuationToken=paginator_token
                    )
                else:
                    resp = await s3.list_objects_v2(Bucket=MEDIA_BUCKET, Prefix=prefix)

                contents = resp.get("Contents") or []
                for obj in contents:
                    key = obj.get("Key")
                    if not key:
                        continue
                    # If this object is not in the keep set, mark it for deletion
                    if key not in to_keep:
                        to_delete.append(key)

                # Pagination handling
                if resp.get("IsTruncated"):
                    paginator_token = resp.get("NextContinuationToken")
                    if not paginator_token:
                        break
                else:
                    break

            # Batch delete (max 1000 per request) in parallel
            CHUNK = 1000
            delete_tasks = []
            for i in range(0, len(to_delete), CHUNK):
                chunk = to_delete[i : i + CHUNK]
                delete_payload = {"Objects": [{"Key": k} for k in chunk], "Quiet": True}
                delete_tasks.append(
                    asyncio.create_task(
                        s3.delete_objects(Bucket=MEDIA_BUCKET, Delete=delete_payload)
                    )
                )
            if delete_tasks:
                await asyncio.gather(*delete_tasks)

    # Process all products concurrently
    await asyncio.gather(*(_process_product(product) for product in products))
