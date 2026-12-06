import hashlib
import logging
import re
import time
import uuid

import requests

from app.config import Config

logger = logging.getLogger(__name__)

_MIME_TO_EXT = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
}


class StorageError(RuntimeError):
    """Raised when Cloudinary upload or configuration fails."""
    pass


def _sign_params(params: dict[str, str | int], api_secret: str) -> str:
    """
    Generate Cloudinary SHA-1 signature from sorted non-empty parameters.
    Secret stays strictly server-side.
    """
    sorted_items = sorted(
        (k, str(v)) for k, v in params.items() if v is not None and v != ""
    )
    query_str = "&".join(f"{k}={v}" for k, v in sorted_items)
    raw = f"{query_str}{api_secret}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def round_folder(round_id: int) -> str:
    """Deterministic per-round Cloudinary folder."""
    return f"prompt-war/round-{round_id}"


def cloudinary_upload(
    file_bytes: bytes,
    content_type: str,
    round_id: int,
    prefix: str = "submission",
) -> dict[str, str]:
    """
    Upload validated image bytes to Cloudinary via signed REST API.
    Never writes to local disk and never trusts client filenames.
    Enforces an 8s timeout so Vercel serverless functions never exceed 10s.

    Returns: {"secure_url": str, "public_id": str}
    """
    cloud_name = Config.CLOUDINARY_CLOUD_NAME
    api_key = Config.CLOUDINARY_API_KEY
    api_secret = Config.CLOUDINARY_API_SECRET

    if not (cloud_name and api_key and api_secret):
        raise StorageError(
            "Cloudinary credentials are not configured on the server."
        )

    ext = _MIME_TO_EXT.get(content_type, "png")
    folder = round_folder(round_id)
    # Safe server-generated identifier; client filename is ignored.
    safe_public_id = f"{prefix}_{uuid.uuid4().hex[:16]}"
    timestamp = int(time.time())

    sign_payload: dict[str, str | int] = {
        "folder": folder,
        "overwrite": "true",
        "public_id": safe_public_id,
        "timestamp": timestamp,
    }
    signature = _sign_params(sign_payload, api_secret)

    endpoint = f"https://api.cloudinary.com/v1_1/{cloud_name}/image/upload"
    files = {
        "file": (f"{safe_public_id}.{ext}", file_bytes, content_type),
    }
    data = {
        "api_key": api_key,
        "timestamp": str(timestamp),
        "signature": signature,
        "folder": folder,
        "public_id": safe_public_id,
        "overwrite": "true",
    }

    try:
        resp = requests.post(
            endpoint,
            data=data,
            files=files,
            timeout=Config.CLOUDINARY_UPLOAD_TIMEOUT_SEC,
        )
    except requests.RequestException as exc:
        logger.exception("Cloudinary upload network/timeout error")
        raise StorageError("Image upload timed out or failed.") from exc

    if resp.status_code >= 400:
        logger.error("Cloudinary upload error status=%s body=%s", resp.status_code, resp.text[:300])
        raise StorageError("Image storage rejected the upload.")

    body = resp.json()
    secure_url = body.get("secure_url")
    public_id = body.get("public_id")
    if not secure_url or not public_id:
        raise StorageError("Malformed response from Cloudinary.")

    return {"secure_url": secure_url, "public_id": public_id}


def cloudinary_delete(public_id: str) -> bool:
    """
    Best-effort deletion of an old Cloudinary asset when an image is replaced.
    Returns True if deleted/accepted, False otherwise.
    """
    if not public_id:
        return False

    cloud_name = Config.CLOUDINARY_CLOUD_NAME
    api_key = Config.CLOUDINARY_API_KEY
    api_secret = Config.CLOUDINARY_API_SECRET
    if not (cloud_name and api_key and api_secret):
        return False

    timestamp = int(time.time())
    sign_payload: dict[str, str | int] = {
        "public_id": public_id,
        "timestamp": timestamp,
    }
    signature = _sign_params(sign_payload, api_secret)
    endpoint = f"https://api.cloudinary.com/v1_1/{cloud_name}/image/destroy"

    try:
        resp = requests.post(
            endpoint,
            data={
                "public_id": public_id,
                "api_key": api_key,
                "timestamp": str(timestamp),
                "signature": signature,
            },
            timeout=5,
        )
        return resp.status_code < 400
    except requests.RequestException:
        logger.warning("Failed best-effort Cloudinary delete for public_id=%s", public_id)
        return False


def extract_cloud_and_public_id(secure_url: str) -> tuple[str | None, str | None]:
    """
    Parse (cloud_name, public_id) from a Cloudinary secure_url.
    Example:
      https://res.cloudinary.com/demo/image/upload/v1700000000/prompt-war/round-1/abc.jpg
    -> ("demo", "prompt-war/round-1/abc")
    """
    if not secure_url:
        return None, None
    match = re.match(
        r"^https?://res\.cloudinary\.com/([^/]+)/image/upload/(?:v\d+/)?(.+)$",
        secure_url.strip(),
    )
    if not match:
        return None, None
    cloud_name = match.group(1)
    tail = match.group(2)
    # Strip trailing file extension if present
    public_id = re.sub(r"\.(?:jpg|jpeg|png|webp)$", "", tail, flags=re.IGNORECASE)
    return cloud_name, public_id


def extract_public_id_from_url(secure_url: str) -> str | None:
    _, public_id = extract_cloud_and_public_id(secure_url)
    return public_id


def cloudinary_thumb_url(secure_url: str | None) -> str | None:
    """
    Build thumbnail transformation URL:
    https://res.cloudinary.com/<cloud>/image/upload/w_400,q_auto,f_auto/<public_id>
    """
    if not secure_url:
        return None
    cloud_name, public_id = extract_cloud_and_public_id(secure_url)
    if cloud_name and public_id:
        return f"https://res.cloudinary.com/{cloud_name}/image/upload/w_400,q_auto,f_auto/{public_id}"
    return secure_url


def cloudinary_full_url(secure_url: str | None) -> str | None:
    """
    Build full-size optimized transformation URL:
    https://res.cloudinary.com/<cloud>/image/upload/q_auto,f_auto/<public_id>
    """
    if not secure_url:
        return None
    cloud_name, public_id = extract_cloud_and_public_id(secure_url)
    if cloud_name and public_id:
        return f"https://res.cloudinary.com/{cloud_name}/image/upload/q_auto,f_auto/{public_id}"
    return secure_url
