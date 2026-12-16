
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.database import SessionLocal
from app.main import app
from app.models import User


@pytest.fixture
def test_email():
    email = f"registration-{uuid4().hex}@example.com"
    yield email

    # Cleanup runs even when an assertion fails.
    with SessionLocal() as db:
        db.execute(delete(User).where(User.email == email))
        db.commit()


@pytest.mark.parametrize("role", ["admin", "organizer"])
def test_public_registration_rejects_privileged_roles(role, test_email):
    payload = {
        "email": test_email,
        "display_name": "Security Test",
        "password": "TestOnly-Pass123!",
        "role": role,
    }

    with TestClient(app) as client:
        response = client.post("/api/auth/register", json=payload)

    assert response.status_code == 422

    # Rejection must not create an account.
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == test_email))
        assert user is None


@pytest.mark.parametrize("explicit_role", [False, True])
def test_public_registration_creates_student(explicit_role, test_email):
    payload = {
        "email": test_email,
        "display_name": "Student Test",
        "password": "TestOnly-Pass123!",
    }

    if explicit_role:
        payload["role"] = "student"

    with TestClient(app) as client:
        response = client.post("/api/auth/register", json=payload)

    assert response.status_code == 201
    assert response.json()["role"] == "student"

    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == test_email))
        assert user is not None
        assert user.role.value == "student"
