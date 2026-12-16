# Quickstart: spec 016

```bash
cd backend
export PATH=$PWD/../.venv/bin:$PATH HANGAR_ACCESS_MODE=disabled HANGAR_AGENT_ACCESS=true HANGAR_SEED_DEMO_DATA=true
export HANGAR_SECRET_KEY=$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')
uvicorn hangar.main:app --port 8116 &
TOKEN=$(curl -s -X POST localhost:8116/api/v1/access/agent-tokens -H 'Content-Type: application/json' \
  -d '{"name":"qs","connection_ids":["gh-main"],"scopes":["findings:read","verify"]}' | python -c 'import json,sys;print(json.load(sys.stdin)["token"])')
H=(-H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream')
curl -s localhost:8116/mcp "${H[@]}" -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
curl -s localhost:8116/mcp "${H[@]}" -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"hangar_list_findings","arguments":{"connection_id":"gh-main","repo_id":"get2know-web"}}}'
curl -si localhost:8116/mcp -H 'Content-Type: application/json' -d '{}' | head -1   # 401
claude mcp add --transport http hangar http://127.0.0.1:8116/mcp --header "Authorization: Bearer $TOKEN"
```

Tests: `pytest tests/integration/test_mcp_http.py tests/unit/test_mcp_schemas.py tests/e2e_agent_workflow`.
