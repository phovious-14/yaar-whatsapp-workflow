from app.workers.tasks import _extract_request_code


def test_extract_request_code_with_hash() -> None:
    assert _extract_request_code("#YQ-ABC123 5.80 per pc ready today") == "YQ-ABC123"


def test_extract_request_code_without_hash_and_lowercase() -> None:
    assert _extract_request_code("yq-ab12cd rs 10") == "YQ-AB12CD"


def test_extract_request_code_missing() -> None:
    assert _extract_request_code("5.80 per pc ready today") is None
