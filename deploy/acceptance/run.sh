#!/usr/bin/env bash
# Packaged-stack acceptance for the operator access boundary (spec 003 FR-025).
#
# Drives a BUILT Hangar image with `docker run`. The reverse proxy is simulated by the
# proxy-secret header — the same proof a real proxy sends — so no Traefik or IdP is needed.
# Prints one PASS/FAIL line per scenario and exits non-zero if any fails.
#
#   docker build -f deploy/Dockerfile -t hangar:acceptance .
#   HANGAR_ACCEPTANCE_IMAGE=hangar:acceptance deploy/acceptance/run.sh
#
# Scenarios mirror backend/tests/integration/test_access_acceptance.py (hermetic twin).
set -uo pipefail

IMAGE="${HANGAR_ACCEPTANCE_IMAGE:-hangar:acceptance}"
PORT="${HANGAR_ACCEPTANCE_PORT:-18103}"
BASE="http://127.0.0.1:${PORT}"
NAME="hangar-acceptance-$$"

KEY="$(docker run --rm --entrypoint python "$IMAGE" -c \
  'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
PROXY_SECRET="$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
TOKEN="ghp_acceptance$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')"
HOOK_SECRET="hook-$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')"
WORK="$(mktemp -d)"
FAILS=0

cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT

pass() { echo "PASS  $1"; }
fail() { echo "FAIL  $1"; FAILS=$((FAILS + 1)); }
check() { if eval "$2"; then pass "$1"; else fail "$1"; fi; }

# Run a container that is expected to REFUSE to start; capture its logs.
refuses() {
  local label="$1" needle="$2"; shift 2
  local out
  out="$(timeout 60 docker run --rm "$@" "$IMAGE" 2>&1)"
  local rc=$?
  if [[ $rc -ne 0 && "$out" == *"$needle"* ]]; then pass "$label"; else
    fail "$label (rc=$rc)"; echo "$out" | tail -5 | sed 's/^/      /'; fi
}

start() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  docker run -d --name "$NAME" -p "127.0.0.1:${PORT}:8000" \
    -e HANGAR_ALLOW_PUBLIC_BIND=true "$@" "$IMAGE" >/dev/null
  for _ in $(seq 1 60); do
    curl -fsS "$BASE/health" >/dev/null 2>&1 && return 0
    sleep 1
  done
  echo "      container did not become healthy:"; docker logs "$NAME" 2>&1 | tail -20
  return 1
}

code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
AS_ALICE=(-H "X-Hangar-Proxy-Secret: ${PROXY_SECRET}" -H "Remote-User: alice")
AS_BOB=(-H "X-Hangar-Proxy-Secret: ${PROXY_SECRET}" -H "Remote-User: bob")
FORGED=(-H "Remote-User: alice")
FA_ENV=(-e HANGAR_ACCESS_MODE=forward-auth -e HANGAR_FORWARD_AUTH_ALLOWED_USER=alice
        -e "HANGAR_TRUSTED_PROXY_SECRET=${PROXY_SECRET}")

echo "== refused starts =="
refuses "no access mode refuses to start" "HANGAR_ACCESS_MODE" -e HANGAR_ALLOW_PUBLIC_BIND=true
refuses "ambiguous selectors refuse" "Ambiguous" -e HANGAR_ALLOW_PUBLIC_BIND=true \
  -e HANGAR_ACCESS_MODE=disabled -e HANGAR_FORWARD_AUTH=enabled
refuses "forward-auth without proxy trust refuses (missing trust fails closed)" "proxy trust" \
  -e HANGAR_ALLOW_PUBLIC_BIND=true -e HANGAR_ACCESS_MODE=forward-auth \
  -e HANGAR_FORWARD_AUTH_ALLOWED_USER=alice
refuses "forward-auth without allowed user refuses" "HANGAR_FORWARD_AUTH_ALLOWED_USER" \
  -e HANGAR_ALLOW_PUBLIC_BIND=true -e HANGAR_ACCESS_MODE=forward-auth \
  -e "HANGAR_TRUSTED_PROXY_SECRET=${PROXY_SECRET}"
refuses "oidc without allowlist/session secret refuses" "HANGAR_SESSION_SECRET" \
  -e HANGAR_ALLOW_PUBLIC_BIND=true -e HANGAR_ACCESS_MODE=oidc \
  -e HANGAR_OIDC_ISSUER=https://idp.invalid -e HANGAR_OIDC_CLIENT_ID=h -e HANGAR_OIDC_CLIENT_SECRET=x
refuses "container bind without acknowledgement refuses" "HANGAR_ALLOW_PUBLIC_BIND" \
  -e HANGAR_ACCESS_MODE=disabled

echo "== forward-auth, key set =="
if start "${FA_ENV[@]}" -e "HANGAR_SECRET_KEY=${KEY}" -e "HANGAR_WEBHOOK_SECRET=${HOOK_SECRET}"; then
  check "intended identity succeeds" \
    '[[ "$(curl -s "${AS_ALICE[@]}" "$BASE/api/v1/me")" == *"\"actor\":\"alice\""* ]]'
  check "second identity denied" '[[ "$(code "${AS_BOB[@]}" "$BASE/api/v1/me")" == 403 ]]'
  check "forged header without proxy proof denied" '[[ "$(code "${FORGED[@]}" "$BASE/api/v1/me")" == 403 ]]'
  check "anonymous request denied" '[[ "$(code "$BASE/api/v1/fleet/overview")" =~ ^40[13]$ ]]'
  body='{"provider_type":"github","label":"gh:acceptance","scope":"org","credential":"'"$TOKEN"'","webhook_secret":"per-conn-'"$HOOK_SECRET"'"}'
  check "protected change refused without identity" \
    '[[ "$(code -X POST -H "Content-Type: application/json" -d "$body" "$BASE/api/v1/providers")" =~ ^40[13]$ ]]'
  check "protected change refused for second identity" \
    '[[ "$(code -X POST "${AS_BOB[@]}" -H "Content-Type: application/json" -d "$body" "$BASE/api/v1/providers")" == 403 ]]'
  check "protected change succeeds for intended identity" \
    '[[ "$(code -X POST "${AS_ALICE[@]}" -H "Content-Type: application/json" -d "$body" "$BASE/api/v1/providers")" == 201 ]]'
  check "credential-less connection refused (#205)" \
    '[[ "$(code -X POST "${AS_ALICE[@]}" -H "Content-Type: application/json" -d "{\"provider_type\":\"github\",\"label\":\"gh:none\",\"scope\":\"org\"}" "$BASE/api/v1/providers")" == 400 ]]'
  for path in /health /api/v1/me /api/v1/access /api/v1/providers /api/v1/providers/audit \
              /api/v1/fleet/overview /api/v1/catalog /auth/info; do
    curl -s "${AS_ALICE[@]}" "$BASE$path" >>"$WORK/responses.txt"
  done
  curl -s "${AS_ALICE[@]}" "$BASE/api/v1/access" >"$WORK/support-export.json"
  docker logs "$NAME" >"$WORK/logs.txt" 2>&1
  docker cp "$NAME:/data/hangar.db" "$WORK/hangar.db" >/dev/null 2>&1
  for s in "$KEY" "$PROXY_SECRET" "$TOKEN" "$HOOK_SECRET"; do
    check "secret absent from responses, support export and logs (${s:0:4}…)" \
      '! grep -qF -- "$s" "$WORK/responses.txt" "$WORK/support-export.json" "$WORK/logs.txt"'
  done
  check "database file holds no plaintext credential" \
    '[[ -s "$WORK/hangar.db" ]] && ! grep -qaF -- "$TOKEN" "$WORK/hangar.db" && ! grep -qaF -- "$HOOK_SECRET" "$WORK/hangar.db"'
else
  fail "forward-auth container started"
fi

echo "== no encryption key =="
if start "${FA_ENV[@]}"; then
  body='{"provider_type":"github","label":"gh:nokey","scope":"org","credential":"'"$TOKEN"'"}'
  check "storing a credential without a key is refused (409)" \
    '[[ "$(code -X POST "${AS_ALICE[@]}" -H "Content-Type: application/json" -d "$body" "$BASE/api/v1/providers")" == 409 ]]'
  check "posture reports the missing key" \
    '[[ "$(curl -s "${AS_ALICE[@]}" "$BASE/api/v1/access")" == *"\"can_store\":false"* ]]'
else
  fail "no-key container started"
fi

echo "== evaluation mode =="
if start -e HANGAR_ACCESS_MODE=disabled; then
  check "evaluation posture is flagged" \
    '[[ "$(curl -s "$BASE/api/v1/access")" == *"\"evaluation\":true"* ]]'
  check "startup warning names the missing access control" \
    'docker logs "$NAME" 2>&1 | grep -q "NO access control"'
else
  fail "evaluation container started"
fi

echo
if [[ $FAILS -eq 0 ]]; then echo "ALL PASSED ($IMAGE)"; else echo "$FAILS FAILED ($IMAGE)"; fi
docker image inspect --format 'image id: {{.Id}}' "$IMAGE" 2>/dev/null || true
exit $(( FAILS > 0 ))
