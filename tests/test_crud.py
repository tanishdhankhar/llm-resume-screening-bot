import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.crud import CandidateCRUD, ResumeCRUD
from app.database.models import Base


@pytest.fixture
def db():
    # Isolated in-memory DB per test — independent of the app's real DATABASE_URL.
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()


class TestCandidateDedup:
    def test_same_email_returns_the_same_candidate(self, db):
        first = CandidateCRUD.get_or_create(db, email="a@example.com", name="A")
        second = CandidateCRUD.get_or_create(db, email="a@example.com", name="A (resubmitted)")
        assert first.id == second.id

    def test_same_phone_falls_back_to_matching_when_email_absent(self, db):
        first = CandidateCRUD.get_or_create(db, email=None, phone="555-0100", name="A")
        second = CandidateCRUD.get_or_create(db, email=None, phone="555-0100", name="A again")
        assert first.id == second.id

    def test_different_email_and_phone_creates_separate_candidates(self, db):
        first = CandidateCRUD.get_or_create(db, email="a@example.com", phone="555-0100", name="A")
        second = CandidateCRUD.get_or_create(db, email="b@example.com", phone="555-0200", name="B")
        assert first.id != second.id


class TestResumeAuditFields:
    def test_raw_llm_output_and_model_are_persisted(self, db):
        candidate = CandidateCRUD.get_or_create(db, email="a@example.com", name="A")
        resume = ResumeCRUD.create(
            db,
            candidate_id=candidate.id,
            filename="resume.pdf",
            file_hash="abc123",
            raw_text="...",
            analysis_result={"skills_with_proficiency": [], "projects_detailed": []},
            raw_llm_output={"skills_with_proficiency": [{"name": "Python", "proficiency": "expert"}]},
            llm_model="ollama:llama3.2",
        )
        fetched = ResumeCRUD.get_by_hash(db, "abc123")
        assert fetched.id == resume.id
        assert fetched.llm_model == "ollama:llama3.2"
        assert fetched.raw_llm_output["skills_with_proficiency"][0]["name"] == "Python"
