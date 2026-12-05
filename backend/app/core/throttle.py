from math import ceil
from threading import Lock
from time import time_ns

from fastapi import HTTPException, Request
from pyrate_limiter import (
    BucketFactory,
    Duration,
    Rate,
    RateItem,
    RedisBucket,
    RedisStateStore,
    SlidingWindowLog,
    StateBucket,
    TokenBucket,
)
from redis import Redis

from app.core.config import settings
from app.core.log import logger

log = logger("auth")
chat_log = logger("chat")
library_log = logger("library")
LIMIT = 5
WINDOW = Duration.MINUTE * 10
CHAT_PER_MINUTE = 10
LIBRARY_PER_MINUTE = 30

_buckets: dict[str, RedisBucket] = {}
_chat_buckets: dict[str, StateBucket] = {}
_library_buckets: dict[str, StateBucket] = {}
_lock = Lock()
_chat_lock = Lock()
_library_lock = Lock()
_redis = Redis.from_url(settings.redis_url)
_rates = [Rate(LIMIT, WINDOW)]
_chat_rates = [Rate(CHAT_PER_MINUTE, Duration.MINUTE)]
_library_rates = [Rate(LIBRARY_PER_MINUTE, Duration.MINUTE)]
_token_bucket = TokenBucket()


class _AuthBuckets(BucketFactory):
    def wrap_item(self, name: str, weight: int = 1) -> RateItem:
        return RateItem(name, time_ns() // 1_000_000, weight=weight)

    def get(self, item: RateItem) -> RedisBucket:
        with _lock:
            return _bucket(item.name)

    def spend(self, name: str) -> int | None:
        with _lock:
            bucket = _bucket(name)
            decision = bucket.put_decision(RateItem(name, int(bucket.now()), weight=1))
        if decision.allowed:
            return None
        return max(1, ceil((decision.retry_after_ms or 0) / 1000))


def _bucket(name: str) -> RedisBucket:
    found = _buckets.get(name)
    if found is None:
        found = RedisBucket.init(_rates, _redis, f"auth:{name}", algorithm=SlidingWindowLog())
        _limits.schedule_leak(found)
        _buckets[name] = found
    return found


_limits = _AuthBuckets()


def _deny(seconds: int) -> None:
    raise HTTPException(429, "Too many requests. Try again later.", headers={"Retry-After": str(max(seconds, 1))})


def _spend(cache: dict[str, StateBucket], lock: Lock, key: str, rates: list[Rate]) -> int | None:
    with lock:
        bucket = cache.get(key)
        if bucket is None:
            bucket = StateBucket(rates, algorithm=_token_bucket, store=RedisStateStore(_redis, key))
            cache[key] = bucket
        decision = bucket.put_decision(RateItem(key, int(bucket.now()), weight=1))
    if decision.allowed:
        return None
    return max(1, ceil((decision.retry_after_ms or 0) / 1000))


def guard_chat(request: Request) -> None:
    if request.client is None or not request.client.host:
        raise HTTPException(400, "Missing client address")
    ip = request.client.host
    wait = _spend(_chat_buckets, _chat_lock, f"chat:ip:{ip}", _chat_rates)
    if wait:
        chat_log.info("chat limited ip=%s", ip)
        _deny(wait)


def guard_library(user_id: int) -> None:
    wait = _spend(_library_buckets, _library_lock, f"library:user:{user_id}", _library_rates)
    if wait:
        library_log.info("library limited user=%s", user_id)
        _deny(wait)


def guard_auth(request: Request, email: str) -> None:
    if request.client is None or not request.client.host:
        raise HTTPException(400, "Missing client address")
    names = [f"ip:{request.client.host}"]
    email = email.strip().lower()
    if email:
        names.append(f"email:{email}")
    retry = 0
    for name in names:
        wait = _limits.spend(name)
        if wait:
            retry = max(retry, wait)
    if retry:
        log.info("auth limited ip=%s email=%s retry=%s", request.client.host, email, retry)
        _deny(retry)
