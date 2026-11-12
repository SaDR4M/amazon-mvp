from __future__ import annotations

import json
from pathlib import Path

from app.config import Settings
from app.main import create_app

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "docs" / "openapi.json"


def _generated_schema() -> dict:
    return create_app(settings=Settings(_env_file=None)).openapi()


def test_openapi_documents_jwt_bearer_security() -> None:
    schema = _generated_schema()
    schemes = schema["components"]["securitySchemes"]

    assert schemes["HTTPBearer"]["type"] == "http"
    assert schemes["HTTPBearer"]["scheme"] == "bearer"
    assert schemes["LegacyApiKey"]["name"] == "X-API-Key"
    assert schemes["AdminToken"]["name"] == "X-Admin-Token"

    resolve_security = schema["paths"]["/v1/products/resolve"]["post"]["security"]
    assert {"HTTPBearer": []} in resolve_security
    assert {"LegacyApiKey": []} in resolve_security

    admin_security = schema["paths"]["/admin/api/users"]["get"]["security"]
    assert {"HTTPBearer": []} in admin_security
    assert {"AdminToken": []} in admin_security

    assert "/auth/token" in schema["paths"]


def test_checked_in_openapi_schema_is_current() -> None:
    generated = _generated_schema()
    saved = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    assert set(saved["paths"]) == set(generated["paths"])
    assert saved["components"]["securitySchemes"] == generated["components"]["securitySchemes"]
