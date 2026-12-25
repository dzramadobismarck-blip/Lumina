"""Simple pressure test: many users hitting the system at once.
   python loadtest.py --url http://127.0.0.1:8000 --email head@school.com --password "..." --users 50 --seconds 30
Use a copy of the system with test data, never the live one. Reports requests per second, response times and errors."""
import argparse, statistics, threading, time
import httpx

def main():
    a = argparse.ArgumentParser()
    a.add_argument("--url", default="http://127.0.0.1:8000"); a.add_argument("--email", required=True); a.add_argument("--password", required=True)
    a.add_argument("--users", type=int, default=20); a.add_argument("--seconds", type=int, default=20)
    a.add_argument("--paths", default="/home,/students,/documents,/document-folders")
    a = a.parse_args()
    r = httpx.post(a.url + "/login", data={"username": a.email, "password": a.password}, timeout=30); r.raise_for_status()
    h = {"Authorization": "Bearer " + r.json()["access_token"]}; paths = [p for p in a.paths.split(",") if p]
    lat, codes, lock, stop = [], {}, threading.Lock(), time.monotonic() + a.seconds

    def worker(n):
        with httpx.Client(base_url=a.url, headers=h, timeout=30) as c:
            i = n
            while time.monotonic() < stop:
                p = paths[i % len(paths)]; i += 1; t = time.perf_counter()
                try: code = c.get(p).status_code
                except Exception: code = "error"
                dt = time.perf_counter() - t
                with lock: lat.append(dt); codes[code] = codes.get(code, 0) + 1

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(a.users)]
    t0 = time.monotonic(); [t.start() for t in ts]; [t.join() for t in ts]; took = time.monotonic() - t0
    lat.sort(); q = lambda p: lat[min(len(lat) - 1, int(len(lat) * p))] * 1000 if lat else 0
    ok = codes.get(200, 0)
    print(f"{len(lat)} requests in {took:.1f}s = {len(lat) / took:.0f}/s with {a.users} users")
    print(f"response time ms: median {statistics.median(lat) * 1000 if lat else 0:.0f}, p95 {q(.95):.0f}, p99 {q(.99):.0f}, slowest {lat[-1] * 1000 if lat else 0:.0f}")
    print("status codes:", codes, f"| success {ok / max(1, len(lat)) * 100:.1f}%")
    if codes.get(429): print("Some requests were throttled (429): raise RATE_LIMIT_PER_MIN for this test, or test from several addresses.")

if __name__ == "__main__": main()
