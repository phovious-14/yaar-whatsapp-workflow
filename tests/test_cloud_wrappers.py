from app.cloud.cloud_tasks_service import CloudTasksService
from app.cloud.pubsub_service import PubSubService
from app.cloud.secret_manager import SecretManagerService
from app.cloud.storage_service import CloudStorageService
from app.core.config import settings


def test_pubsub_local_fallback_calls_handler(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "local")
    seen = {}

    result = PubSubService(enabled=False).publish_json(
        "topic",
        {"hello": "world"},
        local_handler=lambda payload: seen.update(payload),
    )

    assert result is None
    assert seen == {"hello": "world"}


def test_cloud_tasks_local_fallback_returns_mock_task(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "local")

    task = CloudTasksService(enabled=False).create_http_task(
        "supplier-followup-queue",
        "http://localhost/tasks/followup",
        {"inquiry_id": "inq-1"},
        delay_minutes=10,
    )

    assert task["mock"] is True
    assert task["queue"] == "supplier-followup-queue"
    assert task["payload"]["inquiry_id"] == "inq-1"


def test_secret_manager_local_fallback_returns_default(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "local")

    value = SecretManagerService().access_secret("ANY_SECRET", default="fallback")

    assert value == "fallback"


def test_storage_local_fallback_persists_for_local_preview(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(settings, "app_env", "local")
    monkeypatch.chdir(tmp_path)

    storage = CloudStorageService(bucket_name="demo")
    uri = storage.upload_bytes("media/file.txt", b"hello", "text/plain")

    assert uri is not None
    assert uri.startswith("file:")
    assert storage.download_bytes(uri) == b"hello"
