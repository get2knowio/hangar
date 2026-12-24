#!/usr/bin/env python3
"""Upgrade, backup and recovery rehearsal against the REAL images (spec 007).

    python3 scripts/ops/rehearse.py --image hangar:rehearsal --from v0.4.0 \\
        --previous ghcr.io/get2knowio/hangar@sha256:<v0.4.0 index digest> \\
        --platform linux/amd64 --report-dir rehearsal-report

``--from`` names a starting release in ``deploy/upgrade-starts.json`` and ``--previous`` must be
that release's pinned image. Each start is rehearsed separately: v0.3.11 is the pre-Alembic
(legacy) path, v0.4.0 the first Alembic-managed one, v0.5.0 the first past spec 018's
applicability migration. What the upgrade must log, which pre-migration backup it must write,
and which announcement rows it adds (spec 018's, catalog v3's), follow from the start's revision
and the image's head (:func:`expected_upgrade`).

Requires Docker. Standard library only. Every container publishes on 127.0.0.1 only and every
container and volume it creates is removed at the end. Writes ``rehearsal-report.json``,
``rehearsal-report.md`` and each container's log to --report-dir. Exit 0 only when every
scenario passes. The scenario list and the report schema are specified in
specs/007-upgrade-backup-recovery/contracts/rehearsal.md.

Nothing contacts a real provider: the seeded live connection points at an unroutable
``*.invalid`` host with a fake token. Keys are generated per run, passed through env files,
and never written to the report.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import seeding  # noqa: E402

BACKUP_TOOL = HERE / "hangar_backup.py"
SEEDING = HERE / "seeding.py"
NEWER_REVISION = "ffffffffffff"
HEALTH_TIMEOUT = 150
FAIL_TIMEOUT = 120


class ScenarioFailed(AssertionError):
    pass


class NotApplicable(Exception):  # noqa: N818 - a recorded outcome, not an error
    """The scenario's subject does not exist for this start; recorded, never counted a pass."""


MIGRATION_SIGNALS = (
    "schema.migrate.backup",
    "schema.migrate.legacy_reconcile",
    "schema.migrate.upgrade",
    "schema.migrate.fresh",
    "schema.migrate.complete",
)


@dataclass(frozen=True)
class UpgradePlan:
    """What starting the image on a start's volume must do (backend persistence/db.py)."""

    migrates: bool
    signals: tuple[str, ...]  # must be logged
    absent: tuple[str, ...]  # must not be logged
    backup_prefix: str | None  # the one pre-migration backup's name prefix; None: no backup
    # Rows a migration is documented to add to an install that has a policy, by table: the
    # one thing an upgrade may write beyond the baseline (never data the operator had).
    announces: tuple[tuple[str, int], ...] = ()


# Spec 018's migration records one score-history entry announcing the applicability rules on an
# install that has a policy (research R9). Every revision before it — kept equal to the Alembic
# ancestors of ANNOUNCING_REVISION by tests/unit/test_rehearsal_starts.py.
ANNOUNCING_REVISION = "f3b8d2a6c4e1"
PRE_ANNOUNCEMENT_REVISIONS = frozenset(
    {
        "5c0cdbd880ff",
        "a1d5e7c3f9b2",
        "a6b7c8d9e0f1",
        "a7c3e9d1b2f4",
        "b1c2d3e4f5a6",
        "b7c8d9e0f1a2",
        "b7e1c0ffee01",
        "c05e7a1b9d42",
        "c2d3e4f5a6b7",
        "c8d9e0f1a2b3",
        "c9f0d2e4a6b8",
        "d3e4f5a6b7c8",
        "d4c1e8a7f3b6",
        "d9e0f1a2b3c4",
        "e4f5a6b7c8d9",
        "e7f1a3c5b9d2",
        "e8a6c0de4a11",
        "f2a9c4e7b1d3",
        "f5a6b7c8d9e0",
        "f6a7b8c9d0e1",
    }
)


# Catalog v3's migration records one more entry the same way: secret_scanning and dep_review
# became public-only and private_vulnerability_reporting was added. Every revision before it is
# spec 018's set plus spec 018's own revision (pinned to the graph by the same test file).
PUBLIC_ONLY_ANNOUNCING_REVISION = "c6d2a8e4f1b7"
PRE_PUBLIC_ONLY_REVISIONS = PRE_ANNOUNCEMENT_REVISIONS | {ANNOUNCING_REVISION}

# Every announcing migration with the revisions before it, oldest first.
ANNOUNCEMENTS: tuple[tuple[str, frozenset[str]], ...] = (
    (ANNOUNCING_REVISION, PRE_ANNOUNCEMENT_REVISIONS),
    (PUBLIC_ONLY_ANNOUNCING_REVISION, PRE_PUBLIC_ONLY_REVISIONS),
)


def _announces(start_revision: str | None, head: str) -> tuple[tuple[str, int], ...]:
    """One score-history row per announcing migration the upgrade crosses: the start is before
    it (or pre-Alembic) and the image's head is not."""
    rows = sum(
        1
        for _revision, before in ANNOUNCEMENTS
        if (start_revision is None or start_revision in before) and head not in before
    )
    return (("score_set_events", rows),) if rows else ()


def expected_upgrade(start_revision: str | None, head: str) -> UpgradePlan:
    """Pure: the upgrade a database at ``start_revision`` (None: pre-Alembic) must get from an
    image whose packaged head is ``head``."""
    if not head:
        raise ScenarioFailed("the image's packaged head is unknown")
    if start_revision is None:
        step = "schema.migrate.legacy_reconcile"
        prefix = "hangar-pre-migration-pre-alembic-"
    elif start_revision != head:
        step = "schema.migrate.upgrade"
        prefix = f"hangar-pre-migration-{start_revision}-"
    else:
        return UpgradePlan(
            migrates=False,
            signals=("schema.migrate.current",),
            absent=MIGRATION_SIGNALS,
            backup_prefix=None,
        )
    signals = ("schema.migrate.backup", step, "schema.migrate.complete")
    return UpgradePlan(
        migrates=True,
        signals=signals,
        absent=tuple(x for x in MIGRATION_SIGNALS if x not in signals),
        backup_prefix=prefix,
        announces=_announces(start_revision, head),
    )


def check(condition: bool, message: str) -> None:
    if not condition:
        raise ScenarioFailed(message)


def utc() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


class Rehearsal:
    def __init__(
        self,
        image: str,
        previous: str,
        platform: str,
        port: int,
        report: Path,
        start: seeding.Start,
    ) -> None:
        self.image = image
        self.previous = previous
        self.start = start
        self.release = start.release
        self.plan: UpgradePlan | None = None
        self.platform = platform
        self.port = port
        self.report = report
        self.run_id = f"{os.getpid()}-{int(time.time())}"
        self.containers: set[str] = set()
        self.volumes: set[str] = set()
        self.tmp = Path(tempfile.mkdtemp(prefix="hangar-rehearsal-"))
        self.backups = self.report / "backups"
        self.scenarios: list[dict[str, Any]] = []
        self.key = ""
        self.wrong_key = ""
        self.proxy_secret = secrets.token_urlsafe(36)
        self.head = ""
        self.baseline: dict[str, int] = {}
        self.pre_upgrade_backup = Path()
        self.pending_pr_number: int | None = None
        self.upgraded: dict[str, Any] = {}
        self.prod = ""
        self.drill = ""

    # --- docker plumbing -------------------------------------------------------------------

    def docker(
        self, *args: str, check_rc: bool = True, stdin: Path | None = None, timeout: int = 300
    ) -> subprocess.CompletedProcess[str]:
        with stdin.open() if stdin else open(os.devnull) as fh:
            proc = subprocess.run(
                ["docker", *args], stdin=fh, capture_output=True, text=True, timeout=timeout
            )
        if check_rc and proc.returncode != 0:
            raise ScenarioFailed(
                f"docker {args[0]} failed ({proc.returncode}): {proc.stderr.strip()[-600:]}"
            )
        return proc

    def name(self, suffix: str) -> str:
        return f"hangar-rh-{self.run_id}-{suffix}"

    def volume(self, suffix: str) -> str:
        vol = self.name(suffix)
        self.docker("volume", "create", vol)
        self.volumes.add(vol)
        return vol

    def env_file(self, env: dict[str, str]) -> Path:
        path = self.tmp / f"env-{secrets.token_hex(4)}"
        path.write_text("".join(f"{k}={v}\n" for k, v in env.items()))
        path.chmod(0o600)
        return path

    def new_env(self, **extra: str) -> dict[str, str]:
        env = {
            "HANGAR_ACCESS_MODE": "disabled",
            "HANGAR_ALLOW_PUBLIC_BIND": "true",
            "HANGAR_SECRET_KEY": self.key,
            "HANGAR_SEED_DEMO_DATA": "false",
        }
        env.update(extra)
        return env

    def previous_env(self, **extra: str) -> dict[str, str]:
        # The canonical selector plus what the starting release itself reads: v0.3.11 reads only
        # the legacy HANGAR_FORWARD_AUTH (the canonical one is harmless to it); v0.4.0 and later
        # read the canonical one and would refuse a disagreeing legacy one
        # (deploy/upgrade-starts.json).
        return self.new_env(**{**self.start.env, **extra})

    def run(self, suffix: str, image: str, volume: str, env: dict[str, str]) -> str:
        name = self.name(suffix)
        self.remove(name)
        # One Hangar at a time owns the published port; a scenario that failed before its own
        # stop must not leave the next one talking to the wrong instance.
        for other in sorted(self.containers - {name}):
            if not other.endswith("-lock") and self.state(other)[0]:
                self.stop(other)
        self.docker(
            "run",
            "-d",
            "--name",
            name,
            "--platform",
            self.platform,
            "-p",
            f"127.0.0.1:{self.port}:8000",
            "-v",
            f"{volume}:/data",
            "--env-file",
            str(self.env_file(env)),
            image,
        )
        self.containers.add(name)
        return name

    def remove(self, name: str) -> None:
        if self.docker("inspect", name, check_rc=False).returncode == 0:
            self.save_logs(name)
            self.docker("rm", "-f", name, check_rc=False)

    def stop(self, name: str) -> None:
        self.docker("stop", "-t", "20", name, check_rc=False)
        self.save_logs(name)

    def logs(self, name: str) -> str:
        proc = self.docker("logs", name, check_rc=False)
        return proc.stdout + proc.stderr

    def save_logs(self, name: str) -> None:
        text = self.logs(name)
        if text:
            (self.report / "logs").mkdir(parents=True, exist_ok=True)
            (self.report / "logs" / f"{name.rsplit('-', 1)[-1]}-{int(time.time())}.log").write_text(
                text
            )

    def state(self, name: str) -> tuple[bool, int]:
        proc = self.docker(
            "inspect", "-f", "{{.State.Running}} {{.State.ExitCode}}", name, check_rc=False
        )
        if proc.returncode != 0:
            return False, -1
        running, code = proc.stdout.split()
        return running == "true", int(code)

    def wait_healthy(self, name: str) -> float:
        start = time.monotonic()
        while time.monotonic() - start < HEALTH_TIMEOUT:
            running, code = self.state(name)
            if not running:
                raise ScenarioFailed(
                    f"{name} exited ({code}) instead of becoming healthy:\n{self.logs(name)[-1500:]}"
                )
            try:
                status, body = self.http("GET", "/health")
                if status == 200 and body.get("status") == "ok":
                    return time.monotonic() - start
            except (urllib.error.URLError, ConnectionError, OSError):
                pass
            time.sleep(0.25)  # the recorded timings are this precise
        raise ScenarioFailed(f"{name} not healthy within {HEALTH_TIMEOUT}s")

    def wait_exit(self, name: str) -> tuple[int, float, str]:
        """Expect the container to stop on its own; returns (exit code, seconds, logs)."""
        start = time.monotonic()
        while time.monotonic() - start < FAIL_TIMEOUT:
            running, code = self.state(name)
            if not running:
                return code, time.monotonic() - start, self.logs(name)
            try:
                status, _ = self.http("GET", "/health")
                if status == 200:
                    raise ScenarioFailed(f"{name} became healthy, but this start must fail")
            except (urllib.error.URLError, ConnectionError, OSError):
                pass
            time.sleep(0.5)
        raise ScenarioFailed(f"{name} kept running for {FAIL_TIMEOUT}s; expected a refusal")

    def http(
        self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None
    ) -> tuple[int, Any]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read()
                status = resp.status
        except urllib.error.HTTPError as err:
            raw = err.read()
            status = err.code
        try:
            return status, json.loads(raw) if raw else None
        except ValueError:
            return status, raw.decode(errors="replace")

    def py(self, image: str, volume: str, script: Path, *args: str, user: str | None = None) -> Any:
        """Run a stdlib script with IMAGE's Python against VOLUME; returns its JSON output."""
        extra = ["--user", user] if user else []
        proc = self.docker(
            "run",
            "--rm",
            "-i",
            "--platform",
            self.platform,
            *extra,
            "-v",
            f"{volume}:/data",
            "--entrypoint",
            "python",
            image,
            "-",
            *args,
            stdin=script,
        )
        return json.loads(proc.stdout) if proc.stdout.strip() else None

    def py_inline(self, image: str, volume: str, code: str, user: str | None = None) -> str:
        extra = ["--user", user] if user else []
        proc = self.docker(
            "run",
            "--rm",
            "--platform",
            self.platform,
            *extra,
            "-v",
            f"{volume}:/data",
            "--entrypoint",
            "python",
            image,
            "-c",
            code,
        )
        return proc.stdout.strip()

    def inspect(self, volume: str) -> dict[str, Any]:
        return self.py(self.image, volume, BACKUP_TOOL, "inspect", "--db", "/data/hangar.db")

    def pre_migration_backups(self, volume: str) -> list[str]:
        out = self.py_inline(
            self.image,
            volume,
            "import os,json; d='/data/backups'; print(json.dumps(sorted(f for f in "
            "(os.listdir(d) if os.path.isdir(d) else []) if f.startswith('hangar-pre-migration-'))))",
        )
        return json.loads(out)

    def backup(self, container: str) -> tuple[Path, float]:
        start = time.monotonic()
        proc = subprocess.run(
            [str(HERE / "backup.sh"), "--container", container, "--out-dir", str(self.backups)],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if proc.returncode != 0:
            raise ScenarioFailed(f"backup.sh failed: {proc.stderr[-800:]}")
        return Path(proc.stdout.strip().splitlines()[-1]), time.monotonic() - start

    def restore(self, backup: Path, volume: str, image: str | None = None) -> float:
        start = time.monotonic()
        proc = subprocess.run(
            [
                str(HERE / "restore.sh"),
                "--backup",
                str(backup),
                "--volume",
                volume,
                "--image",
                image or self.image,
            ],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if proc.returncode != 0:
            raise ScenarioFailed(f"restore.sh failed: {proc.stderr[-800:]}")
        return time.monotonic() - start

    @staticmethod
    def app_counts(info: dict[str, Any]) -> dict[str, int]:
        return {t: n for t, n in info["counts"].items() if t != "alembic_version"}

    def expected_counts(self) -> dict[str, int]:
        """The baseline plus the rows the upgrade is documented to add (``UpgradePlan.announces``,
        only on an install that has a policy) — nothing else may appear."""
        expected = dict(self.baseline)
        if self.plan is not None and self.baseline.get("policy", 0) > 0:
            for table, n in self.plan.announces:
                expected[table] = expected.get(table, 0) + n
        return expected

    def same_rows(self, info: dict[str, Any]) -> bool:
        """An upgraded database holds the baseline: every baseline table keeps its row count
        (plus any documented announcement row), and a table added by a later migration exists
        only empty (nothing was invented)."""
        counts = self.app_counts(info)
        # Only a database the upgrade reached may hold the announcement: one a kill left at its
        # starting revision was never migrated, so it must hold the baseline exactly.
        migrated = info.get("schema_revision", self.head) == self.head
        expected = self.expected_counts() if migrated else dict(self.baseline)
        kept = all(counts.get(t) == n for t, n in expected.items())
        return kept and not any(n for t, n in counts.items() if t not in expected)

    # --- scenario runner -------------------------------------------------------------------

    def scenario(
        self, name: str, fn: Callable[[dict[str, Any]], None], *, gating: bool = True
    ) -> bool:
        record: dict[str, Any] = {"name": name, "gating": gating, "signals": [], "details": {}}
        start = time.monotonic()
        print(f"::group::scenario {name}", flush=True)
        try:
            fn(record)
            record["result"] = "pass" if gating else "observed"
        except NotApplicable as why:
            record["result"] = "not-applicable"
            record["details"]["not_applicable"] = str(why)
        except Exception as exc:  # noqa: BLE001 - every scenario reports, the run continues
            record["result"] = "fail" if gating else "observed"
            record["error"] = f"{type(exc).__name__}: {exc}"[:3000]
        record["elapsed_seconds"] = round(time.monotonic() - start, 1)
        print(f"{name}: {record['result']} ({record['elapsed_seconds']}s)", flush=True)
        if "error" in record:
            print(record["error"], flush=True)
        if "not_applicable" in record["details"]:
            print(record["details"]["not_applicable"], flush=True)
        print("::endgroup::", flush=True)
        self.scenarios.append(record)
        return record["result"] != "fail"

    def signals(self, record: dict[str, Any], logs: str, *names: str) -> None:
        for name in names:
            check(f'"{name}"' in logs, f"log signal {name!r} not emitted")
            record["signals"].append(name)

    def no_signals(self, logs: str, *names: str) -> None:
        for name in names:
            check(f'"{name}"' not in logs, f"log signal {name!r} emitted, but must not be")

    def upgrade_plan(self) -> UpgradePlan:
        check(self.plan is not None, "the upgrade plan was not derived (setup failed)")
        assert self.plan is not None
        return self.plan

    # --- scenarios -------------------------------------------------------------------------

    def setup(self, record: dict[str, Any]) -> None:
        for ref in (self.image, self.previous):
            if self.docker("image", "inspect", ref, check_rc=False).returncode != 0:
                self.docker("pull", "--platform", self.platform, ref, timeout=600)
        gen = "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
        tmpvol = self.volume("keys")
        self.key = self.py_inline(self.image, tmpvol, gen)
        self.wrong_key = self.py_inline(self.image, tmpvol, gen)
        check(self.key != self.wrong_key and len(self.key) == 44, "key generation failed")
        self.head = self.py_inline(
            self.image,
            tmpvol,
            "from hangar.persistence.db import _script_directory; "
            "print(_script_directory().get_current_head())",
        )
        record["details"]["packaged_head"] = self.head
        record["details"]["from"] = self.release
        record["details"]["start_revision"] = self.start.revision
        self.plan = expected_upgrade(self.start.revision, self.head)
        record["details"]["expected_upgrade"] = (
            "migrates: " + " → ".join(self.plan.signals)
            if self.plan.migrates
            else "no migration pending (the start is at the packaged head)"
        )
        # The image IDs the evidence is bound to (the PR image is loaded, never pushed).
        for key, ref in (("image_id", self.image), ("previous_image_id", self.previous)):
            out = self.docker("image", "inspect", "-f", "{{.Id}}", ref).stdout.strip()
            record["details"][key] = out

    def seed_previous(self, record: dict[str, Any]) -> None:
        vol = self.prod = self.volume("prod")
        name = self.run("prev", self.previous, vol, self.previous_env(HANGAR_SEED_DEMO_DATA="true"))
        record["details"]["previous_start_seconds"] = round(self.wait_healthy(name), 1)
        seeded = seeding.seed_via_api(lambda m, p, b: self.http(m, p, b))
        pr_url = seeded["remediation"]["pr_url"] or ""
        self.pending_pr_number = int(pr_url.rsplit("/", 1)[-1]) if pr_url else None
        self.stop(name)
        self.py(self.previous, vol, SEEDING, "enrich", "--db", "/data/hangar.db")
        info = self.inspect(vol)
        check(
            info["schema_revision"] == self.start.revision,
            f"the seeded {self.release} database is at revision {info['schema_revision']!r}, "
            f"expected {self.start.revision!r}",
        )
        self.baseline = self.app_counts(info)
        record["details"]["baseline_counts"] = self.baseline
        record["details"]["pending_pr"] = pr_url

    def backup_pre_upgrade(self, record: dict[str, Any]) -> None:
        name = self.run("prev", self.previous, self.prod, self.previous_env())
        self.wait_healthy(name)
        path, seconds = self.backup(name)
        self.stop(name)
        manifest = json.loads(Path(f"{path}.json").read_text())
        check(
            manifest["schema_revision"] == self.start.revision,
            f"pre-upgrade backup is at revision {manifest['schema_revision']!r}, "
            f"expected {self.start.revision!r}",
        )
        # The baseline leaves out Alembic's own bookkeeping table (app_counts); the manifest
        # counts every table, so compare like with like. A pre-Alembic start has no such table,
        # which is why comparing the raw counts only ever held for v0.3.11.
        backed_up = self.app_counts(manifest)
        check(backed_up == self.baseline, f"backup counts {backed_up} != baseline")
        self.pre_upgrade_backup = path
        record["details"].update(
            backup_seconds=round(seconds, 1),
            backup=path.name,
            bytes=manifest["bytes"],
            sha256=manifest["sha256"],
        )

    def verify_api_state(
        self, record: dict[str, Any], headers: dict[str, str] | None = None
    ) -> None:
        h = headers or {}
        status, posture = self.http("GET", "/api/v1/access", headers=h)
        check(status == 200, f"/api/v1/access → {status}")
        check(
            posture["credentials"]
            == {"ok": 1, "missing": 0, "unreadable": 0, "rejected": 0, "demo": 3},
            f"credential posture {posture['credentials']}",
        )
        status, providers = self.http("GET", "/api/v1/providers", headers=h)
        ids = {c["id"] for c in providers["connections"]}
        check(ids == {"gh-main", "gh-labs", "gitea", seeding.LIVE_ID}, f"connections {ids}")

        def detail(conn: str, repo: str) -> dict[str, Any]:
            status, body = self.http("GET", f"/api/v1/repos/{conn}/{repo}", headers=h)
            check(status == 200, f"repo {conn}/{repo} → {status}")
            return {c["id"]: c for g in body["check_groups"] for c in g["checks"]} | {
                "_prs": body["pull_requests"]
            }

        dotfiles = detail("gh-main", "dotfiles")
        check(dotfiles["codeowners"]["status"] == "suppressed", "suppression lost")
        hangar = detail("gh-main", "hangar")
        check(
            [p["url"].rsplit("/", 1)[1] for p in hangar["_prs"]] == ["41", "42"],
            "captured pull requests lost",
        )
        check(hangar["license"]["status"] == "pending", "pending Hangar PR lost")
        check(
            hangar["license"]["open_pr_number"] == self.pending_pr_number,
            f"pending PR number {hangar['license']['open_pr_number']}",
        )
        twin = detail(seeding.LIVE_ID, "hangar")
        check(twin["two_fa"]["status"] == "suppressed", "same-named repo collided")
        check(twin["license"]["status"] != "pending", "pending state bled across connections")
        status, policy = self.http("GET", "/api/v1/policy", headers=h)
        entries = {e["check_id"]: e for e in policy["entries"]}
        check(entries["conventional"]["enabled"] is False, "policy change lost")
        status, audit = self.http("GET", "/api/v1/providers/audit?limit=500", headers=h)
        check(len(audit) == self.baseline["audit_log"], f"audit entries {len(audit)}")
        record["details"]["api_checks"] = (
            "connections, credentials, selection, suppressions, captured PRs, pending PR, policy, audit"
        )

    def upgrade_1(self, record: dict[str, Any]) -> None:
        name = self.run("new", self.image, self.prod, self.new_env())
        seconds = self.wait_healthy(name)
        info = self.inspect(self.prod)
        check(
            info["schema_revision"] == self.head,
            f"revision {info['schema_revision']} != {self.head}",
        )
        check(self.same_rows(info), f"counts {self.app_counts(info)} != baseline")
        plan = self.upgrade_plan()
        backups = self.pre_migration_backups(self.prod)
        if plan.backup_prefix is None:
            check(backups == [], f"no migration was pending, yet pre-migration backups {backups}")
        else:
            check(
                len(backups) == 1 and backups[0].startswith(plan.backup_prefix),
                f"pre-migration backups {backups}, expected one {plan.backup_prefix}*",
            )
        logs = self.logs(name)
        self.signals(record, logs, *plan.signals)
        self.no_signals(logs, *plan.absent)
        self.verify_api_state(record)
        self.upgraded = info
        record["details"].update(
            upgrade_to_healthy_seconds=round(seconds, 1),
            pre_migration_backup=backups[0] if backups else None,
            revision=info["schema_revision"],
        )

    def restart_noop(self, record: dict[str, Any]) -> None:
        name = self.name("new")
        self.docker("restart", name)
        seconds = self.wait_healthy(name)
        info = self.inspect(self.prod)
        check(info["schema_revision"] == self.head, "revision changed on restart")
        expected = 0 if self.upgrade_plan().backup_prefix is None else 1
        check(
            len(self.pre_migration_backups(self.prod)) == expected, "a restart took another backup"
        )
        logs = self.logs(name)
        self.signals(record, logs, "schema.migrate.current")
        self.stop(name)
        record["details"]["restart_to_healthy_seconds"] = round(seconds, 1)

    def upgrade_2(self, record: dict[str, Any]) -> None:
        vol = self.volume("again")
        restore_s = self.restore(self.pre_upgrade_backup, vol)
        name = self.run("again", self.image, vol, self.new_env())
        seconds = self.wait_healthy(name)
        self.stop(name)
        info = self.inspect(vol)
        check(info["schema_revision"] == self.upgraded["schema_revision"], "revision differs")
        check(info["counts"] == self.upgraded["counts"], "counts differ from the first upgrade")
        check(
            info["content_sha256"] == self.upgraded["content_sha256"],
            "content differs from the first upgrade",
        )
        record["details"].update(
            restore_seconds=round(restore_s, 1),
            upgrade_to_healthy_seconds=round(seconds, 1),
            content_sha256=info["content_sha256"],
        )

    def interrupted_readonly(self, record: dict[str, Any]) -> None:
        if not self.upgrade_plan().migrates:
            raise NotApplicable(
                f"{self.release} is at the packaged head ({self.head}): no migration to fail. "
                "A start that migrates (v0.3.11, or this start once the head moves) gates it."
            )
        vol = self.volume("ro")
        self.restore(self.pre_upgrade_backup, vol)
        self.py_inline(
            self.image, vol, "import os; os.chmod('/data/hangar.db', 0o444)", user="root"
        )
        name = self.run("ro", self.image, vol, self.new_env())
        code, seconds, logs = self.wait_exit(name)
        check(code != 0, "a failed migration exited 0")
        self.signals(record, logs, "startup.migration_failed")
        info = self.inspect(vol)
        check(
            info["schema_revision"] == self.start.revision,
            f"a failed migration left revision {info['schema_revision']!r}",
        )
        check(self.app_counts(info) == self.baseline, "a failed migration changed data")
        self.remove(name)
        self.py_inline(
            self.image, vol, "import os; os.chmod('/data/hangar.db', 0o644)", user="root"
        )
        name = self.run("ro", self.image, vol, self.new_env())
        retry = self.wait_healthy(name)
        self.stop(name)
        info = self.inspect(vol)
        check(
            info["schema_revision"] == self.head and self.same_rows(info),
            "retry did not converge",
        )
        record["details"].update(
            exit_code=code,
            failure_detected_seconds=round(seconds, 1),
            retry_to_healthy_seconds=round(retry, 1),
        )

    def kill_once(self, n: int, delay: float) -> dict[str, Any]:
        """Start the new image on a fresh copy of the pre-upgrade backup, kill it after
        ``delay`` seconds, check the database is consistent, and check the next start
        converges. Returns where the kill landed."""
        vol = self.volume(f"kill{n}")
        self.restore(self.pre_upgrade_backup, vol)
        name = self.run("kill", self.image, vol, self.new_env())
        time.sleep(delay)
        self.docker("kill", name, check_rc=False)
        logs = self.logs(name)
        self.remove(name)
        phase = (
            "after"
            if '"schema.migrate.complete"' in logs or '"schema.migrate.current"' in logs
            else "during"
            if any(
                f'"{x}"' in logs
                for x in (
                    "schema.migrate.legacy_reconcile",
                    "schema.migrate.upgrade",
                    "schema.migrate.backup",
                )
            )
            else "before"
        )
        info = self.inspect(vol)
        check(
            info["schema_revision"] in (self.start.revision, self.head),
            f"kill at {delay}s left revision {info['schema_revision']}",
        )
        check(self.same_rows(info), f"kill at {delay}s changed data")
        name = self.run("kill", self.image, vol, self.new_env())
        self.wait_healthy(name)
        self.stop(name)
        after = self.inspect(vol)
        check(
            after["schema_revision"] == self.head and self.same_rows(after),
            f"the start after the kill at {delay}s did not converge",
        )
        self.docker("volume", "rm", "-f", vol, check_rc=False)
        self.volumes.discard(vol)
        return {
            "delay": round(delay, 3),
            "phase": phase,
            "revision": info["schema_revision"],
            "hot_journal": info.get("hot_journal", False),
        }

    def interrupted_killed(self, record: dict[str, Any]) -> None:
        # A coarse sweep finds the window between "not started migrating" and "migrated"; a
        # fine sweep then aims kills inside it. With the small fixture the migration itself
        # takes milliseconds, so a kill may never land mid-transaction: where each kill landed
        # is RECORDED, never assumed. The gate is consistency: every kill leaves the database
        # at its starting revision or at head with the same rows, and the next start converges.
        landed = [self.kill_once(n, d) for n, d in enumerate((0.4, 0.7, 1.0, 1.3, 1.7, 2.2))]
        before = [k["delay"] for k in landed if k["phase"] == "before"]
        after = [k["delay"] for k in landed if k["phase"] != "before"]
        if before and after and max(before) < min(after):
            low, high = max(before), min(after)
            step = (high - low) / 9
            landed += [self.kill_once(len(landed) + i, low + step * (i + 1)) for i in range(8)]
        landed.sort(key=lambda k: k["delay"])
        record["details"]["kills"] = landed
        record["details"]["kills_during_migration"] = sum(k["phase"] == "during" for k in landed)

    def unavailable_path(self, record: dict[str, Any]) -> None:
        vol = self.volume("nopath")
        env = self.new_env(HANGAR_DATABASE_URL="sqlite+aiosqlite:////data/missing-dir/hangar.db")
        name = self.run("nopath", self.image, vol, env)
        code, seconds, logs = self.wait_exit(name)
        check(code != 0, "an unavailable database exited 0")
        self.signals(record, logs, "startup.database_unavailable")
        self.remove(name)
        name = self.run("nopath", self.image, vol, self.new_env())
        self.wait_healthy(name)
        self.stop(name)
        record["details"].update(exit_code=code, failure_detected_seconds=round(seconds, 1))

    def unavailable_locked(self, record: dict[str, Any]) -> None:
        lock = self.name("lock")
        self.docker(
            "run",
            "-d",
            "--name",
            lock,
            "--platform",
            self.platform,
            "-v",
            f"{self.prod}:/data",
            "--entrypoint",
            "python",
            self.image,
            "-c",
            "import sqlite3,time; c=sqlite3.connect('/data/hangar.db', isolation_level=None); "
            "c.execute('BEGIN EXCLUSIVE'); print('locked', flush=True); time.sleep(900)",
        )
        self.containers.add(lock)
        deadline = time.monotonic() + 60
        while "locked" not in self.logs(lock):
            check(time.monotonic() < deadline, "lock holder did not start")
            time.sleep(0.5)
        name = self.run("locked", self.image, self.prod, self.new_env())
        code, seconds, logs = self.wait_exit(name)
        check(code != 0, "a locked database exited 0")
        self.signals(record, logs, "startup.database_unavailable")
        check("locked" in logs, "the reason does not say the database is locked")
        self.remove(name)
        self.remove(lock)
        name = self.run("locked", self.image, self.prod, self.new_env())
        self.wait_healthy(name)
        self.stop(name)
        record["details"].update(exit_code=code, failure_detected_seconds=round(seconds, 1))

    def wrong_key_scenario(self, record: dict[str, Any]) -> None:
        name = self.run(
            "wrongkey", self.image, self.prod, self.new_env(HANGAR_SECRET_KEY=self.wrong_key)
        )
        self.wait_healthy(name)
        self.signals(record, self.logs(name), "startup.credentials_unreadable")
        _, posture = self.http("GET", "/api/v1/access")
        check(posture["credentials"]["unreadable"] == 1, f"posture {posture['credentials']}")
        check("unreadable-credentials" in {w["code"] for w in posture["warnings"]}, "no warning")
        status, body = self.http("GET", f"/api/v1/providers/{seeding.LIVE_ID}/repos")
        check(status == 409 and "HANGAR_SECRET_KEY" in json.dumps(body), f"live action → {status}")
        self.stop(name)
        self.remove(name)
        before = self.inspect(self.prod)
        name = self.run("rightkey", self.image, self.prod, self.new_env())
        self.wait_healthy(name)
        _, posture = self.http("GET", "/api/v1/access")
        check(posture["credentials"]["unreadable"] == 0, "the right key did not restore usability")
        self.stop(name)
        check(
            self.inspect(self.prod)["content_sha256"] == before["content_sha256"],
            "the wrong-key start changed stored data",
        )

    def restore_clean(self, record: dict[str, Any]) -> None:
        start = time.monotonic()
        prod = self.run("new", self.image, self.prod, self.new_env())
        self.wait_healthy(prod)
        backup, backup_s = self.backup(prod)
        self.stop(prod)
        manifest = json.loads(Path(f"{backup}.json").read_text())
        drill = self.volume("drill")
        self.drill = drill
        restore_s = self.restore(backup, drill)
        env = self.new_env(
            HANGAR_ACCESS_MODE="forward-auth",
            HANGAR_FORWARD_AUTH_ALLOWED_USER="operator",
            HANGAR_TRUSTED_PROXY_SECRET=self.proxy_secret,
            HANGAR_ISOLATE_PROVIDERS="true",
        )
        # The container binds 0.0.0.0 behind a 127.0.0.1-only publish, so the public-bind
        # acknowledgement stays; forward-auth with the proxy secret is the access boundary.
        name = self.run("drill", self.image, drill, env)
        healthy_s = self.wait_healthy(name)
        h = {"Remote-User": "operator", "X-Hangar-Proxy-Secret": self.proxy_secret}
        info = self.inspect(drill)
        check(info["counts"] == manifest["counts"], "restored counts differ from the backup")
        anon, _ = self.http("GET", "/api/v1/providers")
        check(anon in (401, 403), f"anonymous request → {anon}")
        wrong, _ = self.http("GET", "/api/v1/providers", headers={"Remote-User": "operator"})
        check(wrong in (401, 403), f"identity without the proxy secret → {wrong}")
        self.verify_api_state(record, headers=h)
        _, posture = self.http("GET", "/api/v1/access", headers=h)
        check(
            "provider-isolation" in {w["code"] for w in posture["warnings"]}, "no isolation warning"
        )
        self.signals(record, self.logs(name), "startup.provider_isolation")
        status, _ = self.http("GET", f"/api/v1/providers/{seeding.LIVE_ID}/repos", headers=h)
        check(status == 409, f"isolated live listing → {status}")
        status, _ = self.http("DELETE", f"/api/v1/providers/{seeding.LIVE_ID}", headers=h)
        check(status == 409, f"isolated connection removal → {status}")
        _, before = self.http("GET", "/api/v1/providers/audit?limit=500", headers=h)
        status, _ = self.http(
            "POST",
            "/api/v1/repos/gh-main/dotfiles/checks/license/remediate",
            {"kind": "config_pr"},
            headers=h,
        )
        check(status == 200, f"demo remediation on the drill → {status}")
        _, after = self.http("GET", "/api/v1/providers/audit?limit=500", headers=h)

        # ``timestamp`` is rendered relative to now and can roll over between the two reads.
        def stored(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [{k: v for k, v in e.items() if k != "timestamp"} for e in entries]

        check(
            len(after) == len(before) + 1 and stored(after[1:]) == stored(before),
            "audit continuity broken",
        )
        check(after[0]["actor"] == "operator", f"audit actor {after[0]['actor']}")
        self.stop(name)
        record["details"].update(
            backup_seconds=round(backup_s, 1),
            restore_seconds=round(restore_s, 1),
            restore_to_healthy_seconds=round(healthy_s, 1),
            recovery_total_seconds=round(time.monotonic() - start, 1),
            counts=manifest["counts"],
        )

    def newer_revision(self, record: dict[str, Any]) -> None:
        self.py_inline(
            self.image,
            self.drill,
            "import sqlite3; c=sqlite3.connect('/data/hangar.db'); "
            f"c.execute(\"UPDATE alembic_version SET version_num='{NEWER_REVISION}'\"); c.commit()",
        )
        before = self.inspect(self.drill)
        name = self.run("newer", self.image, self.drill, self.new_env())
        code, seconds, logs = self.wait_exit(name)
        check(code != 0, "an unknown revision exited 0")
        self.signals(record, logs, "startup.migration_failed")
        check("does not know" in logs, "the refusal does not name the unknown revision")
        check(
            self.inspect(self.drill)["content_sha256"] == before["content_sha256"],
            "the refused start changed the database",
        )
        record["details"].update(exit_code=code, failure_detected_seconds=round(seconds, 1))

    def rollback(self, record: dict[str, Any]) -> None:
        vol = self.volume("rollback")
        restore_s = self.restore(self.pre_upgrade_backup, vol, image=self.previous)
        name = self.run("rollback", self.previous, vol, self.previous_env())
        seconds = self.wait_healthy(name)
        status, providers = self.http("GET", "/api/v1/providers")
        check(status == 200, f"{self.release} providers → {status}")
        self.stop(name)
        info = self.inspect(vol)
        check(
            info["schema_revision"] == self.start.revision,
            f"rollback volume is at revision {info['schema_revision']!r}, "
            f"expected {self.start.revision!r}",
        )
        check(self.app_counts(info) == self.baseline, "rollback lost or gained rows")
        record["details"].update(
            restore_seconds=round(restore_s, 1), previous_to_healthy_seconds=round(seconds, 1)
        )

    def image_only_downgrade(self, record: dict[str, Any]) -> None:
        """Observation, not an assertion: what the starting release does on an upgraded volume."""
        name = self.run("downgrade", self.previous, self.prod, self.previous_env())
        if self.start.legacy:
            why = (
                "it cannot see the Alembic stamp or the newer columns, so it neither refuses "
                "nor migrates"
            )
        elif self.upgrade_plan().migrates:
            why = f"the volume is at {self.head}, a revision {self.release} does not know"
        else:
            why = f"the volume is still at {self.head}, the revision {self.release} stamps"
        try:
            seconds = self.wait_healthy(name)
            record["details"]["observed"] = (
                f"{self.release} started on the upgraded volume in {seconds:.1f}s ({why}). "
                "Unsupported (docs/operations/upgrade-rollback.md)."
            )
        except ScenarioFailed as exc:
            record["details"]["observed"] = f"{self.release} did not start ({why}): {exc}"[:500]
        self.remove(name)

    # --- driver ----------------------------------------------------------------------------

    def execute(self) -> int:
        self.report.mkdir(parents=True, exist_ok=True)
        self.backups.mkdir(parents=True, exist_ok=True)
        started = utc()
        try:
            ok = self.scenario("setup", self.setup)
            ok = ok and self.scenario("seed-previous", self.seed_previous)
            ok = ok and self.scenario("backup-pre-upgrade", self.backup_pre_upgrade)
            if ok and self.scenario("upgrade-1", self.upgrade_1):
                self.scenario("restart-noop", self.restart_noop)
            if ok:
                self.scenario("upgrade-2", self.upgrade_2)
                self.scenario("interrupted-migration-readonly", self.interrupted_readonly)
                self.scenario("interrupted-migration-killed", self.interrupted_killed)
                self.scenario("database-unavailable-path", self.unavailable_path)
                self.scenario("database-unavailable-locked", self.unavailable_locked)
                self.scenario("wrong-key", self.wrong_key_scenario)
                if self.scenario("restore-clean-instance", self.restore_clean):
                    self.scenario("newer-revision-refused", self.newer_revision)
                self.scenario("rollback", self.rollback)
                self.scenario("image-only-downgrade", self.image_only_downgrade, gating=False)
        finally:
            self.cleanup()
        # Container logs and backups are uploaded as an artifact: no generated secret may be
        # in any of them (the backups hold ciphertext only; the key never leaves the env files).
        self.scenario("artifacts-secret-free", self.artifacts_secret_free)
        passed = self.verdict()
        self.write_report(started, passed)
        return 0 if passed else 1

    def verdict(self) -> bool:
        """The run passes when no scenario failed and all ran. A not-applicable scenario is
        listed, never counted as a pass; only the read-only interrupted migration may be one,
        and only when the start is already at the image's head (nothing to migrate)."""
        not_applicable = {s["name"] for s in self.scenarios if s["result"] == "not-applicable"}
        allowed = (
            {"interrupted-migration-readonly"}
            if self.plan is not None and not self.plan.migrates
            else set()
        )
        return (
            all(s["result"] != "fail" for s in self.scenarios)
            and len(self.scenarios) >= 14
            and not_applicable <= allowed
        )

    def artifacts_secret_free(self, record: dict[str, Any]) -> None:
        secrets_ = [x.encode() for x in (self.key, self.wrong_key, self.proxy_secret) if x]
        check(len(secrets_) == 3, "the run did not generate its secrets")
        files = [f for f in self.report.rglob("*") if f.is_file()]
        leaked = [
            str(f.relative_to(self.report))
            for f in files
            if any(x in f.read_bytes() for x in secrets_)
        ]
        check(not leaked, f"a generated secret appears in {leaked}")
        record["details"]["files_scanned"] = len(files)

    def cleanup(self) -> None:
        for name in sorted(self.containers):
            self.remove(name)
        for vol in sorted(self.volumes):
            self.docker("volume", "rm", "-f", vol, check_rc=False)
        for f in self.tmp.iterdir():
            f.unlink()
        self.tmp.rmdir()

    def write_report(self, started: str, passed: bool) -> None:
        doc = {
            "result": "pass" if passed else "fail",
            "image": self.image,
            "previous": self.previous,
            "from": self.release,
            "start_revision": self.start.revision,
            "platform": self.platform,
            "revision": os.environ.get("GITHUB_SHA"),  # the tree the image was built from
            "head": os.environ.get("HEAD_SHA"),  # the pull request's head commit
            "run": (
                f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}"
                f"/actions/runs/{os.environ['GITHUB_RUN_ID']}"
                if os.environ.get("GITHUB_RUN_ID")
                else None
            ),
            "started_at": started,
            "finished_at": utc(),
            "scenarios": self.scenarios,
        }
        text = json.dumps(doc, indent=2)
        for secret in (self.key, self.wrong_key, self.proxy_secret):
            if secret:
                check(secret not in text, "a secret reached the report")
        (self.report / "rehearsal-report.json").write_text(text + "\n")
        ids = self.scenarios[0]["details"] if self.scenarios else {}
        lines = [
            f"# Upgrade & recovery rehearsal from {self.release} — {doc['result'].upper()}",
            "",
            f"- image: `{self.image}` · previous ({self.release}, revision "
            f"`{self.start.revision or 'pre-Alembic'}`): `{self.previous}` · platform: "
            f"`{self.platform}`",
            f"- revision: `{doc['revision']}` · head: `{doc['head']}` · run: {doc['run']}",
            f"- image ID: `{ids.get('image_id')}` · previous image ID: "
            f"`{ids.get('previous_image_id')}` · packaged head: `{ids.get('packaged_head')}`",
            "",
            "| Scenario | Result | Seconds | Signals | Key timings |",
            "|---|---|---|---|---|",
        ]
        for s in self.scenarios:
            timings = ", ".join(
                f"{k}={v}" for k, v in s["details"].items() if k.endswith("_seconds")
            )
            lines.append(
                f"| {s['name']} | {s['result']} | {s['elapsed_seconds']} | "
                f"{', '.join(s['signals']) or '—'} | {timings or '—'} |"
            )
        for s in self.scenarios:
            if "error" in s:
                lines += ["", f"## {s['name']} failed", "", "```", s["error"], "```"]
            if s["details"].get("observed"):
                lines += ["", f"## {s['name']}", "", s["details"]["observed"]]
            if s["details"].get("not_applicable"):
                lines += [
                    "",
                    f"## {s['name']} (not applicable)",
                    "",
                    s["details"]["not_applicable"],
                ]
        kills = next(
            (
                s["details"].get("kills")
                for s in self.scenarios
                if s["name"] == "interrupted-migration-killed"
            ),
            None,
        )
        if kills:
            during = sum(k["phase"] == "during" for k in kills)
            lines += [
                "",
                "## Kill points",
                "",
                f"{during} of {len(kills)} kills landed during the migration (between the "
                "pre-migration backup and the commit).",
                "",
                "| delay (s) | phase reached | revision after the kill | hot journal |",
                "|---|---|---|---|",
            ]
            lines += [
                f"| {k['delay']} | {k['phase']} | {k['revision']} | {k['hot_journal']} |"
                for k in kills
            ]
        md = "\n".join(lines) + "\n"
        (self.report / "rehearsal-report.md").write_text(md)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a") as fh:
                fh.write(md)
        print(md)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    starts = seeding.load_starts()
    parser.add_argument("--image", required=True)
    parser.add_argument(
        "--from", dest="start", required=True, choices=sorted(starts), help="starting release"
    )
    parser.add_argument("--previous", required=True, help="the starting release's pinned image")
    parser.add_argument("--platform", required=True, choices=["linux/amd64", "linux/arm64"])
    parser.add_argument("--port", type=int, default=18090)
    parser.add_argument("--report-dir", type=Path, default=Path("rehearsal-report"))
    args = parser.parse_args()
    start = starts[args.start]
    if args.previous != start.image:
        # The report names the start; evidence bound to another image would be mislabelled.
        parser.error(f"--previous must be {args.start}'s pinned image {start.image}")
    return Rehearsal(
        args.image, args.previous, args.platform, args.port, args.report_dir.resolve(), start
    ).execute()


if __name__ == "__main__":
    sys.exit(main())
