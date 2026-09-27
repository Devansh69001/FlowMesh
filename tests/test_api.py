"""API and persistence: CRUD, validation, execution, history and metrics."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tests.conftest import linear_graph

WORKFLOW_DIR = Path(__file__).resolve().parent.parent / "workflows"


async def create_workflow(client, payload) -> dict:
    response = await client.post("/api/v1/workflows", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


class TestSystemEndpoints:
    async def test_health_reports_the_database(self, client):
        response = await client.get("/api/v1/health")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert body["database"]["ok"] is True

    async def test_node_type_catalogue_drives_the_editor(self, client):
        response = await client.get("/api/v1/system/node-types")
        assert response.status_code == 200
        types = {spec["type"] for spec in response.json()}
        assert types == {
            "input",
            "llm",
            "http_request",
            "json_transform",
            "condition",
            "logic",
            "output",
        }

    async def test_public_config_exposes_no_secret_values(self, client):
        response = await client.get("/api/v1/system/config")
        assert response.status_code == 200
        body = response.json()
        assert "test-token-value-not-real" not in json.dumps(body)
        for entry in body["security"]["secrets"]:
            assert set(entry) == {"name", "configured"}
        assert body["limits"]["max_retry_attempts"] >= 1


class TestWorkflowCRUD:
    async def test_create_read_update_delete(self, client, sample_workflow_payload):
        created = await create_workflow(client, sample_workflow_payload)
        workflow_id = created["id"]
        assert created["version"] == 1

        fetched = await client.get(f"/api/v1/workflows/{workflow_id}")
        assert fetched.status_code == 200
        assert fetched.json()["name"] == "Test Workflow"

        listed = await client.get("/api/v1/workflows")
        assert listed.json()["total"] == 1
        assert listed.json()["items"][0]["node_count"] == 3

        renamed = await client.put(
            f"/api/v1/workflows/{workflow_id}", json={"name": "Renamed"}
        )
        assert renamed.status_code == 200
        # A rename is not a graph change, so the version must not move.
        assert renamed.json()["version"] == 1
        assert renamed.json()["name"] == "Renamed"

        new_graph = linear_graph().model_dump(mode="json")
        new_graph["nodes"][1]["config"]["prompt"] = "A different prompt"
        bumped = await client.put(
            f"/api/v1/workflows/{workflow_id}", json={"graph": new_graph}
        )
        assert bumped.json()["version"] == 2

        deleted = await client.delete(f"/api/v1/workflows/{workflow_id}")
        assert deleted.status_code == 204
        assert (await client.get(f"/api/v1/workflows/{workflow_id}")).status_code == 404

    async def test_missing_workflow_returns_404(self, client):
        assert (await client.get("/api/v1/workflows/does-not-exist")).status_code == 404
        assert (
            await client.delete("/api/v1/workflows/does-not-exist")
        ).status_code == 404

    async def test_invalid_graph_is_rejected_on_create(self, client):
        payload = {
            "name": "Broken",
            "graph": {
                "nodes": [{"id": "a", "type": "input"}],
                "edges": [{"id": "e1", "source": "a", "target": "ghost"}],
            },
        }
        response = await client.post("/api/v1/workflows", json=payload)
        assert response.status_code == 422
        codes = {i["code"] for i in response.json()["detail"]["issues"]}
        assert "dangling_edge_target" in codes

    async def test_unknown_node_type_is_rejected_by_the_schema(self, client):
        payload = {
            "name": "Dangerous",
            "graph": {"nodes": [{"id": "a", "type": "shell_exec"}], "edges": []},
        }
        assert (await client.post("/api/v1/workflows", json=payload)).status_code == 422

    async def test_search_and_pagination(self, client, sample_workflow_payload):
        for index in range(3):
            payload = dict(sample_workflow_payload, name=f"Flow {index}")
            await create_workflow(client, payload)

        page = await client.get("/api/v1/workflows", params={"limit": 2})
        assert len(page.json()["items"]) == 2
        assert page.json()["total"] == 3

        found = await client.get("/api/v1/workflows", params={"search": "Flow 1"})
        assert found.json()["total"] == 1


class TestValidationEndpoint:
    async def test_validate_without_saving(self, client):
        response = await client.post(
            "/api/v1/workflows/validate",
            json={"graph": linear_graph().model_dump(mode="json")},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["valid"] is True
        assert body["execution_layers"] == [["start"], ["model"], ["end"]]

    async def test_validate_reports_cycles(self, client):
        graph = {
            "nodes": [
                {"id": "a", "type": "input", "config": {}},
                {"id": "b", "type": "json_transform", "config": {"mapping": {"x": 1}}},
                {"id": "c", "type": "json_transform", "config": {"mapping": {"x": 2}}},
            ],
            "edges": [
                {"id": "e0", "source": "a", "target": "b"},
                {"id": "e1", "source": "b", "target": "c"},
                {"id": "e2", "source": "c", "target": "b"},
            ],
        }
        response = await client.post("/api/v1/workflows/validate", json={"graph": graph})
        body = response.json()
        assert body["valid"] is False
        assert "cycle_detected" in {i["code"] for i in body["issues"]}


class TestExecution:
    async def test_execute_and_read_the_log(self, client, sample_workflow_payload):
        workflow = await create_workflow(client, sample_workflow_payload)

        response = await client.post(
            f"/api/v1/workflows/{workflow['id']}/execute",
            json={"input": {"topic": "orchestration"}, "wait": True},
        )
        assert response.status_code == 200, response.text
        execution = response.json()
        assert execution["status"] == "COMPLETED"
        assert execution["workflow_version"] == 1
        assert execution["duration_ms"] is not None

        log = await client.get(f"/api/v1/executions/{execution['id']}/log")
        assert log.status_code == 200
        rows = log.json()
        assert len(rows) == 3
        by_node = {row["node_id"]: row for row in rows}
        assert by_node["model"]["status"] == "COMPLETED"
        assert by_node["model"]["token_usage"]["total_tokens"] > 0
        assert by_node["model"]["started_at"] is not None
        assert by_node["model"]["finished_at"] is not None
        assert by_node["model"]["duration_ms"] is not None

    async def test_execution_is_persisted_and_listable(
        self, client, sample_workflow_payload
    ):
        workflow = await create_workflow(client, sample_workflow_payload)
        await client.post(
            f"/api/v1/workflows/{workflow['id']}/execute",
            json={"input": {"topic": "x"}, "wait": True},
        )

        listed = await client.get("/api/v1/executions")
        assert listed.status_code == 200
        assert len(listed.json()) == 1

        filtered = await client.get(
            "/api/v1/executions", params={"status": "COMPLETED"}
        )
        assert len(filtered.json()) == 1
        empty = await client.get("/api/v1/executions", params={"status": "FAILED"})
        assert empty.json() == []

    async def test_failed_execution_records_the_failing_node(self, client):
        graph = linear_graph(
            llm_config={
                "prompt": "x",
                "simulate": {"fail_times": 99, "key": "api-failure"},
            },
            retry={"max_attempts": 1},
        ).model_dump(mode="json")
        workflow = await create_workflow(
            client, {"name": "Failing", "graph": graph}
        )

        response = await client.post(
            f"/api/v1/workflows/{workflow['id']}/execute",
            json={"input": {"topic": "x"}, "wait": True},
        )
        execution = response.json()
        assert execution["status"] == "FAILED"
        assert execution["failed_node_id"] == "model"
        assert execution["error_category"] == "network"

        log = await client.get(f"/api/v1/executions/{execution['id']}/log")
        by_node = {row["node_id"]: row for row in log.json()}
        assert by_node["model"]["status"] == "FAILED"
        assert by_node["model"]["error"]

    async def test_async_execution_can_be_polled(self, client):
        graph = linear_graph(
            llm_config={"prompt": "x", "simulate": {"delay_seconds": 0.4}}
        ).model_dump(mode="json")
        workflow = await create_workflow(client, {"name": "Slow", "graph": graph})

        response = await client.post(
            f"/api/v1/workflows/{workflow['id']}/execute",
            json={"input": {"topic": "x"}, "wait": False},
        )
        assert response.status_code == 200
        execution_id = response.json()["id"]
        assert response.json()["status"] in {"QUEUED", "RUNNING"}

        for _ in range(60):
            await asyncio.sleep(0.1)
            polled = await client.get(f"/api/v1/executions/{execution_id}")
            if polled.json()["status"] == "COMPLETED":
                break
        assert polled.json()["status"] == "COMPLETED"

    async def test_running_execution_can_be_cancelled(self, client):
        graph = linear_graph(
            llm_config={"prompt": "x", "simulate": {"delay_seconds": 5}},
            timeout_seconds=30,
        ).model_dump(mode="json")
        workflow = await create_workflow(client, {"name": "Cancellable", "graph": graph})

        started = await client.post(
            f"/api/v1/workflows/{workflow['id']}/execute",
            json={"input": {"topic": "x"}, "wait": False},
        )
        execution_id = started.json()["id"]
        await asyncio.sleep(0.3)

        cancelled = await client.post(f"/api/v1/executions/{execution_id}/cancel")
        assert cancelled.status_code == 200

        for _ in range(50):
            await asyncio.sleep(0.1)
            polled = await client.get(f"/api/v1/executions/{execution_id}")
            if polled.json()["status"] == "CANCELLED":
                break
        assert polled.json()["status"] == "CANCELLED"

    async def test_executing_a_missing_workflow_returns_404(self, client):
        response = await client.post(
            "/api/v1/workflows/nope/execute", json={"input": {}, "wait": True}
        )
        assert response.status_code == 404

    async def test_deleting_a_workflow_removes_its_executions(
        self, client, sample_workflow_payload
    ):
        workflow = await create_workflow(client, sample_workflow_payload)
        await client.post(
            f"/api/v1/workflows/{workflow['id']}/execute",
            json={"input": {"topic": "x"}, "wait": True},
        )
        assert len((await client.get("/api/v1/executions")).json()) == 1

        await client.delete(f"/api/v1/workflows/{workflow['id']}")
        assert (await client.get("/api/v1/executions")).json() == []


class TestMetrics:
    async def test_dashboard_with_no_data_reports_null_rates(self, client):
        response = await client.get("/api/v1/metrics/dashboard")
        assert response.status_code == 200
        body = response.json()
        assert body["executions_total"] == 0
        # No runs means no rate -- not a misleading 0%.
        assert body["success_rate"] is None
        assert body["avg_duration_ms"] is None

    async def test_dashboard_aggregates_real_runs(self, client, sample_workflow_payload):
        good = await create_workflow(client, sample_workflow_payload)
        bad_graph = linear_graph(
            llm_config={"prompt": "x", "simulate": {"fail_times": 99, "key": "metrics"}},
            retry={"max_attempts": 1},
        ).model_dump(mode="json")
        bad = await create_workflow(client, {"name": "Bad", "graph": bad_graph})

        for _ in range(3):
            await client.post(
                f"/api/v1/workflows/{good['id']}/execute",
                json={"input": {"topic": "x"}, "wait": True},
            )
        await client.post(
            f"/api/v1/workflows/{bad['id']}/execute",
            json={"input": {"topic": "x"}, "wait": True},
        )

        body = (await client.get("/api/v1/metrics/dashboard")).json()
        assert body["workflows_total"] == 2
        assert body["executions_total"] == 4
        assert body["completed"] == 3
        assert body["failed"] == 1
        assert body["success_rate"] == pytest.approx(0.75)
        assert body["failure_categories"]["network"] == 1
        assert body["top_node_failures"][0]["node_id"] == "model"
        assert body["llm_calls"] >= 3
        assert body["token_usage"]["total_tokens"] > 0
        assert body["token_usage_reported"] is False

    async def test_workflow_stats(self, client, sample_workflow_payload):
        workflow = await create_workflow(client, sample_workflow_payload)
        await client.post(
            f"/api/v1/workflows/{workflow['id']}/execute",
            json={"input": {"topic": "x"}, "wait": True},
        )
        stats = (await client.get(f"/api/v1/workflows/{workflow['id']}/stats")).json()
        assert stats["executions"] == 1
        assert stats["success_rate"] == 1.0
        assert stats["last_status"] == "COMPLETED"


class TestShippedWorkflows:
    """The example JSON files must stay valid and runnable."""

    @pytest.mark.parametrize(
        "path", sorted(WORKFLOW_DIR.glob("*.json")), ids=lambda p: p.stem
    )
    async def test_example_workflow_validates(self, client, path):
        document = json.loads(path.read_text(encoding="utf-8"))
        response = await client.post(
            "/api/v1/workflows/validate", json={"graph": document["graph"]}
        )
        assert response.status_code == 200
        body = response.json()
        assert body["valid"], [i["message"] for i in body["issues"]]

    @pytest.mark.parametrize(
        "path",
        sorted((WORKFLOW_DIR / "tests").glob("*.json")),
        ids=lambda p: p.stem,
    )
    async def test_reliability_fixture_matches_its_expectation(self, client, path):
        document = json.loads(path.read_text(encoding="utf-8"))
        expect = document.get("expect", {})
        response = await client.post(
            "/api/v1/workflows/validate", json={"graph": document["graph"]}
        )
        if response.status_code == 422:
            # Rejected by the schema itself, which is a stronger guarantee.
            assert expect.get("valid") is False
            return
        body = response.json()
        if expect.get("valid") is False:
            assert body["valid"] is False
            assert set(expect.get("codes", [])) <= {i["code"] for i in body["issues"]}
        else:
            assert body["valid"], [i["message"] for i in body["issues"]]
