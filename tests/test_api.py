import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def c(tmp_path):
    return TestClient(create_app(str(tmp_path / "t.db")))


def graph(c):
    for n in "ABCD":
        assert c.post("/nodes", json={"name": "Server" + n}).status_code == 201
    for s, d, l in [("A", "B", 10), ("B", "D", 13.4), ("A", "C", 5), ("C", "D", 20)]:
        assert c.post("/edges", json={"source": "Server" + s, "destination": "Server" + d, "latency": l}).status_code == 201


def test_nodes(c):
    r = c.post("/nodes", json={"name": "ServerA"})
    assert r.status_code == 201 and r.json() == {"id": 1, "name": "ServerA"}
    assert c.post("/nodes", json={"name": "ServerA"}).status_code == 400
    assert c.post("/nodes", json={}).status_code == 400
    assert c.post("/nodes", json={"name": "  "}).status_code == 400
    assert c.get("/nodes").json() == [{"id": 1, "name": "ServerA"}]


def test_edges_validation(c):
    graph(c)
    bad = [
        {"source": "ServerA", "destination": "ServerB", "latency": 1},  # duplicate
        {"source": "ServerA", "destination": "Nope", "latency": 1},
        {"source": "ServerA", "destination": "ServerC", "latency": 0},
        {"source": "ServerA", "destination": "ServerC", "latency": -2},
        {"source": "ServerA", "destination": "ServerC", "latency": "x"},
        {"destination": "ServerC", "latency": 1},
    ]
    for b in bad:
        assert c.post("/edges", json=b).status_code == 400, b


def test_shortest_and_history(c):
    graph(c)
    r = c.post("/routes/shortest", json={"source": "ServerA", "destination": "ServerD"})
    assert r.status_code == 200
    assert r.json() == {"total_latency": 23.4, "path": ["ServerA", "ServerB", "ServerD"]}
    r = c.post("/routes/shortest", json={"source": "ServerD", "destination": "ServerA"})
    assert r.status_code == 404 and "No path" in r.json()["error"]
    assert c.post("/routes/shortest", json={"source": "ServerA", "destination": "X"}).status_code == 400

    h = c.get("/routes/history").json()
    assert len(h) == 1 and h[0]["path"] == ["ServerA", "ServerB", "ServerD"] and h[0]["created_at"].endswith("Z")
    assert c.get("/routes/history", params={"source": "ServerB"}).json() == []
    assert len(c.get("/routes/history", params={"destination": "ServerD", "limit": 1}).json()) == 1
    assert len(c.get("/routes/history", params={"date_from": "2000-01-01"}).json()) == 1
    assert c.get("/routes/history", params={"date_to": "2000-01-01"}).json() == []
    assert c.get("/routes/history", params={"date_from": "garbage"}).status_code == 400


def test_deletes(c):
    graph(c)
    assert c.delete("/edges/1").status_code == 204
    assert c.delete("/edges/1").status_code == 404
    assert c.delete("/nodes/1").status_code == 204  # cascades its edges
    assert all("ServerA" not in (e["source"], e["destination"]) for e in c.get("/edges").json())
