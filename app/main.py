import hashlib
import os
import sqlite3
from contextlib import closing

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

DB_PATH = os.getenv("DB_PATH", "flags.db")
app = FastAPI(title="Feature Flags API", version="1.0.0")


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
    return {"flag": name, "user_id": user_id, "enabled": enabled}