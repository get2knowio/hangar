# Quickstart: Agent fix workflow (spec 010)

## Run the hermetic end-to-end suite

```bash
cd backend
export HANGAR_ACCESS_MODE=disabled
export HANGAR_SECRET_KEY="$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
pytest tests/e2e_agent_workflow -q          # needs git on PATH; no network, no provider account
pytest tests/unit -q -k agent_workflow       # the rule tests
```

## Use it with a real agent

See `docs/agent-workflow.md`: install `hangar[mcp]`, configure `hangar-mcp` for the client, run
`hangar-fix instructions --client claude-code --install` (or `--client codex`), then invoke the workflow
from any connected checkout in `assess`, `patch` or `pr` mode.
