#!/usr/bin/env bash
# Back up a RUNNING Hangar container's SQLite database (spec 007, docs/operations/backup-restore.md).
#
# Usage: scripts/ops/backup.sh --container NAME [--out-dir DIR] [--db /data/hangar.db]
#
# Uses SQLite's online backup API through the container's own Python (no sqlite3 binary needed;
# works on every released image), so the copy is consistent while Hangar keeps running. The
# backup and its manifest are written under /data/backups/ inside the volume, then copied to
# --out-dir (default ./hangar-backups). Prints the host path of the backup on stdout.
# The encryption key is NOT part of the backup: keep HANGAR_SECRET_KEY separately.
set -euo pipefail

CONTAINER=""
OUT_DIR="./hangar-backups"
DB="/data/hangar.db"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

while [ $# -gt 0 ]; do
  case "$1" in
    --container) CONTAINER="$2"; shift 2 ;;
    --out-dir) OUT_DIR="$2"; shift 2 ;;
    --db) DB="$2"; shift 2 ;;
    -h|--help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[ -n "$CONTAINER" ] || { echo "--container is required" >&2; exit 2; }
[ "$(docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null)" = "true" ] \
  || { echo "container $CONTAINER is not running (for a stopped instance, copy the volume's hangar.db instead)" >&2; exit 1; }

NAME="hangar-$(date -u +%Y%m%dT%H%M%SZ).db"
INNER="$(dirname "$DB")/backups/$NAME"
docker exec -i "$CONTAINER" python - create --db "$DB" --out "$INNER" \
  <"$HERE/hangar_backup.py" >&2
mkdir -p "$OUT_DIR"
docker cp "$CONTAINER:$INNER" "$OUT_DIR/$NAME" >/dev/null
docker cp "$CONTAINER:$INNER.json" "$OUT_DIR/$NAME.json" >/dev/null
python3 "$HERE/hangar_backup.py" verify --backup "$OUT_DIR/$NAME" >&2
echo "$OUT_DIR/$NAME"
