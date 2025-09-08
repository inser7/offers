import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

from backend.constants import Chain
from backend.db.models import Media, MediaItem
from backend.services import media as media_module


def test_media_save_uploads_and_sets_key(monkeypatch, products_partial):
    # Prepare environment and secrets
    monkeypatch.setenv("BUCKET", "test-bucket")
    monkeypatch.setenv("MEDIA_PEPPER", "p" * 64)
    # Ensure MEDIA_SALT for the used chain is long enough
    monkeypatch.setitem(media_module.MEDIA_SALT, Chain.lidl, bytearray(b"s" * 32))

    # Create a minimal product with a single media URL
    # Use a lightweight object instead of the table-backed Product model to avoid
    # SQLModel's table-model init which strips `exclude` fields (like MediaItem.url).
    # Use a real Product fixture (from Chain.lidl) and attach a media URL to it
    product = products_partial[1]
    product.media = Media(items=[MediaItem(url="http://example.com/image.jpg")])

    # Wrap filename generation to measure duration
    original_generate = media_module._generate_filename
    durations: list[float] = []

    def timing_wrapper(url, prod):
        start = time.perf_counter()
        result = original_generate(url, prod)
        dur = time.perf_counter() - start
        durations.append(dur)
        print(f"[test] _generate_filename took {dur * 1000:.2f} ms")
        return result

    monkeypatch.setattr(media_module, "_generate_filename", timing_wrapper)

    # Mock HTTP client to return image bytes
    async def fake_get(url):
        resp = MagicMock()
        resp.content = b"rawimagebytes"
        resp.raise_for_status = lambda: None
        return resp

    async_client_cm = AsyncMock()
    async_client_cm.__aenter__.return_value.get = AsyncMock(side_effect=fake_get)
    async_client_cm.__aexit__.return_value = None

    monkeypatch.setattr(
        media_module, "httpx", MagicMock(AsyncClient=MagicMock(return_value=async_client_cm))
    )

    # Mock pyvips to produce AVIF bytes
    class FakeImage:
        def write_to_buffer(self, fmt, **kwargs):
            return b"avifbytes"

    monkeypatch.setattr(
        media_module.pyvips.Image,
        "new_from_buffer",
        staticmethod(lambda buf, *_args, **_kwargs: FakeImage()),
    )

    # Mock aioboto3 client
    s3_mock = MagicMock()
    s3_mock.put_object = AsyncMock()

    aioboto3_client_cm = AsyncMock()
    aioboto3_client_cm.__aenter__.return_value = s3_mock
    aioboto3_client_cm.__aexit__.return_value = None
    monkeypatch.setattr(
        media_module, "aioboto3", MagicMock(client=MagicMock(return_value=aioboto3_client_cm))
    )

    # Run
    asyncio.run(media_module.media_save(product))

    # Assert upload called and item key set
    s3_mock.put_object.assert_awaited()

    # Verify media item has a key set
    assert product.media.items[0].key is not None
    assert product.media.items[0].key.endswith(".avif")
    assert len(product.media.items[0].key) > 10  # Key should be substantial length

    # Verify the key contains expected path structure
    assert "media/products/" in product.media.items[0].key
    # Product has GTIN so path should contain "gtin" folder structure
    if product.gtin:
        assert "gtin" in product.media.items[0].key
        assert str(product.gtin) in product.media.items[0].key
    else:
        assert product.source.value in product.media.items[0].key  # Chain name should be in path

    # Verify S3 upload was called with correct parameters
    upload_call_args = s3_mock.put_object.call_args
    assert upload_call_args[1]["Bucket"] == "test-bucket"
    assert upload_call_args[1]["Key"] == product.media.items[0].key
    assert upload_call_args[1]["Body"] == b"avifbytes"
    assert upload_call_args[1]["ContentType"] == "image/avif"

    # Print summary of measured durations
    if durations:
        avg = sum(durations) / len(durations)
        avg_ms = avg * 1000
        max_ms = max(durations) * 1000
        print(
            f"[test] _generate_filename summary: count={len(durations)}, "
            f"avg={avg_ms:.2f} ms, max={max_ms:.2f} ms"
        )


def test_media_clean_deletes_unreferenced(monkeypatch, products_partial):
    monkeypatch.setenv("BUCKET", "test-bucket")

    # Product with one keep key
    keep_key = "media/products/lidl/p1/keep.avif"
    # Use a real Product fixture and attach the keep key
    product = products_partial[1]
    product.media = Media(items=[MediaItem(key=keep_key)])

    # Prepare s3 mock to list a keep key and an extra key
    s3_mock = MagicMock()
    s3_mock.list_objects_v2 = AsyncMock(
        return_value={
            "Contents": [{"Key": keep_key}, {"Key": "media/products/lidl/p1/old.avif"}],
            "IsTruncated": False,
        }
    )
    s3_mock.delete_objects = AsyncMock()

    aioboto3_client_cm = AsyncMock()
    aioboto3_client_cm.__aenter__.return_value = s3_mock
    aioboto3_client_cm.__aexit__.return_value = None
    monkeypatch.setattr(
        media_module, "aioboto3", MagicMock(client=MagicMock(return_value=aioboto3_client_cm))
    )

    # Run
    asyncio.run(media_module.media_clean(product))

    # Assert deletion was called
    s3_mock.delete_objects.assert_awaited()

    # Verify the delete call parameters
    called_args = s3_mock.delete_objects.call_args[1]
    assert called_args["Bucket"] == "test-bucket"

    # Ensure the old key is in the payload
    delete_payload = called_args.get("Delete") or called_args.get("Delete")
    # Fallback: inspect positional args if named not present
    if not delete_payload and s3_mock.delete_objects.call_args[0]:
        delete_payload = s3_mock.delete_objects.call_args[0][1]

    # Verify deletion payload structure and content
    assert "Objects" in delete_payload
    objects_to_delete = delete_payload["Objects"]
    assert len(objects_to_delete) == 1  # Should only delete the unreferenced key

    # Check the specific key being deleted
    deleted_key = objects_to_delete[0]["Key"]
    assert deleted_key == "media/products/lidl/p1/old.avif"

    # Verify the keep key was NOT deleted
    assert not any(obj.get("Key") == keep_key for obj in objects_to_delete)
