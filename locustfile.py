"""
Locust 200-concurrent-user load test for Prompt War.
Simulates the full event-day student lifecycle:
  1. Register
  2. Login (receives HttpOnly JWT cookie + CSRF token)
  3. Create team
  4. Fetch rounds (including Round 1 reference_image_url)
  5. Submit Round 1 prompt (image_to_prompt)
  6. Submit Round 2 prompt + generated PNG image (prompt_with_image)

Run:
    locust -f locustfile.py --host=http://127.0.0.1:5000 --users 200 --spawn-rate 20
"""
import io
import struct
import uuid
import zlib

from locust import HttpUser, between, task


def _make_sample_png(width: int = 64, height: int = 64) -> bytes:
    """Generate a valid minimal PNG image in memory (no disk I/O)."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack("!I", len(data))
            + tag
            + data
            + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    raw_rows = b"".join(b"\x00" + b"\x4f\x46\xe5" * width for _ in range(height))
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw_rows))
        + chunk(b"IEND", b"")
    )


SAMPLE_PNG_BYTES = _make_sample_png()


class PromptWarStudentUser(HttpUser):
    wait_time = between(1, 3)

    def on_start(self):
        uid = uuid.uuid4().hex[:10]
        self.email = f"student_{uid}@fest.edu"
        self.password = "PromptWarPass123!"
        self.team_name = f"Team_{uid}"
        self.csrf_token = ""
        # Distinct simulated IP per virtual user so single-host Locust simulates 200 clients
        ip_suffix_a = (int(uid[:2], 16) % 250) + 1
        ip_suffix_b = (int(uid[2:4], 16) % 250) + 1
        self.base_headers = {"X-Forwarded-For": f"10.42.{ip_suffix_a}.{ip_suffix_b}"}

        self.round_1_id = None
        self.round_2_id = None

        # 1. Register
        reg_resp = self.client.post(
            "/api/auth/register",
            json={
                "name": f"Student {uid}",
                "email": self.email,
                "phone": "9876543210",
                "college": "Tech Fest College",
                "password": self.password,
            },
            headers=self.base_headers,
            name="/api/auth/register",
        )
        if reg_resp.ok:
            self.csrf_token = reg_resp.json().get("csrf_token", "")

        # 2. Login
        login_resp = self.client.post(
            "/api/auth/login",
            json={"email": self.email, "password": self.password},
            headers=self.base_headers,
            name="/api/auth/login",
        )
        if login_resp.ok:
            self.csrf_token = login_resp.json().get("csrf_token", self.csrf_token)

        # 3. Create Team
        self.client.post(
            "/api/team/create",
            json={"team_name": self.team_name, "members": []},
            headers=self._auth_headers(),
            name="/api/team/create",
        )

    def _auth_headers(self) -> dict:
        headers = dict(self.base_headers)
        if self.csrf_token:
            headers["X-CSRF-Token"] = self.csrf_token
        return headers

    @task(2)
    def view_rounds_and_submit(self):
        # 4. GET rounds
        rounds_resp = self.client.get(
            "/api/rounds",
            headers=self.base_headers,
            name="/api/rounds",
        )
        if not rounds_resp.ok:
            return

        rounds = rounds_resp.json().get("rounds", [])
        for r in rounds:
            if r.get("status") != "open":
                continue
            if r.get("round_type") == "image_to_prompt":
                self.round_1_id = r["id"]
            elif r.get("round_type") == "prompt_with_image":
                self.round_2_id = r["id"]

        # 5. GET Round 1 detail (with reference_image_url) + submit prompt
        if self.round_1_id:
            self.client.get(
                f"/api/rounds/{self.round_1_id}",
                headers=self.base_headers,
                name="/api/rounds/<id> (image_to_prompt)",
            )
            self.client.post(
                "/api/submissions",
                data={
                    "round_id": str(self.round_1_id),
                    "prompt_text": "Cyberpunk college library at dusk, volumetric neon lighting, 35mm film.",
                },
                headers=self._auth_headers(),
                name="/api/submissions (round 1 text)",
            )

        # 6. Submit Round 2 prompt + generated image upload
        if self.round_2_id:
            self.client.post(
                "/api/submissions",
                data={
                    "round_id": str(self.round_2_id),
                    "prompt_text": "Modern glassmorphism college website homepage hero section with admissions CTA.",
                },
                files={
                    "generated_image": (
                        "homepage_design.png",
                        io.BytesIO(SAMPLE_PNG_BYTES),
                        "image/png",
                    )
                },
                headers=self._auth_headers(),
                name="/api/submissions (round 2 + image)",
            )
