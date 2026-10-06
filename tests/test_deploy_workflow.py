import os
from pathlib import Path
import subprocess

import pytest
import yaml


WORKFLOW = yaml.load(
    (Path(__file__).resolve().parents[1] / ".github/workflows/deploy.yml").read_text(),
    Loader=yaml.BaseLoader,
)
STEPS = {step["name"]: step for step in WORKFLOW["jobs"]["deploy"]["steps"]}


def run_step(name, home, stubs="", **env):
    return subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", stubs + "\n" + STEPS[name]["run"]],
        env={**os.environ, "HOME": str(home), "RUN_URL": "https://github.com/example/run", **env},
        text=True,
        capture_output=True,
    )


def test_deploy_workflow_security_and_trigger():
    assert WORKFLOW["on"] == {"push": {"branches": ["main"]}}
    assert WORKFLOW["permissions"] == {"contents": "read"}
    assert WORKFLOW["jobs"]["deploy"]["runs-on"] == ["self-hosted", "linux", "ARM64"]
    assert WORKFLOW["concurrency"]["cancel-in-progress"] == "false"
    assert STEPS["Checkout code"]["with"]["persist-credentials"] == "false"
    assert STEPS["Log deployment failure"]["if"] == "${{ failure() }}"
    assert "if" not in STEPS["Log successful deployment"]


@pytest.mark.parametrize(
    ("name", "command"),
    [
        ("Pull latest main", "git switch main\ngit pull --ff-only origin main\n"),
        ("Build Docker image", "docker compose --profile telegram build --no-cache\n"),
        ("Deploy application", "docker compose --profile telegram up -d --wait --wait-timeout 180\n"),
    ],
)
def test_deployment_commands_use_persistent_clone(tmp_path, name, command):
    (tmp_path / "eclipsis").mkdir()
    result = run_step(
        name,
        tmp_path,
        'git() { printf "git %s\\n" "$*"; }; '
        'docker() { printf "docker %s\\n" "$*"; }; '
        'cd() { builtin cd "$@" && test "$PWD" = "$HOME/eclipsis"; }',
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == command


@pytest.mark.parametrize(
    ("binding", "expected"),
    [
        ("0.0.0.0:8000", "127.0.0.1:8000"),
        ("127.0.0.1:8001", "127.0.0.1:8001"),
        ("192.168.0.178:8000", "192.168.0.178:8000"),
        ("[::]:8000", "[::1]:8000"),
    ],
)
def test_health_checks_use_published_port(tmp_path, binding, expected):
    (tmp_path / "eclipsis").mkdir()
    result = run_step(
        "Check health endpoints",
        tmp_path,
        'docker() { echo "$BINDING"; }; '
        'curl() { echo "${@: -1}" >&2; printf 200; }',
        BINDING=binding,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr.splitlines() == [
        f"http://{expected}/health",
        f"http://{expected}/db-check",
    ]


@pytest.mark.parametrize("status", ["301", "204", "500", "000"])
@pytest.mark.parametrize("endpoint", ["health", "db-check"])
def test_health_checks_reject_non_200(tmp_path, status, endpoint):
    (tmp_path / "eclipsis").mkdir()
    result = run_step(
        "Check health endpoints",
        tmp_path,
        'docker() { echo "127.0.0.1:8000"; }; '
        'curl() { if [[ "${@: -1}" == */"$ENDPOINT" ]]; then '
        'printf "%s" "$STATUS"; else printf 200; fi; }',
        STATUS=status,
        ENDPOINT=endpoint,
    )
    assert result.returncode != 0
    assert f"/{endpoint} returned HTTP {status}" in result.stderr


def test_health_checks_fail_on_connection_error(tmp_path):
    (tmp_path / "eclipsis").mkdir()
    result = run_step(
        "Check health endpoints",
        tmp_path,
        'docker() { echo "127.0.0.1:8000"; }; curl() { return 7; }',
    )
    assert result.returncode == 7


def test_deployment_logs_append_success_and_failure(tmp_path):
    deployment = tmp_path / "eclipsis"
    deployment.mkdir()
    log = deployment / "deploy.log"
    log.write_text("previous deployment\n")
    for name in ["Log successful deployment", "Log deployment failure"]:
        result = run_step(name, tmp_path, 'git() { echo deployed-sha; }')
        assert result.returncode == 0, result.stderr
    lines = log.read_text().splitlines()
    assert lines[0] == "previous deployment"
    assert "SUCCESS deployed deployed-sha" in lines[1]
    assert "ERROR deployment failed" in lines[2]
    assert all("https://github.com/example/run" in line for line in lines[1:])
