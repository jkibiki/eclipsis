from pathlib import Path

import yaml


def compose_services() -> dict:
    compose_path = Path(__file__).resolve().parents[1] / "compose.yml"
    return yaml.safe_load(compose_path.read_text())["services"]


def test_api_binding_defaults_to_lan_and_is_configurable():
    assert compose_services()["api"]["ports"] == [
        "${API_BIND_HOST:-0.0.0.0}:${API_HOST_PORT:-8000}:8000"
    ]


def test_postgres_binding_stays_localhost_only():
    assert compose_services()["db"]["ports"] == [
        "127.0.0.1:${POSTGRES_HOST_PORT:-5433}:5432"
    ]
