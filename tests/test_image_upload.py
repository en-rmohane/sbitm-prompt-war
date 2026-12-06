from datetime import datetime, timedelta, timezone
import io
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from werkzeug.datastructures import FileStorage

from app import create_app
from app.auth import create_access_token, hash_password
from app.config import Config
from app.storage import cloudinary_full_url, cloudinary_thumb_url, extract_public_id_from_url
from app.utils import FileValidationError, validate_image_upload

VALID_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
VALID_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
VALID_WEBP = b"RIFF\x24\x00\x00\x00WEBP" + b"\x00" * 64


@pytest.fixture
def client():
    app = create_app({"TESTING": True})
    with app.test_client() as c:
        yield c


def test_validate_image_upload_accepts_jpg_png_webp():
    for raw, fname, mime in [
        (VALID_JPEG, "photo.jpg", "image/jpeg"),
        (VALID_PNG, "design.png", "image/png"),
        (VALID_WEBP, "render.webp", "image/webp"),
    ]:
        fs = FileStorage(stream=io.BytesIO(raw), filename=fname, content_type=mime)
        data, detected = validate_image_upload(fs)
        assert data == raw
        assert detected == mime


def test_validate_image_upload_rejects_bad_mime_spoofed_and_oversized():
    # Wrong MIME
    bad_mime = FileStorage(
        stream=io.BytesIO(b"%PDF-1.4\n..."), filename="doc.pdf", content_type="application/pdf"
    )
    with pytest.raises(FileValidationError):
        validate_image_upload(bad_mime)

    # Spoofed MIME (text payload labeled image/png)
    spoofed = FileStorage(
        stream=io.BytesIO(b"hello this is not a png"), filename="evil.png", content_type="image/png"
    )
    with pytest.raises(FileValidationError):
        validate_image_upload(spoofed)

    # Oversized (> MAX_UPLOAD_MB)
    oversized_bytes = VALID_PNG + (b"x" * (Config.MAX_UPLOAD_BYTES + 10))
    oversized = FileStorage(
        stream=io.BytesIO(oversized_bytes), filename="huge.png", content_type="image/png"
    )
    with pytest.raises(FileValidationError):
        validate_image_upload(oversized)


def test_cloudinary_url_helpers():
    url = "https://res.cloudinary.com/demo-cloud/image/upload/v1733456789/prompt-war/round-2/team_5_abc123.png"
    assert extract_public_id_from_url(url) == "prompt-war/round-2/team_5_abc123"
    assert (
        cloudinary_thumb_url(url)
        == "https://res.cloudinary.com/demo-cloud/image/upload/w_400,q_auto,f_auto/prompt-war/round-2/team_5_abc123"
    )
    assert (
        cloudinary_full_url(url)
        == "https://res.cloudinary.com/demo-cloud/image/upload/q_auto,f_auto/prompt-war/round-2/team_5_abc123"
    )


def test_round2_image_upload_and_old_image_cleanup(client):
    student = SimpleNamespace(
        id=30,
        name="Designer",
        email="designer@college.edu",
        phone="9876543210",
        college="Fest College",
        password_hash=hash_password("Pass1234!"),
        role="student",
        created_at=datetime.now(timezone.utc),
    )
    team = SimpleNamespace(
        id=77, team_name="Pixel Forge", leader_user_id=30, is_disqualified=False, members=[]
    )
    now = datetime.now(timezone.utc)
    round_2 = SimpleNamespace(
        id=2,
        title="Round 2: College Homepage",
        description="Design homepage",
        starts_at=now - timedelta(minutes=10),
        ends_at=now + timedelta(minutes=50),
        max_prompt_length=2000,
        round_type="prompt_with_image",
        reference_image_url=None,
        is_active=True,
        leaderboard_enabled=False,
        created_at=now,
    )
    old_url = "https://res.cloudinary.com/demo/image/upload/v100/prompt-war/round-2/team_77_old.png"
    new_url = "https://res.cloudinary.com/demo/image/upload/v200/prompt-war/round-2/team_77_new.png"

    token = create_access_token(student)
    fake_db = MagicMock()
    fake_db.get.side_effect = lambda m, pk: student if m.__name__ == "User" else round_2

    existing_sub = SimpleNamespace(id=501, generated_image_url=old_url)
    sel_res = MagicMock()
    sel_res.scalar_one_or_none.return_value = existing_sub
    upsert_res = MagicMock()
    upsert_res.one.return_value = SimpleNamespace(id=501, created_at=now, updated_at=now)
    fake_db.execute.side_effect = [sel_res, upsert_res]

    with patch("app.auth.get_db", return_value=fake_db), \
         patch("app.routes.submission_routes.get_db", return_value=fake_db), \
         patch("app.utils.get_db", return_value=fake_db), \
         patch("app.routes.submission_routes.get_user_team", return_value=team), \
         patch("app.utils.check_rate_limit", return_value=(True, 9)), \
         patch("app.routes.submission_routes.check_rate_limit", return_value=(True, 9)), \
         patch(
             "app.routes.submission_routes.cloudinary_upload",
             return_value={"secure_url": new_url, "public_id": "prompt-war/round-2/team_77_new"},
         ) as mock_upload, \
         patch("app.routes.submission_routes.cloudinary_delete") as mock_delete:
        resp = client.post(
            "/api/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={
                "round_id": "2",
                "prompt_text": "Clean modern college homepage with hero banner",
                "generated_image": (io.BytesIO(VALID_PNG), "homepage.png", "image/png"),
            },
            content_type="multipart/form-data",
        )

    assert resp.status_code == 200
    body = resp.get_json()
    assert body["submission"]["generated_image_url"] == new_url
    assert "w_400,q_auto,f_auto" in body["submission"]["generated_image_thumb_url"]
    mock_upload.assert_called_once()
    mock_delete.assert_called_once_with("prompt-war/round-2/team_77_old")


def test_admin_reference_image_upload_route(client):
    admin = SimpleNamespace(
        id=1,
        name="Admin",
        email="admin@promptwar.edu",
        phone="0000000000",
        college="Host",
        password_hash=hash_password("AdminPass123!"),
        role="admin",
        created_at=datetime.now(timezone.utc),
    )
    now = datetime.now(timezone.utc)
    round_1 = SimpleNamespace(
        id=1,
        title="Round 1",
        description="Reverse prompt",
        starts_at=now - timedelta(minutes=5),
        ends_at=now + timedelta(minutes=55),
        max_prompt_length=2000,
        round_type="image_to_prompt",
        reference_image_url=None,
        is_active=True,
        leaderboard_enabled=False,
        created_at=now,
    )
    token = create_access_token(admin)
    fake_db = MagicMock()
    fake_db.get.side_effect = lambda m, pk: admin if m.__name__ == "User" else round_1

    ref_url = "https://res.cloudinary.com/demo/image/upload/v1/prompt-war/round-1/reference_abc.webp"
    with patch("app.auth.get_db", return_value=fake_db), \
         patch("app.routes.admin_routes.get_db", return_value=fake_db), \
         patch("app.utils.get_db", return_value=fake_db), \
         patch(
             "app.routes.admin_routes.cloudinary_upload",
             return_value={"secure_url": ref_url, "public_id": "prompt-war/round-1/reference_abc"},
         ):
        resp = client.post(
            "/api/admin/rounds/1/reference-image",
            headers={"Authorization": f"Bearer {token}"},
            data={"reference_image": (io.BytesIO(VALID_WEBP), "ref.webp", "image/webp")},
            content_type="multipart/form-data",
        )

    assert resp.status_code == 200
    assert resp.get_json()["round"]["reference_image_url"] == ref_url
