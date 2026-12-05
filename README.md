# Odoo import assistant

A small web app that migrates data from a ZIP of CSV/XLSX exports into **Odoo 19**, in dependency order,
through a plain-language column-mapping UI. **No AI features, no database, no frontend build step.**

> **Status: v0.1, working prototype.** Unit-tested against a fake Odoo; **not yet verified against a live Odoo 19 instance**
> (see [Unverified assumptions](#unverified-assumptions)). Supports Odoo 19 only (JSON-2 API).

**Supported models:** `product.category`, `res.partner`, `product.template`.

---

## Contents

1. [Quick start](#quick-start)
2. [User flow](#user-flow)
3. [Architecture](#architecture)
4. [Repository layout](#repository-layout)
5. [Core concepts](#core-concepts)
6. [HTTP API contract](#http-api-contract)
7. [Mapping spec format](#mapping-spec-format)
8. [Frontend notes](#frontend-notes)
9. [Invariants and rules](#invariants-and-rules)
10. [Known limitations](#known-limitations)
11. [Unverified assumptions](#unverified-assumptions)
12. [How to extend](#how-to-extend)
13. [Testing](#testing)
14. [Roadmap](#roadmap)

---

## Quick start

Requires Python 3.10+.

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload                          # http://127.0.0.1:8000
```

- Demo data: `samples/demo-export.zip`. In the mapping step choose **Match by legacy ID** for `Parent` (categories),
  `ParentCompany` (partners) and `Category` (products).
- Local Odoo (`http://localhost:8069`): private/loopback URLs are blocked by default (SSRF guard). Run with
  `ALLOW_PRIVATE_URLS=true uvicorn app.main:app --reload`.
- Odoo side: create an **API key** (Preferences → Account Security → New API Key) for a dedicated import user.
- Tests: `python -m pytest`

## User flow

| Step | Screen | What happens |
|---|---|---|
| 1 | Connect | User enters URL, database, API key. `POST /api/connect` makes one cheap authenticated call to verify. |
| 2 | Upload | ZIP is parsed in memory. Each file is assigned an Odoo model (pre-guessed from filename keywords) and a **legacy ID column**. |
| 3 | Map columns | Per file: each column → Odoo field (live from `fields_get`), relation match mode, optional fixed values. Auto-matches by name/label/alias. |
| 4 | Review & import | `POST /api/preview` shows the exact rows that would be sent. `POST /api/import` starts a background job; the UI polls it. Results and rejected rows are shown; errors downloadable as CSV. |

## Architecture

```
Browser (vanilla JS, holds API key in memory only)
   │  JSON / multipart over HTTP, API key sent in each request body
   ▼
FastAPI (app/main.py)
   ├─ SESSIONS: {session_id: parsed files}        in-memory, TTL 1h
   ├─ JOBS:     {job_id: progress/results/errors}  in-memory, TTL 1h
   ├─ files.py      ZIP → ParsedFile(columns, rows)
   ├─ importer.py   spec + ParsedFile + Odoo field meta → Built(load payload) → execute()
   └─ odoo.py       OdooClient.call(model, method, **kwargs)  → POST {base}/json/2/{model}/{method}
                          │
                          ▼
                    Odoo 19 (JSON-2 API)
```

Pipeline for one import: **parse ZIP → user maps → `fields_get` per model → `build()` (normalise, external IDs, order rows)
→ sort files by `IMPORT_ORDER` → `execute()` (batched `load()`, per-row retry on failure) → report.**

Stateless by design except the two in-memory dicts. Consequence: run with **a single process** (`uvicorn` without `--workers`),
or sessions/jobs will not be found by other workers.

## Repository layout

```
app/
  main.py        FastAPI routes, Pydantic request models, session/job stores, background worker thread
  importer.py    Core logic: external IDs, field discovery, build() payload, ordering, execute()
  odoo.py        OdooClient (JSON-2) + validate_url() SSRF guard + OdooError(status)
  files.py       Safe ZIP extraction, CSV (encoding + delimiter sniffing) and XLSX parsing, ParsedFile
  config.py      SUPPORTED_MODELS, IMPORT_ORDER, BATCH_SIZE, LOAD_CONTEXT, suggest_model()
  static/
    index.html   Shell: left step rail + #view container
    app.js       All UI logic (state object S, one view function per step)
    style.css    Styles, light/dark via prefers-color-scheme
tests/
  test_app.py    pytest suite with a FakeOdoo class and FastAPI TestClient
samples/         Demo CSVs and demo-export.zip
requirements.txt fastapi, uvicorn, python-multipart, requests, openpyxl, pytest, httpx2 (for TestClient)
```

## Core concepts

### Odoo API (JSON-2, Odoo 19)
`OdooClient.call(model, method, **kwargs)` → `POST {base}/json/2/{model}/{method}` with JSON body of **named** method
arguments, headers `Authorization: bearer <api key>` and `X-Odoo-Database: <db>`. HTTP ≥400 → `OdooError(message, status)`.
Redirects are not followed (SSRF hardening). 404 is reported as "not Odoo 19".

Methods used: `fields_get`, `default_get`, `load`, `search_read` (on `ir.model.data`).

### Why `load()` and not `create`/`write`
`load(fields, data)` is what Odoo's own importer uses: it upserts by external ID, resolves many2one/many2many by name or
external ID, and returns row-level messages. **A batch with any error is rolled back entirely**, which is why `execute()` retries
failed batches row by row.

### Legacy ID and external IDs
- The user picks a **legacy ID column** per file (or "use the row number" → `row_<n>`).
- External ID = `__import__.<model_with_underscores>_<slug(legacy_id)>`, e.g. `__import__.res_partner_C001`
  (`importer.ext_name` / `xmlid`). Deterministic → re-running the same import **updates** instead of duplicating.
- If the legacy ID contains characters outside `[A-Za-z0-9_]`, the slug gets a short SHA-1 suffix so `A/1` and `A_1` never collide.

### Relations between files
For many2one / many2many fields, the user chooses per column:
- `match: "name"` → column header is the plain field name (`parent_id`); Odoo resolves by name. Target must already exist in Odoo.
- `match: "legacy"` → column header becomes `<field>/id` and values are converted to external IDs of the *related model*
  (comma-separated for many2many). Only allowed when the related model is also being imported in the same run.

### Ordering
- **Across files:** sorted by `IMPORT_ORDER` (the key order of `SUPPORTED_MODELS`). Stable for multiple files of one model.
- **Within a file** (self-reference such as `parent_id`): `_depth_order` puts parents before children. Legacy mode computes depth
  from the file's own keys; name mode puts rows with an empty parent first.

### Field discovery
`importable_fields()` keeps fields that are `store=True`, not `readonly`, not in `EXCLUDED_TYPES`
(`one2many, binary, properties, properties_definition, json, reference`) and not `id`.
`missing_required()` = required fields minus those with an Odoo default (via `default_get`). It is a **UI warning, not a blocker**:
computed required fields can produce false positives, and Odoo rejects bad rows with a clear message anyway.

### Row numbering
Everywhere in user-facing output, "row N" = spreadsheet row (header is row 1), i.e. `index_in_ParsedFile.rows + 2`.

## HTTP API contract

All JSON unless noted. Errors: `{"detail": "<human-readable string>"}` with 400 (bad input), 404 (expired session / job),
502 (Odoo error). The frontend shows `detail` verbatim, so keep messages user-readable.

| Method & path | Body | Response |
|---|---|---|
| `GET /api/models` | – | `[{model, label}]` |
| `POST /api/connect` | `Connection` | `{ok: true}` |
| `POST /api/upload` | multipart `file` (ZIP) | `{session_id, files: [{name, rows, columns, samples, suggested_model}]}` |
| `POST /api/fields` | `{connection, model}` | `{fields: [{name,label,type,required,relation,selection}], missing_required: [name]}` |
| `POST /api/preview` | `{connection, session_id, spec}` | `[{file, model, label, total, importable, fields, sample, problems, problem_count}]` in import order |
| `POST /api/import` | `{connection, session_id, spec}` | `{job_id}` (work runs in a daemon thread) |
| `GET /api/jobs/{id}` | – | `{status: running\|done\|failed, total, done, current, results: [{file,model,created,updated,failed,total}], message, error_count, errors: [first 100 {file,row,field,message}]}` |
| `GET /api/jobs/{id}/errors.csv` | – | CSV: file, row, field, error, original values (formula-injection-safe) |

`Connection = {url, db, api_key}`.

## Mapping spec format

Declarative and serialisable (a future "save profile" feature can persist it as-is):

```json
{
  "files": [{
    "file": "export/customers.csv",
    "model": "res.partner",
    "key_column": "CustomerID",
    "columns": [
      {"column": "Company", "field": "name", "match": "name"},
      {"column": "ParentCompany", "field": "parent_id", "match": "legacy"}
    ],
    "fixed": [{"field": "customer_rank", "value": "1"}]
  }]
}
```

`importer.build()` turns this into a `Built` object: `fields` (load header, always starting with `"id"`), `rows` (ordered, ready for
`load()`), `src` (index of each row in the source file) and `errors` (rows rejected before sending: empty or duplicate legacy ID).
Invalid specs raise `SpecError` (→ HTTP 400): unknown column, field not importable, one Odoo field mapped twice,
legacy match to a model not in the run, no columns mapped.

## Frontend notes

- Single global state object `S`; one function per step: `viewConnect`, `viewUpload`, `viewMap` (async, loads fields), `viewReview`.
  Each re-renders `#view` via template strings.
- Event handlers are inline (`onchange="setField(...)"`) calling global functions. This is deliberate for zero-build simplicity.
- **Always pass dynamic text through `esc()`** before inserting into HTML. Prefer numeric indices in handlers over names.
- Changing a file's model (`setModel`) resets its mapping and fixed values. Uploading a new ZIP resets everything including the fields cache.
- `autoMap` matches by normalised field name/label, then `ALIASES` (common header names → Odoo field names; only applied if the field exists).
- Polling: `startImport` calls `/api/jobs/{id}` every second until `status != running`.
- Design: Odoo plum accent, Instrument Sans with system fallback, automatic dark mode, keyboard-focusable controls, reduced-motion respected.

## Invariants and rules

Keep these true when changing the code:

1. **Never persist or log the API key.** It exists only in browser memory, in request bodies, and in the worker thread's `client`. Never put it in `JOBS`/`SESSIONS`.
2. **Never send data to Odoo outside `execute()`.** `preview` and `fields` must stay read-only.
3. **Import order is dependency order.** A model must come after every model it references via legacy IDs in `SUPPORTED_MODELS`.
4. **External IDs must stay deterministic** (same input → same ID across runs), or idempotent re-imports break.
5. **Validate any user-supplied URL** through `validate_url()`; keep `allow_redirects=False`.
6. **Escape all HTML output** in `app.js` with `esc()`. Neutralise formulas in CSV exports (`_safe`).
7. **Error messages are shown to end users**: plain language, say what to fix, no stack traces.
8. Keep ZIP limits and path-traversal checks in `files.read_zip`.
9. No AI/LLM calls (explicit product decision for this version). No new dependency without a clear reason.

## Known limitations

- **No dry run and no undo.** Imports write immediately. Recommend a staging database.
- One record per input row. **One2many lines** (e.g. sales order lines) are not supported yet.
- XLSX: first sheet only. CSV: encodings tried in order `utf-8-sig`, `cp1252`, `latin-1`; delimiter sniffed from `, ; \t |`.
- Dates/decimals are passed as written; Odoo's `load()` parses them with the connected user's language/format settings. Use ISO dates when possible.
- Selection fields accept the technical value or the label (Odoo handles this); the UI only shows allowed labels as a hint.
- `created` vs `updated` counts rely on reading `ir.model.data`; if the user lacks access, all successes are counted as created.
- Self-reference ordering only works **within one file**. Cross-file same-model references are not ordered.
- In-memory state: single process only; restart loses sessions and jobs.
- Max 2,000 errors kept per job; 50 MB ZIP, 200 MB unzipped, 50 data files.

## Unverified assumptions

Written from the Odoo 19 JSON-2 documentation and never run against a real instance. First thing to verify on a staging DB:

- `load` accepts `context` as a top-level body key and honours `tracking_disable` / `import_file`.
- Argument names: `fields_get(attributes=...)`, `default_get(fields_list=...)`, `load(fields=..., data=...)`, `search_read(domain=..., fields=...)`.
- HTTP status mapping: 401 = bad key/database, 403 = access error (the worker aborts the whole job on 401/403).
- `ir.model.data` is readable by the import user (otherwise only the created/updated split degrades).
- Which `product.template` and `res.partner` fields pass the `importable_fields` filter in Odoo 19.

## How to extend

### Add a supported model
1. In `app/config.py` add an entry to `SUPPORTED_MODELS` **at the correct position in dependency order**:
   `{"label": "...", "keywords": ["filename", "hints"], "self_ref": "parent_id" or None}`.
2. If the UI should auto-map common header names, add entries to `ALIASES` in `app/static/app.js`.
3. Add a case to `tests/test_app.py` (extend `FakeOdoo.META`).
Nothing else is model-specific: fields, required checks and ordering are discovered or driven by config.

### Add an API endpoint
Add Pydantic models and a route in `app/main.py`; use `_client(conn)` and `_plans(...)` helpers; raise `HTTPException` with a
user-readable `detail`. Add the call in `app.js` through `api()`.

### Change batching, context or module name
`app/config.py`: `BATCH_SIZE`, `LOAD_CONTEXT`, `EXTERNAL_ID_MODULE`. (Changing the module name changes all external IDs: breaks idempotency with earlier runs.)

## Testing

```bash
python -m pytest
```

`tests/test_app.py` covers CSV decoding, ZIP safety, external ID determinism, legacy-reference building, parent-before-child ordering,
row-level error isolation, created/updated counting, and the HTTP upload → fields → preview flow (Odoo is replaced by `FakeOdoo`
via `monkeypatch.setattr(main, "OdooClient", ...)`). There are no frontend tests; manually walk the four steps with `samples/demo-export.zip`.

## Roadmap

Suggested order, each with the design hint that fits the current code:

1. **Verify on live Odoo 19** and fix whatever the assumptions above got wrong.
2. **Undo a run:** record every external ID loaded per job, then delete the matching records via `ir.model.data`. Add `DELETE /api/jobs/{id}`.
3. **Save/load mapping profile:** the [spec](#mapping-spec-format) is already declarative JSON; add download/upload buttons.
4. **Sales orders (draft) with lines:** `load()` supports one2many through continuation rows (empty `id`, line columns like
   `order_line/product_id/id`). `build()` currently assumes one row per record, so it needs a "group rows by order key" step.
5. **Dry run:** options are Odoo's `base_import` test mode (semi-internal, version-fragile) or a documented "run on staging" workflow.
6. More models: pricelists, payment terms, users/salespeople.
7. **Invoices (`account.move`) are intentionally out of scope for now**: sequences, journals, locked periods, taxes and reconciliation can corrupt
   books if imported naively. If added later: draft only, with explicit warnings.

## Security summary

API key held in memory only; uploaded data kept in memory for 1 hour; HTTPS + non-private hosts enforced for Odoo URLs;
ZIP size/path checks; CSV formula-injection guard on downloads; HTML output escaped. Use a dedicated Odoo user with minimal rights.
