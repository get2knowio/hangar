#!/usr/bin/env bash
# Restore a Hangar backup into a Docker volume (spec 007, docs/operations/backup-restore.md).
#
# Usage: scripts/ops/restore.sh --backup FILE --volume VOLUME --image IMAGE [--replace]
#
# Verifies the backup (integrity + manifest checksum), then writes it to /data/hangar.db in
# VOLUME using IMAGE's own Python and user, so file ownership matches what Hangar expects.
# Refuses when a running container uses VOLUME (stop Hangar first: no writes may race a
# restore) and when the volume already holds a database, unless --replace, which moves the
# current database and its -wal/-shm aside as *.replaced-<UTC> inside the volume.
# Start Hangar afterwards with the SAME HANGAR_SECRET_KEY the backup was taken under.
set -euo pipefail

BACKUP=""
VOLUME=""
IMAGE=""
REPLACE=()
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

while [ $# -gt 0 ]; do
  case "$1" in
    --backup) BACKUP="$2"; shift 2 ;;
    --volume) VOLUME="$2"; shift 2 ;;
    --image) IMAGE="$2"; shift 2 ;;
    --replace) REPLACE=(--replace); shift ;;
    -h|--help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[ -n "$BACKUP" ] && [ -n "$VOLUME" ] && [ -n "$IMAGE" ] \
  || { echo "--backup, --volume and --image are required" >&2; exit 2; }
[ -f "$BACKUP" ] || { echo "no backup file at $BACKUP" >&2; exit 1; }

python3 "$HERE/hangar_backup.py" verify --backup "$BACKUP" >&2

users="$(docker ps -q --filter "volume=$VOLUME")"
if [ -n "$users" ]; then
  echo "volume $VOLUME is in use by running container(s): $users — stop Hangar before restoring" >&2
  exit 1
fi

BACKUP_ABS="$(cd "$(dirname "$BACKUP")" && pwd)/$(basename "$BACKUP")"
MOUNTS=(-v "$BACKUP_ABS:/restore/hangar.db:ro")
[ -f "$BACKUP_ABS.json" ] && MOUNTS+=(-v "$BACKUP_ABS.json:/restore/hangar.db.json:ro")

docker volume inspect "$VOLUME" >/dev/null 2>&1 || docker volume create "$VOLUME" >/dev/null
docker run --rm -i "${MOUNTS[@]}" -v "$VOLUME:/data" --entrypoint python "$IMAGE" \
  - restore --backup /restore/hangar.db --db /data/hangar.db "${REPLACE[@]+"${REPLACE[@]}"}" \
  <"$HERE/hangar_backup.py"
