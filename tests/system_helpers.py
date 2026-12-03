"""Shared helpers for the whole-system tests (test_system_*.py)."""

from __future__ import annotations

from app.core.permissions import TWO_FA_SESSION_KEY
from app.extensions import db
from app.users.models import User
from app.users.services import create_organization, create_user

PASSWORD = "securepassword1"


class Browser:
    """A logged-in user. Every request gets its own app context, like in
    production: Flask-Login caches the user on `g`, so sharing the test's
    ambient context would leak one user's identity into another's request."""

    def __init__(self, app, email: str | None = None, password: str = PASSWORD):
        self.app = app
        self.client = app.test_client()
        if email:
            response = self.post("/auth/login", data={"email": email, "password": password})
            assert response.status_code == 302, response.get_data(as_text=True)[:500]
            with self.client.session_transaction() as sess:
                sess[TWO_FA_SESSION_KEY] = True

    def open(self, method: str, path: str, **kwargs):
        db.session.commit()
        with self.app.app_context():
            response = self.client.open(path, method=method, **kwargs)
        db.session.expire_all()
        return response

    def get(self, path, **kw):
        return self.open("GET", path, **kw)

    def post(self, path, **kw):
        return self.open("POST", path, **kw)

    def put(self, path, **kw):
        return self.open("PUT", path, **kw)

    def patch(self, path, **kw):
        return self.open("PATCH", path, **kw)

    def delete(self, path, **kw):
        return self.open("DELETE", path, **kw)


def make_user(email: str, role: str, org_id: int | None) -> User:
    user = create_user(email, PASSWORD, role=role, organization_id=org_id)
    user.totp_enabled = True
    db.session.commit()
    return user


def make_org(slug: str):
    """(organization, admin, plain user)"""
    org = create_organization(f"Org {slug}", slug)
    db.session.flush()
    admin = make_user(f"admin@{slug}.fi", "admin", org.id)
    user = make_user(f"user@{slug}.fi", "user", org.id)
    return org, admin, user


def make_superadmin(email: str = "root@flowleads-test.fi") -> User:
    return make_user(email, "superadmin", None)


def ok(response, *codes):
    codes = codes or (200,)
    assert response.status_code in codes, (
        f"{response.status_code} {response.headers.get('Location', '')} "
        f"{response.get_data(as_text=True)[:600]}"
    )
    return response
