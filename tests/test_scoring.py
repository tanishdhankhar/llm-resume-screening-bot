"""
Unit tests for the pure scoring/matching logic in app/main.py.

These deliberately avoid the LLM and the database — they test the deterministic
functions that turn extracted skills/projects into the final match score, which is
the part of the app an HR user is actually trusting.
"""
from app.main import (
    calculate_project_quality_score,
    calculate_smart_ranking,
    normalize_skill,
    skills_match,
)


class TestNormalizeSkill:
    def test_lowercases_and_strips(self):
        assert normalize_skill("  Python ") == "python"

    def test_applies_alias_from_config(self):
        assert normalize_skill("JS") == "javascript"

    def test_passthrough_when_no_alias(self):
        assert normalize_skill("SomeRandomSkillXYZ") == "somerandomskillxyz"


class TestSkillsMatch:
    def test_identical_skills_match_case_insensitively(self):
        assert skills_match("Python", "python") is True

    def test_substring_match(self):
        assert skills_match("React", "React.js") is True

    def test_trailing_version_number_is_ignored(self):
        assert skills_match("Python3", "Python2") is True

    def test_unrelated_skills_do_not_match(self):
        assert skills_match("Python", "Java") is False


class TestProjectQualityScore:
    def test_high_complexity_production_project_scores_near_max(self):
        project = {
            "complexity_level": "advanced",
            "scale_indicators": ["production", "1000+ users", "team", "open source"],
            "primary_stack": ["Python", "FastAPI", "PostgreSQL", "Docker", "Redis"],
            "is_innovative": True,
        }
        assert calculate_project_quality_score(project) == 100

    def test_minimal_unsubstantial_project_scores_low(self):
        project = {
            "complexity_level": "low",
            "scale_indicators": [],
            "primary_stack": ["Python"],
            "is_innovative": False,
            "is_substantial": False,
        }
        assert calculate_project_quality_score(project) < 30

    def test_score_is_capped_at_100(self):
        project = {
            "complexity_level": "advanced",
            "scale_indicators": ["production", "deployed", "users", "customers", "team", "open source", "github"],
            "primary_stack": ["a", "b", "c", "d", "e", "f"],
            "is_innovative": True,
        }
        assert calculate_project_quality_score(project) <= 100

    def test_missing_fields_default_sensibly(self):
        # A project dict with nothing but a name shouldn't raise.
        score = calculate_project_quality_score({"name": "Untitled"})
        assert 0 <= score <= 100


class TestSmartRanking:
    def _job(self, **overrides):
        job = {
            "primary_domain": "backend",
            "min_years": 2,
            "required_skills": [
                {"name": "python", "importance": "mandatory"},
                {"name": "sql", "importance": "preferred"},
            ],
        }
        job.update(overrides)
        return job

    def _resume(self, **overrides):
        resume = {
            "skills_with_proficiency": [],
            "core_skills": [],
            "domain_metrics": {},
            "total_years_experience": 0,
            "projects_detailed": [],
        }
        resume.update(overrides)
        return resume

    def test_strong_match_scores_high(self):
        resume = self._resume(
            skills_with_proficiency=[
                {"name": "python", "proficiency": "expert"},
                {"name": "sql", "proficiency": "advanced"},
            ],
            core_skills=["python"],
            domain_metrics={"backend": {"count": 2, "combined_score": 90}},
            total_years_experience=3,
            projects_detailed=[{"name": "Internal API", "primary_domain": "backend"}],
        )
        result = calculate_smart_ranking(resume, self._job())
        assert result["score"] > 70

    def test_no_matching_skills_scores_low(self):
        resume = self._resume(
            skills_with_proficiency=[{"name": "photoshop", "proficiency": "expert"}],
        )
        result = calculate_smart_ranking(resume, self._job())
        assert result["score"] < 20

    def test_fullstack_projects_count_toward_a_backend_job(self):
        # calculate_smart_ranking explicitly folds "fullstack" projects into
        # frontend/backend scoring — this locks that behavior in place.
        resume = self._resume(
            skills_with_proficiency=[{"name": "python", "proficiency": "expert"}],
            domain_metrics={"fullstack": {"count": 1, "combined_score": 80}},
            total_years_experience=2,
            projects_detailed=[{"name": "ChatApp", "primary_domain": "fullstack"}],
        )
        result = calculate_smart_ranking(resume, self._job(primary_domain="backend"))
        assert result["project_analysis"]["count"] == 1
        assert "ChatApp" in result["project_analysis"]["projects"]

    def test_empty_required_skills_does_not_crash_or_divide_by_zero(self):
        result = calculate_smart_ranking(self._resume(), self._job(required_skills=[]))
        assert result["score"] == 0

    def test_candidate_below_required_experience_is_penalized(self):
        job = self._job(min_years=5)
        resume = self._resume(
            skills_with_proficiency=[{"name": "python", "proficiency": "expert"}],
            total_years_experience=1,
        )
        result = calculate_smart_ranking(resume, job)
        assert result["breakdown"]["experience_match"] < 50
