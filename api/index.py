import os
from pathlib import Path
import sys

# Ensure project root is importable when Vercel runs /api/index.py
ROOT_DIR = str(Path(__file__).resolve().parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from app import create_app  # noqa: E402

# WSGI entry point exported as `app` for Vercel serverless functions
app = create_app()

if __name__ == "__main__":
    # Local development convenience only (never used on Vercel)
    port = int(os.getenv("PORT", "5000"))
    app.run(host="127.0.0.1", port=port, debug=False)
