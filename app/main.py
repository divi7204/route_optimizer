"""Network Route Optimization API (FastAPI + SQLite + Dijkstra).

Edges are treated as directed (source -> destination), matching the spec's
source/destination wording and its "duplicate edge" rule.
"""
import heapq
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    destination TEXT NOT NULL,
    latency REAL NOT NULL,
    UNIQUE (source, destination)
);
CREATE TABLE IF NOT EXISTS route_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    destination TEXT NOT NULL,
    total_latency REAL NOT NULL,
    path TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class Api(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message


def create_app(db_path: Optional[str] = None) -> FastAPI:
    db_path = db_path or os.environ.get("ROUTES_DB", "routes.db")
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    lock = threading.Lock()

    app = FastAPI(title="Network Route Optimization")

    @app.exception_handler(Api)
    async def _api(_: Request, e: Api):
        return JSONResponse({"error": e.message}, status_code=e.status)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, e: RequestValidationError):
        return JSONResponse({"error": "Invalid request"}, status_code=400)

    def body_str(body: Any, key: str) -> str:
        v = body.get(key) if isinstance(body, dict) else None
        if not isinstance(v, str) or not v.strip():
            raise Api(400, "%s missing" % key)
        return v.strip()

    def node_exists(name: str) -> bool:
        return conn.execute("SELECT 1 FROM nodes WHERE name=?", (name,)).fetchone() is not None

    # ---- Nodes ----
    @app.post("/nodes", status_code=201)
    async def add_node(request: Request):
        body = await _json(request)
        name = body_str(body, "name")
        with lock:
            try:
                cur = conn.execute("INSERT INTO nodes(name) VALUES (?)", (name,))
                conn.commit()
            except sqlite3.IntegrityError:
                raise Api(400, "Node '%s' already exists" % name)
        return {"id": cur.lastrowid, "name": name}

    @app.get("/nodes")
    def list_nodes():
        return [dict(r) for r in conn.execute("SELECT id, name FROM nodes ORDER BY id")]

    @app.delete("/nodes/{node_id}", status_code=204)
    def delete_node(node_id: int):
        with lock:
            row = conn.execute("SELECT name FROM nodes WHERE id=?", (node_id,)).fetchone()
            if not row:
                raise Api(404, "Node not found")
            conn.execute("DELETE FROM edges WHERE source=? OR destination=?", (row["name"], row["name"]))
            conn.execute("DELETE FROM nodes WHERE id=?", (node_id,))
            conn.commit()

    # ---- Edges ----
    @app.post("/edges", status_code=201)
    async def add_edge(request: Request):
        body = await _json(request)
        src, dst = body_str(body, "source"), body_str(body, "destination")
        lat = body.get("latency")
        if isinstance(lat, bool) or not isinstance(lat, (int, float)) or lat <= 0:
            raise Api(400, "latency must be a number greater than 0")
        with lock:
            if not node_exists(src) or not node_exists(dst):
                raise Api(400, "Source or destination node not found")
            try:
                cur = conn.execute(
                    "INSERT INTO edges(source, destination, latency) VALUES (?,?,?)", (src, dst, lat)
                )
                conn.commit()
            except sqlite3.IntegrityError:
                raise Api(400, "Edge already exists")
        return {"id": cur.lastrowid, "source": src, "destination": dst, "latency": lat}

    @app.get("/edges")
    def list_edges():
        return [dict(r) for r in conn.execute("SELECT id, source, destination, latency FROM edges ORDER BY id")]

    @app.delete("/edges/{edge_id}", status_code=204)
    def delete_edge(edge_id: int):
        with lock:
            cur = conn.execute("DELETE FROM edges WHERE id=?", (edge_id,))
            conn.commit()
            if cur.rowcount == 0:
                raise Api(404, "Edge not found")

    # ---- Routes ----
    @app.post("/routes/shortest")
    async def shortest(request: Request):
        body = await _json(request)
        src, dst = body_str(body, "source"), body_str(body, "destination")
        with lock:
            if not node_exists(src) or not node_exists(dst):
                raise Api(400, "Invalid or non-existent nodes")
            graph: Dict[str, List] = {}
            for r in conn.execute("SELECT source, destination, latency FROM edges"):
                graph.setdefault(r["source"], []).append((r["destination"], r["latency"]))
            result = dijkstra(graph, src, dst)
            if result is None:
                raise Api(404, "No path exists between %s and %s" % (src, dst))
            total, path = result
            conn.execute(
                "INSERT INTO route_history(source, destination, total_latency, path, created_at) VALUES (?,?,?,?,?)",
                (src, dst, total, json.dumps(path), _now()),
            )
            conn.commit()
        return {"total_latency": total, "path": path}

    @app.get("/routes/history")
    def history(
        source: Optional[str] = None,
        destination: Optional[str] = None,
        limit: Optional[int] = Query(None, ge=1),
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
    ):
        where, params = [], []  # type: List[str], List[Any]
        if source:
            where.append("source=?"); params.append(source)
        if destination:
            where.append("destination=?"); params.append(destination)
        for col_op, raw in (("created_at >= ?", date_from), ("created_at <= ?", date_to)):
            if raw:
                where.append(col_op); params.append(_norm_ts(raw))
        sql = "SELECT * FROM route_history"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC"
        if limit:
            sql += " LIMIT ?"; params.append(limit)
        return [
            {
                "id": r["id"], "source": r["source"], "destination": r["destination"],
                "total_latency": r["total_latency"], "path": json.loads(r["path"]),
                "created_at": r["created_at"],
            }
            for r in conn.execute(sql, params)
        ]

    return app


async def _json(request: Request) -> Any:
    try:
        return await request.json()
    except Exception:
        raise Api(400, "Invalid JSON body")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm_ts(raw: str) -> str:
    """Normalise a user timestamp/date to the stored UTC format for string comparison."""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise Api(400, "Invalid date: %s" % raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def dijkstra(graph: Dict[str, List], src: str, dst: str):
    dist = {src: 0.0}
    prev = {}  # type: Dict[str, str]
    heap = [(0.0, src)]
    while heap:
        d, u = heapq.heappop(heap)
        if d > dist.get(u, float("inf")):
            continue
        if u == dst:
            break
        for v, w in graph.get(u, []):
            nd = d + w
            if nd < dist.get(v, float("inf")):
                dist[v], prev[v] = nd, u
                heapq.heappush(heap, (nd, v))
    if dst not in dist:
        return None
    path = [dst]
    while path[-1] != src:
        path.append(prev[path[-1]])
    return round(dist[dst], 6), path[::-1]


app = create_app()
