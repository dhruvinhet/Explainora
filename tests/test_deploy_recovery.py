"""The Oracle deploy script must never leave production in maintenance mode.

A stub ``docker`` binary records every call so each failure path can be
exercised without a container engine.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_DIR = ROOT / "deploy" / "oracle"

FAKE_DOCKER = r"""#!/usr/bin/env bash
log="${FAKE_DOCKER_LOG:?}"
args="$*"
maintenance="$(grep -E '^MAINTENANCE_MODE=' env/production.env 2>/dev/null | tail -1 | cut -d= -f2)"
echo "${args} | IMAGE=${IMAGE:-} | MAINTENANCE=${maintenance:-unset}" >> "${log}"
case "${args}" in
  *" ps -q web"*) echo web-container ;;
  *" ps -q worker"*) echo worker-container ;;
  *"ps --services --status running"*) echo web ;;
  "exec web-container"*healthz*) [[ "${FAKE_LIVENESS:-ok}" == ok ]] ;;
  "exec web-container"*readyz*) [[ "${FAKE_READINESS:-ok}" == ok ]] ;;
  inspect*) echo "${FAKE_WORKER_HEALTH:-healthy}" ;;
  *" pull"*) [[ "${FAKE_PULL:-ok}" == ok ]] ;;
  *) exit 0 ;;
esac
"""


@pytest.fixture
def release_dir(tmp_path):
    if not shutil.which("bash"):
        pytest.skip("bash is required")
    target = tmp_path / "pencilvid"
    target.mkdir()
    for name in ("deploy.sh", "maintenance.sh", "compose.yaml"):
        shutil.copy2(DEPLOY_DIR / name, target / name)
    # The release workflow installs both scripts with mode 700.
    for name in ("deploy.sh", "maintenance.sh"):
        (target / name).chmod(0o700)
    (target / "env").mkdir()
    (target / "env" / "production.env").write_text("APP_ENV=production\nMAINTENANCE_MODE=1\n")
    (target / ".last-image").write_text("ghcr.io/example/pencilvid:old")
    (target / ".deployment.env").write_text("IMAGE=ghcr.io/example/pencilvid:old\nAPP_VERSION=old\nAPP_DOMAIN=example.com\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    sleep = bin_dir / "sleep"
    sleep.write_text("#!/usr/bin/env bash\nexit 0\n")
    sleep.chmod(sleep.stat().st_mode | stat.S_IEXEC)
    return target, bin_dir, tmp_path / "docker.log"


def _deploy(release_dir, **fake_env):
    target, bin_dir, log = release_dir
    env = dict(os.environ)
    env.update({
        "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
        "FAKE_DOCKER_LOG": str(log),
        "IMAGE": "ghcr.io/example/pencilvid:new",
        "APP_VERSION": "new",
        "APP_DOMAIN": "example.com",
        **fake_env,
    })
    result = subprocess.run(
        ["bash", str(target / "deploy.sh")], env=env, cwd=target,
        capture_output=True, text=True, timeout=60,
    )
    return result, target, log.read_text() if log.exists() else ""


def _maintenance(target: Path) -> str:
    return [line for line in (target / "env" / "production.env").read_text().splitlines()
            if line.startswith("MAINTENANCE_MODE=")][-1]


def test_successful_release_leaves_maintenance_and_records_image(release_dir):
    result, target, _ = _deploy(release_dir)
    assert result.returncode == 0, result.stderr
    assert _maintenance(target) == "MAINTENANCE_MODE=0"
    assert (target / ".last-image").read_text() == "ghcr.io/example/pencilvid:new"


@pytest.mark.parametrize("failure", [
    {"FAKE_READINESS": "fail"},
    {"FAKE_LIVENESS": "fail"},
    {"FAKE_WORKER_HEALTH": "unhealthy"},
    {"FAKE_PULL": "fail"},
])
def test_failed_release_restores_previous_release_and_leaves_maintenance(release_dir, failure):
    result, target, log = _deploy(release_dir, **failure)
    assert result.returncode != 0
    assert _maintenance(target) == "MAINTENANCE_MODE=0"
    assert "IMAGE=ghcr.io/example/pencilvid:old" in (target / ".deployment.env").read_text()
    assert (target / ".last-image").read_text() == "ghcr.io/example/pencilvid:old"
    assert "up -d --no-deps web worker | IMAGE=ghcr.io/example/pencilvid:old" in log
    # The final web restart runs on the restored release with maintenance off.
    assert log.strip().splitlines()[-1].endswith(
        "up -d --no-deps --force-recreate web | IMAGE=ghcr.io/example/pencilvid:old | MAINTENANCE=0"
    )


def test_first_release_failure_still_leaves_maintenance(release_dir):
    target, _, _ = release_dir
    (target / ".last-image").unlink()
    (target / ".deployment.env").unlink()
    result, target, log = _deploy(release_dir, FAKE_READINESS="fail")
    assert result.returncode != 0
    assert _maintenance(target) == "MAINTENANCE_MODE=0"
    assert "--no-deps web worker" not in log


def test_release_workflow_dry_runs_migrations_before_maintenance_and_recovers():
    import yaml

    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text())
    jobs = workflow["jobs"]
    dry_run_steps = " ".join(str(step.get("run", "")) for step in jobs["migration-dry-run"]["steps"])
    assert "supabase db push --dry-run" in dry_run_steps
    assert jobs["maintenance"]["needs"] == "migration-dry-run"
    push_steps = " ".join(str(step.get("run", "")) for step in jobs["database"]["steps"])
    assert "--dry-run" not in push_steps and "supabase db push" in push_steps
    recover = jobs["recover"]
    assert set(recover["needs"]) == {"maintenance", "database", "deploy"}
    assert "always()" in recover["if"]
    assert any("maintenance.sh off" in str(step.get("run", "")) for step in recover["steps"])
