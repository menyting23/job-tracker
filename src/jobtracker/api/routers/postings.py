from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from jobtracker.db import get_db
from jobtracker.models import JobPosting
from jobtracker.schemas import ApplicationOut, PostingOut
from jobtracker.services import discovery

router = APIRouter(prefix="/postings", tags=["discovery"])


@router.get("", response_model=list[PostingOut])
def list_postings(
    status_: str | None = Query(None, alias="status"),
    min_score: float | None = None,
    limit: int = Query(50, le=500),
    db: Session = Depends(get_db),
):
    stmt = select(JobPosting).order_by(JobPosting.score.desc().nulls_last())
    if status_:
        stmt = stmt.where(JobPosting.status == status_)
    if min_score is not None:
        stmt = stmt.where(JobPosting.score >= min_score)
    return db.scalars(stmt.limit(limit)).all()


@router.post("/{posting_id}/apply", response_model=ApplicationOut, status_code=201)
def apply_posting(posting_id: int, db: Session = Depends(get_db)):
    try:
        app = discovery.apply_to_posting(db, posting_id)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    db.commit()
    return app


@router.post("/{posting_id}/dismiss", response_model=PostingOut)
def dismiss_posting(posting_id: int, db: Session = Depends(get_db)):
    try:
        posting = discovery.dismiss_posting(db, posting_id)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    db.commit()
    return posting
