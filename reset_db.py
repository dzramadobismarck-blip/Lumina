"""Delete ALL data in the school database so you can start clean.

    python reset_db.py            asks you to type DELETE before doing anything
    python reset_db.py --yes      skips the question (for scripts)

SQLite (the default, school.db): the file is deleted; the app creates fresh empty tables the next time it starts.
PostgreSQL: every table is dropped; then run `alembic upgrade head` to recreate them.
Refuses to touch a production database (ENV=production) unless --allow-production is also given.
Back up first if there is anything you might want back.
"""
import os, sys

url = os.getenv("DATABASE_URL", "sqlite:///school.db").replace("postgres://", "postgresql://", 1)
is_sqlite = url.startswith("sqlite")
path = url.split("sqlite:///", 1)[1] if is_sqlite else ""
yes = "--yes" in sys.argv

if os.getenv("ENV") == "production" and "--allow-production" not in sys.argv:
    sys.exit("ENV=production: refusing to delete a live database. Add --allow-production if you really mean it.")
target = path if is_sqlite else url.split("@")[-1]
if not yes and input(f"This permanently deletes ALL data in {target}. Type DELETE to continue: ").strip() != "DELETE":
    sys.exit("Nothing was deleted.")

if is_sqlite:
    gone = []
    for suffix in ("", "-journal", "-wal", "-shm"):
        p = path + suffix
        if p and os.path.exists(p): os.remove(p); gone.append(p)
    print("Deleted: " + ", ".join(gone) if gone else "No database file found. Nothing to delete.")
else:
    from sqlalchemy import MetaData, create_engine
    eng = create_engine(url); meta = MetaData(); meta.reflect(bind=eng); n = len(meta.tables); meta.drop_all(bind=eng)
    print(f"Dropped {n} tables. Run: alembic upgrade head")
