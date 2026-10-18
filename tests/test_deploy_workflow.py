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
FLAGS = {
    "api_changed", "telegram_changed", "requirements_changed",
    "systemd_changed", "shared_changed", "skip_deploy",
}


def run_step(name, home, stubs="", **env):
    return subprocess.run(
        [str(BASH) if os.name == "nt" and BASH.is_file() else "bash",
         "-e", "-o", "pipefail", "-c", stubs + "\n" + STEPS[name]["run"]],
        env={
            **os.environ,
            "HOME": str(home),
            "RUN_URL": "https://github.com/example/run",
            "DEPLOY_SHA": "a" * 40,
            **env,
        },
        text=True,
        capture_output=True,
    )


def git(repository, *args):
    result = subprocess.run(
        ["git", "-C", str(repository), *args], text=True, capture_output=True, check=True,
    )
    return result.stdout.strip()


def commit_files(repository, files):
    for name, content in files.items():
        path = repository / name
        if content is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
    git(repository, "add", ".")
    git(repository, "commit", "-qm", "Test deployment change")
    return git(repository, "rev-parse", "HEAD")


@pytest.fixture
def deployment_repo(tmp_path):
    repository = tmp_path / "eclipsis"
    repository.mkdir()
    git(repository, "init", "-q")
    git(repository, "config", "user.email", "test@example.com")
    git(repository, "config", "user.name", "Deployment test")
    # Fetch locally without needing network access or a second clone.
    git(repository, "remote", "add", "origin", str(repository))
    base = commit_files(repository, {"README.md": "Initial docs", "main.py": "# Initial API"})
    (repository / ".git/eclipsis-deployed-sha").write_text(base + "\n")
    return repository


def detect_changes(repository, sha):
    output = repository.parent / "outputs"
    output.write_text("")
    result = run_step(
        "Detect deployment changes", repository.parent,
        DEPLOY_SHA=sha, GITHUB_OUTPUT=str(output),
    )
    assert result.returncode == 0, result.stderr
    return dict(line.split("=", 1) for line in output.read_text().splitlines())


def selected_steps(outputs):
    selected = []
    for name, step in STEPS.items():
        if name in {"Checkout code", "Detect deployment changes", "Log deployment failure"}:
            continue
        source, operator, value = step["if"].split()
        assert source.startswith("steps.changes.outputs.")
        assert value == "'true'"
        assert operator in {"==", "!="}
        matches = outputs[source.rsplit(".", 1)[1]] == "true"
        if matches == (operator == "=="):
            selected.append(name)
    return selected


@pytest.mark.parametrize(
    ("files", "enabled"),
    [
        ({"docs/guide.md": "Docs", "tests/test_example.py": "# Test"}, {"skip_deploy"}),
        ({"main.py": "# Changed API"}, {"api_changed"}),
        ({"routes/new.py": "# Route", "prices/new.py": "# Prices"}, {"api_changed"}),
        ({"Dockerfile": "# Image"}, {"api_changed"}),
        ({"telegram_bot.py": "# Bot", "services/telegram_actions.py": "# Actions"}, {"telegram_changed"}),
        ({"models.py": "# Shared"}, {"shared_changed", "api_changed", "telegram_changed"}),
        ({"logging_config.py": "# Shared logging"}, {"shared_changed", "api_changed", "telegram_changed"}),
        ({"services/core.py": "# Shared"}, {"shared_changed", "api_changed", "telegram_changed"}),
        ({"config/unknown.toml": "# Config"}, {"shared_changed", "api_changed", "telegram_changed"}),
        ({"compose.yml": "# Compose"}, {"shared_changed", "api_changed", "telegram_changed"}),
        ({"requirements.txt": "# Dependencies"}, {
            "requirements_changed", "shared_changed", "api_changed", "telegram_changed",
        }),
        ({"deploy/eclipsis-telegram.service": "# Unit"}, {"systemd_changed", "telegram_changed"}),
        ({"deploy/92-gemini-usage.conf": "# Drop-in"}, {"systemd_changed", "telegram_changed"}),
        ({".github/workflows/deploy.yml": "# Deploy"}, FLAGS - {"skip_deploy"}),
        ({"unknown\nruntime.py": "# Unknown filename"}, {
            "shared_changed", "api_changed", "telegram_changed",
        }),
    ],
)
def test_change_classification(deployment_repo, files, enabled):
    sha = commit_files(deployment_repo, files)
    outputs = detect_changes(deployment_repo, sha)
    assert set(outputs) == FLAGS
    assert {name for name, value in outputs.items() if value == "true"} == enabled


@pytest.mark.parametrize("baseline", [None, "invalid", "b" * 40])
def test_missing_or_unavailable_baseline_deploys_everything(deployment_repo, baseline):
    marker = deployment_repo / ".git/eclipsis-deployed-sha"
    if baseline is None:
        marker.unlink()
    else:
        marker.write_text(baseline)
    outputs = detect_changes(deployment_repo, git(deployment_repo, "rev-parse", "HEAD"))
    assert {name for name, value in outputs.items() if value == "true"} == FLAGS - {"skip_deploy"}


def test_diff_includes_previously_undeployed_changes(deployment_repo):
    commit_files(deployment_repo, {"telegram_bot.py": "# Previously failed deployment"})
    sha = commit_files(deployment_repo, {"main.py": "# Latest API"})
    outputs = detect_changes(deployment_repo, sha)
    assert outputs["api_changed"] == outputs["telegram_changed"] == "true"


def test_partial_deployment_followed_by_revert_forces_full_retry(deployment_repo):
    sha = commit_files(deployment_repo, {"main.py": "# Failed version"})
    detect_changes(deployment_repo, sha)
    sha = commit_files(deployment_repo, {
        "main.py": "# Initial API", "README.md": "Docs after reverting failed version",
    })
    outputs = detect_changes(deployment_repo, sha)
    assert {name for name, value in outputs.items() if value == "true"} == FLAGS - {"skip_deploy"}


def test_rename_out_of_runtime_paths_is_not_skipped(deployment_repo):
    git(deployment_repo, "mv", "main.py", "README_API.md")
    git(deployment_repo, "commit", "-qm", "Move runtime file")
    outputs = detect_changes(deployment_repo, git(deployment_repo, "rev-parse", "HEAD"))
    assert outputs["api_changed"] == "true"
    assert outputs["skip_deploy"] == "false"


def test_deleted_runtime_file_is_not_skipped(deployment_repo):
    sha = commit_files(deployment_repo, {"main.py": None})
    assert detect_changes(deployment_repo, sha)["api_changed"] == "true"


def test_checkout_uses_triggering_sha_even_when_main_has_advanced(deployment_repo):
    sha = commit_files(deployment_repo, {"main.py": "# Triggering version"})
    commit_files(deployment_repo, {"main.py": "# Newer version"})
    outputs = detect_changes(deployment_repo, sha)
    assert outputs["api_changed"] == "true"
    result = run_step("Checkout deployment SHA", deployment_repo.parent, DEPLOY_SHA=sha)
    assert result.returncode == 0, result.stderr
    assert git(deployment_repo, "rev-parse", "HEAD") == sha
    assert (deployment_repo / "main.py").read_text() == "# Triggering version"


def test_detection_fails_before_deploying_dirty_tracked_files(deployment_repo):
    (deployment_repo / "main.py").write_text("# Local modification")
    result = run_step(
        "Detect deployment changes", deployment_repo.parent,
        DEPLOY_SHA=git(deployment_repo, "rev-parse", "HEAD"),
        GITHUB_OUTPUT=str(deployment_repo.parent / "outputs"),
    )
    assert result.returncode != 0


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"README.md": "Updated docs"}, {"Skip non-runtime deployment"}),
        ({"main.py": "# API"}, {
            "Checkout deployment SHA", "Build Docker image", "Deploy application",
            "Check health endpoints", "Log successful deployment",
        }),
        ({"telegram_bot.py": "# Bot"}, {
            "Stop legacy Telegram container", "Stop host Telegram service",
            "Checkout deployment SHA", "Check health endpoints",
            "Start host Telegram service", "Log successful deployment",
        }),
        ({"deploy/92-gemini-usage.conf": "# Drop-in"}, {
            "Stop legacy Telegram container", "Stop host Telegram service",
            "Checkout deployment SHA", "Check health endpoints",
            "Install host Telegram service", "Start host Telegram service",
            "Log successful deployment",
        }),
        ({"requirements.txt": "# Dependencies"}, {
            "Stop legacy Telegram container", "Stop host Telegram service",
            "Checkout deployment SHA", "Refresh host dependencies", "Build Docker image",
            "Deploy application", "Check health endpoints", "Start host Telegram service",
            "Log successful deployment",
        }),
    ],
)
def test_selective_step_paths(deployment_repo, files, expected):
    sha = commit_files(deployment_repo, files)
    assert set(selected_steps(detect_changes(deployment_repo, sha))) == expected


@pytest.mark.parametrize("failure", [False, True])
def test_deployment_records_sha_only_after_verification(deployment_repo, failure):
    marker = deployment_repo / ".git/eclipsis-deployed-sha"
    previous = marker.read_text()
    sha = commit_files(deployment_repo, {"main.py": "# API"})
    outputs = detect_changes(deployment_repo, sha)
    stubs = (
        'docker() { if [[ "$*" == "compose port api 8000" ]]; then '
        'echo 127.0.0.1:8000; fi; }; '
        'curl() { printf "%s" "$HTTP_STATUS"; }'
    )
    for name in selected_steps(outputs):
        result = run_step(
            name, deployment_repo.parent, stubs,
            DEPLOY_SHA=sha, HTTP_STATUS="500" if failure else "200",
        )
        if result.returncode:
            assert failure and name == "Check health endpoints", result.stderr
            break
    assert marker.read_text() == (previous if failure else sha + "\n")
    assert (deployment_repo / ".git/eclipsis-deployment-pending").exists() == failure


def test_skip_logs_message_and_preserves_baseline(deployment_repo):
    marker = deployment_repo / ".git/eclipsis-deployed-sha"
    previous = marker.read_text()
    sha = commit_files(deployment_repo, {"README.md": "Updated docs"})
    for name in selected_steps(detect_changes(deployment_repo, sha)):
        result = run_step(name, deployment_repo.parent, DEPLOY_SHA=sha)
        assert result.returncode == 0, result.stderr
        assert "skipping deployment" in result.stdout
    assert marker.read_text() == previous
    assert not (deployment_repo / ".git/eclipsis-deployment-pending").exists()


def test_deploy_workflow_security_and_trigger():
    assert WORKFLOW["on"] == {"push": {"branches": ["main"]}}
    assert WORKFLOW["permissions"] == {"contents": "read"}
    assert WORKFLOW["jobs"]["deploy"]["runs-on"] == ["self-hosted", "linux", "ARM64"]
    assert WORKFLOW["concurrency"]["cancel-in-progress"] == "false"
    assert STEPS["Checkout code"]["with"]["persist-credentials"] == "false"
    assert STEPS["Log deployment failure"]["if"] == "${{ failure() }}"
    assert WORKFLOW["jobs"]["deploy"]["env"]["DEPLOY_SHA"] == "${{ github.sha }}"
    assert STEPS["Detect deployment changes"]["id"] == "changes"
    assert list(STEPS).index("Stop host Telegram service") < list(STEPS).index(
        "Checkout deployment SHA"
    )
    assert list(STEPS).index("Check health endpoints") < list(STEPS).index(
        "Install host Telegram service"
    ) < list(STEPS).index("Start host Telegram service")


@pytest.mark.parametrize(
    ("name", "command"),
    [
        ("Stop legacy Telegram container", "docker compose --profile telegram stop telegram\n"),
        ("Build Docker image", "docker compose build api\n"),
        ("Deploy application", "docker compose up -d --no-build --wait --wait-timeout 180 api db\n"),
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


def test_host_runtime_stops_before_checkout_and_refreshes_dependencies_selectively():
    script = STEPS["Stop host Telegram service"]["run"]
    assert "systemctl --user stop eclipsis-telegram.service" in script
    assert ".venv/bin/python -m pip install -r requirements.txt" in STEPS[
        "Refresh host dependencies"
    ]["run"]
    assert "XDG_RUNTIME_DIR" in script
    assert "DBUS_SESSION_BUS_ADDRESS" in script


def test_install_host_telegram_service_copies_unit_to_user_config(tmp_path):
    source = Path(__file__).resolve().parents[1] / "deploy/eclipsis-telegram.service"
    deployment = tmp_path / "eclipsis"
    (deployment / "deploy").mkdir(parents=True)
    git(deployment, "init", "-q")
    dropin_source = source.parent / "92-gemini-usage.conf"
    for path in [source, dropin_source]:
        (deployment / "deploy" / path.name).write_text(path.read_text())
    result = run_step(
        "Install host Telegram service",
        tmp_path,
        'systemctl() { printf "systemctl %s\\n" "$*"; }',
    )
    installed = tmp_path / ".config" / "systemd" / "user" / source.name
    assert result.returncode == 0, result.stderr
    assert installed.read_text() == source.read_text()
    dropin_installed = installed.parent / "eclipsis-telegram.service.d" / dropin_source.name
    assert dropin_installed.read_text() == dropin_source.read_text()
    assert "GEMINI_SEARCH_RESERVATION=3" in dropin_installed.read_text()
    if os.name != "nt":
        assert dropin_installed.stat().st_mode & 0o777 == 0o600
    assert "systemctl --user daemon-reload" in result.stdout


def test_systemd_update_removes_deleted_dropins_and_installs_new_ones(deployment_repo):
    base = commit_files(deployment_repo, {
        "deploy/eclipsis-telegram.service": "[Service]\n",
        "deploy/92-gemini-usage.conf": "[Service]\nEnvironment=OLD=true\n",
    })
    (deployment_repo / ".git/eclipsis-deployed-sha").write_text(base + "\n")
    dropins = deployment_repo.parent / ".config/systemd/user/eclipsis-telegram.service.d"
    dropins.mkdir(parents=True)
    (dropins / "92-gemini-usage.conf").write_text("Old managed drop-in")
    (dropins / "local.conf").write_text("Keep local configuration")
    sha = commit_files(deployment_repo, {
        "deploy/92-gemini-usage.conf": None,
        "deploy/eclipsis-telegram.service.d/93-new.conf": "[Service]\nEnvironment=NEW=true\n",
    })
    outputs = detect_changes(deployment_repo, sha)
    assert outputs["systemd_changed"] == outputs["telegram_changed"] == "true"
    assert outputs["api_changed"] == "false"
    result = run_step(
        "Install host Telegram service", deployment_repo.parent,
        'systemctl() { :; }', DEPLOY_SHA=sha,
    )
    assert result.returncode == 0, result.stderr
    assert not (dropins / "92-gemini-usage.conf").exists()
    assert (dropins / "93-new.conf").read_text() == "[Service]\nEnvironment=NEW=true\n"
    assert (dropins / "local.conf").read_text() == "Keep local configuration"


def test_systemd_retry_removes_dropin_from_failed_deployment(deployment_repo):
    base = (deployment_repo / ".git/eclipsis-deployed-sha").read_text()
    sha = commit_files(deployment_repo, {
        "deploy/eclipsis-telegram.service": "[Service]\n",
        "deploy/93-failed.conf": "[Service]\nEnvironment=STALE=true\n",
    })
    detect_changes(deployment_repo, sha)
    # Fail after installation, before the deployment can record success.
    result = run_step(
        "Install host Telegram service", deployment_repo.parent,
        'systemctl() { return 1; }', DEPLOY_SHA=sha,
    )
    assert result.returncode != 0
    assert (deployment_repo / ".git/eclipsis-deployed-sha").read_text() == base
    dropins = deployment_repo.parent / ".config/systemd/user/eclipsis-telegram.service.d"
    assert (dropins / "93-failed.conf").exists()
    (dropins / "local.conf").write_text("Local configuration")
    sha = commit_files(deployment_repo, {"deploy/93-failed.conf": None})
    assert detect_changes(deployment_repo, sha)["systemd_changed"] == "true"
    result = run_step(
        "Install host Telegram service", deployment_repo.parent,
        'systemctl() { :; }', DEPLOY_SHA=sha,
    )
    assert result.returncode == 0, result.stderr
    assert not (dropins / "93-failed.conf").exists()
    assert (dropins / "local.conf").read_text() == "Local configuration"
    assert (deployment_repo / ".git/eclipsis-telegram-dropins").read_bytes() == b""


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
    (deployment / ".git").mkdir()
    log = deployment / "deploy.log"
    log.write_text("previous deployment\n")
    for name in ["Log successful deployment", "Log deployment failure"]:
        result = run_step(
            name, tmp_path,
            'git() { if [[ "$*" == "rev-parse HEAD" ]]; then echo "$DEPLOY_SHA"; '
            'else printf ".git/%s\\n" "$3"; fi; }',
        )
        assert result.returncode == 0, result.stderr
    lines = log.read_text().splitlines()
    assert lines[0] == "previous deployment"
    assert f"SUCCESS deployed {'a' * 40}" in lines[1]
    assert "ERROR deployment failed" in lines[2]
    assert all("https://github.com/example/run" in line for line in lines[1:])
    assert (deployment / ".git/eclipsis-deployed-sha").read_text() == "a" * 40 + "\n"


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
