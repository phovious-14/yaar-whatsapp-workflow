"""Cross-channel policy for the app-first Yaar experience."""

from urllib.parse import urljoin

from app.core.config import settings
from app.schemas.interaction import OutboundInteraction


def mobile_app_url(path: str) -> str:
    """Return one canonical HTTPS link that can open the app or web fallback."""
    base = settings.mobile_app_base_url.rstrip("/") + "/"
    return urljoin(base, path.lstrip("/"))


def app_cta(body: str, path: str, label: str = "Open Yaar") -> OutboundInteraction:
    """Build the only transactional WhatsApp interaction used in app-first mode."""
    return OutboundInteraction(
        body=body,
        cta_url=mobile_app_url(path),
        cta_label=label[:20],
    )


def app_home_path(role: object) -> str:
    value = str(getattr(role, "value", role) or "").lower()
    return "/supplier" if value in {"supplier", "both"} else "/buyer"
