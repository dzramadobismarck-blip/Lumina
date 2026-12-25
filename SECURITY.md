# Security and scaling notes (Lumina, developed by MarKon Digital)

## Built in
- **Passwords:** PBKDF2-HMAC-SHA256, 600,000 rounds, random salt per password. Older hashes are upgraded at the owner's next login. An unknown email takes as long to reject as a wrong password.
- **Sessions:** tokens last 8 hours and carry a version. Changing or resetting a password ends every session of that user. Password-reset tokens are never accepted as logins. Deactivated users are refused at once.
- **Login protection:** 5 failed attempts per account and per address, then a lock. Optional per-address and per-user request limits (RATE_LIMIT_PER_MIN, RATE_LIMIT_USER_PER_MIN, on in docker-compose). With REDIS_URL the limits are shared by all server processes.
- **Request protection:** size limits (1 MB normally, 5 MB for offline sync, 11 MB for uploads, 12 MB at the proxy); at most 1,000 offline operations per sync; uploaded files are checked by content.
- **Browser protection:** Content-Security-Policy, X-Frame-Options, nosniff, no-referrer, HSTS (production), no caching of private data.
- **Audit trail:** every save, change, delete and refused request is recorded (who, what, when, from where, not the data) and shown to the headteacher under Activity log. Kept 365 days (AUDIT_RETENTION_DAYS).
- **Hidden in production:** the /docs and /openapi.json pages (set ENABLE_DOCS=1 to show them).
- **Separation between schools:** every query is scoped to the user's school, class or children, and covered by tests.

## Built for load
- PostgreSQL with a connection pool; SQLite (development only) uses WAL mode.
- Indexes on the columns used to find a school's learners, marks, attendance and documents.
- Document files are not loaded when documents are listed.
- Forecasts used by Home, My class and the parent view are cached for 30 seconds and refreshed after any save.
- Several server workers (WEB_CONCURRENCY), gzip/zstd compression, health checks (/health, /ready) and automatic restart.
- Offline capture means teachers do not depend on the network at the moment of marking.
- `loadtest.py` measures requests per second and response times against a test copy.

## What the operator must do
1. Use a long random SECRET_KEY and DB_PASSWORD, and keep `.env` out of version control and backups that others can read.
2. Run only behind HTTPS (the supplied Caddy does this) and allow only ports 80 and 443 on the server.
3. Run `backup.sh` daily, copy backups off the server, and test a restore.
4. Keep the server, Docker images and packages updated; run `pip install pip-audit` then `pip-audit -r requirements.txt` monthly.
5. Run `python loadtest.py` against a test copy before opening to many schools, and watch CPU, memory and database connections.

## Known limits (be honest with schools)
- No two-step login (MFA) yet; recommended for headteachers and officers next.
- The page uses inline scripts and loads Chart.js from a public CDN, so the Content-Security-Policy allows both. Hosting Chart.js yourself and adding script hashes would tighten this.
- Data saved on a teacher's device for offline use is not encrypted.
- Uploaded documents are checked by type and size but not scanned for malware, and are stored in the database (about 300 MB per school); move them to object storage (for example S3) when schools hold many files.
- Request limits per address can catch a whole school sharing one internet connection; raise RATE_LIMIT_PER_MIN if that happens.
- The audit trail does not record who merely viewed data.
- No independent penetration test or load test has been done. Do both before a national roll-out.
