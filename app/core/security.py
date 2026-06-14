import hmac
from hashlib import sha256


def verify_meta_signature(body: bytes, signature_header: str | None, app_secret: str | None) -> bool:
    from app.core.config import settings
    if not app_secret or settings.app_env == "local":
        return True
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(app_secret.encode(), body, sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)

