"""Spec 012: a plan_id is an unforgeable binding, valid only in the process that issued it."""

from __future__ import annotations

import dataclasses

import pytest

from hangar.services import agent_fix_pr as svc

BINDING = svc.PlanBinding(
    token_id="at_0123456789ab",
    connection_id="acme",
    repo_id="api",
    check_id="security_md",
    evaluation_id="ev_" + "a" * 24,
    policy_version="pv_" + "b" * 16,
    observed_revision="c" * 40,
    plan_digest="sha256:" + "d" * 64,
    simulated=False,
    expires_at=2_000_000_000,
)


def test_a_plan_id_round_trips_every_bound_field() -> None:
    plan_id = svc.encode_plan_id(BINDING)
    assert plan_id.startswith("fp1.") and plan_id.count(".") == 2
    assert svc.decode_plan_id(plan_id) == BINDING
    no_rev = dataclasses.replace(BINDING, observed_revision=None, simulated=True)
    assert svc.decode_plan_id(svc.encode_plan_id(no_rev)) == no_rev


def test_any_change_to_the_payload_or_mac_is_refused() -> None:
    plan_id = svc.encode_plan_id(BINDING)
    prefix, body, mac = plan_id.split(".")
    other = svc.encode_plan_id(dataclasses.replace(BINDING, repo_id="other"))
    _, other_body, _ = other.split(".")
    for bad in (
        f"{prefix}.{other_body}.{mac}",  # payload swapped, old MAC
        f"{prefix}.{body}.{mac[:-2]}",  # truncated MAC
        f"fp2.{body}.{mac}",  # wrong version prefix
        f"{prefix}.{body}",  # missing part
        f"{prefix}.{body}.{mac}.x",  # extra part
        "",
        "fp1.!!.??",
    ):
        assert svc.decode_plan_id(bad) is None, bad


def test_a_plan_id_from_another_process_key_is_refused(monkeypatch) -> None:
    plan_id = svc.encode_plan_id(BINDING)
    monkeypatch.setattr(svc, "_KEY", b"\x00" * 32)  # a restart draws a new key
    assert svc.decode_plan_id(plan_id) is None


def test_a_signed_but_malformed_payload_is_refused() -> None:
    body = b'{"t":"x"}'
    plan_id = f"fp1.{svc._b64(body)}.{svc._b64(svc._mac(body))}"
    assert svc.decode_plan_id(plan_id) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("+token: ghp_" + "A" * 30 + "\n", "[redacted]"),
        ("+a\x1b[31mred\n", " "),
    ],
)
def test_the_diff_preview_is_sanitized(text: str, expected: str) -> None:
    out, truncated, altered = svc.sanitize_diff(text)
    assert expected in out and not truncated and altered
    assert "ghp_" + "A" * 30 not in out and "\x1b" not in out


def test_an_oversized_diff_is_truncated_and_flagged() -> None:
    out, truncated, altered = svc.sanitize_diff("+x\n" * (svc.MAX_DIFF_PREVIEW_CHARS // 2))
    assert truncated and not altered and len(out) == svc.MAX_DIFF_PREVIEW_CHARS


def test_a_clean_diff_is_shown_unaltered() -> None:
    text = "--- a/SECURITY.md\n+++ b/SECURITY.md\n@@ -0,0 +1 @@\n+# Security\tpolicy\n"
    assert svc.sanitize_diff(text) == (text, False, False)
