from app.core.config import settings

if settings.app_env in {"staging", "production"}:
    # Managed environments use Pub/Sub and Cloud Tasks, not local Redis/RQ.
    redis_conn = None
    inbound_queue = None
    outbound_queue = None
else:
    from redis import Redis
    from rq import Queue
    redis_conn = Redis.from_url(settings.redis_url)
    # Separate queues keep webhook ingestion fast and outbound WhatsApp sends async.
    inbound_queue = Queue("inbound", connection=redis_conn, default_timeout=300)
    outbound_queue = Queue("outbound", connection=redis_conn, default_timeout=300)
