from rq import Worker

from app.core.queue import aggregation_queue, inbound_queue, maintenance_queue, redis_conn, supplier_queue


if __name__ == "__main__":
    worker = Worker([inbound_queue, supplier_queue, aggregation_queue, maintenance_queue], connection=redis_conn)
    worker.work(with_scheduler=True)

