"""Password hashing. PBKDF2-HMAC-SHA256 with a per-password random salt; the iteration count is stored inside each hash,
so it can be raised later and old hashes are upgraded the next time their owner logs in."""
import hashlib, hmac, os

ITERATIONS = int(os.getenv("PBKDF2_ITERATIONS", "600000"))     # OWASP guidance for PBKDF2-HMAC-SHA256
LEGACY_ITERATIONS = 200_000                                     # hashes made before the format carried its own count

def _pbkdf2(pw, salt, iters): return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), iters).hex()

def hash_pw(pw, salt=None, iters=None):
    iters = iters or ITERATIONS; salt = salt or os.urandom(16).hex()
    return f"pbkdf2_sha256${iters}${salt}${_pbkdf2(pw, salt, iters)}"

def check_pw(pw, stored):
    p = (stored or "").split("$")
    try:
        if len(p) == 4 and p[0] == "pbkdf2_sha256": iters, salt, digest = int(p[1]), p[2], p[3]
        elif len(p) == 2: iters, salt, digest = LEGACY_ITERATIONS, p[0], p[1]
        else: return False
    except ValueError: return False
    return hmac.compare_digest(_pbkdf2(pw, salt, iters), digest)

def needs_rehash(stored, iters=None):
    return not (stored or "").startswith(f"pbkdf2_sha256${iters or ITERATIONS}$")
