"""API keys and foreign origins."""

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.auth import require_api_key

app = FastAPI()


@app.api_route("/x", methods=["GET", "POST"], dependencies=[Depends(require_api_key)])
def endpoint():
    return "ok"


client = TestClient(app)


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("LLMOBS_API_KEY", "s3cret")


def test_open_without_a_key(monkeypatch):
    monkeypatch.delenv("LLMOBS_API_KEY", raising=False)

    assert client.get("/x").status_code == 200


@pytest.mark.parametrize("headers", [
    {}, {"X-API-Key": "wrong"}, {"Authorization": "Bearer "}, {"Authorization": "s3cret"},
])
def test_key_is_required_once_set(key, headers):
    assert client.get("/x", headers=headers).status_code == 401


@pytest.mark.parametrize("headers", [
    {"X-API-Key": "s3cret"}, {"Authorization": "Bearer s3cret"},
])
def test_accepted_forms(key, headers):
    assert client.get("/x", headers=headers).status_code == 200


def test_foreign_page_cannot_post(monkeypatch):
    monkeypatch.delenv("LLMOBS_API_KEY", raising=False)

    assert client.post("/x", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/x", headers={"Origin": "http://localhost:3000"}).status_code == 200
    assert client.post("/x").status_code == 200
