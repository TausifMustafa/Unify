from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from . import models


def visible_to(user: models.User | type[models.User] | None):
    """Filter events for one viewer, or for each joined reminder recipient."""
    public = models.Event.is_public.is_(True)
    if user is None:
        return public
    return or_(
        public,
        user.role == models.UserRole.admin,
        and_(
            user.role == models.UserRole.organizer,
            models.Event.organizer_id == user.id,
        ),
    )


def get_visible_event(
    db: Session, event_id: UUID, user: models.User | None, *, lock: bool = False
) -> models.Event:
    query = select(models.Event).where(models.Event.id == event_id, visible_to(user))
    if lock:
        # Keep visibility stable until the RSVP or reminder write commits.
        query = query.with_for_update(read=True)
    event = db.scalar(query)
    if event is None:
        raise HTTPException(
            status_code=404, detail="Event not found", headers={"Cache-Control": "no-store"}
        )
    return event
