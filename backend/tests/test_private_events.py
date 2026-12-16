from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.database import engine, get_db
from app.main import app
from app.routers.auth import create_access_token


@pytest.fixture
def db():
    # Endpoint commits release savepoints. Roll back only this test's transaction.
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            with Session(connection, join_transaction_mode="create_savepoint") as session:
                yield session
        finally:
            transaction.rollback()


@pytest.fixture
def client(db):
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        del app.dependency_overrides[get_db]


@pytest.fixture
def users(db):
    accounts = {
        name: models.User(email=f"{uuid4()}@example.com", display_name=name, role=role)
        for name, role in [
            ("student", models.UserRole.student),
            ("owner", models.UserRole.organizer),
            ("other", models.UserRole.organizer),
            ("admin", models.UserRole.admin),
        ]
    }
    db.add_all(accounts.values())
    db.commit()
    return accounts


def auth(users, actor):
    if actor == "anonymous":
        return {}
    token = create_access_token({"sub": str(users[actor].id)})
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def event(db, users):
    start = datetime.utcnow() + timedelta(days=1)
    event = models.Event(
        organizer_id=users["owner"].id, title="Private seminar", description="Restricted",
        location="Room 12", starts_at=start, ends_at=start + timedelta(hours=1),
        is_public=False, capacity=7,
    )
    db.add(event)
    db.commit()
    return event


@pytest.mark.parametrize("actor", ["anonymous", "student", "other", "owner", "admin"])
@pytest.mark.parametrize("path", ["/api/events/{}", "/api/rsvps/event/{}/count"])
def test_private_reads(client, users, event, actor, path):
    headers = auth(users, actor)
    response = client.get(path.format(event.id), headers=headers)
    assert "no-store" in response.headers["Cache-Control"]
    if actor in ("owner", "admin"):
        assert response.status_code == 200
        if path.endswith("/count"):
            assert response.json()["capacity"] == 7
        else:
            assert response.json()["title"] == event.title
    else:
        missing = client.get(path.format(uuid4()), headers=headers)
        assert response.status_code == missing.status_code == 404
        assert response.json() == missing.json() == {"detail": "Event not found"}


@pytest.mark.parametrize("actor", ["student", "other", "anonymous"])
@pytest.mark.parametrize("method", ["POST", "PUT"])
def test_denied_rsvp_cannot_create_records(client, db, users, event, actor, method):
    path = "/api/rsvps"
    payload = {"status": "rsvped"}
    if method == "POST":
        payload["event_id"] = str(event.id)
    else:
        path += f"/me/{event.id}"
    response = client.request(method, path, headers=auth(users, actor), json=payload)
    assert response.status_code == 404
    assert db.scalar(select(models.RSVP).filter_by(event_id=event.id)) is None
    assert db.scalar(select(models.Notification).filter_by(event_id=event.id)) is None


@pytest.mark.parametrize("method", ["GET", "PUT", "POST"])
@pytest.mark.parametrize("actor", ["anonymous", "student", "other"])
def test_organizer_routes_conceal_private_event(client, users, event, actor, method):
    path = "/api/organizer/events/{}"
    if method == "POST":
        path += "/send-push"
    kwargs = {"json": {"title": "Edited"}} if method == "PUT" else {}
    headers = auth(users, actor)
    response = client.request(method, path.format(event.id), headers=headers, **kwargs)
    missing = client.request(method, path.format(uuid4()), headers=headers, **kwargs)
    assert response.status_code == missing.status_code == 404
    assert response.json() == missing.json()
    assert event.title == "Private seminar"


@pytest.mark.parametrize("actor", ["owner", "admin"])
def test_private_management_and_discovery(client, users, event, actor):
    headers = auth(users, actor)
    path = f"/api/organizer/events/{event.id}"
    assert client.get(path, headers=headers).status_code == 200
    assert client.put(path, headers=headers, json={"title": "Updated"}).status_code == 200
    assert client.post(path + "/send-push", headers=headers).status_code == 200
    mine = client.get("/api/organizer/events", headers=auth(users, "owner")).json()
    assert str(event.id) in {item["id"] for item in mine}
    for viewer in ("anonymous", "student", "owner", "admin"):
        public = client.get("/api/events/", headers=auth(users, viewer))
        assert public.status_code == 200
        assert str(event.id) not in {item["id"] for item in public.json()}


def test_public_discovery_and_rsvp(client, db, users, event):
    event.is_public = True
    db.commit()
    eid = str(event.id)
    assert eid in {item["id"] for item in client.get("/api/events/").json()}
    student = auth(users, "student")
    for headers in ({}, student):
        assert client.get(f"/api/events/{eid}", headers=headers).json()["title"] == event.title
        assert client.get(f"/api/rsvps/event/{eid}/count", headers=headers).json()["count"] == 0
    payload = {"event_id": eid}
    assert client.post("/api/rsvps", json=payload).status_code == 401
    assert client.post("/api/rsvps", headers=student, json=payload).status_code == 201
    assert client.get(f"/api/rsvps/event/{eid}/count").json()["count"] == 1
    assert client.get("/api/rsvps/me/map", headers=student).json()[eid] == "rsvped"
    assert client.get("/api/rsvps/me", headers=student).json()[0]["event_id"] == eid
    path = f"/api/rsvps/me/{eid}"
    assert client.get(path, headers=student).json()["status"] == "rsvped"
    assert client.put(path, headers=student, json={"status": "cancelled"}).status_code == 200
    assert client.delete(path, headers=student).status_code == 204


@pytest.fixture
def former_attendee(client, db, users, event):
    event.is_public = True
    db.commit()
    student = auth(users, "student")
    response = client.post("/api/rsvps", headers=student, json={"event_id": str(event.id)})
    assert response.status_code == 201
    notification = client.get("/api/notifications/me", headers=student).json()[0]
    path = f"/api/organizer/events/{event.id}"
    response = client.put(path, headers=auth(users, "owner"), json={"is_public": False})
    assert response.status_code == 200
    return student, notification["id"]


@pytest.mark.parametrize("method", ["GET", "PUT", "POST", "DELETE"])
def test_existing_rsvp_no_longer_accessible(client, db, event, former_attendee, method):
    headers, _ = former_attendee
    path = f"/api/rsvps/me/{event.id}"
    kwargs = {}
    if method == "POST":
        path = "/api/rsvps"
        kwargs["json"] = {"event_id": str(event.id), "status": "cancelled"}
    if method == "PUT":
        kwargs["json"] = {"status": "cancelled"}
    response = client.request(method, path, headers=headers, **kwargs)
    assert response.status_code == 404
    assert db.scalar(select(models.RSVP.status).filter_by(event_id=event.id)) == "rsvped"


@pytest.mark.parametrize("path,expected", [
    ("/api/rsvps/me", []), ("/api/rsvps/me/map", {}), ("/api/notifications/me", []),
])
def test_privacy_change_hides_prior_records(client, former_attendee, path, expected):
    headers, _ = former_attendee
    assert client.get(path, headers=headers).json() == expected


def test_hidden_notifications_cannot_be_read_or_modified(client, db, event, former_attendee):
    headers, notification_id = former_attendee
    response = client.patch(f"/api/notifications/{notification_id}", headers=headers,
                            json={"is_read": True})
    assert response.status_code == 404
    assert client.post("/api/notifications/me/mark-all-read", headers=headers).json() == {"updated": 0}
    assert db.scalar(select(models.Notification.is_read).filter_by(event_id=event.id)) is False


def test_private_reminders_skip_former_attendees(client, users, event, former_attendee):
    response = client.post(f"/api/organizer/events/{event.id}/send-push", headers=auth(users, "owner"))
    assert response.json() == {"sent": 0}


def test_invalid_credentials_cannot_read_or_write_private_event(client, event):
    headers = {"Authorization": "Bearer invalid"}
    assert client.get(f"/api/events/{event.id}", headers=headers).status_code == 404
    assert client.get(f"/api/rsvps/event/{event.id}/count", headers=headers).status_code == 404
    response = client.post("/api/rsvps", headers=headers, json={"event_id": str(event.id)})
    assert response.status_code == 404


def test_role_is_checked_in_database_even_for_owner(client, db, users, event):
    headers = auth(users, "owner")
    users["owner"].role = models.UserRole.student
    db.commit()
    assert client.get(f"/api/events/{event.id}", headers=headers).status_code == 404


@pytest.mark.parametrize("actor", ["owner", "admin"])
def test_private_reminders_reach_authorized_users(client, users, event, actor):
    headers = auth(users, actor)
    eid = str(event.id)
    assert client.post("/api/rsvps", headers=headers, json={"event_id": eid}).status_code == 201
    assert client.get("/api/rsvps/me/map", headers=headers).json() == {eid: "rsvped"}
    response = client.post(f"/api/organizer/events/{eid}/send-push", headers=auth(users, "owner"))
    assert response.json() == {"sent": 1}
    items = client.get("/api/notifications/me", headers=headers).json()
    assert {item["kind"] for item in items} == {"rsvp", "reminder"}


def test_public_reminder_and_unlinked_notifications(client, db, event, users):
    event.is_public = True
    db.add(models.Notification(
        user_id=users["student"].id, kind=models.NotificationKind.system,
        title="Welcome", message="System message",
    ))
    db.commit()
    student = auth(users, "student")
    assert client.post("/api/rsvps", headers=student, json={"event_id": str(event.id)}).status_code == 201
    path = f"/api/organizer/events/{event.id}/send-push"
    assert client.post(path, headers=auth(users, "other")).status_code == 403
    assert client.post(path, headers=auth(users, "owner")).json() == {"sent": 1}
    items = client.get("/api/notifications/me", headers=student).json()
    assert {item["kind"] for item in items} == {"system", "reminder", "rsvp"}
    path = f"/api/notifications/{items[0]['id']}"
    response = client.patch(path, headers=auth(users, "other"), json={"is_read": True})
    assert response.status_code == 404
    assert client.patch(path, headers=student, json={"is_read": True}).status_code == 200
    assert client.post("/api/notifications/me/mark-all-read", headers=student).json() == {"updated": 2}
