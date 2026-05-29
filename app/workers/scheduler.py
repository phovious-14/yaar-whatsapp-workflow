import time

from app.core.queue import maintenance_queue


if __name__ == "__main__":
    while True:
        maintenance_queue.enqueue("app.workers.tasks.expire_old_quotes")
        time.sleep(300)

