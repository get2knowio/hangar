#!/usr/bin/env bash
# Packaged smoke test for the Hangar image (spec 005, FR-008).
#
# Proves, on NATIVE hardware of one claimed platform and with no registry credentials:
#   1. native host        the host architecture is the platform under test (no emulation)
#   2. anonymous pull     the image pulls by reference with an empty Docker config
#   3. platform           the pulled image's os/arch equals the platform under test
#   4. upgrade (optional) a previous release initialises the data volume first
#   5. start + migrate    the container starts on the volume; the database is at the packaged
#                         Alembic heads
#   6. health             the HEALTHCHECK reports healthy and /health returns {"status":"ok"}
#   7. version            /openapi.json reports the expected version (PEP 440 form)
#   8. UI                 the production SPA loads in a real browser (Playwright, packaged mode)
#   9. data write         a policy change is written through the API
#  10. restart            after `docker restart`: healthy, migrations, version, UI, and the
#                         policy change are all still there
#
# Usage:
#   scripts/release/smoke_image.sh --image REF --platform linux/amd64|linux/arm64 \
#       [--expect-version 0.3.12] [--previous REF] [--no-pull] [--skip-ui] \
#       [--port 18080] [--report-dir DIR]
#
# REF is an image reference, normally `ghcr.io/get2knowio/hangar@sha256:...`. --no-pull is for
# an image built locally (CI on pull requests); it skips the anonymous-pull step only.
# --skip-ui exists for hosts without a browser; the release workflow never passes it.
# The container runs in the documented `disabled` access mode, published on 127.0.0.1 only.
# Requires: docker, curl, python3, and (unless --skip-ui) node with the frontend's
# devDependencies installed and `npx playwright install chromium` done.
set -euo pipefail

IMAGE=""
PLATFORM=""
EXPECT_VERSION=""
PREVIOUS=""
PULL=1
SKIP_UI=0
PORT=18080
REPORT_DIR="smoke-report"
HEALTH_TIMEOUT=150

usage() { sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --image) IMAGE="$2"; shift 2 ;;
    --platform) PLATFORM="$2"; shift 2 ;;
    --expect-version) EXPECT_VERSION="$2"; shift 2 ;;
    --previous) PREVIOUS="$2"; shift 2 ;;
    --no-pull) PULL=0; shift ;;
    --skip-ui) SKIP_UI=1; shift ;;
    --port) PORT="$2"; shift 2 ;;
    --report-dir) REPORT_DIR="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done
[ -n "$IMAGE" ] || { echo "--image is required" >&2; exit 2; }
case "$PLATFORM" in
  linux/amd64|linux/arm64) ;;
  *) echo "--platform must be linux/amd64 or linux/arm64" >&2; exit 2 ;;
esac

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
mkdir -p "$REPORT_DIR"
REPORT_DIR="$(cd "$REPORT_DIR" && pwd)"
RUN_ID="$$-$(date +%s)"
NAME="hangar-smoke-$RUN_ID"
PREV_NAME="hangar-smoke-prev-$RUN_ID"
VOLUME="hangar-smoke-$RUN_ID"
ANON_CONFIG="$(mktemp -d)"
BASE_URL="http://127.0.0.1:$PORT"
STEP="setup"
PASSED=()
RESULT="fail"

log() { printf '%s\n' "$*" >&2; }
pass() { PASSED+=("$1"); printf 'SMOKE PASS %s\n' "$1"; }
fail() { printf 'SMOKE FAIL %s: %s\n' "$STEP" "$*" >&2; exit 1; }

write_result() {
  python3 - "$REPORT_DIR/smoke-result.json" "$RESULT" "$IMAGE" "$PLATFORM" "$PREVIOUS" \
    "$EXPECT_VERSION" "$STEP" "${PASSED[@]+"${PASSED[@]}"}" <<'PY'
import datetime, json, sys
path, result, image, platform, previous, version, step, *passed = sys.argv[1:]
json.dump(
    {
        "result": result,
        "image": image,
        "platform": platform,
        "previous": previous or None,
        "expected_version": version or None,
        "failed_step": None if result == "pass" else step,
        "passed": passed,
        "finished_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
    },
    open(path, "w"),
    indent=2,
)
PY
}

cleanup() {
  local code=$?
  docker logs "$NAME" >"$REPORT_DIR/container.log" 2>&1 || true
  if docker inspect "$PREV_NAME" >/dev/null 2>&1; then
    docker logs "$PREV_NAME" >"$REPORT_DIR/previous-container.log" 2>&1 || true
  fi
  docker rm -f "$NAME" "$PREV_NAME" >/dev/null 2>&1 || true
  docker volume rm -f "$VOLUME" >/dev/null 2>&1 || true
  rm -rf "$ANON_CONFIG"
  write_result || true
  exit "$code"
}
trap cleanup EXIT

host_platform() {
  case "$(uname -m)" in
    x86_64|amd64) echo "linux/amd64" ;;
    aarch64|arm64) echo "linux/arm64" ;;
    *) echo "linux/$(uname -m)" ;;
  esac
}

anon_pull() {
  # An empty DOCKER_CONFIG means no stored credential can be used: this is an anonymous pull.
  DOCKER_CONFIG="$ANON_CONFIG" docker pull --platform "$PLATFORM" "$1"
}

run_container() {
  local name="$1" ref="$2"
  # The image binds 0.0.0.0 inside its own namespace, which the spec 003 startup gate
  # refuses in disabled mode without the explicit opt-in. The publish stays loopback-only,
  # as in the Compose files. Older images ignore the variable.
  docker run -d --name "$name" \
    --platform "$PLATFORM" \
    -p "127.0.0.1:$PORT:8000" \
    -v "$VOLUME:/data" \
    -e HANGAR_ACCESS_MODE=disabled \
    -e HANGAR_FORWARD_AUTH=disabled \
    -e HANGAR_ALLOW_PUBLIC_BIND=true \
    "$ref" >/dev/null
}

wait_healthy() {
  local name="$1" deadline=$((SECONDS + HEALTH_TIMEOUT)) status running
  while [ "$SECONDS" -lt "$deadline" ]; do
    running="$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null || echo false)"
    [ "$running" = "true" ] || fail "container $name is not running (see container logs)"
    status="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$name")"
    if [ "$status" = "healthy" ] && curl -fsS "$BASE_URL/health" | grep -q '"ok"'; then
      return 0
    fi
    sleep 3
  done
  fail "container $name did not become healthy within ${HEALTH_TIMEOUT}s"
}

check_migrations() {
  docker exec -i "$NAME" python - <<'PY' || fail "database is not at the packaged migration heads"
import os
import sqlite3
from importlib.resources import files

from alembic.config import Config
from alembic.script import ScriptDirectory

cfg = Config()
cfg.set_main_option("script_location", str(files("hangar") / "migrations"))
heads = set(ScriptDirectory.from_config(cfg).get_heads())
url = os.environ["HANGAR_DATABASE_URL"]
path = url.split(":///", 1)[1]
current = {row[0] for row in sqlite3.connect(path).execute("select version_num from alembic_version")}
print(f"alembic current={sorted(current)} heads={sorted(heads)}")
raise SystemExit(0 if current and current == heads else 1)
PY
}

check_version() {
  [ -n "$EXPECT_VERSION" ] || return 0
  local want got
  want="$(python3 "$REPO_ROOT/scripts/release/promotion.py" normalize --version "$EXPECT_VERSION")"
  got="$(curl -fsS "$BASE_URL/openapi.json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["info"]["version"])')"
  [ "$got" = "$want" ] || fail "the image reports version $got, expected $want"
}

check_ui() {
  [ "$SKIP_UI" = "0" ] || { log "UI check skipped (--skip-ui)"; return 0; }
  local label="$1"
  (
    cd "$REPO_ROOT/frontend"
    HANGAR_SMOKE_BASE_URL="$BASE_URL" \
    HANGAR_SMOKE_EXPECT_VERSION="$EXPECT_VERSION" \
    PLAYWRIGHT_HTML_OUTPUT_DIR="$REPORT_DIR/playwright-$label" \
      npx playwright test --config playwright.config.ts --reporter=line,html
  ) || fail "the packaged UI did not load ($label)"
}

POLICY_CHECK_ID=""
write_policy() {
  POLICY_CHECK_ID="$(curl -fsS "$BASE_URL/api/v1/catalog" | python3 -c '
import json, sys
doc = json.load(sys.stdin)
items = [c for g in doc.get("groups", []) for c in g.get("checks", []) if c.get("id")]
if not items:
    raise SystemExit("catalog is empty")
print(items[0]["id"])')" || fail "could not read the check catalog"
  curl -fsS -X PATCH "$BASE_URL/api/v1/policy" -H 'Content-Type: application/json' \
    -d "{\"check_id\": \"$POLICY_CHECK_ID\", \"enabled\": false}" >/dev/null \
    || fail "policy write was refused"
  check_policy
}

check_policy() {
  curl -fsS "$BASE_URL/api/v1/policy" | python3 -c '
import json, sys
want = sys.argv[1]
doc = json.load(sys.stdin)
entries = [e for e in doc.get("entries", []) if e.get("check_id") == want]
raise SystemExit(0 if entries and entries[0].get("enabled") is False else 1)' "$POLICY_CHECK_ID" \
    || fail "policy change for $POLICY_CHECK_ID is not persisted"
}

STEP="native host"
[ "$(host_platform)" = "$PLATFORM" ] \
  || fail "host is $(host_platform); the smoke must run on native $PLATFORM hardware"
pass "native-host"

if [ "$PULL" = "1" ]; then
  STEP="anonymous pull"
  anon_pull "$IMAGE" || fail "anonymous pull of $IMAGE failed"
  pass "anonymous-pull"
fi

STEP="platform"
got_platform="$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$IMAGE")"
[ "$got_platform" = "$PLATFORM" ] || fail "image platform is $got_platform, expected $PLATFORM"
docker image inspect --format '{{json .RepoDigests}} {{.Id}}' "$IMAGE" >"$REPORT_DIR/image.txt"
pass "platform"

docker volume create "$VOLUME" >/dev/null

if [ -n "$PREVIOUS" ]; then
  STEP="upgrade: previous release"
  anon_pull "$PREVIOUS" || fail "anonymous pull of the previous release $PREVIOUS failed"
  run_container "$PREV_NAME" "$PREVIOUS"
  wait_healthy "$PREV_NAME"
  docker logs "$PREV_NAME" >"$REPORT_DIR/previous-container.log" 2>&1 || true
  docker rm -f "$PREV_NAME" >/dev/null
  pass "previous-release-initialised-volume"
fi

STEP="start + migrate"
run_container "$NAME" "$IMAGE"
STEP="health"
wait_healthy "$NAME"
pass "health"
STEP="migrations"
check_migrations
pass "migrations-at-head"
STEP="version"
check_version
pass "version"
STEP="UI"
check_ui "first-start"
pass "ui"
STEP="data write"
write_policy
pass "data-write"

STEP="restart"
docker restart "$NAME" >/dev/null
wait_healthy "$NAME"
check_migrations
check_version
check_ui "after-restart"
check_policy
pass "restart"

RESULT="pass"
log "smoke passed for $IMAGE on $PLATFORM"
