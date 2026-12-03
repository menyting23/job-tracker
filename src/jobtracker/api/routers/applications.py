from __future__ import annotations

import io

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from jobtracker.db import get_db
from jobtracker.models import Application
from jobtracker.schemas import (
    ApplicationDetail,
    ApplicationIn,
    ApplicationOut,
    EventIn,
    EventOut,
    ImportResultOut,
)
from jobtracker.services import ingest

router = APIRouter(tags=["applications"])


@router.post("/applications", response_model=ApplicationOut, status_code=status.HTTP_201_CREATED)
def create_application(body: ApplicationIn, db: Session = Depends(get_db)):
    try:
        app = ingest.quick_add(
            db,
            company=body.company,
            role=body.role,
            source=body.source,
            resume_version=body.resume_version,
            applied_date=body.applied_date,
            location=body.location,
            job_url=str(body.job_url) if body.job_url else None,
            salary_range=body.salary_range,
            referrer_id=body.referrer_id,
            notes=body.notes,
            allow_duplicate=body.allow_duplicate,
        )
    except ingest.DuplicateApplicationError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    db.commit()
    return app


@router.get("/applications", response_model=list[ApplicationOut])
def list_applications(
    stage: str | None = None,
    source: str | None = None,
    company: str | None = None,
    limit: int = Query(100, le=1000),
    db: Session = Depends(get_db),
):
    stmt = select(Application).order_by(Application.applied_date.desc(), Application.id.desc())
    if stage:
        stmt = stmt.where(Application.current_stage == stage)
    if source:
        stmt = stmt.where(Application.source == source)
    if company:
        stmt = stmt.where(Application.company.ilike(f"%{company}%"))
    return db.scalars(stmt.limit(limit)).all()


@router.get("/applications/{app_id}", response_model=ApplicationDetail)
def get_application(app_id: int, db: Session = Depends(get_db)):
    app = db.scalar(
        select(Application)
        .options(selectinload(Application.events))
        .where(Application.id == app_id)
    )
    if app is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Application not found")
    return app


@router.post(
    "/applications/{app_id}/events", response_model=EventOut, status_code=status.HTTP_201_CREATED
)
def create_event(app_id: int, body: EventIn, db: Session = Depends(get_db)):
    try:
        ev = ingest.add_event(db, app_id, body.event_type, body.event_date, body.notes)
    except ingest.NotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    db.commit()
    return ev


@router.post("/import/csv", response_model=ImportResultOut, tags=["import"])
async def import_csv(file: UploadFile = File(...), db: Session = Depends(get_db)):
    content = (await file.read()).decode("utf-8-sig")
    result = ingest.import_csv(db, io.StringIO(content))
    db.commit()
    return ImportResultOut(**result.__dict__)
