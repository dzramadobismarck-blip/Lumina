#!/bin/sh
# Daily database backup. Run from the project folder on the server, for example from cron:  0 2 * * * /srv/school_system/backup.sh
set -e
mkdir -p backups
docker compose exec -T db pg_dump -U school -Fc school > "backups/school-$(date +%F-%H%M).dump"
find backups -name 'school-*.dump' -mtime +14 -delete       # keep two weeks
echo "Backup written to backups/. Copy it off this server too."
# Restore into an empty database:  docker compose exec -T db pg_restore -U school -d school --clean --if-exists < backups/FILE.dump
