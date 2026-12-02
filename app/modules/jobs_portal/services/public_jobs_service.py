"""Public job search, filter, pagination for external candidates."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import Select, and_, desc, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.modules.jobs_portal.models.job import JobPosting, JobType
from app.modules.jobs_portal.services.company_profile_service import public_company_payload
from app.shared.models.master import MasterIndustry


def _plain_snippet(value: Any, limit: int = 180) -> Optional[str]:
    if not isinstance(value, str) or not value.strip():
        return None
    plain = re.sub(r"<[^>]+>", " ", value)
    plain = re.sub(r"\s+", " ", plain).strip()
    if not plain:
        return None
    if len(plain) <= limit:
        return plain
    cut = plain[:limit].rsplit(" ", 1)[0].strip()
    return f"{cut or plain[:limit].strip()}…"


_DESCRIPTION_SECTION = re.compile(
    r"\n\s*(?:Responsibilities|Key qualifications|Education:|Relevant experience:|Apply by:|Interview:)\b",
    re.IGNORECASE,
)


def _only_description(text: str) -> Optional[str]:
    qualification = re.search(r"Required Qualification:\s*(.+)", text, re.IGNORECASE)
    if qualification:
        return qualification.group(1).strip() or None
    if re.search(r"Name Of Employer:", text, re.IGNORECASE):
        return None
    body = _DESCRIPTION_SECTION.split(text, maxsplit=1)[0].strip()
    return body or None


def _card_description_text(job: JobPosting) -> Optional[str]:
    """Card line is the job description only, not responsibilities or scraped labels."""
    details = job.posting_details if isinstance(job.posting_details, dict) else {}
    summary = details.get("summary") if isinstance(details, dict) else None
    if isinstance(summary, str) and summary.strip():
        return _only_description(summary)

    meta = job.source_metadata if isinstance(job.source_metadata, dict) else {}
    if (job.source_platform or "").strip():
        for key in ("qualification", "description"):
            raw = meta.get(key)
            if isinstance(raw, str) and raw.strip():
                cleaned = _only_description(raw)
                if cleaned:
                    return cleaned

    text = job.description if isinstance(job.description, str) else ""
    if not text.strip():
        return None
    return _only_description(text)


def _parse_loose_date(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1]
    candidates = [text, text[:19], text[:10]]
    formats = (
        "%Y-%m-%d",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%d %b %Y",
        "%d %B %Y",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
    )
    for candidate in candidates:
        for fmt in formats:
            try:
                return datetime.strptime(candidate, fmt)
            except ValueError:
                continue
    return None


def _card_deadline(job: JobPosting) -> Optional[str]:
    details = job.posting_details if isinstance(job.posting_details, dict) else {}
    raw = details.get("application_deadline") if isinstance(details, dict) else None
    if not raw and isinstance(job.source_metadata, dict):
        raw = job.source_metadata.get("last_date_to_apply")
    parsed = _parse_loose_date(raw)
    return parsed.date().isoformat() if parsed else None


def _card_posted_at(job: JobPosting) -> datetime:
    meta = job.source_metadata if isinstance(job.source_metadata, dict) else {}
    return _parse_loose_date(meta.get("posted_on")) or job.created_at


def serialize_public_job(job: JobPosting) -> dict[str, Any]:
    provider = job.provider
    jt = job.job_type.value if job.job_type else None
    skills = job.required_skills if isinstance(job.required_skills, list) else []
    return {
        "id": job.id,
        "title": job.title,
        "company": (provider.company_name if provider else None)
        or job.posted_by_name
        or "Hiring Company",
        "location": job.location,
        "salary_range": job.salary_range,
        "job_type": jt,
        "experience_required": job.experience_required,
        "industry": job.industry,
        "employment_type": job.employment_type,
        "shift": job.shift,
        "post_count": job.post_count or 0,
        "posted_at": _card_posted_at(job),
        "application_deadline": _card_deadline(job),
        "description_snippet": _plain_snippet(_card_description_text(job)),
        "required_skills": [str(skill).strip() for skill in skills if str(skill).strip()][:8],
        "company_logo_url": provider.profile_pic_url if provider else None,
        "company_rating": provider.company_rating if provider else None,
        "company_review_count": provider.company_review_count if provider else None,
        "company_website": provider.company_website if provider else None,
        "source_platform": job.source_platform,
        "external_apply_url": job.external_apply_url,
    }


def serialize_public_job_detail(job: JobPosting) -> dict[str, Any]:
    provider = job.provider
    base = serialize_public_job(job)
    base.update(
        {
            "description": job.description,
            "required_skills": job.required_skills or [],
            "perks": job.perks or [],
            "posting_details": job.posting_details if isinstance(job.posting_details, dict) else None,
            "company_address": provider.company_address if provider else None,
            "company_location": provider.company_location if provider else None,
            **public_company_payload(provider),
        }
    )
    return base


def _apply_text_search(query: Select, q: Optional[str]) -> Select:
    if not q or not q.strip():
        return query
    term = f"%{q.strip().lower()}%"
    return query.filter(
        or_(
            func.lower(JobPosting.title).like(term),
            func.lower(JobPosting.industry).like(term),
            func.lower(JobPosting.location).like(term),
            func.lower(JobPosting.posted_by_name).like(term),
            func.lower(JobPosting.experience_required).like(term),
        )
    )


def _apply_location(query: Select, loc: Optional[str]) -> Select:
    if not loc or not loc.strip():
        return query
    return query.filter(func.lower(JobPosting.location).like(f"%{loc.strip().lower()}%"))


def _apply_experience(query: Select, exp: Optional[str]) -> Select:
    if not exp or not exp.strip():
        return query
    exp = exp.strip()
    if exp.startswith("Freshers"):
        return query.filter(
            or_(
                JobPosting.experience_required.is_(None),
                func.lower(JobPosting.experience_required).like("%fresher%"),
                func.lower(JobPosting.experience_required).like("%0%"),
                func.lower(JobPosting.experience_required).like("%entry%"),
                func.lower(JobPosting.experience_required).like("%1 year%"),
                func.lower(JobPosting.experience_required).like("%1 - 2%"),
            )
        )
    if exp == "30 Years or More":
        return query.filter(
            or_(
                func.lower(JobPosting.experience_required).like("%30%"),
                func.lower(JobPosting.experience_required).like("%25%"),
                func.lower(JobPosting.experience_required).like("%20%"),
                func.lower(JobPosting.experience_required).like("%15%"),
                func.lower(JobPosting.experience_required).like("%10+%"),
                func.lower(JobPosting.experience_required).like("%10 +%"),
                func.lower(JobPosting.experience_required).like("%senior%"),
            )
        )
    match = re.match(r"(\d+)", exp)
    if match:
        y = match.group(1)
        return query.filter(
            or_(
                func.lower(JobPosting.experience_required).like(f"%{y}%"),
                func.lower(JobPosting.experience_required).like(f"%{int(y) - 1}%"),
                JobPosting.experience_required.is_(None),
            )
        )
    return query.filter(func.lower(JobPosting.experience_required).like(f"%{exp.lower()}%"))


def _apply_date_filter(query: Select, date_filter: str) -> Select:
    if not date_filter or date_filter == "all":
        return query
    now = datetime.utcnow()
    if date_filter == "24h":
        cutoff = now - timedelta(days=1)
    elif date_filter == "3d":
        cutoff = now - timedelta(days=3)
    elif date_filter == "7d":
        cutoff = now - timedelta(days=7)
    else:
        return query
    return query.filter(JobPosting.created_at >= cutoff)


def _apply_work_modes(query: Select, modes: list[str]) -> Select:
    if not modes:
        return query
    conditions = []
    for mode in modes:
        m = mode.lower()
        if "home" in m or m == "wfh":
            conditions.append(JobPosting.job_type == JobType.wfh)
        elif "hybrid" in m:
            conditions.append(JobPosting.job_type == JobType.hybrid)
        elif "office" in m:
            conditions.append(JobPosting.job_type == JobType.in_office)
        elif "field" in m:
            conditions.append(func.lower(JobPosting.title).like("%field%"))
    if conditions:
        return query.filter(or_(*conditions))
    return query


def _apply_work_types(query: Select, types: list[str]) -> Select:
    if not types:
        return query
    conditions = []
    for t in types:
        val = (t or "").strip().lower()
        if "part" in val:
            conditions.append(
                or_(
                    JobPosting.employment_type == "part_time",
                    JobPosting.employment_type == "both",
                )
            )
        elif "full" in val:
            conditions.append(
                or_(
                    JobPosting.employment_type == "full_time",
                    JobPosting.employment_type == "both",
                    JobPosting.employment_type.is_(None),
                )
            )
        elif val in ("contract", "internship", "freelance"):
            conditions.append(JobPosting.employment_type == val)
    if conditions:
        return query.filter(or_(*conditions))
    return query


def _apply_shifts(query: Select, shifts: list[str]) -> Select:
    if not shifts:
        return query
    allowed = {"day", "night", "evening", "rotational", "flexible", "any"}
    conditions = []
    for s in shifts:
        key = (s or "").strip().lower().replace(" shift", "").replace(" ", "_")
        if key not in allowed:
            if "night" in key:
                key = "night"
            elif "evening" in key or "afternoon" in key:
                key = "evening"
            elif "rotat" in key:
                key = "rotational"
            elif "flex" in key:
                key = "flexible"
            elif key == "any" or "any_shift" in key:
                key = "any"
            elif "day" in key:
                key = "day"
            else:
                continue
        if key == "day":
            conditions.append(
                or_(JobPosting.shift == "day", JobPosting.shift.is_(None))
            )
        else:
            conditions.append(JobPosting.shift == key)
    if conditions:
        return query.filter(or_(*conditions))
    return query


def _parse_exp_range(exp_req: Optional[str]) -> Optional[tuple[int, int]]:
    if not exp_req or not exp_req.strip():
        return None
    text = exp_req.strip().lower()
    if "fresher" in text or "entry" in text:
        nums = [int(n) for n in re.findall(r"\d+", text)]
        if nums:
            return (0, max(nums))
        return (0, 0)
    if "senior" in text:
        return (5, 99)
    nums = [int(n) for n in re.findall(r"\d+", text)]
    if not nums:
        return None
    if "+" in text or "more" in text or "above" in text:
        return (nums[0], 99)
    if len(nums) >= 2:
        return (min(nums[0], nums[1]), max(nums[0], nums[1]))
    return (nums[0], nums[0])


def _exp_matches_years(exp_req: Optional[str], exp_years: int) -> bool:
    rng = _parse_exp_range(exp_req)
    if rng is None:
        return True
    lo, hi = rng
    if exp_years >= 31:
        return hi >= 10
    return lo <= exp_years <= hi


def _parse_salary_lakh_range(salary_range: Optional[str]) -> Optional[tuple[float, float]]:
    if not salary_range or not salary_range.strip():
        return None
    text = salary_range.strip().lower().replace(",", "")
    if "not disclosed" in text or "negotiable" in text:
        return None
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
    if not nums:
        return None
    lo = nums[0]
    hi = nums[1] if len(nums) >= 2 else nums[0]
    if lo > hi:
        lo, hi = hi, lo
    is_monthly = any(tok in text for tok in ("/month", "per month", "pm", "monthly", "/mo"))
    is_lpa = any(tok in text for tok in ("lpa", "lakh", "lac")) or (not is_monthly and hi <= 100)
    if is_monthly or (not is_lpa and hi >= 1000):
        # Convert monthly or raw INR to LPA
        if hi < 500000:
            return (round((lo * 12) / 100000.0, 2), round((hi * 12) / 100000.0, 2))
        return (round(lo / 100000.0, 2), round(hi / 100000.0, 2))
    return (lo, hi)


def _salary_matches_lakh_range(
    salary_range: Optional[str], salary_min: int, salary_max: int
) -> bool:
    rng = _parse_salary_lakh_range(salary_range)
    if rng is None:
        return False
    lo, hi = rng
    if hi < salary_min:
        return False
    if salary_max < 50 and lo > salary_max:
        return False
    return True


def _apply_experience_years(query: Select, exp_years: Optional[int]) -> Select:
    return query


def _apply_salary_lakh_range(
    query: Select, salary_min: int = 0, salary_max: int = 50
) -> Select:
    if salary_min <= 0 and salary_max >= 50:
        return query
    return query.filter(JobPosting.salary_range.isnot(None), JobPosting.salary_range != "")


_EDUCATION_KEYWORDS = {
    "below_10th": ["below 10", "8th", "9th"],
    "10th": ["10th", "10 th", "matric"],
    "12th": ["12th", "12 th", "intermediate", "hsc"],
    "diploma": ["diploma"],
    "graduate": ["graduate", "graduation", "bachelor", "b.a", "b.com", "b.tech", "b.e"],
    "post_graduate": ["post graduate", "postgraduate", "master", "m.a", "m.com", "mba", "m.tech"],
    "phd": ["phd", "doctorate"],
    "iti": ["education: iti", "iti pass", "iti diploma", "iti certificate", " iti "],
    "any": ["education: any", "any qualification", "any graduate"],
}

_ENGAGEMENT_KEYWORDS = {
    "permanent": ["permanent"],
    "temporary": ["temporary"],
    "contractual": ["contractual", "contract"],
    "consultant": ["consultant"],
}

_ENGLISH_KEYWORDS = {
    "no_english": ["no english"],
    "basic": ["basic english"],
    "good": ["good english", "intermediate english", "advanced english"],
    "fluent": ["fluent english", "excellent english"],
}

_GENDER_KEYWORDS = {
    "any": ["any gender", "both male and female", "male and female"],
    "male": ["male only", "male candidate", "only male"],
    "female": ["female only", "female candidate", "only female", "women"],
}

_INDUSTRY_KEYWORDS = {
    "agriculture": ["agriculture", "agri", "farming"],
    "automotive": ["automotive", "automobile", "auto "],
    "aviation": ["aviation", "airline", "airport"],
    "banking_finance": ["banking", "finance", "accounting", "accounts"],
    "bpo": ["bpo", "kpo", "telecaller", "telecalling", "call center"],
    "construction": ["construction", "site engineer", "civil"],
    "consulting": ["consulting", "consultant"],
    "education": ["education", "teaching", "teacher", "training"],
    "energy": ["energy", "power", "solar", "renewable"],
    "fashion_textiles": ["fashion", "textile", "apparel", "garment"],
    "fmcg": ["fmcg", "consumer goods"],
    "government": ["government", "govt", "public sector", "psu"],
    "healthcare": ["healthcare", "hospital", "medical", "life sciences"],
    "hospitality": ["hospitality", "hotel", "restaurant", "tourism"],
    "hr": ["human resource", "hr ", "recruitment"],
    "it": ["information technology", "it & software", "it & information", "software", "developer", "information security"],
    "it_software": ["it & software", "information technology", "software", "developer", "information security"],
    "legal": ["legal", "law", "advocate", "compliance"],
    "logistics": ["logistics", "delivery", "driver", "supply chain", "warehouse"],
    "manufacturing": ["manufacturing", "production", "factory"],
    "media_entertainment": ["media", "entertainment", "journalism", "broadcast"],
    "pharmaceuticals": ["pharmaceutical", "pharma"],
    "real_estate": ["real estate", "property", "realtor"],
    "retail": ["retail", "ecommerce", "e-commerce", "counter sales"],
    "startups": ["startup", "entrepreneurship"],
    "telecommunications": ["telecommunication", "telecom"],
    # Legacy URL slug compatibility
    "sales": ["sales", "business development", "bd"],
    "delivery": ["delivery", "driver", "logistics"],
    "finance": ["finance", "accounting", "accounts"],
    "marketing": ["marketing", "digital marketing", "brand"],
    "data_science": ["data science", "analytics", "data analyst"],
    "customer_support": ["customer support", "customer service"],
    "admin": ["back office", "admin", "data entry"],
}

_INDUSTRY_ALIAS_GROUPS: list[tuple[set[str], list[str], set[str]]] = [
    (
        {"it", "it_software", "information technology", "it & software", "it and software", "it/software", "it / saas", "technology", "tech"},
        ["information technology", "it & software", "it & information", "software", "developer", "information security"],
        {"it"},
    ),
    (
        {"banking_finance", "banking & finance", "finance", "finance & accounting"},
        ["banking", "finance", "accounting", "accounts"],
        {"bfsi"},
    ),
    (
        {"bpo", "bpo/kpo", "telecaller / bpo"},
        ["bpo", "kpo", "telecaller", "telecalling", "call center"],
        {"bpo", "kpo"},
    ),
    (
        {"hr", "human resources"},
        ["human resource", "hr ", "recruitment"],
        {"hr"},
    ),
    (
        {"retail", "retail & e-commerce", "retail & ecommerce"},
        ["retail", "ecommerce", "e-commerce", "counter sales"],
        set(),
    ),
    (
        {"logistics", "delivery", "delivery / driver / logistics"},
        ["logistics", "delivery", "driver", "supply chain", "warehouse"],
        set(),
    ),
    (
        {"fashion_textiles", "fashion & textiles"},
        ["fashion", "textile", "apparel", "garment"],
        set(),
    ),
    (
        {"media_entertainment", "media & entertainment"},
        ["media", "entertainment", "journalism", "broadcast"],
        set(),
    ),
    (
        {"real_estate", "real estate"},
        ["real estate", "property", "realtor"],
        set(),
    ),
    (
        {"startups", "startups & entrepreneurship"},
        ["startup", "entrepreneurship"],
        set(),
    ),
]


def _industry_terms(val: str) -> tuple[list[str], set[str]]:
    norm = (val or "").strip().lower()
    if not norm:
        return [], set()
    for aliases, kws, exact_inds in _INDUSTRY_ALIAS_GROUPS:
        if norm in aliases:
            return kws, exact_inds
    if norm in _INDUSTRY_KEYWORDS:
        return _INDUSTRY_KEYWORDS[norm], set()
    slug = norm.replace(" & ", "_").replace("/", "_").replace(" ", "_")
    if slug in _INDUSTRY_KEYWORDS:
        return _INDUSTRY_KEYWORDS[slug], set()
    return [norm.replace("_", " ")], set()


def _text_matches_keywords(keywords: list[str]):
    desc_lower = func.lower(func.coalesce(JobPosting.description, ""))
    title_lower = func.lower(func.coalesce(JobPosting.title, ""))
    conds = []
    for kw in keywords:
        conds.append(desc_lower.like(f"%{kw}%"))
        conds.append(title_lower.like(f"%{kw}%"))
    return or_(*conds)


def _job_gender_flags(job: JobPosting) -> tuple[bool, bool]:
    text = f"{job.title or ''} {job.description or ''}".lower()
    open_both = any(kw in text for kw in _GENDER_KEYWORDS["any"])
    male_only = not open_both and any(kw in text for kw in _GENDER_KEYWORDS["male"])
    female_only = not open_both and any(kw in text for kw in _GENDER_KEYWORDS["female"])
    return male_only, female_only


def _apply_keyword_filters(
    query: Select,
    *,
    education: Optional[list[str]] = None,
    english: Optional[list[str]] = None,
    gender: Optional[list[str]] = None,
    industries: Optional[list[str]] = None,
    engagement: Optional[list[str]] = None,
) -> Select:
    def _match_keywords(keyword_map: dict[str, list[str]], values: list[str]) -> list:
        conds = []
        for val in values:
            for kw in keyword_map.get(val, [val.replace("_", " ")]):
                conds.append(func.lower(JobPosting.description).like(f"%{kw}%"))
                conds.append(func.lower(JobPosting.title).like(f"%{kw}%"))
        return conds

    if education:
        conds = _match_keywords(_EDUCATION_KEYWORDS, education)
        for val in education:
            key = (val or "").strip().lower()
            if key:
                conds.append(
                    func.lower(
                        JobPosting.source_metadata["posting_form"]["education"].as_string()
                    ) == key
                )
        if conds:
            query = query.filter(or_(*conds))
    if english:
        conds = _match_keywords(_ENGLISH_KEYWORDS, english)
        if conds:
            query = query.filter(or_(*conds))
    if gender:
        open_both_sql = _text_matches_keywords(_GENDER_KEYWORDS["any"])
        male_only_sql = and_(_text_matches_keywords(_GENDER_KEYWORDS["male"]), not_(open_both_sql))
        female_only_sql = and_(_text_matches_keywords(_GENDER_KEYWORDS["female"]), not_(open_both_sql))
        gender_conds = []
        for g in gender:
            key = (g or "").strip().lower()
            if key == "any":
                gender_conds.append(and_(not_(male_only_sql), not_(female_only_sql)))
            elif key == "male":
                gender_conds.append(not_(female_only_sql))
            elif key == "female":
                gender_conds.append(not_(male_only_sql))
        if gender_conds:
            query = query.filter(or_(*gender_conds))
    if industries:
        conds = []
        for val in industries:
            kws, exact_inds = _industry_terms(val)
            for exact in exact_inds:
                conds.append(func.lower(func.trim(func.coalesce(JobPosting.industry, ""))) == exact)
                conds.append(func.lower(func.coalesce(JobPosting.industry, "")).like(f"{exact} %"))
                conds.append(func.lower(func.coalesce(JobPosting.industry, "")).like(f"{exact}/%"))
                conds.append(func.lower(func.coalesce(JobPosting.industry, "")).like(f"{exact}&%"))
            for kw in kws:
                kw_l = kw.lower()
                conds.append(func.lower(func.coalesce(JobPosting.industry, "")).like(f"%{kw_l}%"))
                conds.append(func.lower(func.coalesce(JobPosting.title, "")).like(f"%{kw_l}%"))
        if conds:
            query = query.filter(or_(*conds))
    if engagement:
        conds = _match_keywords(_ENGAGEMENT_KEYWORDS, engagement)
        for val in engagement:
            key = (val or "").strip().lower()
            if key:
                conds.append(
                    func.lower(
                        JobPosting.source_metadata["posting_form"]["engagement"].as_string()
                    ) == key
                )
        if conds:
            query = query.filter(or_(*conds))
    return query


def _job_matches_keywords(job: JobPosting, keyword_map: dict[str, list[str]], value: str) -> bool:
    text = f"{job.title or ''} {job.description or ''}".lower()
    for kw in keyword_map.get(value, [value.replace("_", " ")]):
        if kw in text:
            return True
    return False


def _job_matches_industry(job: JobPosting, value: str) -> bool:
    ind_raw = (job.industry or "").strip().lower()
    text = f"{ind_raw} {job.title or ''}".lower()
    kws, exact_inds = _industry_terms(value)
    if ind_raw in exact_inds or any(
        ind_raw.startswith(f"{ex} ") or ind_raw.startswith(f"{ex}/") or ind_raw.startswith(f"{ex}&")
        for ex in exact_inds
    ):
        return True
    for kw in kws:
        if kw.lower() in text:
            return True
    return False


async def get_job_filter_facets(
    db: AsyncSession,
    *,
    q: Optional[str] = None,
    loc: Optional[str] = None,
    exp_years: Optional[int] = None,
    salary_min: int = 0,
    salary_max: int = 50,
    work_modes: Optional[list[str]] = None,
    work_types: Optional[list[str]] = None,
    engagement: Optional[list[str]] = None,
    work_shifts: Optional[list[str]] = None,
    education: Optional[list[str]] = None,
    english: Optional[list[str]] = None,
    gender: Optional[list[str]] = None,
    industries: Optional[list[str]] = None,
    date_filter: str = "all",
) -> dict[str, dict[str, int]]:
    base = build_public_jobs_query(
        q=q,
        loc=loc,
        exp_years=exp_years,
        salary_min=salary_min,
        salary_max=salary_max,
        work_modes=work_modes,
        work_types=work_types,
        engagement=engagement,
        work_shifts=work_shifts,
        education=education,
        english=english,
        gender=gender,
        industries=industries,
        date_filter=date_filter,
    )
    result = await db.execute(base.limit(3000))
    jobs = _refine_jobs_range_filters(
        result.scalars().all(),
        exp_years=exp_years,
        salary_min=salary_min,
        salary_max=salary_max,
    )

    master_ind_res = await db.execute(select(MasterIndustry.name))
    industry_keys = list(dict.fromkeys([
        *_INDUSTRY_KEYWORDS.keys(),
        *[row[0] for row in master_ind_res.all() if row[0]],
    ]))

    facets: dict[str, dict[str, int]] = {
        "work_mode": {},
        "work_type": {},
        "engagement": {},
        "work_shift": {},
        "education": {},
        "english": {},
        "gender": {},
        "industry": {},
    }

    for job in jobs:
        jt = job.job_type.value if job.job_type else ""
        if jt == "wfh":
            facets["work_mode"]["wfh"] = facets["work_mode"].get("wfh", 0) + 1
        elif jt == "hybrid":
            facets["work_mode"]["hybrid"] = facets["work_mode"].get("hybrid", 0) + 1
        elif jt == "in_office":
            facets["work_mode"]["office"] = facets["work_mode"].get("office", 0) + 1
        if "field" in (job.title or "").lower():
            facets["work_mode"]["field"] = facets["work_mode"].get("field", 0) + 1

        et = (job.employment_type or "full_time").strip().lower()
        if et == "both":
            facets["work_type"]["full_time"] = facets["work_type"].get("full_time", 0) + 1
            facets["work_type"]["part_time"] = facets["work_type"].get("part_time", 0) + 1
        else:
            facets["work_type"][et] = facets["work_type"].get(et, 0) + 1

        sh = job.shift or "day"
        facets["work_shift"][sh] = facets["work_shift"].get(sh, 0) + 1

        details = job.posting_details if isinstance(job.posting_details, dict) else {}
        edu_val = (details.get("education") or "").strip().lower()
        for key in _EDUCATION_KEYWORDS:
            if edu_val == key or _job_matches_keywords(job, _EDUCATION_KEYWORDS, key):
                facets["education"][key] = facets["education"].get(key, 0) + 1
        for key in _ENGLISH_KEYWORDS:
            if _job_matches_keywords(job, _ENGLISH_KEYWORDS, key):
                facets["english"][key] = facets["english"].get(key, 0) + 1

        male_only, female_only = _job_gender_flags(job)
        if not male_only and not female_only:
            facets["gender"]["any"] = facets["gender"].get("any", 0) + 1
        if not female_only:
            facets["gender"]["male"] = facets["gender"].get("male", 0) + 1
        if not male_only:
            facets["gender"]["female"] = facets["gender"].get("female", 0) + 1

        for key in industry_keys:
            if _job_matches_industry(job, key):
                facets["industry"][key] = facets["industry"].get(key, 0) + 1
        eng_val = (details.get("engagement") or "").strip().lower()
        for key in _ENGAGEMENT_KEYWORDS:
            if eng_val == key or _job_matches_keywords(job, _ENGAGEMENT_KEYWORDS, key):
                facets["engagement"][key] = facets["engagement"].get(key, 0) + 1

    return facets


def _apply_min_salary(query: Select, min_salary: int) -> Select:
    if min_salary <= 0:
        return query
    # Loose match on salary_range text for monthly thresholds
    patterns = []
    for thousands in range(min_salary // 1000, min_salary // 1000 + 200, 5):
        patterns.append(JobPosting.salary_range.ilike(f"%{thousands:,}%"))
        patterns.append(JobPosting.salary_range.ilike(f"%{thousands}%"))
    for lakh in range(1, 50):
        if lakh * 100000 / 12 >= min_salary:
            patterns.append(JobPosting.salary_range.ilike(f"%{lakh}%"))
    return query.filter(or_(*patterns)) if patterns else query


def build_public_jobs_query(
    *,
    q: Optional[str] = None,
    loc: Optional[str] = None,
    exp: Optional[str] = None,
    exp_years: Optional[int] = None,
    date_filter: str = "all",
    min_salary: int = 0,
    salary_min: int = 0,
    salary_max: int = 50,
    work_modes: Optional[list[str]] = None,
    work_types: Optional[list[str]] = None,
    engagement: Optional[list[str]] = None,
    work_shifts: Optional[list[str]] = None,
    department: Optional[str] = None,
    education: Optional[list[str]] = None,
    english: Optional[list[str]] = None,
    gender: Optional[list[str]] = None,
    industries: Optional[list[str]] = None,
    sort: str = "relevant",
) -> Select:
    query = (
        select(JobPosting)
        .options(selectinload(JobPosting.provider))
        .filter(JobPosting.is_active == True)
    )
    query = _apply_text_search(query, q)
    query = _apply_location(query, loc)
    if exp_years is not None and exp_years > 0:
        query = _apply_experience_years(query, exp_years)
    else:
        query = _apply_experience(query, exp)
    query = _apply_date_filter(query, date_filter)
    if salary_min > 0 or salary_max < 50:
        query = _apply_salary_lakh_range(query, salary_min, salary_max)
    else:
        query = _apply_min_salary(query, min_salary)
    query = _apply_work_modes(query, work_modes or [])
    query = _apply_work_types(query, work_types or [])
    query = _apply_shifts(query, work_shifts or [])
    if department:
        term = f"%{department.strip().lower()}%"
        query = query.filter(
            or_(
                func.lower(JobPosting.industry).like(term),
                func.lower(JobPosting.title).like(term),
            )
        )
    query = _apply_keyword_filters(
        query,
        education=education,
        english=english,
        gender=gender,
        industries=industries,
        engagement=engagement,
    )

    if sort == "date":
        query = query.order_by(desc(JobPosting.created_at))
    else:
        query = query.order_by(desc(JobPosting.created_at))
    return query


def _refine_jobs_range_filters(
    jobs: list[JobPosting],
    *,
    exp_years: Optional[int] = None,
    salary_min: int = 0,
    salary_max: int = 50,
) -> list[JobPosting]:
    need_exp = exp_years is not None and exp_years > 0
    need_sal = salary_min > 0 or salary_max < 50
    if not need_exp and not need_sal:
        return jobs
    out = []
    for job in jobs:
        if need_exp and not _exp_matches_years(job.experience_required, exp_years or 0):
            continue
        if need_sal and not _salary_matches_lakh_range(job.salary_range, salary_min, salary_max):
            continue
        out.append(job)
    return out


async def search_public_jobs(
    db: AsyncSession,
    *,
    q: Optional[str] = None,
    loc: Optional[str] = None,
    exp: Optional[str] = None,
    exp_years: Optional[int] = None,
    date_filter: str = "all",
    min_salary: int = 0,
    salary_min: int = 0,
    salary_max: int = 50,
    work_modes: Optional[list[str]] = None,
    work_types: Optional[list[str]] = None,
    engagement: Optional[list[str]] = None,
    work_shifts: Optional[list[str]] = None,
    department: Optional[str] = None,
    education: Optional[list[str]] = None,
    english: Optional[list[str]] = None,
    gender: Optional[list[str]] = None,
    industries: Optional[list[str]] = None,
    sort: str = "relevant",
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    page = max(1, page)
    page_size = min(max(1, page_size), 50)
    base = build_public_jobs_query(
        q=q,
        loc=loc,
        exp=exp,
        exp_years=exp_years,
        date_filter=date_filter,
        min_salary=min_salary,
        salary_min=salary_min,
        salary_max=salary_max,
        work_modes=work_modes,
        work_types=work_types,
        engagement=engagement,
        work_shifts=work_shifts,
        department=department,
        education=education,
        english=english,
        gender=gender,
        industries=industries,
        sort=sort,
    )

    needs_python_pass = (
        sort == "salary"
        or (exp_years is not None and exp_years > 0)
        or salary_min > 0
        or salary_max < 50
    )
    if needs_python_pass:
        result = await db.execute(base.limit(3000))
        matched = _refine_jobs_range_filters(
            list(result.scalars().all()),
            exp_years=exp_years,
            salary_min=salary_min,
            salary_max=salary_max,
        )
        if sort == "salary":
            matched.sort(
                key=lambda j: _salary_sort_key(j.salary_range),
                reverse=True,
            )
        total = len(matched)
        start = (page - 1) * page_size
        jobs = matched[start : start + page_size]
    else:
        count_result = await db.execute(select(func.count()).select_from(base.subquery()))
        total = count_result.scalar() or 0

        result = await db.execute(base.offset((page - 1) * page_size).limit(page_size))
        jobs = result.scalars().all()

    items = [serialize_public_job(j) for j in jobs]

    total_pages = max(1, (total + page_size - 1) // page_size)
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


def _salary_sort_key(salary_range: Optional[str]) -> float:
    rng = _parse_salary_lakh_range(salary_range)
    if rng is None:
        return -1.0
    return rng[1]


_STREET_PART_RE = re.compile(
    r"\b("
    r"road|rd\.?|street|st\.?|lane|ln\.?|colony|nagar|sector|plot|phase|"
    r"near|opp\.?|opposite|floor|building|tower|complex|market|chowk|"
    r"avenue|marg|gali|bypass|highway|nh-?\d+"
    r")\b",
    re.IGNORECASE,
)
_PINCODE_RE = re.compile(r"\s*[-–]?\s*\b\d{6}\b")


def _location_place_parts(location: str) -> list[str]:
    """Split a free-text job location into city/state tokens (never 'City, State')."""
    text = _PINCODE_RE.sub("", (location or "").strip())
    text = re.sub(r"\s+", " ", text).strip(" ,-|/")
    if not text:
        return []

    parts = [p.strip(" ,-|/") for p in text.split(",") if p.strip(" ,-|/")]
    if not parts:
        return []

    place_parts = [p for p in parts if not _STREET_PART_RE.search(p)]
    if not place_parts:
        place_parts = [parts[-1]]

    # Prefer last two place tokens (city, state) when address has more segments
    if len(place_parts) >= 2:
        return [place_parts[-2], place_parts[-1]]
    return [place_parts[0]]


_PROTECTED_PLURALS = frozenset(
    {
        "sales",
        "business",
        "human resources",
        "operations",
        "logistics",
        "analytics",
        "graphics",
        "electronics",
        "mathematics",
        "physics",
        "economics",
        "news",
        "series",
        "status",
        "campus",
        "bonus",
        "focus",
        "hr",
        "it",
        "ui",
        "ux",
    }
)


def _singularize_word(word: str) -> str:
    w = word.lower()
    if len(w) <= 3 or w in _PROTECTED_PLURALS:
        return w
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith(("ches", "shes", "xes", "zes", "sses")) and len(w) > 5:
        return w[:-2]
    if w.endswith("es") and len(w) > 4 and w[-3] in "sxz":
        return w[:-2]
    if w.endswith("s") and not w.endswith(("ss", "us", "is", "os")):
        return w[:-1]
    return w


def _title_dedupe_key(title: str) -> str:
    """Collapse singular/plural variants so 'Computer Operator' ≈ 'Computer Operators'."""
    words = re.sub(r"\s+", " ", (title or "").strip().lower()).split()
    if not words:
        return ""
    return " ".join(_singularize_word(w) for w in words)


def _prefer_title(existing: str, candidate: str) -> str:
    """Keep the shorter / singular-leaning display form when titles collide."""
    if len(candidate) < len(existing):
        return candidate
    if len(candidate) == len(existing) and candidate.lower().endswith("s") is False:
        return candidate
    return existing


def _suggestion_matches_term(display: str, term: str, *, normalize_title: bool) -> bool:
    if not term:
        return True
    lower = display.lower()
    if term in lower:
        return True
    if not normalize_title:
        return False
    term_key = _title_dedupe_key(term)
    key = _title_dedupe_key(display)
    return bool(term_key) and bool(key) and (term_key == key or term_key in key or key in term_key)


async def get_job_suggestions(
    db: AsyncSession,
    *,
    suggest_type: str,
    q: str = "",
    limit: int = 8,
) -> list[str]:
    limit = min(max(1, limit), 20)
    query = select(JobPosting).filter(JobPosting.is_active == True)
    term = q.strip().lower()
    normalize_title = suggest_type != "location"

    col = JobPosting.location if suggest_type == "location" else JobPosting.title
    if term:
        like_term = func.lower(col).like(f"%{term}%")
        if normalize_title:
            term_key = _title_dedupe_key(term)
            if term_key and term_key != term:
                query = query.filter(or_(like_term, func.lower(col).like(f"%{term_key}%")))
            else:
                query = query.filter(like_term)
        else:
            query = query.filter(like_term)

    result = await db.execute(query.limit(500))
    jobs = result.scalars().all()

    counts: dict[str, int] = {}
    chosen: dict[str, str] = {}

    def _add(val: str) -> None:
        display = (val or "").strip()
        if not display or not _suggestion_matches_term(display, term, normalize_title=normalize_title):
            return
        key = _title_dedupe_key(display) if normalize_title else display.lower()
        if not key:
            return
        counts[key] = counts.get(key, 0) + 1
        if key in chosen:
            if normalize_title:
                chosen[key] = _prefer_title(chosen[key], display)
        else:
            chosen[key] = display

    for job in jobs:
        if suggest_type == "location":
            # Prefer city token for autocomplete (first place part)
            city = _extract_city_label(job.location or "")
            if city:
                _add(city)
        else:
            _add((job.title or "").strip())

    ranked = sorted(chosen.keys(), key=lambda k: (-counts.get(k, 0), chosen[k].lower()))
    return [chosen[k] for k in ranked[:limit]]


def _extract_city_label(location: str) -> Optional[str]:
    """Return the city token from a job location (not 'City, State')."""
    parts = _location_place_parts(location)
    if not parts:
        return None
    return parts[0]


# Only categories with count > 0 are returned. Counts use the same text search
# as clicking the chip (title/industry/location/experience) — not description
# keyword scans, which produced false positives.
_BROWSE_CATEGORIES: list[dict[str, Any]] = [
    {"key": "manufacturing", "label": "Manufacturing", "query": "manufacturing"},
    {"key": "engineering", "label": "Engineering", "query": "engineer"},
    {"key": "technician", "label": "Technician & ITI", "query": "technician"},
    {"key": "production", "label": "Production", "query": "production"},
    {"key": "operations", "label": "Operations", "query": "operations"},
    {"key": "automotive", "label": "Automotive", "query": "automobile"},
    {"key": "electrical", "label": "Electrical", "query": "electrical"},
    {"key": "mechanical", "label": "Mechanical", "query": "mechanical"},
    {"key": "supply_chain", "label": "Supply Chain", "query": "supply chain"},
    {"key": "logistics", "label": "Logistics", "query": "logistics"},
    {"key": "sales", "label": "Sales", "query": "sales"},
    {"key": "marketing", "label": "Marketing", "query": "marketing"},
    {"key": "accounts", "label": "Accounts", "query": "account"},
    {"key": "banking_finance", "label": "Banking & Finance", "query": "banking"},
    {"key": "hr_admin", "label": "HR & Admin", "query": "hr"},
    {"key": "software_it", "label": "Software & IT", "query": "software"},
    {"key": "data_science", "label": "Data Science", "query": "data science"},
    {"key": "project_mgmt", "label": "Project Mgmt", "query": "project manager"},
    {"key": "healthcare", "label": "Healthcare", "query": "health"},
    {"key": "retail", "label": "Retail", "query": "retail"},
    {"key": "customer_support", "label": "Support", "query": "support"},
    {"key": "construction", "label": "Construction", "query": "construction"},
    {"key": "hospitality", "label": "Hospitality", "query": "hospitality"},
    {"key": "education", "label": "Education", "query": "education"},
    {"key": "fresher", "label": "Fresher", "query": "fresher"},
    {"key": "remote", "label": "Remote", "query": "remote"},
    {"key": "mnc", "label": "MNC", "query": "mnc"},
    {"key": "internship", "label": "Internship", "query": "internship"},
]

_GENERIC_INDUSTRIES = frozenset({
    "other",
    "others",
    "n/a",
    "na",
    "none",
    "not specified",
    "any",
    "all",
    "general",
})
_MAX_BROWSE_CATEGORIES = 12


async def _count_category_jobs(db: AsyncSession, cat: dict[str, Any]) -> int:
    """Count active jobs that would appear when the category chip is clicked."""
    base = select(func.count()).select_from(JobPosting).filter(JobPosting.is_active == True)
    # Same `q` filter as public job search — chip only if click returns jobs
    result = await db.execute(_apply_text_search(base, cat["query"]))
    return int(result.scalar() or 0)


async def get_job_browse_meta(
    db: AsyncSession,
    *,
    title_limit: int = 10,
    city_limit: int = 12,
) -> dict[str, Any]:
    """Popular job titles, cities, and category chips that have live jobs."""
    title_limit = min(max(1, title_limit), 30)
    city_limit = min(max(1, city_limit), 100)

    total_q = await db.execute(
        select(func.count()).select_from(JobPosting).filter(JobPosting.is_active == True)
    )
    total_jobs = int(total_q.scalar() or 0)

    # Titles: sample recent active jobs for popular chips
    result = await db.execute(
        select(JobPosting.title)
        .filter(JobPosting.is_active == True)
        .order_by(desc(JobPosting.created_at))
        .limit(2000)
    )
    title_rows = result.all()

    title_counts: dict[str, int] = {}
    title_labels: dict[str, str] = {}

    for (title,) in title_rows:
        display = (title or "").strip()
        if display:
            key = _title_dedupe_key(display)
            if key:
                title_counts[key] = title_counts.get(key, 0) + 1
                title_labels[key] = (
                    _prefer_title(title_labels[key], display)
                    if key in title_labels
                    else display
                )

    # Distinct locations only — same city extraction as platform stats / Find Jobs
    city_counts: dict[str, int] = {}
    city_labels: dict[str, str] = {}
    loc_rows = (
        await db.execute(
            select(JobPosting.location, func.count())
            .filter(
                JobPosting.is_active == True,
                JobPosting.location.isnot(None),
                func.trim(JobPosting.location) != "",
            )
            .group_by(JobPosting.location)
        )
    ).all()
    for location, job_count in loc_rows:
        city = _extract_city_label(location or "")
        if not city:
            continue
        ckey = city.lower()
        city_counts[ckey] = city_counts.get(ckey, 0) + int(job_count or 0)
        city_labels[ckey] = city_labels.get(ckey) or city

    industries_q = await db.execute(
        select(func.count(func.distinct(func.lower(func.trim(JobPosting.industry))))).filter(
            JobPosting.is_active == True,
            JobPosting.industry.isnot(None),
            func.trim(JobPosting.industry) != "",
        )
    )
    total_industries = int(industries_q.scalar() or 0)

    categories: list[dict[str, Any]] = []
    for cat in _BROWSE_CATEGORIES:
        count = await _count_category_jobs(db, cat)
        if count <= 0:
            continue
        categories.append(
            {
                "key": cat["key"],
                "label": cat["label"],
                "query": cat["query"],
                "count": count,
            }
        )

    # Supplement with top live industries from DB so every active domain appears
    if len(categories) < _MAX_BROWSE_CATEGORIES:
        ind_rows = (
            await db.execute(
                select(JobPosting.industry, func.count())
                .filter(
                    JobPosting.is_active == True,
                    JobPosting.industry.isnot(None),
                    func.trim(JobPosting.industry) != "",
                )
                .group_by(JobPosting.industry)
                .order_by(desc(func.count()))
                .limit(30)
            )
        ).all()

        existing_terms = [
            (c["query"].lower(), c["label"].lower()) for c in categories
        ]
        seen_keys = {c["key"] for c in categories}

        for raw_ind, _ind_count in ind_rows:
            ind = (raw_ind or "").strip()
            ind_lower = ind.lower()
            if not ind or ind_lower in _GENERIC_INDUSTRIES:
                continue
            if any(
                q in ind_lower or ind_lower in lbl or lbl in ind_lower
                for q, lbl in existing_terms
            ):
                continue
            slug = re.sub(r"[^a-z0-9]+", "_", ind_lower).strip("_")
            if not slug:
                continue
            key = f"industry_{slug}"
            if key in seen_keys:
                continue
            count = await _count_category_jobs(db, {"query": ind})
            if count <= 0:
                continue
            seen_keys.add(key)
            existing_terms.append((ind_lower, ind_lower))
            categories.append(
                {
                    "key": key,
                    "label": ind,
                    "query": ind,
                    "count": count,
                }
            )
            if len(categories) >= _MAX_BROWSE_CATEGORIES:
                break

    categories.sort(key=lambda c: (-c["count"], c["label"].lower()))
    categories = categories[:_MAX_BROWSE_CATEGORIES]

    popular_titles = [
        {"label": title_labels[k], "count": title_counts[k]}
        for k in sorted(title_counts.keys(), key=lambda x: (-title_counts[x], title_labels[x].lower()))[
            :title_limit
        ]
    ]
    ranked_city_keys = sorted(
        city_counts.keys(), key=lambda x: (-city_counts[x], city_labels[x].lower())
    )
    cities = [
        {"label": city_labels[k], "count": city_counts[k]}
        for k in ranked_city_keys[:city_limit]
    ]

    return {
        "total_jobs": total_jobs,
        "total_cities": len(city_counts),
        "total_industries": total_industries,
        "popular_titles": popular_titles,
        "cities": cities,
        "categories": categories,
    }


async def get_similar_jobs(
    db: AsyncSession, job: JobPosting, limit: int = 6
) -> list[dict[str, Any]]:
    query = (
        select(JobPosting)
        .options(selectinload(JobPosting.provider))
        .filter(JobPosting.is_active == True, JobPosting.id != job.id)
    )
    if job.industry:
        query = query.filter(
            or_(
                JobPosting.industry == job.industry,
                func.lower(JobPosting.title).like(f"%{job.title.split()[0].lower()}%"),
            )
        )
    result = await db.execute(query.order_by(desc(JobPosting.created_at)).limit(limit))
    return [serialize_public_job(j) for j in result.scalars().all()]
