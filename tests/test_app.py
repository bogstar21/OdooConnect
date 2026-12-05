import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from app import main
from app.files import FileError, parse_csv, read_zip
from app.importer import ext_name, build, execute, SpecError
from app.main import ColumnMap, FileSpec, FixedValue


# ---------- fake Odoo ----------

class FakeOdoo:
    META = {
        "res.partner": {
            "name": {"string": "Name", "type": "char", "required": True, "store": True},
            "email": {"string": "Email", "type": "char", "store": True},
            "parent_id": {"string": "Related Company", "type": "many2one", "relation": "res.partner", "store": True},
            "id": {"string": "ID", "type": "integer", "store": True, "readonly": True},
        },
        "product.category": {
            "name": {"string": "Name", "type": "char", "required": True, "store": True},
            "parent_id": {"string": "Parent", "type": "many2one", "relation": "product.category", "store": True},
        },
        "product.template": {
            "name": {"string": "Name", "type": "char", "required": True, "store": True},
            "categ_id": {"string": "Category", "type": "many2one", "relation": "product.category", "store": True},
            "type": {"string": "Type", "type": "selection", "selection": [["consu", "Goods"], ["service", "Service"]], "store": True},
        },
    }

    def __init__(self):
        self.loads = []
        self.known = set()

    def call(self, model, method, **kw):
        if method == "fields_get":
            return self.META[model]
        if method == "default_get":
            return {}
        if method == "search_read":
            names = kw["domain"][2][2]
            return [{"name": n} for n in names if n in self.known]
        if method == "load":
            self.loads.append((model, kw["fields"], kw["data"]))
            errs = [{"type": "error", "message": "boom", "field": "name"}
                    for r in kw["data"] if "BAD" in r]
            if errs:
                return {"ids": False, "messages": errs}
            for r in kw["data"]:
                self.known.add(r[0].split(".", 1)[1])
            return {"ids": list(range(len(kw["data"]))), "messages": []}
        raise AssertionError(method)


def pf(name, columns, rows):
    from app.files import ParsedFile
    return ParsedFile(name, columns, rows)


# ---------- files ----------

def make_zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, c in files.items():
            z.writestr(n, c)
    return buf.getvalue()


def test_csv_semicolon_and_latin1():
    raw = "Nombre;Teléfono\nJosé;123\n".encode("cp1252")
    p = parse_csv("a.csv", raw)
    assert p.columns == ["Nombre", "Teléfono"] and p.rows == [["José", "123"]]


def test_zip_rejects_path_traversal():
    with pytest.raises(FileError):
        read_zip(make_zip({"../evil.csv": "a\n1"}))


def test_zip_ignores_junk_and_requires_data():
    with pytest.raises(FileError):
        read_zip(make_zip({"__MACOSX/x.csv": "a", "readme.txt": "hi"}))
    out = read_zip(make_zip({"a/customers.csv": "name\nAda\n", ".hidden.csv": "x"}))
    assert [f.name for f in out] == ["a/customers.csv"]


# ---------- external IDs & build ----------

def test_ext_id_is_deterministic_and_safe():
    assert ext_name("res.partner", "C001") == "res_partner_C001"
    assert ext_name("res.partner", "A/1") != ext_name("res.partner", "A_1")
    assert ext_name("res.partner", "A/1") == ext_name("res.partner", "A/1")


def test_build_legacy_refs_and_parent_ordering():
    meta = FakeOdoo.META["product.category"]
    f = pf("cats.csv", ["id", "name", "parent"],
           [["3", "Chairs", "2"], ["2", "Furniture", "1"], ["1", "All", ""]])
    fs = FileSpec(file="cats.csv", model="product.category", key_column="id",
                  columns=[ColumnMap(column="name", field="name"),
                           ColumnMap(column="parent", field="parent_id", match="legacy")])
    b = build(f, fs, {k: {**v, "required": v.get("required", False), "relation": v.get("relation", ""), "label": v["string"], "selection": []} for k, v in meta.items()}, {"product.category"})
    assert b.fields == ["id", "name", "parent_id/id"]
    assert [r[1] for r in b.rows] == ["All", "Furniture", "Chairs"]  # parents first
    assert b.rows[1][2] == "__import__.product_category_1"


def test_build_reports_bad_rows():
    meta = {"name": {"name": "name", "label": "Name", "type": "char", "required": True, "relation": "", "selection": []}}
    f = pf("p.csv", ["id", "name"], [["1", "A"], ["1", "B"], ["", "C"]])
    fs = FileSpec(file="p.csv", model="res.partner", key_column="id", columns=[ColumnMap(column="name", field="name")])
    b = build(f, fs, meta, {"res.partner"})
    assert len(b.rows) == 1 and [e["row"] for e in b.errors] == [3, 4]


def test_build_rejects_duplicate_field():
    meta = {"name": {"name": "name", "label": "Name", "type": "char", "required": True, "relation": "", "selection": []}}
    f = pf("p.csv", ["a", "b"], [["x", "y"]])
    fs = FileSpec(file="p.csv", model="res.partner", columns=[ColumnMap(column="a", field="name"), ColumnMap(column="b", field="name")])
    with pytest.raises(SpecError):
        build(f, fs, meta, {"res.partner"})


# ---------- execution ----------

def test_execute_isolates_bad_rows_and_counts_updates():
    odoo = FakeOdoo()
    meta = {"name": {"name": "name", "label": "Name", "type": "char", "required": True, "relation": "", "selection": []}}
    f = pf("p.csv", ["id", "name"], [["1", "Ada"], ["2", "BAD"], ["3", "Grace"]])
    fs = FileSpec(file="p.csv", model="res.partner", key_column="id", columns=[ColumnMap(column="name", field="name")])
    b = build(f, fs, meta, {"res.partner"})
    job = {"results": [], "errors": [], "done": 0, "total": 0, "current": ""}
    execute(odoo, [(fs, f, b)], job)
    r = job["results"][0]
    assert (r["created"], r["updated"], r["failed"]) == (2, 0, 1)
    assert job["errors"][0]["row"] == 3 and job["errors"][0]["source"] == ["2", "BAD"]
    # Second run: previously created records are reported as updates.
    job2 = {"results": [], "errors": [], "done": 0, "total": 0, "current": ""}
    execute(odoo, [(fs, f, b)], job2)
    assert job2["results"][0]["updated"] == 2


# ---------- HTTP flow ----------

def test_http_upload_fields_preview(monkeypatch):
    fake = FakeOdoo()
    monkeypatch.setattr(main, "OdooClient", lambda *a, **k: fake)
    c = TestClient(main.app)
    conn = {"url": "https://x.odoo.com", "db": "d", "api_key": "k"}
    z = make_zip({"customers.csv": "ID,Name,Email\nC1,Ada,a@x.com\n", "product_categories.csv": "ID,Name\n1,All\n"})
    up = c.post("/api/upload", files={"file": ("e.zip", z)}).json()
    sug = {f["name"]: f["suggested_model"] for f in up["files"]}
    assert sug == {"customers.csv": "res.partner", "product_categories.csv": "product.category"}
    fl = c.post("/api/fields", json={"connection": conn, "model": "res.partner"}).json()
    assert "id" not in [x["name"] for x in fl["fields"]] and fl["missing_required"] == ["name"]
    spec = {"files": [
        {"file": "customers.csv", "model": "res.partner", "key_column": "ID",
         "columns": [{"column": "Name", "field": "name"}, {"column": "Email", "field": "email"}]},
        {"file": "product_categories.csv", "model": "product.category", "key_column": "ID",
         "columns": [{"column": "Name", "field": "name"}]}]}
    pv = c.post("/api/preview", json={"connection": conn, "session_id": up["session_id"], "spec": spec}).json()
    assert [p["model"] for p in pv] == ["product.category", "res.partner"]  # dependency order
    assert pv[1]["sample"] == [["__import__.res_partner_C1", "Ada", "a@x.com"]]
