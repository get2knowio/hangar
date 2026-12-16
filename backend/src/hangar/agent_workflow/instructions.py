"""The portable instructions, single-sourced (spec 010 FR-021).

``instructions.md`` is the one copy of the workflow text. ``render`` wraps it in the front matter
each client expects; ``install`` writes it into the client's USER-level configuration — never into
a repository, so the target checkout gains no Hangar file.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from hangar.agent_workflow.guards import Refused
from hangar.agent_workflow.state import is_within

SOURCE = Path(__file__).with_name("instructions.md")
DESCRIPTION = (
    "Fix a repository's Hangar findings: assess, prepare a local patch, or open one PR, "
    "honestly and without adding Hangar files to the repo."
)
ARGUMENT_HINT = "[assess|patch|pr] [extra hangar-fix start flags]"


@dataclass(frozen=True, slots=True)
class Client:
    name: str
    relative_path: str
    front_matter: str


CLIENTS: dict[str, Client] = {
    # Claude Code personal skill: ~/.claude/skills/<name>/SKILL.md, invoked as /hangar-fix.
    "claude-code": Client(
        "claude-code",
        ".claude/skills/hangar-fix/SKILL.md",
        f"---\nname: hangar-fix\ndescription: {DESCRIPTION}\n"
        f'argument-hint: "{ARGUMENT_HINT}"\n---\n\n',
    ),
    # Codex custom prompt: ~/.codex/prompts/<name>.md, invoked as /prompts:hangar-fix.
    "codex": Client(
        "codex",
        ".codex/prompts/hangar-fix.md",
        f"---\ndescription: {DESCRIPTION}\nargument-hint: {ARGUMENT_HINT}\n---\n\n",
    ),
}


def render(client: str) -> str:
    return CLIENTS[client].front_matter + SOURCE.read_text()


def install(client: str, home: Path, *, forbid_inside: Path | None = None) -> Path:
    target = home / CLIENTS[client].relative_path
    if forbid_inside is not None and is_within(target, forbid_inside):
        raise Refused(
            "install-in-checkout",
            f"{target} is inside the repository {forbid_inside}; the instructions install into "
            "your user configuration only (pass --home elsewhere).",
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render(client))
    return target
