from unittest.mock import MagicMock

import pytest

from app.api.routes.pubsub_handlers import _log_inbound_message as log_pubsub_inbound
from app.workers.tasks import _log_inbound_message as log_worker_inbound


@pytest.mark.asyncio
@pytest.mark.parametrize("logger", [log_pubsub_inbound, log_worker_inbound])
async def test_successful_inbound_audit_is_marked_processed(logger) -> None:
    session = MagicMock()
    await logger(
        session,
        {
            "provider_message_id": "wamid.test",
            "from_phone": "919876543210",
            "routing_environment": "staging",
            "message_type": "text",
            "body_text": "hi",
            "raw": {},
        },
    )

    message_log = session.add.call_args.args[0]
    assert message_log.processed is True
    assert message_log.source_environment == "staging"
