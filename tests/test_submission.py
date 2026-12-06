from datetime import datetime, timedelta, timezone
import io
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app import create_app
from app.auth import create_access_token, hash_password


def _make_student(user_id: int = 20):
    return SimpleNamespace(
        id=user_id,
        name="Contestant",
        email="contestant@college.edu",
        phone="9876543210",
        college="Fest Tech",
        password_hash=hash_password("Pass1234!"),
        role="student",
        created_at=datetime.now(timezone.utc),
    )


def _make_team(team_id: int = 50, leader_id: int = 20, disqualified: bool = False):
    return SimpleNamespace(
        id=team_id,
        team_name="Prompt Ninjas",
        leader_user_id=leader_id,
        is_disqualified=disqualified,
        created_at=datetime.now(timezone.utc),
        members=[],
    )


def _make_round(
    round_id: int = 1,
    round_type: str = "image_to_prompt",
    open_window: bool = True,
    max_prompt_length: int = 500,
):
    now = datetime.now(timezone.utc)
    if open_window:
        starts_at = now - timedelta(minutes=15)
        ends_at = now + timedelta(minutes=45)
    else:
        starts_at = now - timedelta(hours=2)
        ends_at = now - timedelta(minutes=5)
    return SimpleNamespace(
        id=round_id,
        title="Test Round",
        description="Test round instructions",
        starts_at=starts_at,
        ends_at=ends_at,
        max_prompt_length=max_prompt_length,
        round_type=round_type,
        reference_image_url="https://res.cloudinary.com/demo/image/upload/v1/prompt-war/round-1/ref.jpg"
        if round_type == "image_to_prompt"
        else None,
        is_active=True,
        leaderboard_enabled=False,
        created_at=now,
    )


@pytest.fixture
def client():
    app = create_app({"TESTING": True})
    with app.test_client() as c:
        yield c


def test_submission_upsert_before_deadline(client):
    student = _make_student()
    team = _make_team()
    round_obj = _make_round(round_id=1, round_type="image_to_prompt", open_window=True)
    token = create_access_token(student)

    now = datetime.now(timezone.utc)
    fake_db = MagicMock()

    def _get(model, pk):
        if model.__name__ == "User":
            return student
        if model.__name__ == "Round":
            return round_obj
        return None

    fake_db.get.side_effect = _get

    # 1st call: existing_sub = None; 2nd call: UPSERT returning row
    sel_res = MagicMock()
    sel_res.scalar_one_or_none.return_value = None
    upsert_res = MagicMock()
    upsert_res.one.return_value = SimpleNamespace(id=301, created_at=now, updated_at=now)
    fake_db.execute.side_effect = [sel_res, upsert_res]

    with patch("app.auth.get_db", return_value=fake_db), \
         patch("app.routes.submission_routes.get_db", return_value=fake_db), \
         patch("app.utils.get_db", return_value=fake_db), \
         patch("app.routes.submission_routes.get_user_team", return_value=team), \
         patch("app.utils.check_rate_limit", return_value=(True, 19)):
        resp = client.post(
            "/api/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={"round_id": "1", "prompt_text": "Neon cyberpunk temple at sunrise"},
        )

    assert resp.status_code == 200
    body = resp.get_json()
    assert body["submission"]["id"] == 301
    assert "Submitted!" in body["message"]


def test_submission_locked_after_deadline(client):
    student = _make_student()
    team = _make_team()
    expired_round = _make_round(round_id=1, round_type="text_only", open_window=False)
    token = create_access_token(student)

    fake_db = MagicMock()
    fake_db.get.side_effect = lambda m, pk: student if m.__name__ == "User" else expired_round

    with patch("app.auth.get_db", return_value=fake_db), \
         patch("app.routes.submission_routes.get_db", return_value=fake_db), \
         patch("app.routes.submission_routes.get_user_team", return_value=team), \
         patch("app.utils.check_rate_limit", return_value=(True, 19)):
        resp = client.post(
            "/api/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={"round_id": "1", "prompt_text": "Too late prompt"},
        )

    assert resp.status_code == 403
    assert "locked" in resp.get_json()["error"].lower()


def test_round_type_validation_rules(client):
    student = _make_student()
    team = _make_team()
    token = create_access_token(student)

    # Case A: text_only forbids uploaded image
    text_round = _make_round(round_id=3, round_type="text_only", open_window=True)
    fake_db = MagicMock()
    fake_db.get.side_effect = lambda m, pk: student if m.__name__ == "User" else text_round
    fake_db.execute.return_value.scalar_one_or_none.return_value = None

    with patch("app.auth.get_db", return_value=fake_db), \
         patch("app.routes.submission_routes.get_db", return_value=fake_db), \
         patch("app.routes.submission_routes.get_user_team", return_value=team), \
         patch("app.utils.check_rate_limit", return_value=(True, 19)):
        resp_forbidden_img = client.post(
            "/api/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={
                "round_id": "3",
                "prompt_text": "Text prompt",
                "generated_image": (io.BytesIO(b"\x89PNG\r\n\x1a\n1234"), "img.png", "image/png"),
            },
            content_type="multipart/form-data",
        )
    assert resp_forbidden_img.status_code == 400

    # Case B: prompt_with_image requires image on initial submit
    r2 = _make_round(round_id=2, round_type="prompt_with_image", open_window=True)
    fake_db.get.side_effect = lambda m, pk: student if m.__name__ == "User" else r2
    fake_db.execute.return_value.scalar_one_or_none.return_value = None

    with patch("app.auth.get_db", return_value=fake_db), \
         patch("app.routes.submission_routes.get_db", return_value=fake_db), \
         patch("app.routes.submission_routes.get_user_team", return_value=team), \
         patch("app.utils.check_rate_limit", return_value=(True, 19)):
        resp_missing_img = client.post(
            "/api/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={"round_id": "2", "prompt_text": "College homepage prompt without image"},
        )
    assert resp_missing_img.status_code == 400
    assert "image" in resp_missing_img.get_json()["error"].lower()
