from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app import create_app
from app.auth import create_access_token, hash_password, verify_password


def _make_user(
    user_id: int = 1,
    email: str = "student@college.edu",
    password: str = "StrongPass123!",
    role: str = "student",
):
    return SimpleNamespace(
        id=user_id,
        name="Test Student",
        email=email,
        phone="9876543210",
        college="ABC Tech",
        password_hash=hash_password(password),
        role=role,
        created_at=datetime.now(timezone.utc),
    )


@pytest.fixture
def client():
    app = create_app({"TESTING": True})
    with app.test_client() as c:
        yield c


def test_bcrypt_hash_and_verify():
    hashed = hash_password("PromptWar2026!")
    assert hashed.startswith("$2b$12$")
    assert verify_password("PromptWar2026!", hashed) is True
    assert verify_password("WrongPassword", hashed) is False


def test_register_sets_jwt_httponly_cookie(client):
    fake_db = MagicMock()
    fake_db.execute.return_value.scalar_one_or_none.return_value = None

    def _add(obj):
        if getattr(obj, "id", None) is None and hasattr(obj, "email"):
            obj.id = 10
            obj.created_at = datetime.now(timezone.utc)

    fake_db.add.side_effect = _add

    with patch("app.routes.auth_routes.get_db", return_value=fake_db), \
         patch("app.utils.get_db", return_value=fake_db):
        resp = client.post(
            "/api/auth/register",
            json={
                "name": "Aarav",
                "email": "aarav@college.edu",
                "phone": "9876543210",
                "college": "MIT Fest",
                "password": "Password123!",
            },
        )

    assert resp.status_code == 201
    body = resp.get_json()
    assert body["user"]["email"] == "aarav@college.edu"
    assert body["user"]["role"] == "student"
    assert "csrf_token" in body

    cookies = resp.headers.getlist("Set-Cookie")
    cookie_blob = "\n".join(cookies)
    assert "access_token=" in cookie_blob
    assert "HttpOnly" in cookie_blob
    assert "SameSite=Lax" in cookie_blob


def test_login_success_and_wrong_password(client):
    user = _make_user(user_id=7, email="ada@college.edu", password="CorrectPassword1!")
    fake_db = MagicMock()
    fake_db.execute.return_value.scalar_one_or_none.return_value = user

    with patch("app.routes.auth_routes.get_db", return_value=fake_db), \
         patch("app.routes.auth_routes.check_rate_limit", return_value=(True, 9)), \
         patch("app.utils.check_rate_limit", return_value=(True, 9)), \
         patch("app.utils.get_db", return_value=fake_db):
        bad_resp = client.post(
            "/api/auth/login",
            json={"email": "ada@college.edu", "password": "WrongPassword"},
        )
        assert bad_resp.status_code == 401

        good_resp = client.post(
            "/api/auth/login",
            json={"email": "ada@college.edu", "password": "CorrectPassword1!"},
        )
        assert good_resp.status_code == 200
        assert good_resp.get_json()["user"]["email"] == "ada@college.edu"


def test_role_decorator_blocks_student_from_admin(client):
    student = _make_user(user_id=3, email="stu@college.edu", role="student")
    token = create_access_token(student)
    fake_db = MagicMock()
    fake_db.get.return_value = student

    with patch("app.auth.get_db", return_value=fake_db):
        resp = client.get(
            "/api/admin/teams",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert resp.status_code == 403


def test_csrf_required_on_cookie_mutating_request(client):
    student = _make_user(user_id=4, email="stu4@college.edu", role="student")
    token = create_access_token(student)
    fake_db = MagicMock()
    fake_db.get.return_value = student

    client.set_cookie("access_token", token)
    client.set_cookie("csrf_token", "valid-csrf-123")

    with patch("app.auth.get_db", return_value=fake_db):
        # Missing X-CSRF-Token header -> 403
        resp = client.post("/api/team/create", json={"team_name": "Alpha", "members": []})
        assert resp.status_code == 403


def test_vercel_rewrite_middleware_restores_path_and_query(client):
    r_root = client.get("/api/index")
    assert r_root.status_code == 302
    assert r_root.headers["Location"].endswith("/login")

    r_login = client.get("/api/index?__path=/login")
    assert r_login.status_code == 200
    assert b"LET&rsquo;S GO, PROMPTER!" in r_login.data

    r_health = client.get("/api/index?__path=/api/health&foo=bar")
    assert r_health.status_code == 200
    assert r_health.get_json()["status"] == "ok"
