
import time
from collections import defaultdict, deque

class Limiter:
    """In-memory sliding window. Use Redis instead if you run more than one server process."""
    def __init__(self, max_attempts=5, window=900, clock=time.monotonic):
        self.max, self.window, self.clock = max_attempts, window, clock
        self.hits = defaultdict(deque)

    def _trim(self, key):
        q, now = self.hits[key], self.clock()
        while q and now - q[0] > self.window: q.popleft()
        return q

    def blocked(self, key):
        return len(self._trim(key)) >= self.max

    def retry_after(self, key):
        q = self._trim(key)
        return max(1, int(self.window - (self.clock() - q[0]))) if q else 0

    def fail(self, key):
        self._trim(key).append(self.clock())

    def reset(self, key):
        self.hits.pop(key, None)


class RedisLimiter:
    """Same interface as Limiter but shared between server processes through Redis (fixed window).
    If Redis cannot be reached, it falls back to an in-memory limiter for that process so logins keep working."""
    def __init__(self, client, name, max_attempts=5, window=900, fallback=None):
        self.r, self.name, self.max, self.window = client, name, max_attempts, window
        self.fallback = fallback or Limiter(max_attempts, window)

    def _k(self, key): return f"rl:{self.name}:{key}"

    def _try(self, fn, fb):
        try: return fn()
        except Exception: return fb()

    def blocked(self, key):
        return self._try(lambda: int(self.r.get(self._k(key)) or 0) >= self.max, lambda: self.fallback.blocked(key))

    def retry_after(self, key):
        def f():
            t = self.r.ttl(self._k(key)); return max(1, int(t)) if t and t > 0 else 0
        return self._try(f, lambda: self.fallback.retry_after(key))

    def fail(self, key):
        def f():
            k = self._k(key); n = self.r.incr(k)
            if n == 1: self.r.expire(k, self.window)
        return self._try(f, lambda: self.fallback.fail(key))

    def reset(self, key):
        return self._try(lambda: self.r.delete(self._k(key)), lambda: self.fallback.reset(key))

def make_limiter(name, max_attempts, window):
    """Redis-backed when REDIS_URL is set (needed once more than one server process runs), otherwise in memory."""
    import os
    url = os.getenv("REDIS_URL")
    if url:
        try:
            import redis
            return RedisLimiter(redis.Redis.from_url(url, socket_timeout=1, socket_connect_timeout=1), name, max_attempts, window)
        except ImportError: pass
    return Limiter(max_attempts, window)
