from redis import Redis
from rq import Queue

from app.core.config import settings


redis_conn = Redis.from_url(settings.redis_url)

# Separate queues keep webhook ingestion fast and outbound WhatsApp sends async.
inbound_queue = Queue("inbound", connection=redis_conn, default_timeout=300)
outbound_queue = Queue("outbound", connection=redis_conn, default_timeout=300)
