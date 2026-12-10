import csv, io, re
from uuid import uuid4
from fastapi import FastAPI, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, String, Integer, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker, Session

engine = create_engine("sqlite:///./leadforge.db", connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

class Base(DeclarativeBase): pass
class Lead(Base):
    __tablename__ = "leads"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    company_name: Mapped[str] = mapped_column(String(250))
    website: Mapped[str] = mapped_column(String(500), default="")
    company_type: Mapped[str] = mapped_column(String(80), default="Unknown")
    products: Mapped[str] = mapped_column(Text, default="")
    location: Mapped[str] = mapped_column(String(250), default="")
    source_url: Mapped[str] = mapped_column(String(1000), default="")
    evidence_summary: Mapped[str] = mapped_column(Text, default="")
    lead_score: Mapped[int] = mapped_column(Integer, default=0)
    review_status: Mapped[str] = mapped_column(String(40), default="Needs Review")
    search_id: Mapped[str] = mapped_column(String(36), index=True)

Base.metadata.create_all(bind=engine)
app = FastAPI(title="LeadForge AI API", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173","http://127.0.0.1:5173"], allow_methods=["*"], allow_headers=["*"])

class SearchRequest(BaseModel):
    category: str = Field(min_length=2, max_length=120)
    region: str = Field(min_length=2, max_length=120)
    keywords: str = Field(default="", max_length=250)
    company_type: str = "Manufacturer"
    max_results: int = Field(default=25, ge=1, le=100)

def get_db():
    db = SessionLocal()
    try: yield db
    finally: db.close()

def build_queries(category, region, keywords=""):
    queries = [f"{category} manufacturers in {region}", f"{category} manufacturing companies {region}", f"official websites of {category} manufacturers {region}"]
    queries += [f"{x.strip()} manufacturers in {region}" for x in re.split(r"[,;]", keywords) if x.strip()]
    return list(dict.fromkeys(queries))

@app.get("/health")
def health():
    return {"status":"ok", "mode":"demo", "live_discovery_enabled":False}

@app.post("/api/searches")
def create_search(payload: SearchRequest, db: Session = Depends(get_db)):
    sid = str(uuid4())
    queries = build_queries(payload.category, payload.region, payload.keywords)
    # Fixture provider only: replace with a permitted search API adapter for live discovery.
    records = [{
        "company_name": f"DEMO — Candidate {i+1}", "website":"", "company_type":"Unknown",
        "products":"Sample product category — not real company data", "location":"Sample region",
        "source_url":"", "evidence_summary":"Demo fixture only. No live discovery or verification performed.",
        "lead_score":5, "review_status":"Needs Review", "search_id":sid
    } for i in range(min(payload.max_results, 3))]
    db.add_all([Lead(**x) for x in records]); db.commit()
    return {"search_id":sid,"status":"completed_demo","queries":queries,"leads_found":len(records),
            "note":"Demo mode: records are fixtures, not real companies. Configure a permitted provider for live discovery."}

@app.get("/api/leads")
def list_leads(db: Session = Depends(get_db)):
    return [ {c.name:getattr(x,c.name) for c in Lead.__table__.columns} for x in db.query(Lead).order_by(Lead.id.desc()).limit(500).all() ]

@app.get("/api/exports.csv")
def export_csv(db: Session = Depends(get_db)):
    rows = db.query(Lead).order_by(Lead.id.desc()).all()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Company Name","Website","Company Type","Products","Location","Lead Score","Review Status","Evidence Summary","Source URL"])
    for x in rows:
        vals = [x.company_name,x.website,x.company_type,x.products,x.location,x.lead_score,x.review_status,x.evidence_summary,x.source_url]
        writer.writerow([("'" + v if isinstance(v,str) and v.startswith(("=","+","-","@")) else v) for v in vals])
    output.seek(0)
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv", headers={"Content-Disposition":'attachment; filename="leadforge-leads.csv"'})
