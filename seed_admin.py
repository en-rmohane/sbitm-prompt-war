"""
Idempotent database initialization & initial admin seeding script.
Usage:
    python seed_admin.py
"""
import sys

from sqlalchemy import select

from app.auth import hash_password
from app.config import Config
from app.db import init_db, session_scope
from app.models import AuditLog, User


def main() -> int:
    if not Config.DATABASE_URL:
        print("ERROR: DATABASE_URL is not set.", file=sys.stderr)
        return 1
    if not Config.ADMIN_EMAIL or not Config.ADMIN_PASSWORD:
        print("ERROR: ADMIN_EMAIL and ADMIN_PASSWORD must be set.", file=sys.stderr)
        return 1

    print("Initializing database tables and indexes...")
    init_db()

    admin_email = Config.ADMIN_EMAIL.strip().lower()
    with session_scope() as db:
        existing = db.execute(
            select(User).where(User.email == admin_email)
        ).scalar_one_or_none()

        if existing is not None:
            if existing.role != "admin":
                existing.role = "admin"
                print(f"Promoted existing user '{admin_email}' to admin.")
            else:
                print(f"Admin '{admin_email}' already exists. Nothing to do.")
            return 0

        admin_user = User(
            name=Config.ADMIN_NAME,
            email=admin_email,
            phone="0000000000",
            college="Host Institution",
            password_hash=hash_password(Config.ADMIN_PASSWORD),
            role="admin",
        )
        db.add(admin_user)
        db.flush()
        db.add(
            AuditLog(
                user_id=admin_user.id,
                action="admin.seed",
                meta={"email": admin_email},
            )
        )
        print(f"Created initial admin account: {admin_email}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
