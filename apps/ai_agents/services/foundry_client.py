
import json
import os
import re
import unicodedata
from urllib.parse import urlparse, urlunparse

from azure.identity import DefaultAzureCredential
from azure.ai.projects import AIProjectClient

from apps.ai_agents.services.job_retrieval import (
    fetch_public_job_page,
    find_matching_listing_link,
    source_from_url,
)


def _normalise_match_text(value):
    """
    Normalise text for comparing job descriptions and retrieved pages.
    """
    if not value:
        return ""

    text = str(value).lower()

    # Normalize Unicode characters
    text = unicodedata.normalize("NFKD", text)

    # Remove accents
    text = "".join(
        char for char in text
        if not unicodedata.combining(char)
    )

    # Replace punctuation with spaces
    text = re.sub(r"[^a-z0-9\s]", " ", text)

    # Collapse repeated whitespace
    text = re.sub(r"\s+", " ", text)

    return text.strip()


def _normalise_url(url):
    """
    Normalise a URL for comparing discovered and extracted job listing URLs.
    Removes query strings, fragments, and trailing slashes.
    """
    if not url:
        return ""

    try:
        parsed = urlparse(str(url).strip())

        if not parsed.scheme or not parsed.netloc:
            return ""

        return urlunparse((
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            parsed.path.rstrip("/"),
            "",
            "",
            "",
        ))
    except Exception:
        return ""



# ============================================================
# 1. AZURE AI FOUNDRY CONNECTION
# ============================================================

def send_message(message: str) -> dict:
    """
    Send a message to the existing Azure AI Foundry agent.
    Uses the tools configured on that agent.
    """

    endpoint = os.getenv("FOUNDRY_PROJECT_ENDPOINT")
    agent_name = os.getenv("FOUNDRY_AGENT_NAME")

    if not endpoint or not agent_name:
        raise ValueError("Foundry configuration is missing.")

    with DefaultAzureCredential() as credential:
        with AIProjectClient(
            endpoint=endpoint,
            credential=credential,
            allow_preview=True,
        ) as project_client:

            openai_client = project_client.get_openai_client(
                agent_name=agent_name
            )

            conversation = openai_client.conversations.create()

            response = openai_client.responses.create(
                conversation=conversation.id,
                input=[
                    {
                        "role": "user",
                        "content": message,
                    }
                ],
            )

            return {
                "conversation_id": conversation.id,
                "response": response.output_text or "",
            }


# ============================================================
# 2. JSON RESPONSE PARSER
# ============================================================

def _extract_json(response_text: str) -> dict:
    """
    Extract a JSON object from the Foundry agent response.
    Supports JSON inside Markdown code fences.
    """

    text = (response_text or "").strip()

    # Foundry can append Markdown source citations after JSON values, e.g.
    # ["evidence"]([example.com](https://example.com/...)).
    # Remove that citation wrapper so the underlying JSON remains parseable.
    text = re.sub(
        r"\(\[[^\]\r\n]+\]\(https?://[^)]+\)\)",
        "",
        text,
    )

    text = re.sub(
        r"^```(?:json)?\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )

    text = re.sub(r"\s*```$", "", text)

    try:
        parsed = json.loads(text)

    except json.JSONDecodeError:
        match = re.search(
            r"\{.*\}",
            text,
            flags=re.DOTALL,
        )

        if not match:
            raise ValueError(
                "The Foundry agent did not return a JSON object."
            )

        try:
            parsed = json.loads(match.group(0))

        except json.JSONDecodeError as exc:
            raise ValueError(
                "The Foundry agent returned malformed JSON."
            ) from exc

    if not isinstance(parsed, dict):
        raise ValueError(
            "The Foundry agent response must be a JSON object."
        )

    return parsed


# ============================================================
# 3. JOB DISCOVERY
# ============================================================

def find_relevant_jobs_for_cv(
    cv_analysis: dict,
    limit: int = 10,
) -> dict:
    """
    Discover vacancies that match the primary professional role evidenced
    by the uploaded CV. The role is selected dynamically; it is not fixed
    to Machine Learning or any other single IT discipline.

    Supports public LinkedIn listings, job boards and official company
    career pages. Discovery does not automatically mean verification.
    """

    limit = max(1, min(int(limit), 10))

    scope = (
        "Sri Lanka only"
        if cv_analysis.get("job_search_scope") == "sri_lanka"
        else "Global"
    )

    candidate_location = (
        cv_analysis.get("location") or "Not stated in CV"
    )

    # Include the structured CV analysis so the agent can identify the
    # role from evidence rather than relying on a hardcoded job title.
    cv_context = json.dumps(
        cv_analysis,
        ensure_ascii=False,
        default=str,
    )[:24000]

    prompt = f"""
You are the role-aware job-discovery component of CareerIntel AI.

Your first task is to identify the candidate's PRIMARY IT ROLE from the
supplied CV analysis. Your second task is to find vacancies for that role
and closely related role titles.

IMPORTANT: There is NO default target role. Do not assume the candidate
is a Machine Learning Engineer, Software Engineer, or any other role.
Do not search for Machine Learning or AI jobs unless the CV evidence
supports that role.

ROLE IDENTIFICATION RULES

1. Use explicit CV headline, professional summary, work experience,
   project descriptions, and demonstrated skills as evidence.
2. Give the strongest weight to the candidate's actual experience and
   projects. Do not classify someone as an ML Engineer merely because
   Python, SQL, or a common data library appears in the skills list.
3. For a Frontend CV, suitable titles may include Frontend Developer,
   Frontend Engineer, React Developer, UI Developer, or Web UI Engineer.
4. For a Backend CV, suitable titles may include Backend Developer,
   Backend Engineer, API Developer, or relevant framework-specific
   backend roles.
5. For a Data Analyst CV, suitable titles may include Data Analyst,
   BI Analyst, Reporting Analyst, or SQL Analyst.
6. For a QA CV, suitable titles may include QA Engineer, Software Tester,
   Test Automation Engineer, or SDET when the evidence supports it.
7. For a Cloud/DevOps CV, suitable titles may include DevOps Engineer,
   Cloud Engineer, Platform Engineer, or Site Reliability Engineer
   when the evidence supports it.
8. For a Cybersecurity CV, suitable titles may include Security Analyst,
   SOC Analyst, Cybersecurity Analyst, or Vulnerability Analyst.
9. For an ML/AI CV, suitable titles may include ML Engineer, AI Engineer,
   Applied ML Engineer, or Data Scientist only when supported by the CV.
10. These examples are not an exhaustive list. Identify other IT roles
    when the CV supports them.
11. Do not force a role classification if the CV is genuinely ambiguous.
    In that case, choose the best-supported role and explain the uncertainty
    in role_reasoning.

ROLE RELEVANCE FILTER

- Every returned vacancy must be for the identified primary role or a
  closely related role in the same professional discipline.
- Do not include unrelated roles merely because they share generic skills
  such as Python, SQL, JavaScript, Git, or communication.
- A Frontend Developer CV must not receive ML Engineer vacancies unless
  the CV contains substantial, direct ML engineering evidence.
- A Data Analyst CV must not receive ML Engineer vacancies merely because
  it mentions Python, Pandas, or basic statistics.
- If no relevant vacancies can be found, return fewer jobs or an empty
  jobs array. Do not fill the list with unrelated vacancies.
- Search job titles using the identified role and its related titles,
  not a fixed Machine Learning query.

CANDIDATE CONTEXT

Current location: {candidate_location}
Required search scope: {scope}
Requested vacancy limit: {limit}

CV ANALYSIS (source of candidate evidence):
{cv_context}

LOCATION RULES

- If scope is Sri Lanka only, include jobs located in Sri Lanka.
- Include remote jobs only when Sri Lanka-based applicants are eligible.
- If scope is Global, search internationally.
- Never infer a candidate's location or change the requested scope.

SOURCE RULES

Search legitimate public sources, including:
- LinkedIn job listings
- Agency.lk
- ITPro.lk
- Official company career pages
- Other public recruitment websites

Do not require a LinkedIn URL.
Prefer individual vacancy URLs over category pages, search result pages,
or general job board pages.
Do not invent vacancies, companies, URLs or requirements.
Never use placeholder URLs.
Do not claim that a vacancy is currently open unless the source
provides evidence.

STATUS DEFINITIONS

DISCOVERED:
A relevant vacancy was identified through a search result, aggregator
or public listing, but its individual details have not been fully confirmed.

VERIFIED:
The individual vacancy page was accessed and its title, company and
location were confirmed.

ANALYSED:
The full job description was accessed and its requirements were extracted
from that description.

Only ANALYSED jobs may contain extracted skills.
Do not treat a search snippet as a full job description.

Return up to {limit} genuine, role-relevant vacancies.

Return ONLY valid JSON in this structure. Do not append citations, Markdown links, footnotes, source annotations, or any text outside the JSON object. Put source URLs only in the designated URL fields.

{{
    "search_scope": "{scope}",
    "candidate_location": "{candidate_location}",
    "target_role": "",
    "related_roles": [],
    "role_reasoning": "",
    "jobs": [
        {{
            "title": "",
            "company": "",
            "location": "",
            "source_url": "",
            "source_type": "",
            "source": "",
            "linkedin_url": null,
            "status": "DISCOVERED",
            "search_snippet": "",
            "full_description": null,
            "required_skills": [],
            "preferred_skills": [],
            "experience_requirements": [],
            "qualification_requirements": [],
            "evidence_notes": []
        }}
    ],
    "search_notes": [],
    "limitations": []
}}
"""

    result = send_message(prompt)
    data = _extract_json(result.get("response", ""))

    jobs = data.get("jobs", [])
    if not isinstance(jobs, list):
        raise ValueError(
            "The Foundry agent returned an invalid jobs list."
        )

    target_role = str(data.get("target_role") or "").strip()
    related_roles = data.get("related_roles", [])
    if not isinstance(related_roles, list):
        related_roles = []

    accepted = []
    seen_urls = set()

    for job in jobs:
        if not isinstance(job, dict):
            continue

        source_url = str(
            job.get("source_url") or job.get("linkedin_url") or ""
        ).strip()

        if not source_url or any(x in source_url for x in ["...", "<", ">"]):
            continue

        parsed = urlparse(source_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            continue

        normalized_url = source_url.rstrip("/").lower()
        if normalized_url in seen_urls:
            continue
        seen_urls.add(normalized_url)

        status = str(job.get("status") or "DISCOVERED").upper()
        if status not in {"DISCOVERED", "VERIFIED", "ANALYSED"}:
            status = "DISCOVERED"

        full_description = str(
            job.get("full_description") or ""
        ).strip()
        if status == "ANALYSED" and len(full_description) < 250:
            status = "VERIFIED"

        linkedin_url = str(job.get("linkedin_url") or "").strip()
        linkedin_parsed = urlparse(linkedin_url)
        valid_linkedin = (
            linkedin_parsed.scheme in {"http", "https"}
            and linkedin_parsed.netloc.lower() in {
                "linkedin.com", "www.linkedin.com"
            }
            and linkedin_parsed.path.startswith("/jobs/")
            and "..." not in linkedin_url
        )
        if not valid_linkedin:
            linkedin_url = None

        accepted.append({
            "title": str(job.get("title") or "Title not confirmed")[:300],
            "company": str(job.get("company") or "Company not confirmed")[:300],
            "location": str(job.get("location") or "Location not confirmed")[:300],
            "url": source_url[:2000],
            "source_url": source_url[:2000],
            "source": str(job.get("source") or parsed.netloc)[:200],
            "source_type": str(job.get("source_type") or "public_job_source")[:100],
            "linkedin_url": linkedin_url,
            "status": status,
            "search_snippet": str(job.get("search_snippet") or "")[:3000],
            "full_description": (
                full_description[:30000] if status == "ANALYSED" else None
            ),
            "required_skills": job.get("required_skills", []) if status == "ANALYSED" else [],
            "preferred_skills": job.get("preferred_skills", []) if status == "ANALYSED" else [],
            "experience_requirements": job.get("experience_requirements", []) if status == "ANALYSED" else [],
            "qualification_requirements": job.get("qualification_requirements", []) if status == "ANALYSED" else [],
            "evidence_notes": job.get("evidence_notes", []),
        })

        if len(accepted) >= limit:
            break

    return {
        "conversation_id": result.get("conversation_id"),
        "search_scope": scope,
        "candidate_location": candidate_location,
        "target_role": target_role or "Not confidently identified",
        "related_roles": related_roles,
        "role_reasoning": str(data.get("role_reasoning") or ""),
        "jobs": accepted,
        "search_notes": data.get("search_notes", []),
        "limitations": data.get("limitations", []),
        "counts": {
            "discovered": sum(job["status"] == "DISCOVERED" for job in accepted),
            "verified": sum(job["status"] == "VERIFIED" for job in accepted),
            "analysed": sum(job["status"] == "ANALYSED" for job in accepted),
        },
    }


# Backwards-compatible alias for any older code that still imports the
# previous function name. New code should use find_relevant_jobs_for_cv.
def find_top_linkedin_ml_jobs(cv_analysis: dict, limit: int = 10) -> dict:
    return find_relevant_jobs_for_cv(cv_analysis, limit=limit)


# ============================================================
# 4. JOB VERIFICATION AND ENRICHMENT
# ============================================================

def enrich_discovered_linkedin_jobs(
    discovered_jobs: list,
) -> list:
    """
    Retrieve public job pages in Django/Python first, then use Foundry
    to extract requirements from the retrieved page text.

    Search results remain DISCOVERED until the individual vacancy page
    and its details are supported by retrieved page content.
    """
    if not discovered_jobs:
        return []

    prepared = []

    for original in discovered_jobs:
        if not isinstance(original, dict):
            continue

        source_url = str(original.get("source_url") or original.get("url") or "").strip()
        if not source_url:
            continue

        fetched = fetch_public_job_page(source_url)
        listing_url = fetched.get("url") or source_url

        # If the supplied URL is a search/category page, locate a matching
        # individual vacancy link using both company and title evidence.
        path_lower = urlparse(listing_url).path.lower()
        looks_like_search_page = any(
            marker in path_lower
            for marker in ("/search", "/category", "/categories", "/tag/", "/jobs/")
        ) and not re.search(r"/jobs?/[^/]+-at-[^/]+", path_lower)

        if fetched.get("ok") and looks_like_search_page:
            matching_url = find_matching_listing_link(
                fetched,
                str(original.get("title") or ""),
                str(original.get("company") or ""),
            )
            if matching_url and matching_url != listing_url:
                fetched = fetch_public_job_page(matching_url)
                listing_url = fetched.get("url") or matching_url

        prepared.append({
            "original": original,
            "original_url": source_url,
            "listing_url": listing_url,
            "page": fetched,
        })

    # Send only text actually retrieved by this backend to Foundry.
    pages_for_analysis = []
    for item in prepared:
        page = item["page"]
        if page.get("ok") and page.get("text"):
            pages_for_analysis.append({
                "original_source_url": item["original_url"],
                "listing_url": item["listing_url"],
                "discovered_title": item["original"].get("title"),
                "discovered_company": item["original"].get("company"),
                "discovered_location": item["original"].get("location"),
                "retrieved_page_text": page["text"][:28000],
            })

    extracted_by_original = {}

    if pages_for_analysis:
        prompt = f"""
You are CareerIntel's job-description extraction component.

The following page text was retrieved by our backend from public
HTTP pages. Do NOT browse the internet and do NOT invent missing facts.
Use only the supplied page text.

For each page:
- Determine whether it is an individual vacancy page or a search/category page.
- Confirm the exact job title, company and location only when supported.
- Extract the actual job description.
- Separate explicitly required skills from explicitly preferred skills.
- If the advert does not distinguish mandatory and preferred skills,
  put relevant skills in skills_not_classified and explain that distinction.
- Extract experience and qualification requirements only when present.
- Quote short evidence snippets that support extracted requirements.
- Do not infer a full job description from search snippets.
- Do not assume a vacancy is still open unless the page says so.
- Return one result for every supplied page.

Return ONLY valid JSON:
{{
  "jobs": [
    {{
      "original_source_url": "",
      "listing_url": "",
      "is_individual_listing": false,
      "title": "",
      "company": "",
      "location": "",
      "full_description": null,
      "required_skills": [],
      "preferred_skills": [],
      "skills_not_classified": [],
      "experience_requirements": [],
      "qualification_requirements": [],
      "evidence_notes": [],
      "limitations": []
    }}
  ]
}}

RETRIEVED PAGES:
{json.dumps(pages_for_analysis, ensure_ascii=False)}
"""
        result = send_message(prompt)
        parsed = _extract_json(result.get("response", ""))
        for extracted in parsed.get("jobs", []):
            if not isinstance(extracted, dict):
                continue
            key = _normalise_url(extracted.get("original_source_url") or "")
            if key:
                extracted_by_original[key] = extracted

    enriched = []

    for item in prepared:
        original = dict(item["original"])
        original_url = item["original_url"]
        listing_url = item["listing_url"]
        page = item["page"]
        extracted = extracted_by_original.get(_normalise_url(original_url), {})

        if not page.get("ok"):
            original.update({
                "discovery_url": original_url,
                "source_url": original_url,
                "url": original_url,
                "status": "DISCOVERED",
                "full_description": None,
                "required_skills": [],
                "preferred_skills": [],
                "limitations": [page.get("error") or "Public page retrieval failed."],
            })
            enriched.append(original)
            continue

        title = str(extracted.get("title") or "").strip()
        company = str(extracted.get("company") or "").strip()
        location = str(extracted.get("location") or "").strip()
        description = str(extracted.get("full_description") or "").strip()
        is_individual = extracted.get("is_individual_listing") is True

        # Require retrieved page text to support the key identity fields.
        retrieved_norm = _normalise_match_text(page.get("text", ""))
        title_supported = bool(title) and (
            _normalise_match_text(title) in retrieved_norm
        )
        company_supported = bool(company) and (
            _normalise_match_text(company) in retrieved_norm
        )
        location_supported = bool(location) and (
            _normalise_match_text(location) in retrieved_norm
        )

        verified = bool(
            is_individual and title_supported and company_supported and location_supported
        )
        analysed = bool(verified and len(description) >= 250)

        status_value = "ANALYSED" if analysed else "VERIFIED" if verified else "DISCOVERED"

        original.update({
            "title": title if title_supported else original.get("title"),
            "company": company if company_supported else original.get("company"),
            "location": location if location_supported else original.get("location"),
            "discovery_url": original_url,
            "source_url": listing_url,
            "url": listing_url,
            "source": source_from_url(listing_url),
            "source_type": "individual_job_listing" if verified else "aggregator_listing",
            "linkedin_url": (
                listing_url
                if urlparse(listing_url).netloc.lower().removeprefix("www.") == "linkedin.com"
                and urlparse(listing_url).path.startswith("/jobs/")
                else None
            ),
            "status": status_value,
            "full_description": description[:30000] if analysed else None,
            "required_skills": extracted.get("required_skills", []) if analysed else [],
            "preferred_skills": extracted.get("preferred_skills", []) if analysed else [],
            "skills_not_classified": extracted.get("skills_not_classified", []) if analysed else [],
            "experience_requirements": extracted.get("experience_requirements", []) if analysed else [],
            "qualification_requirements": extracted.get("qualification_requirements", []) if analysed else [],
            "evidence_notes": extracted.get("evidence_notes", []),
            "limitations": extracted.get("limitations", []) if isinstance(extracted.get("limitations"), list) else [],
        })

        if not extracted:
            original["limitations"] = ["Page was retrieved, but the Foundry extraction response did not include a matching result."]
        elif not verified:
            original["limitations"] = original.get("limitations", []) + [
                "The retrieved page did not provide sufficient evidence to confirm an individual vacancy and its title, company and location."
            ]
        elif not analysed:
            original["limitations"] = original.get("limitations", []) + [
                "The full job description was not extracted or was shorter than 250 characters."
            ]

        enriched.append(original)

    return enriched


# ============================================================
# 5. CV-TO-JOB MATCHING
# ============================================================

def compare_cv_to_linkedin_jobs(
    cv_analysis: dict,
    discovered_jobs: list,
) -> dict:
    """
    Compare CV evidence against ANALYSED job descriptions only.

    DISCOVERED and VERIFIED vacancies are excluded.
    """

    analysed_jobs = [
        job
        for job in discovered_jobs
        if (
            isinstance(job, dict)
            and job.get("status") == "ANALYSED"
            and str(
                job.get("full_description") or ""
            ).strip()
        )
    ]

    if not analysed_jobs:

        return {
            "job_count_analysed": 0,

            "message": (
                "No full job descriptions were accessible. "
                "Discovered and verified listings are retained, "
                "but a reliable skills comparison cannot "
                "yet be performed."
            ),

            "skills": [],
            "job_results": [],

            "limitations": [
                "Only ANALYSED vacancies contribute to "
                "skill demand and CV matching."
            ],
        }

    cv_evidence = {
        "professional_summary": cv_analysis.get(
            "professional_summary"
        ),

        "education": cv_analysis.get(
            "education", []
        ),

        "technical_skills": cv_analysis.get(
            "technical_skills", []
        ),

        "soft_skills": cv_analysis.get(
            "soft_skills", []
        ),

        "tools_and_technologies": cv_analysis.get(
            "tools_and_technologies", []
        ),

        "projects": cv_analysis.get(
            "projects", []
        ),

        "certifications": cv_analysis.get(
            "certifications", []
        ),
    }

    prompt = f"""
You are CareerIntel AI's CV-to-job matching and skill
intelligence component.

Compare the candidate CV against ONLY the supplied
ANALYSED job descriptions.

Do not invent candidate skills or job requirements.

A skill is MATCHED only when the CV provides evidence.

A skill is WEAK EVIDENCE when the CV mentions it
but does not demonstrate sufficient practical experience.

A skill is NOT DEMONSTRATED when the CV provides
no supporting evidence.

Not demonstrated does not mean the candidate
definitely lacks the skill.

SKILL DEMAND CALCULATION

Calculate jobs_requiring using only the supplied
ANALYSED vacancies.

Use:

(number of analysed jobs requiring a skill
 / total analysed jobs) * 100

Do not include DISCOVERED or VERIFIED vacancies.

Return ONLY valid JSON:

{{
    "overall_match_percentage": null,
    "summary": "",
    "job_count_analysed": {len(analysed_jobs)},

    "skills": [
        {{
            "name": "",
            "jobs_requiring": 0,
            "demand_percentage": 0,
            "cv_status": "matched",
            "cv_evidence": "",
            "priority": "high"
        }}
    ],

    "job_results": [
        {{
            "title": "",
            "company": "",
            "listing_url": "",
            "match_percentage": null,
            "matched_requirements": [],
            "weak_evidence": [],
            "not_demonstrated": []
        }}
    ],

    "cv_improvements": [],
    "recommended_projects": [],
    "limitations": []
}}

CV EVIDENCE:

{json.dumps(cv_evidence, ensure_ascii=False)}

ANALYSED JOBS:

{json.dumps(analysed_jobs, ensure_ascii=False)}
"""

    result = send_message(prompt)

    report = _extract_json(
        result.get("response", "")
    )

    report["job_count_analysed"] = len(analysed_jobs)

    report["job_results"] = report.get(
        "job_results", []
    )[:len(analysed_jobs)]

    report.setdefault("skills", [])
    report.setdefault("limitations", [])

    report["limitations"].append(
        "Match scores are indicative comparisons, "
        "not probabilities of getting hired."
    )

    return report
