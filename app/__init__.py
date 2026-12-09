from __future__ import annotations

import os
from pathlib import Path

from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from . import db
from .fixtures import CONFIDENCE, SELF_LEVELS


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-only-change-me"),
        DATABASE=os.environ.get("DATABASE", str(Path(app.instance_path) / "courtside.sqlite")),
        # Public base URL baked into QR codes. Set this to the deployed origin.
        PUBLIC_BASE_URL=os.environ.get("PUBLIC_BASE_URL", ""),
        # Shared secret sent as X-Courtside-Signature on webhooks (HMAC-SHA256).
        WEBHOOK_SECRET=os.environ.get("WEBHOOK_SECRET", ""),
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,  # CSV imports
        # Staff pages and the API need this password once it is set. Leave it
        # unset on a laptop at the venue; always set it when the app is online.
        STAFF_PASSWORD=os.environ.get("STAFF_PASSWORD", ""),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=60 * 60 * 14,  # a long evening, then sign in again
    )
    if test_config:
        app.config.update(test_config)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    db.init_app(app)

    from . import routes

    app.register_blueprint(routes.bp)

    @app.context_processor
    def _globals():
        return {"SELF_LEVELS": SELF_LEVELS, "CONFIDENCE": CONFIDENCE}

    @app.after_request
    def _no_store(resp):
        # Rosters change by the second and a 410 "closed" page is cacheable by
        # default, so never let a phone show a stale state when it's reopened.
        if not resp.direct_passthrough and resp.mimetype != "image/svg+xml":
            resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    return app
