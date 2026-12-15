"""Tests para formulario con archivo, historial y almacenamiento multimedia."""

import io
import os
import sys
from pathlib import Path

import pytest
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def app(tmp_path):
    from app import create_app
    from models import db
    from seed import seed_database

    application = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_ENGINE_OPTIONS": {"poolclass": StaticPool},
            "WTF_CSRF_ENABLED": False,
            "RATELIMIT_ENABLED": False,
            "UPLOAD_FOLDER": str(tmp_path / "uploads"),
        }
    )

    with application.app_context():
        db.create_all()
        seed_database()
        yield application
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    return app.test_client()


def test_submission_upload_stores_file_and_returns_record(client, app):
    data = {
        "name": "Ana",
        "email": "ana@example.com",
        "message": "Consulta de prueba",
        "client_id": "client-1",
        "attachment": (io.BytesIO(b"fake-image-bytes"), "foto.png"),
    }
    response = client.post("/api/submissions", data=data, content_type="multipart/form-data")

    assert response.status_code == 201
    payload = response.get_json()
    assert payload["name"] == "Ana"
    assert payload["message"] == "Consulta de prueba"
    assert payload["attachment_name"] == "foto.png"
    assert payload["attachment_url"].startswith("/uploads/")

    # archivo guardado en backend
    upload_dir = Path(app.config["UPLOAD_FOLDER"])
    files = list(upload_dir.iterdir())
    assert len(files) == 1
    assert files[0].read_bytes() == b"fake-image-bytes"


def test_submissions_history_returns_client_records(client):
    data = {
        "name": "Ana",
        "email": "ana@example.com",
        "message": "Primera consulta",
        "client_id": "client-1",
        "attachment": (io.BytesIO(b"abc"), "audio.mp3"),
    }
    client.post("/api/submissions", data=data, content_type="multipart/form-data")

    response = client.get("/api/submissions", query_string={"client_id": "client-1"})

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["count"] == 1
    assert payload["submissions"][0]["message"] == "Primera consulta"
    assert payload["submissions"][0]["attachment_name"] == "audio.mp3"


def test_submission_requires_file_and_fields(client):
    response = client.post("/api/submissions", data={"name": "Ana"}, content_type="multipart/form-data")
    assert response.status_code == 400
