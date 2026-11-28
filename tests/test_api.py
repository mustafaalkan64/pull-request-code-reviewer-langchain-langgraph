"""Tests for the FastAPI REST API endpoints."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from code_review_agents.api import create_app
from code_review_agents.config import AppSettings

REPO_ROOT = Path(__file__).resolve().parents[1]
STANDARDS_DIR = REPO_ROOT / "standards"


def test_api_full_lifecycle_hitl_and_resume(tmp_path: Path) -> None:
    settings = AppSettings(
        LLM_MODE="mock",
        GITHUB_DRY_RUN=True,
        SMTP_DRY_RUN=True,
        STANDARDS_DIR=str(STANDARDS_DIR),
        CHECKPOINT_DB_PATH=str(tmp_path / "api_checkpoints.db"),
        MAX_REANALYSIS_ITERATIONS=2,
    )
    client = TestClient(create_app(settings_override=settings))

    # 1. Health check
    health_resp = client.get("/health")
    assert health_resp.status_code == 200
    assert health_resp.json()["status"] == "ok"
    assert health_resp.json()["rag_indexed_chunks"] >= 4

    # 2. Start review -> pauses at HITL after iteration 2 re-analysis
    start_resp = client.post(
        "/api/v1/reviews",
        json={
            "diff_source": "Sample",
            "thread_id": "api-test-pr-101",
            "repository_owner": "acme",
            "repository_name": "demo",
            "pull_request_number": 101,
            "mock": True,
        },
    )
    assert start_resp.status_code == 200
    body = start_resp.json()
    assert body["thread_id"] == "api-test-pr-101"
    assert body["status"] == "PAUSED_FOR_HUMAN_APPROVAL"
    assert body["iteration"] == 2
    assert body["interrupt_payload"] is not None

    # 3. Inspect checkpoint status
    status_resp = client.get("/api/v1/reviews/api-test-pr-101")
    assert status_resp.status_code == 200
    assert status_resp.json()["status"] == "PAUSED_FOR_HUMAN_APPROVAL"

    # 4. Resume with human approval
    resume_resp = client.post(
        "/api/v1/reviews/api-test-pr-101/resume",
        json={
            "approved": True,
            "reviewer": "Mustafa",
            "notes": "API üzerinden onaylandı.",
            "mock": True,
        },
    )
    assert resume_resp.status_code == 200
    done = resume_resp.json()
    assert done["status"] == "APPROVED_AND_PUBLISHED"
    assert done["human_decision"]["approved"] is True
    assert done["pr_comment_result"] is not None
