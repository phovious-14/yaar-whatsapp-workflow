import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.services.whatsapp_client import WhatsAppClient


async def provision() -> dict:
    languages = [
        language.strip()
        for language in settings.mobile_otp_template_language.split(",")
        if language.strip()
    ]
    return await WhatsAppClient().upsert_copy_code_authentication_template(
        settings.mobile_otp_template_name,
        languages,
        settings.mobile_otp_expiration_minutes,
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Create or update Yaar's Meta AUTHENTICATION copy-code template."
    )
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Confirm that this command may update templates in the configured WhatsApp account.",
    )
    args = parser.parse_args()
    if not args.confirm:
        parser.error("Pass --confirm to update the configured WhatsApp Business Account")
    print(json.dumps(asyncio.run(provision()), indent=2))


if __name__ == "__main__":
    main()
