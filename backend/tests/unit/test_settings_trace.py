"""Every setting is documented and reaches the container (spec 003 FR-024; #206 regression).

The variable set is derived from :class:`hangar.config.Settings` itself, so a new setting
cannot be added without documenting it in ``deploy/.env.example`` and the
``docs/configuration.md`` table, and both Compose files must deliver every documented
setting to the ``hangar`` service: through ``env_file: .env``, with any explicit
``environment:`` entry written as ``${SAME:-default}`` so a value in ``.env`` always wins (an
explicit literal would silently override what the operator documented).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from hangar.config import Settings

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOY = _ROOT / "deploy"
_COMPOSE = ("docker-compose.yml", "docker-compose.example.yml", "quickstart/compose.yaml")

# Settings whose only effect is to narrow who may enter or which peer is trusted (#206).
_RESTRICTIONS = (
    "HANGAR_FORWARD_AUTH_ALLOWED_USER",
    "HANGAR_TRUSTED_PROXY_SECRET",
    "HANGAR_TRUSTED_PROXY_CIDR",
    "HANGAR_OIDC_ALLOWED_USERS",
    "HANGAR_OIDC_ALLOWED_GROUPS",
    "HANGAR_OIDC_GROUPS_CLAIM",
)

# The only defaults the Compose files may supply (evaluation boot without a .env).
_ALLOWED_DEFAULTS = {
    "docker-compose.example.yml": {
        "HANGAR_ACCESS_MODE": "disabled",
        "HANGAR_ALLOW_PUBLIC_BIND": "true",
        "HANGAR_SEED_DEMO_DATA": "false",
    },
    "docker-compose.yml": {"HANGAR_ALLOW_PUBLIC_BIND": "true"},
    # The no-checkout quickstart (spec 014): the access mode always comes from .env.
    "quickstart/compose.yaml": {
        "HANGAR_ALLOW_PUBLIC_BIND": "true",
        "HANGAR_SEED_DEMO_DATA": "false",
    },
}


def _env_names() -> list[str]:
    return [f.alias or f"HANGAR_{name.upper()}" for name, f in Settings.model_fields.items()]


def _service(compose: str) -> dict:
    doc = yaml.safe_load((_DEPLOY / compose).read_text())
    return doc["services"]["hangar"]


def _documented_in_env_example() -> set[str]:
    text = (_DEPLOY / ".env.example").read_text()
    return set(re.findall(r"^#?(HANGAR_[A-Z0-9_]+)=", text, re.M))


def test_every_setting_is_documented_in_env_example() -> None:
    documented = _documented_in_env_example()
    missing = [n for n in _env_names() if n not in documented]
    assert not missing, f"settings read by config.py but not in deploy/.env.example: {missing}"


def test_every_setting_is_in_the_configuration_reference() -> None:
    # The operator configuration reference moved out of CONTRIBUTING.md (spec 015); the rule
    # is unchanged: every setting config.py reads has its own row in the table.
    table = (_ROOT / "docs" / "configuration.md").read_text()
    rows = "\n".join(line for line in table.splitlines() if line.startswith("| `HANGAR_"))
    missing = [n for n in _env_names() if f"`{n}`" not in rows]
    assert not missing, f"settings missing from the docs/configuration.md table: {missing}"


def test_documented_variables_exist() -> None:
    """No documented HANGAR_* variable that the app does not read (a dead knob misleads)."""
    compose_only = {"HANGAR_DOMAIN", "HANGAR_IMAGE"}
    unknown = _documented_in_env_example() - set(_env_names()) - compose_only
    assert not unknown, f"documented but not read by config.py: {sorted(unknown)}"


@pytest.mark.parametrize("compose", _COMPOSE)
def test_compose_delivers_the_env_file(compose: str) -> None:
    files = _service(compose).get("env_file")
    assert files, f"{compose}: hangar has no env_file, so documented settings are dropped"
    paths = [f if isinstance(f, str) else f["path"] for f in files]
    assert ".env" in paths


@pytest.mark.parametrize("compose", _COMPOSE)
def test_compose_environment_never_overrides_env_file(compose: str) -> None:
    env = _service(compose).get("environment") or {}
    assert isinstance(env, dict), f"{compose}: use the mapping form for environment"
    for key, value in env.items():
        m = re.fullmatch(r"\$\{([A-Z0-9_]+):-([^}]*)\}", str(value))
        assert m and m.group(1) == key, f"{compose}: {key}={value!r} would override deploy/.env"
        assert _ALLOWED_DEFAULTS[compose].get(key) == m.group(2), (
            f"{compose}: unexpected default for {key}: {m.group(2)!r}"
        )


@pytest.mark.parametrize("compose", _COMPOSE)
def test_every_access_restriction_reaches_the_container(compose: str) -> None:
    """#206 regression: a restriction set in deploy/.env is never dropped on the way in."""
    documented = _documented_in_env_example()
    env = _service(compose).get("environment") or {}
    for name in _RESTRICTIONS:
        assert name in documented
        assert name not in env, f"{compose} pins {name}; it must come from deploy/.env"


def test_env_example_selects_the_canonical_mode_only() -> None:
    """The legacy selector is commented out, so copying .env.example is never ambiguous."""
    text = (_DEPLOY / ".env.example").read_text()
    assert re.search(r"^HANGAR_ACCESS_MODE=\S+", text, re.M)
    assert not re.search(r"^HANGAR_FORWARD_AUTH=", text, re.M)
    assert not re.search(r"^HANGAR_TRUSTED_PROXY_CIDR=", text, re.M), "no broad CIDR default"


def test_image_launches_through_the_gated_launcher() -> None:
    dockerfile = (_DEPLOY / "Dockerfile").read_text()
    assert 'CMD ["python", "-m", "hangar"]' in dockerfile
    assert 'HANGAR_HOST="0.0.0.0"' in dockerfile
