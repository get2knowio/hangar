#!/usr/bin/env bash
# Packaged MCP smoke test for the Hangar image (spec 016).
#
# Starts the image in its own container with the agent channel on and demo data seeded
# (documented `disabled` access mode, published on 127.0.0.1 only, no provider contacted), then
# runs scripts/release/smoke_mcp_checks.py against it:
#   no token -> 401 invalid_token; issue a token; initialize; tools/list (4 tools);
#   tools/call hangar_list_findings; Origin -> 403; GET -> 405; revoked token -> 401.
# This proves, in the packaged image, that the MCP SDK is installed, /mcp is routed (not the
# SPA), and it sits behind the agent-token boundary.
#
# Usage: scripts/release/smoke_mcp.sh --image REF --platform linux/amd64|linux/arm64 \
#            [--port 18081] [--report-dir DIR]
# Requires: docker, curl, python3.
set -euo pipefail

IMAGE=""
PLATFORM=""
PORT=18081
REPORT_DIR="smoke-report-mcp"
HEALTH_TIMEOUT=150

while [ $# -gt 0 ]; do
  case "$1" in
    --image) IMAGE="$2"; shift 2 ;;
    --platform) PLATFORM="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --report-dir) REPORT_DIR="$2"; shift 2 ;;
    -h|--help) sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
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
NAME="hangar-smoke-mcp-$$-$(date +%s)"
BASE_URL="http://127.0.0.1:$PORT"

cleanup() {
  local code=$?
  docker logs "$NAME" >"$REPORT_DIR/container.log" 2>&1 || true
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  exit "$code"
}
trap cleanup EXIT

docker run -d --name "$NAME" \
  --platform "$PLATFORM" \
  -p "127.0.0.1:$PORT:8000" \
  -e HANGAR_ACCESS_MODE=disabled \
  -e HANGAR_ALLOW_PUBLIC_BIND=true \
  -e HANGAR_AGENT_ACCESS=true \
  -e HANGAR_SEED_DEMO_DATA=true \
  "$IMAGE" >/dev/null

deadline=$((SECONDS + HEALTH_TIMEOUT))
until curl -fsS "$BASE_URL/health" 2>/dev/null | grep -q '"ok"'; do
  running="$(docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null || echo false)"
  [ "$running" = "true" ] || { echo "MCP SMOKE FAIL container exited" >&2; exit 1; }
  [ "$SECONDS" -lt "$deadline" ] || { echo "MCP SMOKE FAIL not healthy in ${HEALTH_TIMEOUT}s" >&2; exit 1; }
  sleep 2
done

python3 "$REPO_ROOT/scripts/release/smoke_mcp_checks.py" \
  --base-url "$BASE_URL" --report "$REPORT_DIR/mcp-smoke-result.json"
