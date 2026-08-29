import pytest
from fastapi.testclient import TestClient

from app import main as main_module


class TestRequireApiKeyUnit:
    async def test_passes_through_when_no_api_key_configured(self, monkeypatch):
        monkeypatch.setattr(main_module, "API_KEY", None)
        await main_module.require_api_key(x_api_key=None)  # must not raise

    async def test_rejects_missing_key_when_configured(self, monkeypatch):
        monkeypatch.setattr(main_module, "API_KEY", "secret123")
        with pytest.raises(Exception):
            await main_module.require_api_key(x_api_key=None)

    async def test_rejects_wrong_key(self, monkeypatch):
        monkeypatch.setattr(main_module, "API_KEY", "secret123")
        with pytest.raises(Exception):
            await main_module.require_api_key(x_api_key="wrong-key")

    async def test_accepts_correct_key(self, monkeypatch):
        monkeypatch.setattr(main_module, "API_KEY", "secret123")
        await main_module.require_api_key(x_api_key="secret123")  # must not raise


class TestAuthEnforcedOnRoutes:
    """End-to-end check that the dependency is actually wired onto the routes,
    not just correct in isolation."""

    def test_db_route_rejects_missing_key_when_configured(self, monkeypatch):
        monkeypatch.setattr(main_module, "API_KEY", "secret123")
        with TestClient(main_module.app) as client:
            resp = client.get("/api/db/stats")
        assert resp.status_code == 401

    def test_db_route_accepts_correct_key(self, monkeypatch):
        monkeypatch.setattr(main_module, "API_KEY", "secret123")
        with TestClient(main_module.app) as client:
            resp = client.get("/api/db/stats", headers={"X-API-Key": "secret123"})
        assert resp.status_code == 200

    def test_db_route_open_when_api_key_not_configured(self, monkeypatch):
        monkeypatch.setattr(main_module, "API_KEY", None)
        with TestClient(main_module.app) as client:
            resp = client.get("/api/db/stats")
        assert resp.status_code == 200


class TestConfigurableWeights:
    def test_default_weights_are_reported_in_output(self):
        resume = {
            "skills_with_proficiency": [],
            "core_skills": [],
            "domain_metrics": {},
            "total_years_experience": 0,
            "projects_detailed": [],
        }
        job = {"primary_domain": "backend", "min_years": 1, "required_skills": []}
        result = main_module.calculate_smart_ranking(resume, job)
        assert result["weights_used"]["skill_match"] == 0.45
        assert result["weights_used"]["experience_match"] == 0.15
        assert result["weights_used"]["project_score"] == 0.40

    def test_overriding_config_weights_changes_the_score(self, monkeypatch):
        resume = {
            "skills_with_proficiency": [],
            "core_skills": [],
            "domain_metrics": {"backend": {"count": 1, "combined_score": 100}},
            "total_years_experience": 0,
            "projects_detailed": [{"name": "X", "primary_domain": "backend"}],
        }
        job = {"primary_domain": "backend", "min_years": 5, "required_skills": []}

        baseline = main_module.calculate_smart_ranking(resume, job)

        monkeypatch.setitem(
            main_module.config_manager.config,
            "matching",
            {"weights": {"skill_match": 0.0, "experience_match": 0.0, "project_score": 1.0}},
        )
        boosted = main_module.calculate_smart_ranking(resume, job)

        assert boosted["weights_used"]["project_score"] == 1.0
        assert boosted["score"] > baseline["score"]

    def test_project_score_breakdown_is_on_a_0_100_scale(self):
        # Regression test: this used to be pre-scaled to a 0-40 range, inconsistent
        # with skill_match/experience_match which are always 0-100.
        resume = {
            "skills_with_proficiency": [],
            "core_skills": [],
            "domain_metrics": {"backend": {"count": 1, "combined_score": 90}},
            "total_years_experience": 0,
            "projects_detailed": [{"name": "X", "primary_domain": "backend"}],
        }
        job = {"primary_domain": "backend", "min_years": 1, "required_skills": []}
        result = main_module.calculate_smart_ranking(resume, job)
        assert result["breakdown"]["project_score"] == 90
