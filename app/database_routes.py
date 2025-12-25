from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from app.database.connection import get_db
from app.database.crud import CandidateCRUD, ResumeCRUD, JobPostingCRUD, ApplicationCRUD
from app.database.models import Candidate, Resume, JobPosting, Application
from typing import List
from pydantic import BaseModel

router = APIRouter(prefix="/api/db", tags=["Database"])

# Response models
class CandidateResponse(BaseModel):
    id: int
    name: str
    email: str = None
    phone: str = None
    linkedin: str = None
    
    class Config:
        from_attributes = True

class ResumeResponse(BaseModel):
    id: int
    filename: str
    candidate_id: int
    total_years_experience: float
    is_analyzed: bool
    
    class Config:
        from_attributes = True

class JobResponse(BaseModel):
    id: int
    title: str
    primary_domain: str
    is_active: bool
    
    class Config:
        from_attributes = True

class ApplicationResponse(BaseModel):
    id: int
    candidate_id: int
    job_posting_id: int
    overall_score: float
    status: str
    
    class Config:
        from_attributes = True

# GET endpoints
@router.get("/candidates", response_model=List[CandidateResponse])
async def list_candidates(skip: int = 0, limit: int = 100, db: Session = Depends(get_db)):
    """List all candidates"""
    candidates = CandidateCRUD.get_all(db, skip=skip, limit=limit)
    return candidates

@router.get("/candidates/search")
async def search_candidates(query: str, db: Session = Depends(get_db)):
    """Search candidates by name or email"""
    candidates = CandidateCRUD.search(db, query)
    return candidates

@router.get("/jobs", response_model=List[JobResponse])
async def list_jobs(db: Session = Depends(get_db)):
    """List all active job postings"""
    jobs = JobPostingCRUD.get_all_active(db)
    return jobs

@router.get("/applications/{job_id}", response_model=List[ApplicationResponse])
async def get_applications_for_job(job_id: int, db: Session = Depends(get_db)):
    """Get all applications for a specific job"""
    applications = ApplicationCRUD.get_by_job(db, job_id)
    return applications

@router.get("/stats")
async def get_stats(db: Session = Depends(get_db)):
    """Get database statistics"""
    return {
        "total_candidates": db.query(Candidate).count(),
        "total_resumes": db.query(Resume).count(),
        "total_jobs": db.query(JobPosting).count(),
        "total_applications": db.query(Application).count(),
        "analyzed_resumes": db.query(Resume).filter(Resume.is_analyzed == True).count()
    }

