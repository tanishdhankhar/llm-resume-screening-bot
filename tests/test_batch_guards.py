from fastapi.testclient import TestClient

from app import main as main_module


async def _fake_analyze_job_deep(job_description):
    return {"primary_domain": "backend", "min_years": 1, "required_skills": []}, {}


class TestMaxBatchBytesGuard:
    def test_batch_exceeding_the_limit_is_rejected_before_any_llm_call(self, monkeypatch):
        monkeypatch.setattr(main_module, "API_KEY", None)
        monkeypatch.setenv("MAX_BATCH_BYTES", "50")  # tiny, deliberately smaller than the upload below

        job_calls = []

        async def tracking_analyze_job_deep(job_description):
            job_calls.append(1)
            return await _fake_analyze_job_deep(job_description)

        monkeypatch.setattr(main_module, "analyze_job_deep", tracking_analyze_job_deep)

        with TestClient(main_module.app) as client:
            files = [("files", ("resume.pdf", b"x" * 1000, "application/pdf"))]
            resp = client.post("/batch_match", params={"job_description": "a job"}, files=files)

        assert resp.status_code == 400
        assert "MB limit" in resp.json()["detail"]
        assert job_calls == []  # confirms the guard runs before the job-analysis LLM call

    def test_batch_within_the_limit_is_accepted(self, monkeypatch):
        monkeypatch.setattr(main_module, "API_KEY", None)
        monkeypatch.setenv("MAX_BATCH_BYTES", "20000000")
        monkeypatch.setattr(main_module, "analyze_job_deep", _fake_analyze_job_deep)

        async def fake_analyze_resume_with_quality(resume_text):
            return {
                "skills_with_proficiency": [],
                "projects_detailed": [],
                "domain_metrics": {},
                "core_skills": [],
                "total_years_experience": 0,
            }, {}

        monkeypatch.setattr(main_module, "analyze_resume_with_quality", fake_analyze_resume_with_quality)

        # A minimal valid PDF so pypdf can extract (empty) text without erroring.
        minimal_pdf = (
            b"%PDF-1.1\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
            b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
            b"3 0 obj<</Type/Page/Parent 2 0 R/Resources<<>>/MediaBox[0 0 200 200]"
            b"/Contents 4 0 R>>endobj\n"
            b"4 0 obj<</Length 44>>stream\nBT /F1 12 Tf 10 100 Td (Jane Doe) Tj ET\nendstream endobj\n"
            b"xref\n0 5\n0000000000 65535 f \ntrailer<</Size 5/Root 1 0 R>>\nstartxref\n0\n%%EOF"
        )

        with TestClient(main_module.app) as client:
            files = [("files", ("resume.pdf", minimal_pdf, "application/pdf"))]
            resp = client.post("/batch_match", params={"job_description": "a job"}, files=files)

        assert resp.status_code == 200
        body = resp.json()
        assert "estimated_input_tokens" in body
        assert body["estimated_input_tokens"] >= 0
