"""FastAPI app. Run with:  uvicorn app.main:app --reload

Security notes
- The API key is never written to disk or kept in server state: the browser
  sends it with each request; the import thread holds it only while it runs.
- Uploaded data lives in memory for SESSION_TTL seconds, then is dropped.
"""
import csv
import io
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import files as filesmod
from .config import IMPORT_ORDER, SUPPORTED_MODELS, suggest_model
from .importer import (AbortImport, SpecError, build, execute, importable_fields, missing_required)
from .odoo import OdooClient, OdooError

SESSION_TTL = 3600
SESSIONS: dict = {}
JOBS: dict = {}

app = FastAPI(title="Odoo import assistant")


# ---------- request models ----------

class Connection(BaseModel):
    url: str
    db: str
    api_key: str


class ColumnMap(BaseModel):
    column: str
    field: str
    match: str = "name"  # "name" or "legacy"


class FixedValue(BaseModel):
    field: str
    value: str


class FileSpec(BaseModel):
    file: str
    model: str
    key_column: Optional[str] = None
    columns: list[ColumnMap] = []
    fixed: list[FixedValue] = []


class Spec(BaseModel):
    files: list[FileSpec]


class FieldsRequest(BaseModel):
    connection: Connection
    model: str


class RunRequest(BaseModel):
    connection: Connection
    session_id: str
    spec: Spec


# ---------- helpers ----------

def _client(conn: Connection) -> OdooClient:
    try:
        return OdooClient(conn.url, conn.db, conn.api_key)
    except OdooError as e:
        raise HTTPException(400, str(e))


def _purge():
    now = time.time()
    for sid in [k for k, v in SESSIONS.items() if now - v["created"] > SESSION_TTL]:
        del SESSIONS[sid]
    for jid in [k for k, v in JOBS.items() if now - v["created"] > SESSION_TTL]:
        del JOBS[jid]


def _plans(client, session_id: str, spec: Spec):
    session = SESSIONS.get(session_id)
    if not session:
        raise HTTPException(404, "Your uploaded files expired. Upload the ZIP again.")
    if not spec.files:
        raise HTTPException(400, "Assign at least one file to an Odoo model.")
    models = {fs.model for fs in spec.files}
    metas, plans = {}, []
    try:
        for fs in spec.files:
            if fs.model not in SUPPORTED_MODELS:
                raise SpecError(f"{fs.file}: model '{fs.model}' is not supported yet.")
            pf = session["files"].get(fs.file)
            if not pf:
                raise SpecError(f"{fs.file}: file not found in the upload.")
            if fs.model not in metas:
                metas[fs.model] = importable_fields(client, fs.model)
            plans.append((fs, pf, build(pf, fs, metas[fs.model], models)))
    except SpecError as e:
        raise HTTPException(400, str(e))
    except OdooError as e:
        raise HTTPException(502, str(e))
    plans.sort(key=lambda p: IMPORT_ORDER.index(p[0].model))  # stable: keeps file order per model
    return plans


# ---------- API ----------

@app.get("/api/models")
def models():
    return [{"model": m, "label": c["label"]} for m, c in SUPPORTED_MODELS.items()]


@app.post("/api/connect")
def connect(conn: Connection):
    client = _client(conn)
    try:
        client.call("res.partner", "fields_get", attributes=["string"])
    except OdooError as e:
        raise HTTPException(502, str(e))
    return {"ok": True}


@app.post("/api/upload")
async def upload(file: UploadFile = File(...)):
    _purge()
    data = await file.read(filesmod.MAX_ZIP_BYTES + 1)
    try:
        parsed = filesmod.read_zip(data)
    except filesmod.FileError as e:
        raise HTTPException(400, str(e))
    sid = uuid.uuid4().hex
    SESSIONS[sid] = {"created": time.time(), "files": {p.name: p for p in parsed}}
    return {
        "session_id": sid,
        "files": [{
            "name": p.name,
            "rows": len(p.rows),
            "columns": p.columns,
            "samples": p.samples(),
            "suggested_model": suggest_model(p.name),
        } for p in parsed],
    }


@app.post("/api/fields")
def fields(req: FieldsRequest):
    if req.model not in SUPPORTED_MODELS:
        raise HTTPException(400, "Unsupported model.")
    client = _client(req.connection)
    try:
        meta = importable_fields(client, req.model)
        missing = missing_required(client, req.model, meta)
    except OdooError as e:
        raise HTTPException(502, str(e))
    items = sorted(meta.values(), key=lambda m: (not m["required"], m["label"].lower()))
    return {"fields": items, "missing_required": missing}


@app.post("/api/preview")
def preview(req: RunRequest):
    client = _client(req.connection)
    plans = _plans(client, req.session_id, req.spec)
    return [{
        "file": fs.file,
        "model": fs.model,
        "label": SUPPORTED_MODELS[fs.model]["label"],
        "total": len(pf.rows),
        "importable": len(b.rows),
        "fields": b.fields,
        "sample": b.rows[:5],
        "problems": [f"Row {e['row']}: {e['message']}" for e in b.errors[:5]],
        "problem_count": len(b.errors),
    } for fs, pf, b in plans]


@app.post("/api/import")
def start_import(req: RunRequest):
    client = _client(req.connection)
    plans = _plans(client, req.session_id, req.spec)
    job_id = uuid.uuid4().hex
    job = {"created": time.time(), "status": "running", "total": 0, "done": 0,
           "current": "", "results": [], "errors": [], "message": ""}
    JOBS[job_id] = job

    def worker():
        try:
            execute(client, plans, job)
            job["status"] = "done"
        except AbortImport as e:
            job["status"], job["message"] = "failed", f"Stopped: {e}"
        except Exception as e:  # keep the UI informed instead of hanging
            job["status"], job["message"] = "failed", f"Unexpected error: {e.__class__.__name__}"
        finally:
            job["current"] = ""

    threading.Thread(target=worker, daemon=True).start()
    return {"job_id": job_id}


def _public(job):
    return {k: job[k] for k in ("status", "total", "done", "current", "results", "message")} | {
        "error_count": len(job["errors"]),
        "errors": [{k: e[k] for k in ("file", "row", "field", "message")} for e in job["errors"][:100]],
    }


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found.")
    return _public(job)


def _safe(v):
    """Neutralise spreadsheet formula injection in the downloadable report."""
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


@app.get("/api/jobs/{job_id}/errors.csv")
def job_errors(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found.")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["file", "row", "field", "error", "original values"])
    for e in job["errors"]:
        w.writerow([_safe(e["file"]), e["row"], _safe(e["field"]), _safe(e["message"]),
                    _safe(" | ".join(e["source"]))])
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=import-errors.csv"})


app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="static")
