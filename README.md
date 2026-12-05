# Odoo import assistant

A small web app that imports several CSV/XLSX files from a ZIP into **Odoo 19** in the right order,
with a plain-language column mapping screen. No AI, no database, no build step.

**Supported models (v0.1):** product categories, partners, products.
Add more in `app/config.py`.

## How it works

1. **Connect** with your Odoo URL, database and an API key.
2. **Upload** a ZIP of `.csv` / `.xlsx` files. Pick which Odoo record type each file contains
   (a filename guess is pre-selected) and which column is the *legacy ID*.
3. **Map columns** to Odoo fields. Field lists come live from your database (`fields_get`), so custom fields appear too.
   Relations (e.g. product → category) can be matched **by name** or **by legacy ID** of another file in the same upload.
   You can also set **fixed values** (e.g. Product type = Goods).
4. **Review** the generated rows, then **Import**. Files are pushed in dependency order
   (categories → partners → products) in batches of 100 using Odoo's `load()`, the same method the built-in importer uses.
   A failing batch is retried row by row, so good rows still go in and bad rows are reported with their spreadsheet row number.
   Download the rejected rows as CSV, fix them, and import again.

Every record gets a deterministic external ID (`__import__.res_partner_<legacy id>`), so running the same import twice
**updates** records instead of duplicating them.

## Run it

Requires Python 3.10+.

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload
# open http://127.0.0.1:8000
```

Try it with `samples/demo-export.zip`. In the mapping step, choose **Match by legacy ID** for
`Parent` (categories), `ParentCompany` (partners) and `Category` (products).

Testing against a local Odoo (`http://localhost:8069`)? Private addresses are blocked by default:

```bash
ALLOW_PRIVATE_URLS=true uvicorn app.main:app --reload
```

Run tests: `python -m pytest`

## Odoo 19 notes

- Uses the **JSON-2 API** (`POST /json/2/<model>/<method>`, bearer API key). Older Odoo versions are not supported.
- Create an API key under *Preferences → Account Security → New API Key*. Use a dedicated user with only the rights needed.
- External API access can depend on your Odoo plan (Odoo Online / Odoo.sh / self-hosted). Check yours.
- Set the **Product type** with a fixed value if your products need it. In Odoo 19 the type values are `Goods`, `Service` and `Combo`.

## Safety

- The API key is never written to disk or logged; it lives in the browser tab and is sent with each request.
- Uploaded data is held in server memory for 1 hour, then dropped.
- ZIP safety: size limits, path traversal rejected, hidden/macOS junk files ignored.
- The Odoo URL must be `https` and must not resolve to a private address (SSRF guard).
- There is **no dry run or rollback** yet: imports write to Odoo immediately. Use a staging database first.

## Project layout

```
app/
  main.py       API routes + job runner
  importer.py   mapping -> load() payload, ordering, batch execution
  odoo.py       Odoo 19 JSON-2 client + URL validation
  files.py      safe ZIP/CSV/XLSX parsing
  config.py     supported models + import order
  static/       the UI (index.html, app.js, style.css)
tests/          pytest suite with a fake Odoo
samples/        demo data
```

## Roadmap

Sales orders (draft) with lines, undo for a run (delete by external ID), saving mappings as a reusable profile, more models.
Invoices need accounting-aware handling and are deliberately left out for now.
