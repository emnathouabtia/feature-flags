import hashlib
import json
import logging
import os
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Request
from prometheus_client import Counter
from prometheus_fastapi_instrumentator import Instrumentator
from pydantic import BaseModel, Field

DB_PATH = os.getenv("DB_PATH", "flags.db")
app = FastAPI(title="Feature Flags API", version="1.0.0")


# --- Observabilité : logs JSON ---
class JsonFormatter(logging.Formatter):
    def format(self, record):
        entry = {"ts": datetime.now(timezone.utc).isoformat(),
                 "level": record.levelname, "msg": record.getMessage()}
        entry.update(getattr(record, "fields", {}))
        return json.dumps(entry)


log = logging.getLogger("flags")
_handler = logging.StreamHandler()
_handler.setFormatter(JsonFormatter())
log.addHandler(_handler)
log.setLevel(logging.INFO)
log.propagate = False


@app.middleware("http")
async def log_requests(request: Request, call_next):
    start = time.perf_counter()
    request_id = request.headers.get("x-request-id", str(uuid.uuid4()))
    response = await call_next(request)
    response.headers["x-request-id"] = request_id
    log.info("request", extra={"fields": {
        "request_id": request_id,
        "method": request.method,
        "path": request.url.path,
        "status": response.status_code,
        "duration_ms": round((time.perf_counter() - start) * 1000, 1),
    }})
    return response
@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers["Cache-Control"] = "no-store"
    return response

# --- Observabilité : métriques Prometheus (/metrics) ---
CHECKS = Counter("flag_checks_total", "Évaluations de flags", ["flag", "result"])
Instrumentator().instrument(app).expose(app)


# --- Base de données ---
def run(sql, args=()):
    """Exécute une requête SQL et retourne les lignes."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        with conn:  # commit automatique
            return conn.execute(sql, args).fetchall()


run("""CREATE TABLE IF NOT EXISTS flags (
    name TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0,
    rollout INTEGER NOT NULL DEFAULT 100
)""")


# --- Modèles ---
class FlagIn(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_-]+$")
    enabled: bool = False
    rollout: int = Field(100, ge=0, le=100)  # % d'utilisateurs concernés


class FlagUpdate(BaseModel):
    enabled: bool
    rollout: int = Field(100, ge=0, le=100)


def get_flag_or_404(name: str):
    rows = run("SELECT * FROM flags WHERE name = ?", (name,))
    if not rows:
        raise HTTPException(status_code=404, detail="Flag not found")
    return dict(rows[0])


# --- Endpoints ---
@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/flags", status_code=201)
def create_flag(flag: FlagIn):
    if run("SELECT 1 FROM flags WHERE name = ?", (flag.name,)):
        raise HTTPException(status_code=409, detail="Flag already exists")
    run("INSERT INTO flags (name, enabled, rollout) VALUES (?, ?, ?)",
        (flag.name, int(flag.enabled), flag.rollout))
    return get_flag_or_404(flag.name)


@app.get("/flags")
def list_flags():
    return [dict(r) for r in run("SELECT * FROM flags ORDER BY name")]


@app.get("/flags/{name}")
def get_flag(name: str):
    return get_flag_or_404(name)


@app.put("/flags/{name}")
def update_flag(name: str, flag: FlagUpdate):
    get_flag_or_404(name)
    run("UPDATE flags SET enabled = ?, rollout = ? WHERE name = ?",
        (int(flag.enabled), flag.rollout, name))
    return get_flag_or_404(name)


@app.delete("/flags/{name}", status_code=204)
def delete_flag(name: str):
    get_flag_or_404(name)
    run("DELETE FROM flags WHERE name = ?", (name,))


@app.get("/flags/{name}/check")
def check_flag(name: str, user_id: str):
    flag = get_flag_or_404(name)
    # Hash déterministe : un même utilisateur obtient toujours le même résultat
    digest = hashlib.sha256(f"{name}:{user_id}".encode()).hexdigest()
    bucket = int(digest, 16) % 100
    enabled = bool(flag["enabled"]) and bucket < flag["rollout"]
    CHECKS.labels(flag=name, result=str(enabled).lower()).inc()
    return {"flag": name, "user_id": user_id, "enabled": enabled}