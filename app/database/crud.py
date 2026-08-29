from sqlalchemy.orm import Session
from app.database.models import Candidate, Resume, JobPosting, Application
from typing import Optional, List
from datetime import datetime

class CandidateCRUD:
    @staticmethod
    def get_or_create(db: Session, email: str = None, phone: str = None, name: str = "Unknown") -> Candidate:
        if email:
            candidate = db.query(Candidate).filter(Candidate.email == email).first()
            if candidate:
                return candidate
        if phone:
            # Fallback dedup key for resumes with no (or a different) email on file.
            candidate = db.query(Candidate).filter(Candidate.phone == phone).first()
            if candidate:
                return candidate
        candidate = Candidate(email=email, phone=phone, name=name)
        db.add(candidate)
        db.commit()
        db.refresh(candidate)
        return candidate
    
    @staticmethod
    def get_all(db: Session, skip: int = 0, limit: int = 100) -> List[Candidate]:
        return db.query(Candidate).offset(skip).limit(limit).all()
    
    @staticmethod
    def search(db: Session, query: str) -> List[Candidate]:
        return db.query(Candidate).filter(
            (Candidate.name.ilike(f"%{query}%")) | 
            (Candidate.email.ilike(f"%{query}%"))
        ).all()

class ResumeCRUD:
    @staticmethod
    def get_by_hash(db: Session, file_hash: str) -> Optional[Resume]:
        return db.query(Resume).filter(Resume.file_hash == file_hash).first()
    
    @staticmethod
    def create(db: Session, candidate_id: int, filename: str, file_hash: str,
               raw_text: str, analysis_result: dict, raw_llm_output: dict = None,
               llm_model: str = None) -> Resume:
        resume = Resume(
            candidate_id=candidate_id,
            filename=filename,
            file_hash=file_hash,
            raw_text=raw_text,
            skills_with_proficiency=analysis_result.get("skills_with_proficiency"),
            projects_detailed=analysis_result.get("projects_detailed"),
            domain_metrics=analysis_result.get("domain_metrics"),
            core_skills=analysis_result.get("core_skills"),
            total_years_experience=analysis_result.get("total_years_experience", 0),
            is_analyzed=True,
            analyzed_at=datetime.utcnow(),
            raw_llm_output=raw_llm_output,
            llm_model=llm_model,
        )
        db.add(resume)
        db.commit()
        db.refresh(resume)
        return resume

class JobPostingCRUD:
    @staticmethod
    def create(db: Session, title: str, description: str, job_analysis: dict,
               raw_llm_output: dict = None, llm_model: str = None) -> JobPosting:
        job = JobPosting(
            title=title,
            description=description,
            primary_domain=job_analysis.get("primary_domain"),
            required_skills=job_analysis.get("required_skills"),
            min_years=job_analysis.get("min_years", 0),
            raw_llm_output=raw_llm_output,
            llm_model=llm_model,
        )
        db.add(job)
        db.commit()
        db.refresh(job)
        return job
    
    @staticmethod
    def get_all_active(db: Session) -> List[JobPosting]:
        return db.query(JobPosting).filter(JobPosting.is_active == True).all()

class ApplicationCRUD:
    @staticmethod
    def create_or_update(db: Session, candidate_id: int, job_posting_id: int, 
                        resume_id: int, match_result: dict) -> Application:
        app = db.query(Application).filter(
            Application.candidate_id == candidate_id,
            Application.job_posting_id == job_posting_id
        ).first()
        
        if app:
            app.resume_id = resume_id
            app.overall_score = match_result["score"]
            app.skill_match_score = match_result["breakdown"]["skill_match"]
            app.experience_match_score = match_result["breakdown"]["experience_match"]
            app.project_score = match_result["breakdown"]["project_score"]
            app.matched_skills = match_result["matched_skills"]
            app.project_analysis = match_result.get("project_analysis")
            app.weights_used = match_result.get("weights_used")
            app.updated_at = datetime.utcnow()
        else:
            app = Application(
                candidate_id=candidate_id,
                job_posting_id=job_posting_id,
                resume_id=resume_id,
                overall_score=match_result["score"],
                skill_match_score=match_result["breakdown"]["skill_match"],
                experience_match_score=match_result["breakdown"]["experience_match"],
                project_score=match_result["breakdown"]["project_score"],
                matched_skills=match_result["matched_skills"],
                project_analysis=match_result.get("project_analysis"),
                weights_used=match_result.get("weights_used"),
            )
            db.add(app)
        
        db.commit()
        db.refresh(app)
        return app
    
    @staticmethod
    def get_by_job(db: Session, job_posting_id: int) -> List[Application]:
        return db.query(Application).filter(
            Application.job_posting_id == job_posting_id
        ).order_by(Application.overall_score.desc()).all()
