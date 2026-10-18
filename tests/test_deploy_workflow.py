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
BASH = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git/bin/bash.exe"


def run_step(name, home, stubs="", **env):
    return subprocess.run(
        [str(BASH) if os.name == "nt" and BASH.is_file() else "bash",
         "-e", "-o", "pipefail", "-c", stubs + "\n" + STEPS[name]["run"]],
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
    assert list(STEPS).index("Check health endpoints") < list(STEPS).index(
        "Install host Telegram service"
    ) < list(STEPS).index("Start host Telegram service")


@pytest.mark.parametrize(
    ("name", "command"),
    [
        ("Pull latest main", "git switch main\ngit pull --ff-only origin main\n"),
        ("Stop legacy Telegram container", "docker compose --profile telegram stop telegram\n"),
        ("Build Docker image", "docker compose build --no-cache\n"),
        ("Deploy application", "docker compose up -d --wait --wait-timeout 180\n"),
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
        'cd() { :; }; docker() { echo "$BINDING"; }; '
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
        'cd() { :; }; docker() { echo "127.0.0.1:8000"; }; '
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
        'cd() { :; }; docker() { echo "127.0.0.1:8000"; }; curl() { return 7; }',
    )
    assert result.returncode == 7


def test_prepare_host_telegram_runtime_stops_service_and_installs_dependencies(tmp_path):
    script = STEPS["Prepare host Telegram runtime"]["run"]
    assert "systemctl --user stop eclipsis-telegram.service" in script
    assert ".venv/bin/python -m pip install -r requirements.txt" in script
    assert "XDG_RUNTIME_DIR" in script
    assert "DBUS_SESSION_BUS_ADDRESS" in script


def test_install_host_telegram_service_copies_unit_to_user_config(tmp_path):
    result = run_step(
        "Install host Telegram service",
        tmp_path,
        'cd() { :; }; systemctl() { printf "systemctl %s\\n" "$*"; }',
    )
    source = Path(__file__).resolve().parents[1] / "deploy/eclipsis-telegram.service"
    installed = tmp_path / ".config" / "systemd" / "user" / source.name
    assert result.returncode == 0, result.stderr
    assert installed.read_text() == source.read_text()
    dropin_source = source.parent / "92-gemini-usage.conf"
    dropin_installed = installed.parent / "eclipsis-telegram.service.d" / dropin_source.name
    assert dropin_installed.read_text() == dropin_source.read_text()
    assert "GEMINI_SEARCH_RESERVATION=3" in dropin_installed.read_text()
    if os.name != "nt":
        assert dropin_installed.stat().st_mode & 0o777 == 0o600
    assert "systemctl --user daemon-reload" in result.stdout


@pytest.mark.parametrize(
    ("binding", "backend_url"),
    [
        ("0.0.0.0:8000", "http://127.0.0.1:8000"),
        ("192.168.0.178:8000", "http://192.168.0.178:8000"),
        ("[::]:8001", "http://[::1]:8001"),
    ],
)
def test_host_telegram_start_requires_gui_and_uses_published_api_port(
    tmp_path, binding, backend_url,
):
    (tmp_path / "eclipsis").mkdir()
    result = run_step(
        "Start host Telegram service",
        tmp_path,
        'cd() { :; }; '
        'docker() { echo "$BINDING"; }; '
        'systemctl() { if [[ "$*" == "--user show-environment" ]]; then '
        'printf "DISPLAY=:0\\nWAYLAND_DISPLAY=wayland-0\\n"; '
        'else printf "systemctl %s\\n" "$*"; fi; }',
        BINDING=binding,
    )
    assert result.returncode == 0, result.stderr
    assert f"systemctl --user set-environment BACKEND_BASE_URL={backend_url}" in result.stdout
    assert "systemctl --user restart eclipsis-telegram.service" in result.stdout


def test_host_telegram_start_fails_when_gui_environment_is_missing(tmp_path):
    (tmp_path / "eclipsis").mkdir()
    result = run_step(
        "Start host Telegram service",
        tmp_path,
        'cd() { :; }; docker() { echo "127.0.0.1:8000"; }; '
        'systemctl() { if [[ "$*" == "--user show-environment" ]]; then '
        'printf "LANG=C.UTF-8\\n"; fi; }',
    )
    assert result.returncode != 0
    assert "systemd user manager has no GUI display environment" in result.stderr


def test_host_telegram_service_runs_from_host_venv_and_inherits_gui_environment():
    service = (
        Path(__file__).resolve().parents[1] / "deploy/eclipsis-telegram.service"
    ).read_text()
    assert "WorkingDirectory=%h/eclipsis" in service
    assert "ExecStart=%h/eclipsis/.venv/bin/python -u telegram_bot.py" in service
    assert "BACKEND_BASE_URL=" not in service
    assert "DISPLAY=" not in service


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


@pytest.mark.parametrize("name,step", STEPS.items())
def test_workflow_shell_steps_have_valid_bash_syntax(name, step):
    if "run" not in step:
        return
    result = subprocess.run(
        [str(BASH) if os.name == "nt" and BASH.is_file() else "bash", "-n", "-c", step["run"]],
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, f"{name}: {result.stderr}"
