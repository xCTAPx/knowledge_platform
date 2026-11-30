import logging
import threading
from multiprocessing import get_context

from redis import Redis
from rq import Queue, SimpleWorker

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.embeddings import load_embedder
from app.core.jobs import DROP, INDEX, relay, resume

WORKERS = 2


def serve() -> None:
    logging.basicConfig(level=logging.INFO)
    load_embedder()
    connection = Redis.from_url(settings.redis_url)
    # SimpleWorker keeps the loaded CUDA model in this process. The default RQ worker forks.
    SimpleWorker(
        [Queue(DROP, connection=connection), Queue(INDEX, connection=connection)],
        connection=connection,
    ).work()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    db = SessionLocal()
    try:
        resume(db)
    finally:
        db.close()
    threading.Thread(target=relay, daemon=True).start()
    ctx = get_context("spawn")
    workers = [ctx.Process(target=serve, daemon=True) for _ in range(WORKERS)]
    for worker in workers:
        worker.start()
    try:
        for worker in workers:
            worker.join()
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
        for worker in workers:
            worker.join()


if __name__ == "__main__":
    main()
