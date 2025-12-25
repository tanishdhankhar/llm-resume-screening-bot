import json, os, io, time, hashlib, re
from fastapi import FastAPI, HTTPException, Query, File, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from typing import List, Dict, Set
from dotenv import load_dotenv
import requests
from pypdf import PdfReader
from docx import Document

load_dotenv()

app = FastAPI(title="AI Resume Analyzer - Strict Domain Classification", version="14.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

analysis_cache = {}

class ConfigurationManager:
    def __init__(self):
        self.config = self._load_config()
    def _load_config(self) -> Dict:
        try:
            with open("config.json", "r") as f:
                return json.load(f)
        except:
            return {
                "llm": {"provider": "ollama", "model": "llama3.2", "base_url": "http://localhost:11434"},
                "skill_database": {},
                "skill_aliases": {}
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

async def call_ollama_robust(prompt: str, cache_key: str = None, retries: int = 5) -> Dict:
    if cache_key and cache_key in analysis_cache:
        return analysis_cache[cache_key]
    
    for attempt in range(retries):
        try:
            base_url = config_manager.get("llm.base_url", "http://localhost:11434")
            model = config_manager.get("llm.model", "llama3.2")
            
            response = requests.post(
                f"{base_url}/api/generate",
                json={"model": model, "prompt": prompt, "stream": False, "format": "json", "temperature": 0},
                timeout=300
            )
            
            if response.status_code == 200:
                result = response.json().get("response", "")
                if result and result.strip():
                    try:
                        parsed = json.loads(result)
                        if parsed and isinstance(parsed, dict):
                            if cache_key:
                                analysis_cache[cache_key] = parsed
                            return parsed
                    except:
                        pass
            time.sleep(3)
        except:
            time.sleep(3)
    
    return {}

def get_cache_key(text: str, prefix: str) -> str:
    return f"{prefix}_{hashlib.md5(text[:500].encode()).hexdigest()}"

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

async def analyze_resume_with_quality(resume_text: str):
    """Extract REAL projects with STRICT domain classification"""
    cache_key = get_cache_key(resume_text, "resume_v9_strict")
    
    print(f"    📄 Extracting real projects from resume...")
    
    real_project_names = extract_project_names_from_text(resume_text)
    print(f"       Found {len(real_project_names)} potential project names")
    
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
    
    llm_result = await call_ollama_robust(prompt, cache_key)
    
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
                    print(f"       🔧 Correcting domain: {project_name} → ml (detected ML keywords)")
                    project["primary_domain"] = "ml"
            
            project["quality_score"] = calculate_project_quality_score(project)
            validated_projects.append(project)
            print(f"       ✅ {project_name} (Quality: {project['quality_score']:.1f}/100, Domain: {project.get('primary_domain')})")
        else:
            print(f"       ❌ Rejected: {project_name}")
    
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
    
    print(f"       Domain metrics: {list(domain_metrics.keys())}")
    
    result = {
        "skills_with_proficiency": skills_with_prof,
        "projects_detailed": validated_projects,
        "total_years_experience": llm_result.get("total_years_experience", 2),
        "domain_metrics": domain_metrics,
        "core_skills": [normalize_skill(s) for s in llm_result.get("core_skills", [])]
    }
    
    return result

async def analyze_job_deep(job_description: str):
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
    
    result = await call_ollama_robust(prompt, cache_key)
    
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
    
    return result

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
    
    print(f"\n    🎯 SMART RANKING:")
    print(f"       Job domain: {primary_domain}")
    print(f"       Relevant projects: {project_count}")
    print(f"       Combined score: {combined_score:.1f}/100")
    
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
    
    project_bonus = (combined_score / 100) * 40 if project_count > 0 else 0
    
    print(f"       Project bonus: {project_bonus:.1f}%")
    
    final_score = (
        (skill_match_pct / 100 * 0.45) +
        (min(exp_pct, 100) / 100 * 0.15) +
        (project_bonus / 100)
    )
    
    final_pct = min(final_score * 100, 100)
    
    print(f"       FINAL: {final_pct:.1f}% = Skill({skill_match_pct:.1f}) + Exp({min(exp_pct,100):.1f}) + Project({project_bonus:.1f})")
    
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
            "project_score": round(project_bonus, 2)
        },
        "matched_skills": [d["skill"] for d in matched_skills_detail],
        "project_analysis": {
            "count": project_count,
            "quality_count_score": round(combined_score, 2),
            "projects": relevant_projects
        }
    }

async def extract_filename_as_candidate_name(filename: str) -> str:
    return filename.replace('.pdf', '').replace('.docx', '').replace('_', ' ').replace('-', ' ')

@app.post("/batch_match")
async def batch_match(files: List[UploadFile] = File(...), job_description: str = Query(...)):
    if len(files) > 50:
        raise HTTPException(status_code=400, detail="Max 50 resumes")
    
    print(f"\n{'='*70}")
    print(f"🚀 STRICT DOMAIN CLASSIFICATION")
    print(f"{'='*70}")
    
    job_data = await analyze_job_deep(job_description)
    
    results = []
    processed_hashes = set()
    
    for i, file in enumerate(files):
        try:
            print(f"\n[{i+1}/{len(files)}] {file.filename}")
            content = await file.read()
            
            file_hash = hashlib.md5(content).hexdigest()
            if file_hash in processed_hashes:
                continue
            processed_hashes.add(file_hash)
            
            if file.filename.endswith('.pdf'):
                reader = PdfReader(io.BytesIO(content))
                resume_text = "".join([page.extract_text() for page in reader.pages])
            elif file.filename.endswith('.docx'):
                doc = Document(io.BytesIO(content))
                resume_text = "\n".join([p.text for p in doc.paragraphs])
            else:
                continue
            
            resume_data = await analyze_resume_with_quality(resume_text)
            match_result = calculate_smart_ranking(resume_data, job_data)
            
            results.append({
                "candidate_name": await extract_filename_as_candidate_name(file.filename),
                "filename": file.filename,
                "score": match_result["score"],
                "breakdown": match_result["breakdown"],
                "matched_skills": match_result["matched_skills"],
                "project_analysis": match_result.get("project_analysis", {})
            })
                
        except Exception as e:
            print(f"    ❌ Error: {e}")
            continue
    
    results.sort(key=lambda x: x["score"], reverse=True)
    
    print(f"\n{'='*70}")
    print(f"✅ FINAL RANKINGS:")
    for i, r in enumerate(results):
        proj_info = r.get("project_analysis", {})
        print(f"   {i+1}. {r['candidate_name']}: {r['score']}% ({proj_info.get('count', 0)} projects, score: {proj_info.get('quality_count_score', 0):.1f})")
    print(f"{'='*70}\n")
    
    return {
        "status": "success",
        "job_domain": job_data.get("primary_domain"),
        "total_resumes": len(files),
        "processed": len(results),
        "ranked_results": results,
        "summary": {
            "avg_score": round(sum([r["score"] for r in results]) / len(results), 2) if results else 0,
            "top_candidate": results[0] if results else None
        }
    }

@app.post("/upload_and_match")
async def upload_and_match(resume_file: UploadFile = File(...), job_description: str = Query(...)):
    content = await resume_file.read()
    if resume_file.filename.endswith('.pdf'):
        reader = PdfReader(io.BytesIO(content))
        resume_text = "".join([page.extract_text() for page in reader.pages])
    elif resume_file.filename.endswith('.docx'):
        doc = Document(io.BytesIO(content))
        resume_text = "\n".join([p.text for p in doc.paragraphs])
    else:
        raise HTTPException(status_code=400, detail="Only PDF/DOCX")
    
    resume_data = await analyze_resume_with_quality(resume_text)
    job_data = await analyze_job_deep(job_description)
    match_result = calculate_smart_ranking(resume_data, job_data)
    
    return {"status": "success", "filename": resume_file.filename, "data": match_result}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
