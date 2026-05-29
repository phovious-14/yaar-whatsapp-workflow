from redis import Redis
from rq import Queue

from app.core.config import settings


redis_conn = Redis.from_url(settings.redis_url)

# Separate queues keep webhook ingestion fast and make worker scaling easier later.
inbound_queue = Queue("inbound", connection=redis_conn, default_timeout=300)
supplier_queue = Queue("supplier", connection=redis_conn, default_timeout=300)
aggregation_queue = Queue("aggregation", connection=redis_conn, default_timeout=300)
maintenance_queue = Queue("maintenance", connection=redis_conn, default_timeout=600)
