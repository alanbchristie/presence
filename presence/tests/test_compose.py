"""Tests for the defaults in docker-compose.yml and .env.example.

The web container must default to gunicorn, not Django's development server,
so a deployment that keeps the defaults is fit for production. It must also
pass the trusted-proxy count to the app, which the rate limiter needs to find
the real client IP behind Caddy.
"""
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def _web_environment():
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    return compose["services"]["web"]["environment"]


def _env_example():
    lines = (REPO_ROOT / ".env.example").read_text().splitlines()
    pairs = [line.split("=", 1) for line in lines if line and not line.startswith("#")]
    return {name: value for name, value in pairs}


def test_web_defaults_to_gunicorn():
    assert _web_environment()["PRESENCE_SERVER"] == "${PRESENCE_SERVER:-gunicorn}"


def test_env_example_selects_gunicorn():
    assert _env_example()["PRESENCE_SERVER"] == "gunicorn"


def test_web_passes_the_trusted_proxy_count_defaulting_to_one():
    assert (
        _web_environment()["PRESENCE_TRUSTED_PROXIES"]
        == "${PRESENCE_TRUSTED_PROXIES:-1}"
    )


def test_env_example_documents_the_trusted_proxy_count():
    assert _env_example()["PRESENCE_TRUSTED_PROXIES"] == "1"
