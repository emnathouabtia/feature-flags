import os
import tempfile

# La base de test doit être définie AVANT l'import de l'application
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")

import pytest
from fastapi.testclient import TestClient

from app.main import app, run

client = TestClient(app)


@pytest.fixture(autouse=True)
def clean_db():
    run("DELETE FROM flags")


def create(name="dark-mode", enabled=True, rollout=100):
    return client.post("/flags", json={"name": name, "enabled": enabled, "rollout": rollout})


def test_health():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_create_and_get_flag():
    r = create(rollout=50)
    assert r.status_code == 201
    assert r.json() == {"name": "dark-mode", "enabled": 1, "rollout": 50}
    assert client.get("/flags/dark-mode").status_code == 200


def test_create_duplicate_returns_409():
    create()
    assert create().status_code == 409


@pytest.mark.parametrize("payload", [
    {"name": "Bad Name!"},                 # caractères interdits
    {"name": ""},                          # nom vide
    {"name": "ok", "rollout": 101},        # rollout trop grand
    {"name": "ok", "rollout": -1},         # rollout négatif
])
def test_invalid_payload_returns_422(payload):
    assert client.post("/flags", json=payload).status_code == 422


def test_get_unknown_flag_returns_404():
    assert client.get("/flags/nope").status_code == 404


def test_list_flags():
    create("a")
    create("b")
    assert [f["name"] for f in client.get("/flags").json()] == ["a", "b"]


def test_update_flag():
    create(enabled=False, rollout=10)
    r = client.put("/flags/dark-mode", json={"enabled": True, "rollout": 80})
    assert r.status_code == 200
    assert r.json()["enabled"] == 1 and r.json()["rollout"] == 80


def test_delete_flag():
    create()
    assert client.delete("/flags/dark-mode").status_code == 204
    assert client.get("/flags/dark-mode").status_code == 404


def test_check_disabled_flag_is_false_for_everyone():
    create(enabled=False, rollout=100)
    assert client.get("/flags/dark-mode/check?user_id=emna").json()["enabled"] is False


def test_check_rollout_bounds():
    create("full", enabled=True, rollout=100)
    create("none", enabled=True, rollout=0)
    assert client.get("/flags/full/check?user_id=u1").json()["enabled"] is True
    assert client.get("/flags/none/check?user_id=u1").json()["enabled"] is False


def test_check_is_deterministic():
    create(rollout=50)
    results = {client.get("/flags/dark-mode/check?user_id=emna").json()["enabled"] for _ in range(5)}
    assert len(results) == 1


def test_check_distribution_is_roughly_uniform():
    create(rollout=50)
    hits = sum(client.get(f"/flags/dark-mode/check?user_id=user{i}").json()["enabled"]
               for i in range(1000))
    assert 400 <= hits <= 600


def test_metrics_endpoint():
    create(rollout=100)
    client.get("/flags/dark-mode/check?user_id=u1")
    body = client.get("/metrics").text
    assert "http_requests_total" in body
    assert "flag_checks_total" in body


def test_request_id_header_is_returned():
    assert "x-request-id" in client.get("/health").headers

def test_security_headers_are_set():
    r = client.get("/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cross-origin-resource-policy"] == "same-origin"
    assert r.headers["cache-control"] == "no-store"