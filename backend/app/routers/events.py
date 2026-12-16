from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session
from typing import List

from .. import models, schemas
from ..database import get_db
from ..permissions import get_visible_event
from .auth import get_optional_user

router = APIRouter(tags=["events"])


@router.get("/", response_model=List[schemas.EventListItem])
def list_events(db: Session = Depends(get_db)):
    events = (
        db.query(models.Event)
        .filter(models.Event.is_public == True)
        .order_by(models.Event.starts_at)
        .all()
    )

    return [
        schemas.EventListItem(
            id=str(event.id),
            title=event.title,
            location=event.location,
            starts_at=event.starts_at,
            ends_at=event.ends_at,
            tags=[t.tag for t in event.tags] if event.tags else [],
        )
        for event in events
    ]


@router.get("/{event_id}", response_model=schemas.EventDetail)
def get_event(
    event_id: UUID,
    response: Response,
    db: Session = Depends(get_db),
    viewer: models.User | None = Depends(get_optional_user),
):
    event = get_visible_event(db, event_id, viewer)
    response.headers["Cache-Control"] = "private, no-store"

    return schemas.EventDetail(
        id=str(event.id),
        organizer_id=str(event.organizer_id),
        title=event.title,
        description=event.description,
        location=event.location,
        starts_at=event.starts_at,
        ends_at=event.ends_at,
        is_public=event.is_public,
        tags=[t.tag for t in event.tags] if event.tags else [],
    )
