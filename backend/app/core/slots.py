import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from redis import Redis
from redis.exceptions import LockError
from redis.lock import Lock

from app.core.config import settings
from app.core.log import logger

log = logger("slot")
HOLD = 900


@contextmanager
def slot(name: str, limit: int) -> Iterator[None]:
    client = Redis.from_url(settings.redis_url)
    locks = [
        Lock(client, f"{name}:{i}", timeout=HOLD, thread_local=False, blocking=False, raise_on_release_error=False)
        for i in range(limit)
    ]
    while True:
        held = next((lock for lock in locks if lock.acquire(blocking=False)), None)
        if held is not None:
            break
        time.sleep(0.1)
    stop = threading.Event()

    def renew() -> None:
        while not stop.wait(HOLD / 3):
            try:
                held.reacquire()
            except LockError:
                log.error("lost slot %s", held.name)
                return
            except Exception:
                log.exception("slot renew failed %s", held.name)

    thread = threading.Thread(target=renew, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()
        try:
            held.release()
        except LockError:
            log.error("slot already gone %s", held.name)
