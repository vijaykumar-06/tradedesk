from fastapi.testclient import TestClient

from tradedesk.api.app import create_app

PLAN = {"symbol": "MSFT", "entry": "400", "stop": "392", "target": "416", "strategy": "manual"}


def test_health_needs_no_token(container):
    r = TestClient(create_app(container)).get("/health")
    assert r.status_code == 200


def test_root_redirects_to_docs(container):
    r = TestClient(create_app(container)).get("/", follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == "/docs"


def test_routes_need_token(container):
    r = TestClient(create_app(container)).get("/status")
    assert r.status_code == 401
    r = TestClient(create_app(container), headers={"X-API-Token": "wrong"}).get("/status")
    assert r.status_code == 401


def test_status(client):
    body = client.get("/status").json()
    assert body["mode"] == "paper"
    assert body["broker"] == "paper"
    assert body["kill_switch"]["on"] is False


def test_invalid_plan_is_422(client):
    r = client.post("/plans", json={**PLAN, "stop": "401"})
    assert r.status_code == 422


def test_full_flow_through_api(client):
    r = client.post("/plans", json=PLAN)
    assert r.status_code == 201
    intent = r.json()
    assert intent["status"] == "PENDING_APPROVAL"
    assert intent["quantity"] == 5  # min(50/8=6, 20% of 10k / 400 = 5)

    r = client.post(f"/intents/{intent['id']}/approve", json={"confirm_code": "AAAAAA"})
    assert r.status_code == 400

    r = client.post(f"/intents/{intent['id']}/approve", json={"confirm_code": intent["confirm_code"]})
    assert r.json()["status"] == "SUBMITTED"
    assert len(client.get("/orders").json()) == 3

    bar = {"symbol": "MSFT", "ts": "2026-12-03T21:00:00Z", "open": "401", "high": "402",
           "low": "399", "close": "401"}
    assert len(client.post("/paper/bars", json=bar).json()["fills"]) == 1
    assert client.get(f"/intents/{intent['id']}").json()["status"] == "FILLED"
    assert client.get("/positions").json()[0]["quantity"] == 5

    r = client.post(f"/intents/{intent['id']}/approve", json={"confirm_code": intent["confirm_code"]})
    assert r.status_code == 409


def test_kill_switch_endpoint(client):
    assert client.post("/kill-switch", json={"on": True, "reason": "test"}).json()["on"] is True
    r = client.post("/plans", json=PLAN)
    assert r.json()["status"] == "BLOCKED"
    assert client.post("/kill-switch", json={"on": False}).json()["on"] is False


def test_unknown_intent_404(client):
    assert client.get("/intents/int_missing").status_code == 404
