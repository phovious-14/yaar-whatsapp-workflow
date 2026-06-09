from rq import Worker

from app.core.queue import inbound_queue, outbound_queue, redis_conn


if __name__ == "__main__":
    # The cleaned shell only needs inbound processing and outbound WhatsApp replies.
    worker = Worker([inbound_queue, outbound_queue], connection=redis_conn)
    worker.work(with_scheduler=True)
