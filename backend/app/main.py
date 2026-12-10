import csv
import io
import re
from urllib.parse import urlparse

from ddgs import DDGS
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import (
    Column,
    Integer,
    String,
    Text,
    create_engine,
)
from sqlalchemy.orm import declarative_base, sessionmaker


# ============================================================
# CONFIGURATION
# ============================================================

DATABASE_URL = "sqlite:///./leadforge.db"

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False},
)

SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)

Base = declarative_base()

app = FastAPI(
    title="LeadForge AI",
    description="Free web-search-powered B2B lead discovery.",
    version="0.2.0",
)


# ============================================================
# CORS
# ============================================================

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ============================================================
# DATABASE MODEL
# ============================================================

class Lead(Base):
    __tablename__ = "leads"

    id = Column(Integer, primary_key=True, index=True)

    company_name = Column(String, nullable=False)
    website = Column(String, default="")
    company_type = Column(String, default="Unknown")
    products = Column(Text, default="")
    location = Column(String, default="")

    source_url = Column(String, default="")
    evidence_summary = Column(Text, default="")

    lead_score = Column(Integer, default=0)
    review_status = Column(String, default="Needs Review")

    search_id = Column(String, default="")


Base.metadata.create_all(bind=engine)


# ============================================================
# REQUEST SCHEMA
# ============================================================

class SearchRequest(BaseModel):
    category: str = Field(
        min_length=2,
        max_length=120,
    )

    region: str = Field(
        min_length=2,
        max_length=120,
    )

    keywords: str = Field(
        default="",
        max_length=250,
    )

    company_type: str = Field(
        default="Manufacturer",
        max_length=50,
    )

    max_results: int = Field(
        default=25,
        ge=1,
        le=100,
    )


# ============================================================
# NORMALIZATION HELPERS
# ============================================================

def normalize_name(name: str) -> str:
    """Normalize a company name for duplicate detection."""

    name = (name or "").strip().lower()

    name = re.sub(
        r"\b(private limited|pvt\.?\s*ltd\.?|limited|ltd\.?|llp)\b",
        "",
        name,
    )

    name = re.sub(r"[^a-z0-9]", "", name)

    return name


def normalize_domain(url: str) -> str:
    """Extract a normalized domain from a URL."""

    if not url:
        return ""

    url = url.strip()

    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    try:
        parsed = urlparse(url)
        domain = (parsed.hostname or "").lower()

        if domain.startswith("www."):
            domain = domain[4:]

        return domain

    except Exception:
        return ""


def website_from_url(url: str) -> str:
    """Return the base URL for the supplied search-result URL."""

    domain = normalize_domain(url)

    if not domain:
        return ""

    return f"https://{domain}"


# ============================================================
# SEARCH QUERY GENERATION
# ============================================================

def build_queries(payload: SearchRequest) -> list[str]:
    """
    Generate focused queries first, followed by broader queries
    for improved discovery when local searches are insufficient.
    """

    category = payload.category.strip()
    region = payload.region.strip()

    queries = [
        f"{category} manufacturers in {region}",
        f"{category} manufacturing companies in {region}",
        f"{category} factory official website {region}",
    ]

    keywords = re.split(
        r"[,;\n]+",
        payload.keywords or "",
    )

    for keyword in keywords:
        keyword = keyword.strip()

        if keyword:
            queries.append(
                f"{keyword} manufacturers in {region}"
            )

    # Broader searches help discover companies that are not
    # indexed under the exact city name.
    region_parts = [
        part.strip()
        for part in region.split(",")
        if part.strip()
    ]

    if len(region_parts) >= 2:
        state_region = ", ".join(region_parts[1:])

        queries.extend([
            f"{category} manufacturers in {state_region}",
            f"{category} manufacturing companies in {state_region}",
        ])

    queries.extend([
        f"{category} manufacturers India",
        f"{category} manufacturing companies India",
    ])

    # Remove duplicate queries while preserving order.
    unique_queries = []
    seen_queries = set()

    for query in queries:
        key = query.lower().strip()

        if key not in seen_queries:
            seen_queries.add(key)
            unique_queries.append(query)

    return unique_queries


# ============================================================
# COMPANY CLASSIFICATION
# ============================================================

def classify_company(
    title: str,
    snippet: str,
) -> str:
    """
    Preliminary classification based on search-result text.

    This is a heuristic, not independent verification.
    """

    text = f"{title} {snippet}".lower()

    manufacturer_terms = [
        "manufacturer",
        "manufacturers",
        "manufacturing",
        "manufactures",
        "manufactured by",
        "our factory",
        "production facility",
        "factory",
        "industrial plant",
        "made in our facility",
        "oem",
    ]

    distributor_terms = [
        "distributor",
        "distributors",
        "wholesale distributor",
        "authorized dealer",
        "authorised dealer",
        "reseller",
        "dealership",
    ]

    has_manufacturer = any(
        term in text for term in manufacturer_terms
    )

    has_distributor = any(
        term in text for term in distributor_terms
    )

    if has_manufacturer and not has_distributor:
        return "Manufacturer"

    if has_distributor and not has_manufacturer:
        return "Distributor"

    return "Unknown"


# ============================================================
# LEAD SCORING
# ============================================================

def score_lead(
    name: str,
    website: str,
    source_url: str,
    products: str,
    company_type: str,
) -> int:
    """
    Calculate a preliminary lead-priority score from 0 to 100.

    The score indicates prioritization, not verified quality.
    """

    score = 0

    if name and len(name.strip()) >= 3:
        score += 10

    if website:
        score += 20

    if source_url:
        score += 10

    if products and len(products.strip()) >= 20:
        score += 20

    if company_type == "Manufacturer":
        score += 25

    elif company_type == "Distributor":
        score += 10

    if normalize_domain(website):
        score += 10

    return min(score, 100)


# ============================================================
# DATABASE DUPLICATE DETECTION
# ============================================================

def get_existing_domains(db) -> set[str]:
    """Retrieve existing website domains from the database."""

    existing_domains = set()

    leads = db.query(Lead).all()

    for lead in leads:
        domain = normalize_domain(lead.website)

        if domain:
            existing_domains.add(domain)

    return existing_domains


def get_existing_names(db) -> set[str]:
    """Retrieve normalized company names from the database."""

    existing_names = set()

    leads = db.query(Lead).all()

    for lead in leads:
        normalized = normalize_name(lead.company_name)

        if normalized:
            existing_names.add(normalized)

    return existing_names


# ============================================================
# FREE SEARCH DISCOVERY ENGINE
# ============================================================

def discover_candidates(
    queries: list[str],
    max_results: int,
) -> tuple[list[dict], list[dict]]:
    """
    Search the web using DDGS.

    Returns:
        candidates: collected search-result candidates
        errors: genuine query errors

    A query returning no results does not stop other queries.
    """

    candidates = []
    errors = []

    seen_domains = set()
    seen_names = set()

    try:
        search_client = DDGS()

    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail={
                "message": (
                    "Could not initialize the free search provider."
                ),
                "errors": [str(exc)],
            },
        )

    attempted_queries = 0
    failed_queries = 0

    for query in queries:

        if len(candidates) >= max_results:
            break

        attempted_queries += 1

        try:
            remaining = max_results - len(candidates)

            results = search_client.text(
                query,
                max_results=min(remaining, 10),
            )

            if not results:
                continue

            for result in results:

                if len(candidates) >= max_results:
                    break

                title = (
                    result.get("title") or ""
                ).strip()

                source_url = (
                    result.get("href") or ""
                ).strip()

                snippet = (
                    result.get("body") or ""
                ).strip()

                if not title or not source_url:
                    continue

                domain = normalize_domain(source_url)
                normalized_name = normalize_name(title)

                # Avoid duplicate search results.
                if (
                    domain
                    and domain in seen_domains
                ):
                    continue

                if (
                    normalized_name
                    and normalized_name in seen_names
                ):
                    continue

                if domain:
                    seen_domains.add(domain)

                if normalized_name:
                    seen_names.add(normalized_name)

                company_type = classify_company(
                    title,
                    snippet,
                )

                website = website_from_url(source_url)

                lead_score = score_lead(
                    title,
                    website,
                    source_url,
                    snippet,
                    company_type,
                )

                candidates.append({
                    "company_name": title,
                    "website": website,
                    "company_type": company_type,
                    "products": snippet,

                    # The search region is not necessarily
                    # the company's verified physical location.
                    "location": "",

                    "source_url": source_url,

                    "evidence_summary": (
                        "Candidate discovered through free web search. "
                        "The result title and snippet are preliminary "
                        "evidence. Verify the company's identity, "
                        "official website, physical location, products, "
                        "and manufacturer status before outreach."
                    ),

                    "lead_score": lead_score,
                })

        except Exception as exc:

            error_text = str(exc)

            # Some DDGS versions report no results by raising
            # an exception rather than returning an empty list.
            if "no results found" in error_text.lower():
                continue

            failed_queries += 1

            errors.append({
                "query": query,
                "error": error_text,
            })

            # Continue with the remaining queries.
            continue

    # Raise an error only when every attempted query failed
    # with a genuine provider/search exception and no results
    # were collected.
    if (
        not candidates
        and attempted_queries > 0
        and failed_queries == attempted_queries
    ):
        raise HTTPException(
            status_code=502,
            detail={
                "message": (
                    "The free search provider failed for all "
                    "attempted queries. Try again later."
                ),
                "errors": errors,
            },
        )

    return candidates, errors


# ============================================================
# HEALTH CHECK
# ============================================================

@app.get("/health")
def health_check():
    return {
        "status": "ok",
        "mode": "free_search",
        "search_provider": "ddgs",
        "live_discovery_enabled": True,
        "verification_note": (
            "Search results are candidates and require review."
        ),
    }


# ============================================================
# CREATE SEARCH
# ============================================================

@app.post("/api/searches")
def create_search(payload: SearchRequest):

    db = SessionLocal()

    try:
        queries = build_queries(payload)

        candidates, provider_errors = discover_candidates(
            queries=queries,
            max_results=payload.max_results,
        )

        existing_domains = get_existing_domains(db)
        existing_names = get_existing_names(db)

        search_id = __import__("uuid").uuid4().hex[:12]

        leads_saved = 0
        duplicates_skipped = 0
        filtered_out = 0

        requested_type = payload.company_type.strip().lower()

        for candidate in candidates:

            domain = normalize_domain(
                candidate.get("website", "")
            )

            normalized_name = normalize_name(
                candidate.get("company_name", "")
            )

            # Filter by requested company type.
            if requested_type == "manufacturer":
                if candidate["company_type"] == "Distributor":
                    filtered_out += 1
                    continue

            elif requested_type == "distributor":
                if candidate["company_type"] == "Manufacturer":
                    filtered_out += 1
                    continue

            # Avoid saving existing companies again.
            if (
                domain and domain in existing_domains
            ) or (
                normalized_name
                and normalized_name in existing_names
            ):
                duplicates_skipped += 1
                continue

            lead = Lead(
                company_name=candidate["company_name"],
                website=candidate["website"],
                company_type=candidate["company_type"],
                products=candidate["products"],
                location=candidate["location"],
                source_url=candidate["source_url"],
                evidence_summary=candidate["evidence_summary"],
                lead_score=candidate["lead_score"],
                review_status="Needs Review",
                search_id=search_id,
            )

            db.add(lead)

            # Update the sets immediately so candidates from
            # this search cannot duplicate one another.
            if domain:
                existing_domains.add(domain)

            if normalized_name:
                existing_names.add(normalized_name)

            leads_saved += 1

        db.commit()

        return {
            "status": "completed",
            "mode": "free_search",
            "search_id": search_id,
            "search_provider": "ddgs",
            "queries": queries,
            "candidates_found": len(candidates),
            "leads_saved": leads_saved,
            "duplicates_skipped": duplicates_skipped,
            "filtered_out": filtered_out,
            "provider_warnings": provider_errors,
            "note": (
                "Results are preliminary candidates. "
                "Review company websites and evidence before "
                "contacting any company."
            ),
        }

    except HTTPException:
        db.rollback()
        raise

    except Exception as exc:
        db.rollback()

        raise HTTPException(
            status_code=500,
            detail={
                "message": "An error occurred while processing the search.",
                "error": str(exc),
            },
        )

    finally:
        db.close()


# ============================================================
# GET LEADS
# ============================================================

@app.get("/api/leads")
def get_leads(
    limit: int = Query(default=500, ge=1, le=1000),
):
    db = SessionLocal()

    try:
        leads = (
            db.query(Lead)
            .order_by(Lead.id.desc())
            .limit(limit)
            .all()
        )

        return [
            {
                "id": lead.id,
                "company_name": lead.company_name,
                "website": lead.website,
                "company_type": lead.company_type,
                "products": lead.products,
                "location": lead.location,
                "source_url": lead.source_url,
                "evidence_summary": lead.evidence_summary,
                "lead_score": lead.lead_score,
                "review_status": lead.review_status,
                "search_id": lead.search_id,
            }
            for lead in leads
        ]

    finally:
        db.close()


# ============================================================
# EXPORT LEADS TO CSV
# ============================================================

@app.get("/api/exports.csv")
def export_leads_csv():

    db = SessionLocal()

    try:
        leads = (
            db.query(Lead)
            .order_by(Lead.id.desc())
            .all()
        )

        output = io.StringIO()

        fieldnames = [
            "id",
            "company_name",
            "website",
            "company_type",
            "products",
            "location",
            "source_url",
            "evidence_summary",
            "lead_score",
            "review_status",
            "search_id",
        ]

        writer = csv.DictWriter(
            output,
            fieldnames=fieldnames,
        )

        writer.writeheader()

        for lead in leads:

            row = {
                "id": lead.id,
                "company_name": lead.company_name,
                "website": lead.website,
                "company_type": lead.company_type,
                "products": lead.products,
                "location": lead.location,
                "source_url": lead.source_url,
                "evidence_summary": lead.evidence_summary,
                "lead_score": lead.lead_score,
                "review_status": lead.review_status,
                "search_id": lead.search_id,
            }

            # Prevent spreadsheet formula injection.
            for key, value in row.items():

                if isinstance(value, str):
                    stripped = value.lstrip()

                    if stripped.startswith(
                        ("=", "+", "-", "@", "\t", "\r")
                    ):
                        row[key] = "'" + value

            writer.writerow(row)

        output.seek(0)

        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={
                "Content-Disposition": (
                    'attachment; filename="leadforge_leads.csv"'
                )
            },
        )

    finally:
        db.close()