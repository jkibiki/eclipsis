from pathlib import Path
import shlex
import subprocess

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]


def workflow(name):
    return yaml.load(
        (ROOT / ".github/workflows" / name).read_text(),
        Loader=yaml.BaseLoader,
    )


def test_fast_triggers_and_docs_filters():
    fast = workflow("ci-fast.yml")
    assert set(fast["on"]) == {"pull_request", "push"}
    assert fast["on"]["push"]["branches-ignore"] == ["main"]
    for event in fast["on"].values():
        assert event["paths-ignore"] == ["**/*.md", "docs/**"]
    assert fast["permissions"] == {"contents": "read"}
    assert fast["concurrency"]["cancel-in-progress"] == "true"


def test_fast_tests_are_an_existing_subset_without_services_or_coverage():
    job = workflow("ci-fast.yml")["jobs"]["quick-checks"]
    assert "services" not in job
    assert "matrix" not in job.get("strategy", {})
    assert job["env"]["DATABASE_URL"] == "sqlite://"
    steps = {step["name"]: step for step in job["steps"]}
    command = shlex.split(steps["Run quick tests"]["run"])
    assert command[:3] == ["python", "-m", "pytest"]
    selected = [arg for arg in command if arg.startswith("tests/")]
    assert selected
    assert all((ROOT / path).is_file() for path in selected)
    assert len(selected) < len(list((ROOT / "tests").glob("test_*.py")))
    assert not any(arg.startswith("--cov") for arg in command)


@pytest.mark.parametrize(
    "files, expected",
    [
        (["requirements-dev.txt", "requirements.txt"], ["-r requirements-dev.txt"]),
        (["requirements.txt"], ["-r requirements.txt"]),
        (["pyproject.toml"], ["."]),
        (["requirements.txt", "pyproject.toml"], ["-r requirements.txt", "."]),
    ],
)
def test_fast_dependency_install_supports_project_layouts(tmp_path, files, expected):
    for name in files:
        (tmp_path / name).touch()
    steps = workflow("ci-fast.yml")["jobs"]["quick-checks"]["steps"]
    install = next(step["run"] for step in steps if step["name"] == "Install dependencies")
    # Record pip calls without installing packages or accessing the network.
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c",
         'python() { printf "%s\\n" "$*"; }\n' + install],
        cwd=tmp_path, text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "-m pip install --upgrade pip",
        *[f"-m pip install {args}" for args in expected],
    ]


@pytest.mark.parametrize(
    "installed, failing_command, exit_code",
    [
        (False, "", 0),
        (True, "", 0),
        (True, "-m ruff check .", 1),
        (True, "-m ruff format --check .", 1),
    ],
)
def test_optional_ruff_checks_propagate_failures(installed, failing_command, exit_code):
    steps = workflow("ci-fast.yml")["jobs"]["quick-checks"]["steps"]
    check = next(step["run"] for step in steps if step["name"] == "Ruff checks when installed")
    stub = f"""
python() {{
  if [ "$*" = "-m pip show ruff" ]; then
    return {0 if installed else 1}
  fi
  printf '%s\\n' "$*"
  if [ "$*" = {shlex.quote(failing_command)} ]; then
    return 1
  fi
}}
"""
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", stub + check],
        text=True, capture_output=True,
    )
    assert result.returncode == exit_code, result.stderr
    if installed:
        assert "-m ruff check ." in result.stdout
        if failing_command != "-m ruff check .":
            assert "-m ruff format --check ." in result.stdout
    else:
        assert "skipping lint/format checks" in result.stdout
        assert "-m ruff" not in result.stdout


@pytest.mark.parametrize("name", ["ci-fast.yml", "ci-full.yml", "tests.yml", "telegram-preview.yml"])
def test_workflow_shell_syntax(name):
    for job in workflow(name)["jobs"].values():
        for step in job.get("steps", []):
            if "run" in step:
                result = subprocess.run(
                    ["bash", "-n"], input=step["run"], text=True, capture_output=True,
                )
                assert result.returncode == 0, result.stderr


def test_telegram_preview_is_manual_and_owner_only_on_feature_branches():
    preview = workflow("telegram-preview.yml")
    assert set(preview["on"]) == {"workflow_dispatch"}
    inputs = preview["on"]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"preview_kind", "scenario"}
    for name, options, default in [
        ("preview_kind", ["ask", "fx", "exposure"], "ask"),
        ("scenario", ["happy", "missing-data"], "happy"),
    ]:
        assert inputs[name]["type"] == "choice"
        assert inputs[name]["required"] == "true"
        assert inputs[name]["options"] == options
        assert inputs[name]["default"] == default
    assert preview["permissions"] == {"contents": "read"}
    job = preview["jobs"]["preview"]
    assert job["runs-on"] == "ubuntu-latest"
    assert job["timeout-minutes"] == "2"
    assert job["if"] == "${{ github.ref_type == 'branch' && github.ref_name != 'main' }}"
    steps = {step["name"]: step for step in job["steps"]}
    assert steps["Checkout"]["with"]["persist-credentials"] == "false"
    send = steps["Send Telegram preview"]
    assert send["run"] == "python -m scripts.send_telegram_preview"
    assert send["env"] == {
        "TELEGRAM_BOT_TOKEN": "${{ secrets.TELEGRAM_BOT_TOKEN }}",
        "TELEGRAM_ALLOWED_USER_ID": "${{ secrets.TELEGRAM_ALLOWED_USER_ID }}",
        "PREVIEW_KIND": "${{ inputs.preview_kind }}",
        "PREVIEW_SCENARIO": "${{ inputs.scenario }}",
    }
    assert all("${{" not in step.get("run", "") for step in job["steps"])
    assert not any("pip install" in step.get("run", "") for step in job["steps"])


def test_full_reuses_complete_postgres_matrix_and_reports():
    full = workflow("ci-full.yml")
    assert set(full["on"]) == {"push", "schedule", "workflow_dispatch"}
    assert full["on"]["push"]["branches"] == ["main"]
    assert full["on"]["schedule"] == [{"cron": "23 2 * * *"}]
    assert full["permissions"] == {"contents": "read"}
    assert full["jobs"]["full-tests"]["uses"] == "./.github/workflows/tests.yml"

    reusable = workflow("tests.yml")
    assert set(reusable["on"]) == {"workflow_call"}
    job = reusable["jobs"]["pytest"]
    assert job["strategy"]["matrix"]["python-version"] == ["3.11", "3.12"]
    assert "postgres" in job["services"]
    steps = {step["name"]: step for step in job["steps"]}
    command = steps["Run pytest with coverage"]["run"]
    assert "python -m pytest -v" in command
    assert "--cov-report=xml" in command
    assert "--junitxml=junit.xml" in command
    upload = steps["Upload coverage and test results"]
    assert upload["if"] == "${{ !cancelled() }}"
    assert {"coverage.xml", "junit.xml"} <= set(upload["with"]["path"].splitlines())
