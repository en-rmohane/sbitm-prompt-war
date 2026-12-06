from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app import create_app
from app.auth import create_access_token, hash_password


def _make_student(user_id: int = 1, email: str = "leader@college.edu"):
    return SimpleNamespace(
        id=user_id,
        name="Team Leader",
        email=email,
        phone="9876543210",
        college="Fest College",
        password_hash=hash_password("Pass1234!"),
        role="student",
        created_at=datetime.now(timezone.utc),
    )


@pytest.fixture
def client():
    app = create_app({"TESTING": True})
    with app.test_client() as c:
        yield c


def test_create_team_success_with_leader_auto_added(client):
    leader = _make_student(user_id=10, email="leader@college.edu")
    token = create_access_token(leader)

    fake_db = MagicMock()
    fake_db.get.return_value = leader
    # 1) existing_leader_membership -> None
    # 2) existing_team (duplicate name check) -> None
    # 3) conflicting members -> []
    # 4) matched registered users -> []
    r1 = MagicMock()
    r1.scalar_one_or_none.return_value = None
    r2 = MagicMock()
    r2.scalar_one_or_none.return_value = None
    r3 = MagicMock()
    r3.scalars.return_value.all.return_value = []
    r4 = MagicMock()
    r4.scalars.return_value.all.return_value = []
    fake_db.execute.side_effect = [r1, r2, r3, r4]

    created_team = SimpleNamespace(
        id=99,
        team_name="Prompt Titans",
        leader_user_id=10,
        is_disqualified=False,
        created_at=datetime.now(timezone.utc),
        members=[
            SimpleNamespace(
                id=1, user_id=10, name="Team Leader", email="leader@college.edu", is_leader=True
            ),
            SimpleNamespace(
                id=2, user_id=None, name="Teammate", email="mate@college.edu", is_leader=False
            ),
        ],
    )

    with patch("app.auth.get_db", return_value=fake_db), \
         patch("app.routes.team_routes.get_db", return_value=fake_db), \
         patch("app.utils.get_db", return_value=fake_db), \
         patch("app.routes.team_routes.get_user_team", return_value=created_team):
        resp = client.post(
            "/api/team/create",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "team_name": "Prompt Titans",
                "members": [{"name": "Teammate", "email": "mate@college.edu"}],
            },
        )

    assert resp.status_code == 201
    data = resp.get_json()
    assert data["team"]["team_name"] == "Prompt Titans"
    assert len(data["team"]["members"]) == 2
    assert data["team"]["members"][0]["is_leader"] is True


def test_duplicate_team_name_rejected(client):
    leader = _make_student(user_id=11, email="leader11@college.edu")
    token = create_access_token(leader)

    fake_db = MagicMock()
    fake_db.get.return_value = leader

    r1 = MagicMock()
    r1.scalar_one_or_none.return_value = None  # leader not in a team yet
    r2 = MagicMock()
    r2.scalar_one_or_none.return_value = SimpleNamespace(id=5, team_name="Prompt Titans")
    fake_db.execute.side_effect = [r1, r2]

    with patch("app.auth.get_db", return_value=fake_db), \
         patch("app.routes.team_routes.get_db", return_value=fake_db):
        resp = client.post(
            "/api/team/create",
            headers={"Authorization": f"Bearer {token}"},
            json={"team_name": "Prompt Titans", "members": []},
        )

    assert resp.status_code == 409
    assert "taken" in resp.get_json()["error"].lower()


def test_team_size_exceeding_four_rejected(client):
    leader = _make_student(user_id=12, email="leader12@college.edu")
    token = create_access_token(leader)
    fake_db = MagicMock()
    fake_db.get.return_value = leader

    with patch("app.auth.get_db", return_value=fake_db):
        resp = client.post(
            "/api/team/create",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "team_name": "Too Big",
                "members": [
                    {"name": "M1", "email": "m1@college.edu"},
                    {"name": "M2", "email": "m2@college.edu"},
                    {"name": "M3", "email": "m3@college.edu"},
                    {"name": "M4", "email": "m4@college.edu"},
                ],
            },
        )
    assert resp.status_code == 400
