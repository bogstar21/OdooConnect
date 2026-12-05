"""Turns a parsed file + user mapping into Odoo `load()` calls, and runs them.

Why `load()`: it is what Odoo's own importer uses. It resolves external IDs,
creates or updates (upsert), resolves many2one/many2many by name, and returns
row-level error messages.
"""
import hashlib
import re
from dataclasses import dataclass, field

from .config import (BATCH_SIZE, EXTERNAL_ID_MODULE, LOAD_CONTEXT, SUPPORTED_MODELS)
from .odoo import OdooError

EXCLUDED_TYPES = {"one2many", "binary", "properties", "properties_definition", "json", "reference"}
MAX_ERRORS = 2000


class SpecError(ValueError):
    """The user's mapping is invalid (bad column, duplicate field, ...)."""


# ---------- external IDs ----------

def ext_name(model: str, key: str) -> str:
    """Deterministic external ID name: same input -> same ID, so re-runs update
    records instead of duplicating them."""
    slug = re.sub(r"[^A-Za-z0-9_]+", "_", key).strip("_")
    if slug != key or not slug:
        slug = f"{slug}_{hashlib.sha1(key.encode()).hexdigest()[:6]}".lstrip("_")
    return f"{model.replace('.', '_')}_{slug}"


def xmlid(model: str, key: str) -> str:
    return f"{EXTERNAL_ID_MODULE}.{ext_name(model, key)}"


# ---------- Odoo field discovery ----------

def importable_fields(client, model: str) -> dict:
    raw = client.call(model, "fields_get",
                      attributes=["string", "type", "required", "readonly", "relation", "store", "selection"])
    out = {}
    for name, m in raw.items():
        if name == "id" or not m.get("store") or m.get("readonly") or m.get("type") in EXCLUDED_TYPES:
            continue
        sel = m.get("selection")
        out[name] = {
            "name": name,
            "label": m.get("string") or name,
            "type": m["type"],
            "required": bool(m.get("required")),
            "relation": m.get("relation") or "",
            "selection": [s[1] for s in sel] if isinstance(sel, list) else [],
        }
    return out


def missing_required(client, model: str, meta: dict) -> list:
    """Required fields that Odoo cannot fill with a default."""
    req = [n for n, m in meta.items() if m["required"]]
    if not req:
        return []
    defaults = client.call(model, "default_get", fields_list=req)
    return [n for n in req if n not in defaults]


# ---------- building the load() payload ----------

@dataclass
class Built:
    fields: list = field(default_factory=list)
    rows: list = field(default_factory=list)    # ordered, ready for load()
    src: list = field(default_factory=list)     # index in ParsedFile.rows for each row
    errors: list = field(default_factory=list)  # {"row", "src", "field", "message"}


def _depth_order(rows, parent_idx, legacy_mode):
    """Parents before children, so references resolve."""
    if parent_idx is None:
        return list(range(len(rows)))
    if not legacy_mode:
        return sorted(range(len(rows)), key=lambda i: 0 if not rows[i][parent_idx] else 1)
    parent_of = {r[0]: r[parent_idx] for r in rows}

    def depth(i):
        d, cur = 0, rows[i][parent_idx]
        while cur and cur in parent_of and d < 50:
            d, cur = d + 1, parent_of[cur]
        return d
    return sorted(range(len(rows)), key=depth)


def build(pf, fs, meta: dict, models_in_spec: set) -> Built:
    cols = {c: i for i, c in enumerate(pf.columns)}
    if fs.key_column and fs.key_column not in cols:
        raise SpecError(f"{pf.name}: legacy ID column '{fs.key_column}' not found.")

    load_fields, plan, used = ["id"], [], set()
    for cm in fs.columns:
        if cm.column not in cols:
            raise SpecError(f"{pf.name}: column '{cm.column}' not found.")
        m = meta.get(cm.field)
        if not m:
            raise SpecError(f"{pf.name}: '{cm.field}' cannot be imported into {fs.model}.")
        legacy = cm.match == "legacy"
        if legacy:
            if m["type"] not in ("many2one", "many2many") or m["relation"] not in models_in_spec:
                raise SpecError(f"{pf.name}: '{m['label']}' can only use legacy IDs from a file you are importing.")
        if cm.field in used:
            raise SpecError(f"{pf.name}: more than one column is mapped to '{m['label']}'.")
        used.add(cm.field)
        load_fields.append(cm.field + ("/id" if legacy else ""))
        plan.append((cols[cm.column], legacy, m))
    for fv in fs.fixed:
        if fv.field not in meta:
            raise SpecError(f"{pf.name}: fixed value field '{fv.field}' cannot be imported.")
        if fv.field in used:
            raise SpecError(f"{pf.name}: '{meta[fv.field]['label']}' is both mapped and set as a fixed value.")
        used.add(fv.field)
        load_fields.append(fv.field)
    if len(load_fields) == 1:
        raise SpecError(f"{pf.name}: map at least one column.")

    b = Built(fields=load_fields)
    rows, src, seen = [], [], set()
    for i, raw in enumerate(pf.rows):
        n = i + 2  # row number as seen in Excel (header is row 1)
        key = raw[cols[fs.key_column]].strip() if fs.key_column else f"row_{n}"
        if not key:
            b.errors.append({"row": n, "src": i, "field": "", "message": "Legacy ID is empty."})
            continue
        name = ext_name(fs.model, key)
        if name in seen:
            b.errors.append({"row": n, "src": i, "field": "", "message": f"Duplicate legacy ID '{key}' in this file."})
            continue
        seen.add(name)
        out = [f"{EXTERNAL_ID_MODULE}.{name}"]
        for idx, legacy, m in plan:
            v = raw[idx].strip()
            if legacy and v:
                parts = [p.strip() for p in v.split(",")] if m["type"] == "many2many" else [v]
                v = ",".join(xmlid(m["relation"], p) for p in parts if p)
            out.append(v)
        out += [fv.value for fv in fs.fixed]
        rows.append(out)
        src.append(i)

    # Self-reference (e.g. parent category/company): parents must load first.
    ref = SUPPORTED_MODELS[fs.model]["self_ref"]
    parent_idx, legacy_mode = None, False
    for cand, lm in ((ref, False), (f"{ref}/id", True)):
        if ref and cand in load_fields:
            parent_idx, legacy_mode = load_fields.index(cand), lm
    order = _depth_order(rows, parent_idx, legacy_mode)
    b.rows = [rows[i] for i in order]
    b.src = [src[i] for i in order]
    return b


# ---------- running the import ----------

class AbortImport(Exception):
    pass


def _try_load(client, model, fields, rows):
    try:
        r = client.call(model, "load", fields=fields, data=rows, context=LOAD_CONTEXT)
    except OdooError as e:
        if e.status in (401, 403):
            raise AbortImport(str(e))
        return False, [{"type": "error", "message": str(e)}]
    errs = [m for m in (r.get("messages") or []) if m.get("type") == "error"]
    return not errs, errs


def _existing(client, model, rows):
    names = [r[0].split(".", 1)[1] for r in rows]
    try:
        found = client.call("ir.model.data", "search_read",
                            domain=[["module", "=", EXTERNAL_ID_MODULE], ["model", "=", model], ["name", "in", names]],
                            fields=["name"])
        return {f["name"] for f in found}
    except OdooError:
        return set()


def _add_error(job, file, row, fld, message, source):
    if len(job["errors"]) < MAX_ERRORS:
        job["errors"].append({"file": file, "row": row, "field": fld, "message": message, "source": source})


def execute(client, plans, job):
    """plans: [(FileSpec, ParsedFile, Built)] already sorted by dependency order."""
    job["total"] = sum(len(p[2].rows) for p in plans)
    for fs, pf, b in plans:
        res = {"file": fs.file, "model": fs.model, "created": 0, "updated": 0,
               "failed": len(b.errors), "total": len(pf.rows)}
        job["results"].append(res)
        job["current"] = fs.file
        for e in b.errors:
            _add_error(job, fs.file, e["row"], e["field"], e["message"], pf.rows[e["src"]])

        for s in range(0, len(b.rows), BATCH_SIZE):
            rows, srcs = b.rows[s:s + BATCH_SIZE], b.src[s:s + BATCH_SIZE]
            existing = _existing(client, fs.model, rows)
            ok, _ = _try_load(client, fs.model, b.fields, rows)
            if ok:
                upd = sum(1 for r in rows if r[0].split(".", 1)[1] in existing)
                res["updated"] += upd
                res["created"] += len(rows) - upd
            else:
                # A failed batch is rolled back by Odoo: retry row by row to
                # import the good rows and pinpoint the bad ones.
                for r, si in zip(rows, srcs):
                    ok1, errs = _try_load(client, fs.model, b.fields, [r])
                    if ok1:
                        res["updated" if r[0].split(".", 1)[1] in existing else "created"] += 1
                    else:
                        res["failed"] += 1
                        for m in errs:
                            _add_error(job, fs.file, si + 2, m.get("field") or "", str(m.get("message", "")), pf.rows[si])
            job["done"] += len(rows)
