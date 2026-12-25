"""Small in-process cache with a time limit, used for expensive read-only results such as forecasts."""
import threading, time
from collections import OrderedDict

class TTLCache:
    def __init__(self, ttl=30.0, maxsize=64, clock=time.monotonic):
        self.ttl, self.maxsize, self.clock = ttl, maxsize, clock
        self._d = OrderedDict(); self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            hit = self._d.get(key)
            if hit is None: return None
            at, value = hit
            if self.clock() - at > self.ttl: self._d.pop(key, None); return None
            self._d.move_to_end(key); return value

    def set(self, key, value):
        if self.ttl <= 0: return
        with self._lock:
            self._d[key] = (self.clock(), value); self._d.move_to_end(key)
            while len(self._d) > self.maxsize: self._d.popitem(last=False)

    def clear(self):
        with self._lock: self._d.clear()
