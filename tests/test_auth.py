"""API key authentication.

The default test configuration has no keys, so the rest of the suite runs
unauthenticated. These tests switch keys on explicitly and assert both halves
of the contract: configured keys are enforced everywhere, and no key value
ever leaves the process.
"""

from __future__ import annotations

import pytest

from backend.api.auth import (
    MissingAuthConfiguration,
    extract_key,
    generate_key,
    is_valid_key,
    verify_startup_configuration,
)
from backend.config import settings
from tests.conftest import linear_graph

VALID_KEY = "test-key-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
OTHER_KEY = "test-key-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"


@pytest.fixture
def auth_on(monkeypatch):
    """Enable authentication for one test."""
    monkeypatch.setattr(settings, "api_keys", f"{VALID_KEY},{OTHER_KEY}")
    return VALID_KEY


class TestStartupGate:
    def test_production_without_keys_refuses_to_start(self, monkeypatch):
        monkeypatch.setattr(settings, "api_keys", "")
        monkeypatch.setattr(settings, "environment", "production")
        monkeypatch.setattr(settings, "allow_unauthenticated", False)

        with pytest.raises(MissingAuthConfiguration) as excinfo:
            verify_startup_configuration()
        # The message must say how to fix it, not just that it is wrong.
        assert "API_KEYS" in str(excinfo.value)
        assert "ALLOW_UNAUTHENTICATED" in str(excinfo.value)

    def test_production_can_opt_out_explicitly(self, monkeypatch):
        monkeypatch.setattr(settings, "api_keys", "")
        monkeypatch.setattr(settings, "environment", "production")
        monkeypatch.setattr(settings, "allow_unauthenticated", True)
        verify_startup_configuration()  # must not raise

    def test_production_with_keys_starts(self, monkeypatch):
        monkeypatch.setattr(settings, "api_keys", VALID_KEY)
        monkeypatch.setattr(settings, "environment", "production")
        verify_startup_configuration()  # must not raise

    def test_development_without_keys_is_allowed(self, monkeypatch):
        monkeypatch.setattr(settings, "api_keys", "")
        monkeypatch.setattr(settings, "environment", "development")
        verify_startup_configuration()  # warns, does not raise


class TestKeyChecking:
    def test_valid_and_invalid_keys(self, auth_on):
        assert is_valid_key(VALID_KEY) is True
        assert is_valid_key(OTHER_KEY) is True
        assert is_valid_key("wrong") is False
        assert is_valid_key("") is False
        assert is_valid_key(None) is False

    def test_prefix_of_a_valid_key_is_rejected(self, auth_on):
        assert is_valid_key(VALID_KEY[:-1]) is False
        assert is_valid_key(VALID_KEY + "x") is False

    def test_generated_keys_are_unique_and_long(self):
        keys = {generate_key() for _ in range(10)}
        assert len(keys) == 10
        assert all(len(k) >= 32 for k in keys)

    def test_extracts_key_from_either_header(self):
        class FakeRequest:
            def __init__(self, headers):
                self.headers = headers

        assert extract_key(FakeRequest({"X-API-Key": " abc "})) == "abc"
        assert extract_key(FakeRequest({"Authorization": "Bearer abc"})) == "abc"
        assert extract_key(FakeRequest({"Authorization": "bearer abc"})) == "abc"
        assert extract_key(FakeRequest({"Authorization": "Basic abc"})) is None
        assert extract_key(FakeRequest({})) is None


class TestEnforcement:
    async def test_requests_without_a_key_are_rejected(self, client, auth_on):
        response = await client.get("/api/v1/workflows")
        assert response.status_code == 401
        assert response.json()["error"] == "unauthorized"
        assert response.headers.get("WWW-Authenticate") == "Bearer"

    async def test_wrong_key_is_rejected(self, client, auth_on):
        response = await client.get(
            "/api/v1/workflows", headers={"X-API-Key": "not-the-key"}
        )
        assert response.status_code == 401

    @pytest.mark.parametrize(
        "headers",
        [
            {"X-API-Key": VALID_KEY},
            {"Authorization": f"Bearer {VALID_KEY}"},
            {"X-API-Key": OTHER_KEY},
        ],
    )
    async def test_valid_key_is_accepted_in_any_form(self, client, auth_on, headers):
        response = await client.get("/api/v1/workflows", headers=headers)
        assert response.status_code == 200

    async def test_health_stays_public_for_probes(self, client, auth_on):
        """A load balancer cannot carry a key, so /health must not need one."""
        response = await client.get("/api/v1/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

    async def test_root_and_docs_stay_public(self, client, auth_on):
        assert (await client.get("/")).status_code == 200
        assert (await client.get("/openapi.json")).status_code == 200

    async def test_execution_endpoints_are_protected(self, client, auth_on):
        for path in (
            "/api/v1/executions",
            "/api/v1/metrics/dashboard",
            "/api/v1/system/config",
        ):
            assert (await client.get(path)).status_code == 401, path

    async def test_mutations_are_protected(self, client, auth_on):
        payload = {"name": "x", "graph": linear_graph().model_dump(mode="json")}
        assert (await client.post("/api/v1/workflows", json=payload)).status_code == 401
        assert (await client.delete("/api/v1/workflows/any")).status_code == 401

    async def test_a_full_authenticated_round_trip_works(self, client, auth_on):
        headers = {"X-API-Key": VALID_KEY}
        created = await client.post(
            "/api/v1/workflows",
            headers=headers,
            json={"name": "Authed", "graph": linear_graph().model_dump(mode="json")},
        )
        assert created.status_code == 201

        run = await client.post(
            f"/api/v1/workflows/{created.json()['id']}/execute",
            headers=headers,
            json={"input": {"topic": "auth"}, "wait": True},
        )
        assert run.status_code == 200
        assert run.json()["status"] == "COMPLETED"

    async def test_everything_is_open_when_no_keys_are_configured(self, client):
        """The default dev experience must stay frictionless."""
        assert settings.auth_enabled is False
        assert (await client.get("/api/v1/workflows")).status_code == 200


class TestNoKeyLeakage:
    async def test_config_endpoint_reports_status_not_keys(self, client, auth_on):
        response = await client.get(
            "/api/v1/system/config", headers={"X-API-Key": VALID_KEY}
        )
        assert response.status_code == 200
        body = response.text
        assert VALID_KEY not in body
        assert OTHER_KEY not in body

        auth = response.json()["security"]["auth"]
        assert auth == {
            "enabled": True,
            "keys_configured": 2,
            "unauthenticated_allowed": False,
        }

    async def test_rejection_does_not_echo_the_supplied_key(self, client, auth_on):
        attempted = "sk-live-should-never-be-echoed"
        response = await client.get(
            "/api/v1/workflows", headers={"X-API-Key": attempted}
        )
        assert response.status_code == 401
        assert attempted not in response.text
