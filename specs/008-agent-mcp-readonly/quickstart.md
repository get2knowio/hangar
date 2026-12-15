# Quickstart: Agent MCP Server (read-only release)

Hermetic, using the seeded demo data. Run from the repository root with the project venv.

```bash
export PATH=$PWD/.venv/bin:$PATH
export HANGAR_ACCESS_MODE=disabled HANGAR_AGENT_ACCESS=true HANGAR_SEED_DEMO_DATA=true
export HANGAR_SECRET_KEY=$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')
cd backend && uvicorn hangar.main:app --port 8108 &
```

1. Issue a token (or use **Providers → Agent access** in the UI):

   ```bash
   curl -s -X POST localhost:8108/api/v1/access/agent-tokens -H 'Content-Type: application/json' \
     -d '{"name":"demo","connection_ids":["gh-main"],"scopes":["findings:read","verify"],"expires_in_days":1}' \
     | python -c 'import json,sys; print(json.load(sys.stdin)["token"])' > /tmp/hangar-agent-token
   ```

2. Drive the adapter with any MCP client, for example the SDK's inspector or Claude Code:

   ```bash
   HANGAR_MCP_URL=http://127.0.0.1:8108 HANGAR_MCP_TOKEN_FILE=/tmp/hangar-agent-token hangar-mcp
   ```

   Expected: `tools/list` returns the four tools. `hangar_resolve_repo` with
   `git@github.com:get2knowio/get2know-web.git` resolves to `gh-main/get2know-web`.
   `hangar_list_findings` lists its failures with `simulated: true`. `hangar_verify_fix` on
   `security_md` completes `not_verified`, because the demo read changes nothing upstream.

3. Revoke it: `curl -X DELETE localhost:8108/api/v1/access/agent-tokens/<id>`. The next tool
   call returns `invalid_token`.

Automated equivalents:

- `backend/tests/integration/test_mcp_stdio.py` (real subprocess over stdio). Set
  `HANGAR_WRITE_TRANSCRIPT=1` to regenerate `contracts/transcript.md`.
- `test_agent_tokens.py`, `test_agent_findings.py` and `test_agent_verify.py`.
- `tests/unit/test_mcp_schemas.py`, `test_agent_remote.py` and `test_agent_contract_sync.py`.
