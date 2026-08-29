from sqlalchemy import Column, Integer, String, Float, DateTime, Text, JSON, ForeignKey, Boolean, UniqueConstraint
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import relationship
from datetime import datetime

Base = declarative_base()

class Candidate(Base):
    __tablename__ = "candidates"
    
    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, index=True, nullable=True)
    phone = Column(String, nullable=True)
    name = Column(String, index=True)
    linkedin = Column(String, nullable=True)
    github = Column(String, nullable=True)
    location = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    resumes = relationship("Resume", back_populates="candidate", cascade="all, delete-orphan")
    applications = relationship("Application", back_populates="candidate", cascade="all, delete-orphan")

class Resume(Base):
    __tablename__ = "resumes"
    
    id = Column(Integer, primary_key=True, index=True)
    candidate_id = Column(Integer, ForeignKey("candidates.id"), index=True)
    filename = Column(String)
    file_hash = Column(String, unique=True, index=True)
    raw_text = Column(Text)
    skills_with_proficiency = Column(JSON)
    projects_detailed = Column(JSON)
    domain_metrics = Column(JSON)
    core_skills = Column(JSON)
    total_years_experience = Column(Float, default=0)
    is_analyzed = Column(Boolean, default=False)
    analyzed_at = Column(DateTime, nullable=True)
    raw_llm_output = Column(JSON, nullable=True)
    llm_model = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    candidate = relationship("Candidate", back_populates="resumes")
    applications = relationship("Application", back_populates="resume")

class JobPosting(Base):
    __tablename__ = "job_postings"
    
    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, index=True)
    company = Column(String, nullable=True)
    description = Column(Text)
    primary_domain = Column(String, index=True)
    required_skills = Column(JSON)
    min_years = Column(Float, default=0)
    is_active = Column(Boolean, default=True)
    raw_llm_output = Column(JSON, nullable=True)
    llm_model = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    applications = relationship("Application", back_populates="job_posting", cascade="all, delete-orphan")

class Application(Base):
    __tablename__ = "applications"
    __table_args__ = (UniqueConstraint('candidate_id', 'job_posting_id', name='unique_application'),)
    
    id = Column(Integer, primary_key=True, index=True)
    candidate_id = Column(Integer, ForeignKey("candidates.id"), index=True)
    job_posting_id = Column(Integer, ForeignKey("job_postings.id"), index=True)
    resume_id = Column(Integer, ForeignKey("resumes.id"), index=True)
    overall_score = Column(Float)
    skill_match_score = Column(Float)
    experience_match_score = Column(Float)
    project_score = Column(Float)
    matched_skills = Column(JSON)
    project_analysis = Column(JSON)
    weights_used = Column(JSON, nullable=True)
    status = Column(String, default="pending")
    notes = Column(Text, nullable=True)
    applied_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    candidate = relationship("Candidate", back_populates="applications")
    job_posting = relationship("JobPosting", back_populates="applications")
    resume = relationship("Resume", back_populates="applications")
