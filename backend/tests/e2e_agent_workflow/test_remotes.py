"""Resolving the intended upstream before any edit (spec 010 US4, FR-004)."""

from __future__ import annotations

import pytest

from tests.e2e_agent_workflow.fixture import (
    BASE_URL,
    Remote,
    add_repo,
    fixture_hangar,
    git,
    mixed_world,
    seed_connection,
    widget_files,
)
from tests.integration.agent_support import issue, run


@pytest.fixture
def hangar(monkeypatch, tmp_path):
    with fixture_hangar(monkeypatch, tmp_path) as ctx:
        yield ctx


def test_a_remote_on_two_connections_stops_until_one_is_chosen(
    monkeypatch, tmp_path, hangar
) -> None:
    api, live, provider = hangar
    w, remote, cid = mixed_world(monkeypatch, tmp_path, api, live, provider)
    cid2 = run(seed_connection(provider, remote, label="fixture-mirror"))
    token, _ = issue(api, [cid, cid2], scopes=["findings:read", "verify"])
    w.token_file.write_text(token)
    checkout = w.clone(remote)

    res = w.cli(checkout, "start", "--mode", "pr")
    assert res.code == 3, res
    assert "--connection" in res.err and cid in res.err and cid2 in res.err
    assert not w.state.exists() or not any(w.state.rglob("run.json"))

    res = w.cli(checkout, "start", "--mode", "assess", "--connection", cid2)
    assert res.code == 0, res.err
    assert w.run_state(checkout)["connection_id"] == cid2


def test_remotes_naming_different_repositories_stop(monkeypatch, tmp_path, hangar) -> None:
    api, live, provider = hangar
    w, remote, cid = mixed_world(monkeypatch, tmp_path, api, live, provider)
    gadget = w.make_remote(
        Remote(owner="acme", name="gadget", bare=tmp_path / "remotes" / "gadget.git"),
        widget_files(),
    )
    run(add_repo(provider, cid, gadget))
    checkout = w.clone(remote)
    git(checkout, "remote", "add", "other", gadget.url, env=w.env)

    res = w.cli(checkout, "start", "--mode", "pr")
    assert res.code == 3 and "different Hangar repositories" in res.err, res
    res = w.cli(checkout, "start", "--mode", "assess", "--remote", "origin")
    assert res.code == 0, res.err
    assert w.run_state(checkout)["repo_id"] == "widget"


def test_a_fork_needs_an_explicit_remote_choice(monkeypatch, tmp_path, hangar) -> None:
    api, live, provider = hangar
    w, remote, _ = mixed_world(monkeypatch, tmp_path, api, live, provider)
    fork = w.make_remote(
        Remote(owner="me", name="widget", bare=tmp_path / "remotes" / "fork.git"), widget_files()
    )
    checkout = w.clone(fork)  # origin = the fork, which Hangar does not know
    git(checkout, "remote", "add", "upstream", remote.url, env=w.env)
    assert fork.url.startswith(BASE_URL)

    res = w.cli(checkout, "start", "--mode", "pr")
    assert res.code == 3 and "fork" in res.err and "--push-remote" in res.err, res
    res = w.cli(
        checkout, "start", "--mode", "assess", "--remote", "upstream", "--push-remote", "origin"
    )
    assert res.code == 0, res.err
    state = w.run_state(checkout)
    assert (state["remote"], state["push_remote"], state["repo_id"]) == (
        "upstream",
        "origin",
        "widget",
    )
