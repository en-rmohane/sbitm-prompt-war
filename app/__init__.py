import logging
from pathlib import Path

from flask import Flask, jsonify, request

from app.config import Config
from app.db import close_db

ROOT_DIR = Path(__file__).resolve().parent.parent


def create_app(test_config: dict | None = None) -> Flask:
    """Application factory for Prompt War (stateless, Vercel serverless-ready)."""
    app = Flask(
        __name__,
        template_folder=str(ROOT_DIR / "templates"),
        static_folder=str(ROOT_DIR / "static"),
        static_url_path="/static",
    )

    # Bound incoming multipart payload size slightly above MAX_UPLOAD_MB
    app.config["MAX_CONTENT_LENGTH"] = (Config.MAX_UPLOAD_MB + 1) * 1024 * 1024
    app.config["JSON_SORT_KEYS"] = False

    if test_config:
        app.config.update(test_config)

    # Register request-scoped DB teardown (NullPool connection closed every request)
    app.teardown_appcontext(close_db)

    # Register blueprints
    from app.routes.auth_routes import auth_bp
    from app.routes.team_routes import team_bp
    from app.routes.round_routes import round_bp
    from app.routes.submission_routes import submission_bp
    from app.routes.admin_routes import admin_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(team_bp)
    app.register_blueprint(round_bp)
    app.register_blueprint(submission_bp)
    app.register_blueprint(admin_bp)

    @app.get("/api/health")
    def health_check():
        return jsonify({"status": "ok"}), 200

    @app.after_request
    def _security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    @app.errorhandler(404)
    def _not_found(err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Endpoint or resource not found."}), 404
        return jsonify({"error": "Page not found."}), 404

    @app.errorhandler(413)
    def _payload_too_large(err):
        return jsonify({
            "error": f"Upload exceeds maximum allowed size of {Config.MAX_UPLOAD_MB} MB."
        }), 400

    @app.errorhandler(500)
    def _internal_error(err):
        # Never leak stack traces in production responses
        logging.getLogger(__name__).exception("Unhandled internal server error")
        return jsonify({"error": "An unexpected server error occurred."}), 500

    return app
