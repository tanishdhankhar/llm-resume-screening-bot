import asyncio
import copy
import hashlib
import io
import json
import logging
import os
import re
import secrets
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from docx import Document
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pypdf import PdfReader
from sqlalchemy.orm import Session

from app.database.connection import SessionLocal, get_db, init_db
from app.database.crud import ApplicationCRUD, CandidateCRUD, JobPostingCRUD, ResumeCRUD
from app.database_routes import router as db_router
from app.llm_client import DEFAULT_MODELS, LLMProviderError, call_llm
from app.utils.contact_extractor import extract_contact_info

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("resume_screening")

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.json"

API_KEY = os.getenv("API_KEY")
ALLOWED_ORIGINS = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "*").split(",") if o.strip()]

if not API_KEY:
    logger.warning(
        "API_KEY is not set — every endpoint is UNAUTHENTICATED. "
        "Set API_KEY in .env before pointing this at real candidate data."
    )
if ALLOWED_ORIGINS == ["*"]:
    logger.warning(
        "ALLOWED_ORIGINS is not set — CORS is wide open to any site. "
        "Set ALLOWED_ORIGINS in .env to your frontend's origin before deploying."
    )


async def require_api_key(x_api_key: Optional[str] = Header(default=None)):
    """No-op if API_KEY isn't configured (local dev); enforced once it is."""
    if API_KEY and not (x_api_key and secrets.compare_digest(x_api_key, API_KEY)):
        raise HTTPException(status_code=401, detail="Missing or invalid API key")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    logger.info("Database ready")
    yield


app = FastAPI(
    title="AI Resume Analyzer - Strict Domain Classification",
    version="14.0.0",
    lifespan=lifespan,
)
app.add_middleware(CORSMiddleware, allow_origins=ALLOWED_ORIGINS, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
app.include_router(db_router, dependencies=[Depends(require_api_key)])

# The page itself is public (it's just the HTML/JS shell); the /batch_match and
# /upload_and_match calls it makes are what require the API key.
STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/ui", StaticFiles(directory=STATIC_DIR, html=True), name="ui")

# Bounded in-process cache for raw LLM responses, keyed by a hash of the input text.
# Evicted least-recently-used once MAX_CACHE_ENTRIES is exceeded — this only smooths
# out repeat calls within a process lifetime; it is not the audit record (that's the
# raw_llm_output column on Resume/JobPosting) and it is not persistent across restarts.
MAX_CACHE_ENTRIES = 500
analysis_cache: "OrderedDict[str, Dict]" = OrderedDict()


def _cache_get(key: str) -> Optional[Dict]:
    if key in analysis_cache:
        analysis_cache.move_to_end(key)
        return analysis_cache[key]
    return None


def _cache_set(key: str, value: Dict) -> None:
    analysis_cache[key] = value
    analysis_cache.move_to_end(key)
    if len(analysis_cache) > MAX_CACHE_ENTRIES:
        analysis_cache.popitem(last=False)


class ConfigurationManager:
    def __init__(self):
        self.config = self._load_config()

    def _load_config(self) -> Dict:
        try:
            with open(CONFIG_PATH, "r") as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError) as e:
            logger.error(
                f"Could not load config from {CONFIG_PATH} ({e}). "
                "Falling back to an empty skill database — skill matching will not work "
                "until this is fixed."
            )
            return {
                "llm": {"provider": "ollama", "model": "llama3.2", "base_url": "http://localhost:11434"},
                "skill_database": {},
                "skill_aliases": {},
            }

    def get(self, key: str, default=None):
        keys = key.split(".")
        value = self.config
        for k in keys:
            value = value.get(k, default) if isinstance(value, dict) else default
        return value


config_manager = ConfigurationManager()
SKILL_DATABASE = config_manager.get("skill_database", {})
SKILL_ALIASES = config_manager.get("skill_aliases", {})


def normalize_skill(skill: str) -> str:
    skill_lower = skill.lower().strip()
    return SKILL_ALIASES.get(skill_lower, skill_lower)


def skills_match(skill1: str, skill2: str) -> bool:
    norm1 = normalize_skill(skill1)
    norm2 = normalize_skill(skill2)
    if norm1 == norm2:
        return True
    if norm1 in norm2 or norm2 in norm1:
        return True
    clean1 = re.sub(r'\d+', '', norm1)
    clean2 = re.sub(r'\d+', '', norm2)
    if clean1 == clean2:
        return True
    return False


def extract_skills_from_text(text: str) -> Set[str]:
    text_lower = text.lower()
    found_skills = set()
    for domain, skills in SKILL_DATABASE.items():
        for skill in skills:
            skill_lower = skill.lower()
            if re.search(r'\b' + re.escape(skill_lower) + r'\b', text_lower):
                found_skills.add(normalize_skill(skill))
    return found_skills


def extract_project_names_from_text(text: str) -> Set[str]:
    """Extract actual project names from resume text"""
    patterns = [
        r'(?:Project|PROJECT)[\s:]+([A-Z][A-Za-z0-9\s-]{2,50})',
        r'•\s*([A-Z][A-Za-z0-9\s-]{2,50})(?:\s*[-–—]\s*)',
        r'\n([A-Z][A-Za-z0-9\s-]{2,50})\s*(?:\(|:|\n)',
        r'^\s*([A-Z][A-Za-z0-9\s-]{3,50})\s*$',
    ]

    found_names = set()
    for pattern in patterns:
        matches = re.findall(pattern, text, re.MULTILINE)
        for match in matches:
            name = match.strip()
            if len(name) > 3 and not any(x in name.lower() for x in ['experience', 'education', 'skills', 'summary', 'objective', 'certificate', 'achievement']):
                found_names.add(name)

    return found_names


def resolve_llm_settings() -> Tuple[str, str, str]:
    """Resolve (provider, model, base_url), letting env vars override config.json.

    LLM_PROVIDER/LLM_MODEL/OLLAMA_BASE_URL take precedence when set (deployment
    concern — e.g. pointing the same image at a different provider without
    editing config.json). If the provider is overridden via env but no model
    is given, fall back to that provider's default rather than reusing
    config.json's model (which was tuned for config.json's own provider).
    """
    config_provider = config_manager.get("llm.provider", "ollama")
    provider = os.getenv("LLM_PROVIDER") or config_provider

    model = os.getenv("LLM_MODEL")
    if not model:
        if provider == config_provider:
            model = config_manager.get("llm.model")
        model = model or DEFAULT_MODELS.get(provider, "llama3.2")

    base_url = os.getenv("OLLAMA_BASE_URL") or config_manager.get("llm.base_url", "http://localhost:11434")
    return provider, model, base_url


def _extract_json_object(text: str) -> str:
    """Best-effort extraction of a JSON object from LLM output that may be
    wrapped in markdown code fences or preceded/followed by prose — Ollama's
    format="json" mode guarantees clean output, but Anthropic/OpenAI prompted
    for JSON in plain text sometimes don't."""
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start:end + 1]
    return text


async def call_llm_robust(prompt: str, cache_key: str = None, retries: int = 5) -> Dict:
    if cache_key:
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached

    provider, model, base_url = resolve_llm_settings()

    for attempt in range(1, retries + 1):
        try:
            raw = await call_llm(provider, prompt, base_url=base_url, model=model)
            if raw and raw.strip():
                parsed = json.loads(_extract_json_object(raw))
                if isinstance(parsed, dict) and parsed:
                    if cache_key:
                        _cache_set(cache_key, parsed)
                    return parsed
            logger.warning(f"{provider} returned an empty/invalid response (attempt {attempt}/{retries})")
        except LLMProviderError as e:
            logger.warning(f"{provider} call failed (attempt {attempt}/{retries}): {e}")
            if not e.retryable:
                break
        except json.JSONDecodeError as e:
            logger.warning(f"{provider} returned non-JSON response (attempt {attempt}/{retries}): {e}")

        if attempt < retries:
            await asyncio.sleep(3)

    logger.error(f"{provider} call failed after {retries} attempts — returning empty result")
    return {}


def get_cache_key(text: str, prefix: str) -> str:
    return f"{prefix}_{hashlib.md5(text[:500].encode()).hexdigest()}"


def current_llm_model() -> str:
    provider, model, _ = resolve_llm_settings()
    return f"{provider}:{model}"


def get_domain_weights(domain: str) -> Dict:
    return config_manager.get(f"domain_weights.{domain}", {})


def calculate_project_quality_score(project: Dict) -> float:
    """Calculate project quality score (0-100)"""
    score = 0

    complexity = project.get("complexity_level", "low")
    complexity_points = {"basic": 10, "low": 10, "medium": 22, "high": 30, "advanced": 35}
    score += complexity_points.get(complexity, 10)

    scale_indicators = project.get("scale_indicators", [])
    scale_score = 0
    if any(x in str(scale_indicators).lower() for x in ["production", "deployed", "live"]):
        scale_score += 12
    if any(x in str(scale_indicators).lower() for x in ["users", "customers", "clients"]):
        scale_score += 10
    if any(x in str(scale_indicators).lower() for x in ["team", "collaborative"]):
        scale_score += 5
    if any(x in str(scale_indicators).lower() for x in ["open source", "github"]):
        scale_score += 3
    score += min(scale_score, 30)

    tech_count = len(project.get("primary_stack", []))
    if tech_count >= 5:
        score += 20
    elif tech_count >= 3:
        score += 12
    else:
        score += 5

    if project.get("is_innovative", False):
        score += 15
    elif project.get("is_substantial", True):
        score += 8
    else:
        score += 3

    return min(score, 100)


async def analyze_resume_with_quality(resume_text: str) -> Tuple[Dict, Dict]:
    """Extract REAL projects with STRICT domain classification.

    Returns (result, raw_llm_output) — the raw output is kept for the audit trail
    even though `result` reshapes/validates it, so a score can be explained later.
    """
    cache_key = get_cache_key(resume_text, "resume_v9_strict")

    real_project_names = extract_project_names_from_text(resume_text)
    logger.debug(f"Found {len(real_project_names)} potential project names")

    keyword_skills = extract_skills_from_text(resume_text)

    project_names_hint = ", ".join(list(real_project_names)[:10]) if real_project_names else "Extract from resume"

    prompt = f"""Analyze resume. ONLY extract projects that ACTUALLY EXIST. BE STRICT about domain classification.

POTENTIAL PROJECT NAMES: {project_names_hint}

STRICT DOMAIN CLASSIFICATION RULES:

1. **ml** or **AI/ML**:
   - KEYWORDS: "Machine Learning", "ML", "AI", "Neural Network", "Deep Learning", "Federated Learning", "TensorFlow", "PyTorch", "Model Training", "Classification", "Prediction"
   - PRIMARY PURPOSE: Training/deploying ML models, data analysis, AI algorithms
   - EXAMPLE: "MediKit Federated Learning", "Credit Scoring Model", "Image Recognition"

2. **frontend**:
   - KEYWORDS: "React", "Vue", "Angular", "UI", "User Interface", "HTML/CSS intensive"
   - PRIMARY PURPOSE: Building user interfaces, web pages, client-side apps
   - NOT frontend if: Backend project with minimal UI, ML project with dashboard

3. **backend**:
   - KEYWORDS: "API", "Server", "Database", "REST", "GraphQL", "Node.js backend"
   - PRIMARY PURPOSE: Server logic, APIs, database management
   - NOT backend if: Has significant frontend component

4. **fullstack**:
   - MUST HAVE: Both substantial frontend AND backend components
   - EQUAL FOCUS: Not 90% backend + 10% UI
   - EXAMPLE: "Chat app with React frontend + Node.js backend"

5. **devops**:
   - KEYWORDS: "Kubernetes", "Docker", "CI/CD", "Infrastructure", "Deployment", "Chaos Engineering"
   - PRIMARY PURPOSE: Infrastructure, deployment, monitoring

6. **mobile**:
   - KEYWORDS: "iOS", "Android", "React Native", "Flutter", "Mobile App"
   - PRIMARY PURPOSE: Native mobile applications

CRITICAL RULES:
- If project name contains "Federated Learning", "Neural Network", "ML", "AI" → MUST be "ml" domain
- If project has ML model but also has web UI → Still "ml" (not fullstack)
- Only mark as "fullstack" if EQUAL focus on frontend AND backend

Return JSON (ONLY real projects):
{{
  "skills_with_proficiency": [
    {{"name": "Python", "proficiency": "expert"}}
  ],
  "projects_detailed": [
    {{
      "name": "MediKit Federated Learning",
      "primary_domain": "ml",
      "complexity_level": "high",
      "scale_indicators": ["research", "federated learning"],
      "primary_stack": ["Python", "TensorFlow", "Federated Learning"],
      "is_innovative": true,
      "is_substantial": true
    }},
    {{
      "name": "ClubChat",
      "primary_domain": "fullstack",
      "complexity_level": "medium",
      "scale_indicators": ["real-time", "50+ users"],
      "primary_stack": ["Node.js", "Express", "HTML", "CSS", "Socket.io"],
      "is_innovative": false,
      "is_substantial": true
    }}
  ],
  "total_years_experience": 2.5,
  "core_skills": ["Python", "TensorFlow"]
}}

Resume:
{resume_text}

BE STRICT. Classify ML projects as "ml", not "fullstack"!"""

    llm_result = await call_llm_robust(prompt, cache_key)
    # Snapshot before any in-place mutation below (including cases where llm_result
    # is the same object sitting in analysis_cache) — this is the actual audit record.
    raw_llm_output = copy.deepcopy(llm_result)

    skills_with_prof = llm_result.get("skills_with_proficiency", [])
    llm_skill_names = {normalize_skill(s.get("name", "")) for s in skills_with_prof}
    for kw_skill in keyword_skills:
        if kw_skill not in llm_skill_names:
            skills_with_prof.append({"name": kw_skill, "proficiency": "intermediate"})

    for skill in skills_with_prof:
        skill["name"] = normalize_skill(skill.get("name", ""))

    projects_detailed = llm_result.get("projects_detailed", [])
    validated_projects = []

    for project in projects_detailed:
        project_name = project.get("name", "")

        # Validate project name exists in resume
        if any(name.lower() in project_name.lower() or project_name.lower() in name.lower() for name in real_project_names):

            # EXTRA VALIDATION: Check for ML keywords in name/description
            ml_keywords = ["federated learning", "machine learning", "ml", "neural", "deep learning", "model", "classification", "prediction", "ai"]
            project_lower = (project_name + " " + project.get("description", "")).lower()

            if any(kw in project_lower for kw in ml_keywords):
                # Force ML domain if ML keywords detected
                if project.get("primary_domain") not in ["ml", "AI/ML"]:
                    logger.debug(f"Correcting domain: {project_name} -> ml (detected ML keywords)")
                    project["primary_domain"] = "ml"

            project["quality_score"] = calculate_project_quality_score(project)
            validated_projects.append(project)
            logger.debug(f"{project_name} (quality: {project['quality_score']:.1f}/100, domain: {project.get('primary_domain')})")
        else:
            logger.debug(f"Rejected project not found in resume text: {project_name}")

    domain_projects = {}
    for project in validated_projects:
        domain = project.get("primary_domain", "unknown")
        if domain not in domain_projects:
            domain_projects[domain] = []
        domain_projects[domain].append({
            "name": project.get("name"),
            "quality": project.get("quality_score", 0)
        })

    domain_metrics = {}
    for domain, projs in domain_projects.items():
        count = len(projs)
        qualities = [p["quality"] for p in projs]
        avg_quality = sum(qualities) / len(qualities) if qualities else 0

        quality_score = avg_quality * 0.7
        count_score = min(count * 10, 30)
        combined_score = quality_score + count_score

        domain_metrics[domain] = {
            "count": count,
            "avg_quality": avg_quality,
            "combined_score": combined_score
        }

    result = {
        "skills_with_proficiency": skills_with_prof,
        "projects_detailed": validated_projects,
        "total_years_experience": llm_result.get("total_years_experience", 2),
        "domain_metrics": domain_metrics,
        "core_skills": [normalize_skill(s) for s in llm_result.get("core_skills", [])]
    }

    return result, raw_llm_output


async def analyze_job_deep(job_description: str) -> Tuple[Dict, Dict]:
    cache_key = get_cache_key(job_description, "job_v9")

    job_lower = job_description.lower()
    detected_domain = "backend"

    if any(x in job_lower for x in ["frontend", "front-end", "react", "vue", "angular", "html", "css", "javascript"]):
        detected_domain = "frontend"
    elif any(x in job_lower for x in ["fullstack", "full-stack"]):
        detected_domain = "fullstack"
    elif any(x in job_lower for x in ["devops", "sre", "kubernetes", "docker", "aws"]):
        detected_domain = "devops"
    elif any(x in job_lower for x in ["machine learning", "ml", "ai", "tensorflow", "pytorch"]):
        detected_domain = "ml"

    prompt = f"""Extract job requirements.

Return JSON:
{{
  "primary_domain": "{detected_domain}",
  "min_years": 2,
  "required_skills": [
    {{"name": "HTML", "importance": "mandatory"}},
    {{"name": "JavaScript", "importance": "mandatory"}}
  ]
}}

Job:
{job_description}"""

    llm_result = await call_llm_robust(prompt, cache_key)
    # Snapshot before any in-place mutation below — see the matching comment in
    # analyze_resume_with_quality for why this can't just reuse llm_result.
    raw_llm_output = copy.deepcopy(llm_result)
    result = llm_result

    if not result or not result.get("required_skills"):
        required_skills_set = extract_skills_from_text(job_description)
        result = {
            "primary_domain": detected_domain,
            "min_years": 2,
            "required_skills": [{"name": skill, "importance": "mandatory"} for skill in required_skills_set]
        }

    result["primary_domain"] = detected_domain

    for skill in result.get("required_skills", []):
        skill["name"] = normalize_skill(skill.get("name", ""))

    return result, raw_llm_output


def calculate_smart_ranking(resume_data: Dict, job_data: Dict) -> Dict:
    """SMART ranking with fullstack support"""

    primary_domain = job_data.get("primary_domain", "backend").lower()
    domain_weights = get_domain_weights(primary_domain)

    skills_with_prof = resume_data.get("skills_with_proficiency", [])
    domain_metrics = resume_data.get("domain_metrics", {})
    core_skills = resume_data.get("core_skills", [])
    required_skills = job_data.get("required_skills", [])
    projects = resume_data.get("projects_detailed", [])

    # FULLSTACK FIX: Include fullstack projects for frontend/backend jobs
    if primary_domain in ["frontend", "backend"]:
        primary_metrics = domain_metrics.get(primary_domain, {})
        fullstack_metrics = domain_metrics.get("fullstack", {})

        if fullstack_metrics and primary_metrics:
            metrics = {
                "count": primary_metrics.get("count", 0) + fullstack_metrics.get("count", 0),
                "combined_score": max(primary_metrics.get("combined_score", 0), fullstack_metrics.get("combined_score", 0))
            }
        elif fullstack_metrics:
            metrics = fullstack_metrics
        else:
            metrics = primary_metrics
    else:
        metrics = domain_metrics.get(primary_domain, {})

    project_count = metrics.get("count", 0)
    combined_score = metrics.get("combined_score", 0)

    prof_multipliers = {"expert": 1.0, "advanced": 0.9, "intermediate": 0.6, "beginner": 0.3, "unknown": 0.5}

    matched_score = 0
    total_weight = 0
    matched_skills_detail = []

    for req_skill in required_skills:
        req_name = normalize_skill(req_skill.get("name", ""))
        importance = req_skill.get("importance", "preferred")

        imp_weights = {"mandatory": 1.0, "preferred": 0.7, "nice-to-have": 0.4}
        imp_weight = imp_weights.get(importance, 0.7)

        skill_weight = domain_weights.get(req_name, 5)
        total_weight += skill_weight * imp_weight

        for cand_skill in skills_with_prof:
            cand_name = cand_skill.get("name", "")
            if skills_match(req_name, cand_name):
                proficiency = cand_skill.get("proficiency", "unknown")
                prof_multiplier = prof_multipliers.get(proficiency, 0.5)

                if cand_name in core_skills:
                    prof_multiplier = min(prof_multiplier * 1.2, 1.0)

                score_contribution = skill_weight * imp_weight * prof_multiplier
                matched_score += score_contribution
                matched_skills_detail.append({"skill": req_name, "proficiency": proficiency})
                break

    skill_match_pct = (matched_score / total_weight * 100) if total_weight > 0 else 0

    candidate_years = resume_data.get("total_years_experience", 0)
    required_years = job_data.get("min_years", 1)

    if candidate_years < required_years:
        exp_pct = (candidate_years / required_years) * 100
    else:
        exp_pct = min(100 + ((candidate_years - required_years) / required_years * 20), 120)

    # project_quality_pct is on the same 0-100 scale as skill_match_pct and exp_pct —
    # the weight below is what determines its actual contribution to final_pct.
    # (Previously this was pre-scaled to a 0-40 range and reported that way in
    # `breakdown`, inconsistent with the other two 0-100 fields — fixed here.)
    project_quality_pct = combined_score if project_count > 0 else 0

    weights = config_manager.get("matching.weights", {})
    w_skill = weights.get("skill_match", 0.45)
    w_experience = weights.get("experience_match", 0.15)
    w_project = weights.get("project_score", 0.40)

    final_score = (
        (skill_match_pct / 100 * w_skill) +
        (min(exp_pct, 100) / 100 * w_experience) +
        (project_quality_pct / 100 * w_project)
    )

    final_pct = min(final_score * 100, 100)

    logger.debug(
        f"score={final_pct:.1f} skill={skill_match_pct:.1f} exp={min(exp_pct, 100):.1f} project={project_quality_pct:.1f}"
    )

    relevant_projects = []
    for p in projects:
        p_domain = p.get("primary_domain", "")
        if p_domain == primary_domain or (p_domain == "fullstack" and primary_domain in ["frontend", "backend"]):
            relevant_projects.append(p.get("name"))

    return {
        "score": round(final_pct, 2),
        "breakdown": {
            "skill_match": round(skill_match_pct, 2),
            "experience_match": round(min(exp_pct, 100), 2),
            "project_score": round(project_quality_pct, 2)
        },
        "matched_skills": [d["skill"] for d in matched_skills_detail],
        "project_analysis": {
            "count": project_count,
            "quality_count_score": round(combined_score, 2),
            "projects": relevant_projects
        },
        "weights_used": {
            "skill_match": w_skill,
            "experience_match": w_experience,
            "project_score": w_project,
            "domain": primary_domain,
            "domain_skill_weights": domain_weights,
        },
    }


async def extract_filename_as_candidate_name(filename: str) -> str:
    return filename.replace('.pdf', '').replace('.docx', '').replace('_', ' ').replace('-', ' ')


def extract_resume_text(filename: str, content: bytes) -> str:
    if filename.endswith('.pdf'):
        reader = PdfReader(io.BytesIO(content))
        return "".join(page.extract_text() or "" for page in reader.pages)
    elif filename.endswith('.docx'):
        doc = Document(io.BytesIO(content))
        return "\n".join(p.text for p in doc.paragraphs)
    raise ValueError("Unsupported file type (only .pdf and .docx are supported)")


def _fill_missing_contact_fields(candidate, contact: Dict) -> None:
    """Backfill a candidate's contact fields without clobbering existing data."""
    for field in ("phone", "linkedin", "github"):
        value = contact.get(field)
        if value and not getattr(candidate, field, None):
            setattr(candidate, field, value)


def _job_title_from(job_title: str, job_description: str) -> str:
    if job_title:
        return job_title
    first_line = job_description.strip().splitlines()[0] if job_description.strip() else "Untitled job posting"
    return first_line[:120]


async def process_one_resume(
    filename: str,
    content: bytes,
    file_hash: str,
    job_data: Dict,
    job_posting_id: int,
    semaphore: asyncio.Semaphore,
) -> Dict:
    result = {"filename": filename}
    try:
        try:
            resume_text = extract_resume_text(filename, content)
        except ValueError as e:
            result["error"] = str(e)
            return result

        if not resume_text.strip():
            result["error"] = "No extractable text found in this file (it may be a scanned/image PDF)"
            return result

        contact = extract_contact_info(resume_text)

        db = SessionLocal()
        try:
            existing_resume = ResumeCRUD.get_by_hash(db, file_hash)
            raw_resume_llm = None
            if existing_resume and existing_resume.is_analyzed:
                # Same file bytes we've already paid an LLM call for — reuse the
                # stored analysis instead of re-calling the LLM.
                resume_data = {
                    "skills_with_proficiency": existing_resume.skills_with_proficiency or [],
                    "projects_detailed": existing_resume.projects_detailed or [],
                    "domain_metrics": existing_resume.domain_metrics or {},
                    "core_skills": existing_resume.core_skills or [],
                    "total_years_experience": existing_resume.total_years_experience or 0,
                }
            else:
                async with semaphore:
                    resume_data, raw_resume_llm = await analyze_resume_with_quality(resume_text)

            match_result = calculate_smart_ranking(resume_data, job_data)
            candidate_name = contact.get("name") or await extract_filename_as_candidate_name(filename)

            candidate = CandidateCRUD.get_or_create(
                db, email=contact.get("email"), phone=contact.get("phone"), name=candidate_name
            )
            _fill_missing_contact_fields(candidate, contact)
            db.commit()

            resume = existing_resume or ResumeCRUD.create(
                db,
                candidate_id=candidate.id,
                filename=filename,
                file_hash=file_hash,
                raw_text=resume_text,
                analysis_result=resume_data,
                raw_llm_output=raw_resume_llm,
                llm_model=current_llm_model(),
            )

            ApplicationCRUD.create_or_update(
                db,
                candidate_id=candidate.id,
                job_posting_id=job_posting_id,
                resume_id=resume.id,
                match_result=match_result,
            )
        finally:
            db.close()

        result.update({
            "candidate_name": candidate_name,
            "contact": contact,
            "score": match_result["score"],
            "breakdown": match_result["breakdown"],
            "matched_skills": match_result["matched_skills"],
            "project_analysis": match_result.get("project_analysis", {}),
            "resume_text_chars": len(resume_text),
        })
        return result
    except Exception:
        logger.exception(f"Failed to process resume: {filename}")
        result["error"] = "Internal error while processing this resume — see server logs"
        return result


@app.post("/batch_match", dependencies=[Depends(require_api_key)])
async def batch_match(
    files: List[UploadFile] = File(...),
    job_description: str = Query(...),
    job_title: str = Query(None),
    db: Session = Depends(get_db),
):
    if len(files) > 50:
        raise HTTPException(status_code=400, detail="Max 50 resumes")

    logger.info(f"Batch match started: {len(files)} file(s)")

    # Read every file and enforce the size guard before spending anything on an
    # LLM call — no point paying for job analysis on a batch we're about to reject.
    max_batch_bytes = int(os.getenv("MAX_BATCH_BYTES", config_manager.get("matching.max_batch_bytes", 20_000_000)))
    file_contents: List[Tuple[str, bytes]] = []
    total_upload_bytes = 0
    for file in files:
        content = await file.read()
        total_upload_bytes += len(content)
        if total_upload_bytes > max_batch_bytes:
            raise HTTPException(
                status_code=400,
                detail=f"Batch upload exceeds the {max_batch_bytes // 1_000_000}MB limit for a single batch.",
            )
        file_contents.append((file.filename, content))

    job_data, raw_job_llm = await analyze_job_deep(job_description)
    job_posting = JobPostingCRUD.create(
        db,
        title=_job_title_from(job_title, job_description),
        description=job_description,
        job_analysis=job_data,
        raw_llm_output=raw_job_llm,
        llm_model=current_llm_model(),
    )

    seen_hashes = set()
    to_process = []
    skipped_duplicates = 0
    for filename, content in file_contents:
        file_hash = hashlib.md5(content).hexdigest()
        if file_hash in seen_hashes:
            skipped_duplicates += 1
            continue
        seen_hashes.add(file_hash)
        to_process.append((filename, content, file_hash))

    semaphore = asyncio.Semaphore(5)
    outcomes = await asyncio.gather(*[
        process_one_resume(filename, content, file_hash, job_data, job_posting.id, semaphore)
        for filename, content, file_hash in to_process
    ])

    results = [r for r in outcomes if "error" not in r]
    failed = [r for r in outcomes if "error" in r]
    results.sort(key=lambda x: x["score"], reverse=True)

    logger.info(
        f"Batch match finished: {len(results)} scored, {len(failed)} failed, "
        f"{skipped_duplicates} duplicate(s) skipped"
    )

    # Rough visibility into spend, not a billing-grade figure: ~4 chars/token is a
    # commonly-cited English-text approximation, not a real tokenizer count for any
    # specific provider. Good enough to flag "this batch was unusually large."
    total_chars = len(job_description) + sum(r.get("resume_text_chars", 0) for r in results)
    estimated_input_tokens = total_chars // 4

    return {
        "status": "success",
        "job_domain": job_data.get("primary_domain"),
        "job_posting_id": job_posting.id,
        "total_resumes": len(files),
        "processed": len(results),
        "failed": failed,
        "skipped_duplicates": skipped_duplicates,
        "ranked_results": results,
        "estimated_input_tokens": estimated_input_tokens,
        "summary": {
            "avg_score": round(sum(r["score"] for r in results) / len(results), 2) if results else 0,
            "top_candidate": results[0] if results else None
        }
    }


@app.post("/upload_and_match", dependencies=[Depends(require_api_key)])
async def upload_and_match(
    resume_file: UploadFile = File(...),
    job_description: str = Query(...),
    job_title: str = Query(None),
    db: Session = Depends(get_db),
):
    content = await resume_file.read()
    try:
        resume_text = extract_resume_text(resume_file.filename, content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if not resume_text.strip():
        raise HTTPException(
            status_code=422,
            detail="No extractable text found in this file (it may be a scanned/image PDF)",
        )

    contact = extract_contact_info(resume_text)
    file_hash = hashlib.md5(content).hexdigest()

    existing_resume = ResumeCRUD.get_by_hash(db, file_hash)
    raw_resume_llm = None
    if existing_resume and existing_resume.is_analyzed:
        resume_data = {
            "skills_with_proficiency": existing_resume.skills_with_proficiency or [],
            "projects_detailed": existing_resume.projects_detailed or [],
            "domain_metrics": existing_resume.domain_metrics or {},
            "core_skills": existing_resume.core_skills or [],
            "total_years_experience": existing_resume.total_years_experience or 0,
        }
    else:
        resume_data, raw_resume_llm = await analyze_resume_with_quality(resume_text)

    job_data, raw_job_llm = await analyze_job_deep(job_description)
    match_result = calculate_smart_ranking(resume_data, job_data)

    candidate_name = contact.get("name") or await extract_filename_as_candidate_name(resume_file.filename)

    job_posting = JobPostingCRUD.create(
        db,
        title=_job_title_from(job_title, job_description),
        description=job_description,
        job_analysis=job_data,
        raw_llm_output=raw_job_llm,
        llm_model=current_llm_model(),
    )
    candidate = CandidateCRUD.get_or_create(
        db, email=contact.get("email"), phone=contact.get("phone"), name=candidate_name
    )
    _fill_missing_contact_fields(candidate, contact)
    db.commit()

    resume = existing_resume or ResumeCRUD.create(
        db,
        candidate_id=candidate.id,
        filename=resume_file.filename,
        file_hash=file_hash,
        raw_text=resume_text,
        analysis_result=resume_data,
        raw_llm_output=raw_resume_llm,
        llm_model=current_llm_model(),
    )
    ApplicationCRUD.create_or_update(
        db,
        candidate_id=candidate.id,
        job_posting_id=job_posting.id,
        resume_id=resume.id,
        match_result=match_result,
    )

    return {
        "status": "success",
        "filename": resume_file.filename,
        "candidate_name": candidate_name,
        "contact": contact,
        "data": match_result,
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host=os.getenv("API_HOST", "0.0.0.0"),
        port=int(os.getenv("API_PORT", "8000")),
        reload=True,
    )
