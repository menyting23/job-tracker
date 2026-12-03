from __future__ import annotations

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.orm import Session

from jobtracker.api.routers import applications, contacts, postings
from jobtracker.db import get_db

app = FastAPI(
    title="Job Application Tracker",
    version="0.2.0",
    description="Log applications, track stages as events, discover matching jobs.",
)
app.include_router(applications.router)
app.include_router(contacts.router)
app.include_router(postings.router)


@app.get("/health", tags=["meta"])
def health(db: Session = Depends(get_db)) -> dict:
    db.execute(text("SELECT 1"))
    return {"status": "ok"}
