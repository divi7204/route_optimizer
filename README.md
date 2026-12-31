# Network Route Optimization API

FastAPI + SQLite (stdlib) + Dijkstra. Implements the spec in "Python Exercise - Leegality.pdf",
including the optional GET/DELETE endpoints for nodes and edges.

```bash
python3 -m venv .venv && .venv/bin/pip install fastapi uvicorn httpx pytest
.venv/bin/uvicorn app.main:app --reload   # docs at /docs
.venv/bin/pytest
```

Design notes
- Edges are **directed** (source -> destination); add both directions for a bidirectional link.
- `GET /routes/history` is newest-first; query params are `source`, `destination`, `limit`, `date_from`, `date_to`
  (ISO 8601; naive values are treated as UTC). Only successful route queries are recorded.
- Deleting a node also deletes its edges.
- All validation failures return 400 with `{"error": ...}`.
- DB file defaults to `routes.db` (override with `ROUTES_DB`).
