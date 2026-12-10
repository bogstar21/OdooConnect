/* Odoo import assistant: vanilla JS, no build step.
   The API key lives only in this page's memory (S.conn) and is sent with each request. */

const STEPS = ["Connect", "Upload", "Map columns", "Review & import"];
const S = {
  step: 0,
  conn: { url: "", db: "", api_key: "" },
  connected: false,
  models: [],
  sessionId: null,
  files: [],
  fields: {},
  tab: 0,
  preview: null,
  jobId: null,
  timer: null,
};

const $ = (s) => document.querySelector(s);
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[c]));
const norm = (s) => String(s).toLowerCase().replace(/[^a-z0-9]/g, "");
const modelLabel = (m) => (S.models.find((x) => x.model === m) || {}).label || m;
const assigned = () => S.files.filter((f) => f.model);

// Common header names -> Odoo field names (used only if the field exists on the model).
const ALIASES = {
  companyname: "name",
  customername: "name",
  fullname: "name",
  productname: "name",
  title: "name",
  mail: "email",
  emailaddress: "email",
  telephone: "phone",
  tel: "phone",
  mobilephone: "mobile",
  taxid: "vat",
  vatnumber: "vat",
  vatid: "vat",
  address: "street",
  postalcode: "zip",
  postcode: "zip",
  zipcode: "zip",
  town: "city",
  country: "country_id",
  state: "state_id",
  parent: "parent_id",
  parentcategory: "parent_id",
  category: "categ_id",
  sku: "default_code",
  code: "default_code",
  reference: "default_code",
  price: "list_price",
  saleprice: "list_price",
  cost: "standard_price",
  costprice: "standard_price",
  ean: "barcode",
  notes: "comment",
  producttype: "type",
};

async function api(path, body) {
  const opts =
    body === undefined
      ? {}
      : body instanceof FormData
        ? { method: "POST", body }
        : {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
          };
  const r = await fetch(path, opts);
  let data = {};
  try {
    data = await r.json();
  } catch (e) {
    /* non-JSON error */
  }
  if (!r.ok) {
    throw new Error(typeof data.detail === "string" ? data.detail : "The request was not valid.");
  }
  return data;
}

function msg(kind, text) {
  const el = $("#msg");
  if (el) {
    el.innerHTML = text ? `<div class="msg ${kind}">${esc(text)}</div>` : "";
  }
}

/* ---------- navigation ---------- */
function renderRail() {
  const stepsEl = $("#steps");
  if (!stepsEl) return;
  stepsEl.innerHTML = STEPS.map(
    (s, i) =>
      `<li class="${i === S.step ? "current" : i < S.step ? "done" : ""}" ${
        i < S.step ? `onclick="go(${i})"` : ""
      }>
       <span class="n">${i < S.step ? "✓" : i + 1}</span>${s}</li>`
  ).join("");
}

function go(i) {
  S.step = i;
  render();
}

function render() {
  renderRail();
  [viewConnect, viewUpload, viewMap, viewReview][S.step]();
  window.scrollTo(0, 0);
}

/* ---------- step 1: connect ---------- */
function viewConnect() {
  $("#view").innerHTML = `
    <h2>Connect to Odoo</h2>
    <p class="lead">Use an API key from a dedicated import user. In Odoo: Preferences → Account Security → New API Key. Your key stays in this browser tab and is never saved.</p>
    <div class="hero-box">
      <div class="form">
        <label for="url">Odoo URL</label>
        <input id="url" type="url" placeholder="https://mycompany.odoo.com" value="${esc(S.conn.url)}" autocomplete="off">
        <label for="db">Database name</label>
        <input id="db" type="text" placeholder="mycompany-prod" value="${esc(S.conn.db)}" autocomplete="off">
        <label for="key">API key</label>
        <input id="key" type="password" placeholder="Paste API key" value="${esc(S.conn.api_key)}" autocomplete="off">
      </div>
      <div class="hero-actions">
        <button id="test" type="button" class="primary">Test connection</button>
        <button id="next" type="button" ${S.connected ? "" : "disabled"}>Continue →</button>
      </div>
    </div>
    <div id="msg">${S.connected ? '<div class="msg ok">Connected to Odoo.</div>' : ""}</div>`;

  const sync = () => {
    S.conn = {
      url: $("#url").value.trim(),
      db: $("#db").value.trim(),
      api_key: $("#key").value.trim(),
    };
    S.connected = false;
    $("#next").disabled = true;
    msg("", "");
  };
  ["#url", "#db", "#key"].forEach((s) => $(s).addEventListener("input", sync));

  $("#test").onclick = async () => {
    S.conn = {
      url: $("#url").value.trim(),
      db: $("#db").value.trim(),
      api_key: $("#key").value.trim(),
    };
    if (!S.conn.url || !S.conn.db || !S.conn.api_key) {
      return msg("err", "Fill in the URL, database and API key.");
    }
    $("#test").disabled = true;
    msg("", "");
    try {
      await api("/api/connect", S.conn);
      S.connected = true;
      $("#next").disabled = false;
      msg("ok", "Connected to Odoo.");
    } catch (e) {
      msg("err", e.message);
    }
    $("#test").disabled = false;
  };
  $("#next").onclick = () => go(1);
}

/* ---------- step 2: upload & assign ---------- */
function guessKey(columns) {
  const wanted = ["id", "externalid", "legacyid", "oldid", "code", "ref", "reference", "sku"];
  return (
    columns.find((c) => wanted.includes(norm(c))) ||
    columns.find((c) => /id$/.test(norm(c))) ||
    ""
  );
}

async function upload(file) {
  msg("", "");
  const fd = new FormData();
  fd.append("file", file);
  $("#drop").innerHTML = "<strong>Reading files…</strong>";
  try {
    const d = await api("/api/upload", fd);
    S.sessionId = d.session_id;
    S.fields = {};
    S.files = d.files.map((f) => ({
      ...f,
      model: f.suggested_model,
      key_column: guessKey(f.columns),
      map: null,
      fixed: [],
    }));
    viewUpload();
  } catch (e) {
    viewUpload();
    msg("err", e.message);
  }
}

function viewUpload() {
  const modelOpts = (sel) =>
    `<option value="">Skip this file</option>` +
    S.models
      .map(
        (m) =>
          `<option value="${esc(m.model)}" ${m.model === sel ? "selected" : ""}>${esc(m.label)}</option>`
      )
      .join("");
  const keyOpts = (f) =>
    `<option value="">Use the row number</option>` +
    f.columns
      .map(
        (c) => `<option ${c === f.key_column ? "selected" : ""} value="${esc(c)}">${esc(c)}</option>`
      )
      .join("");
  const table = S.files.length
    ? `
    <div class="scroll"><table>
      <tr><th>File</th><th>Rows</th><th>Import as</th><th>Legacy ID column</th></tr>
      ${S.files
        .map(
          (f, i) => `<tr>
        <td class="colname">${esc(f.name)}</td><td class="num">${f.rows}</td>
        <td><select aria-label="Odoo model for ${esc(f.name)}" onchange="setModel(${i}, this.value)">${modelOpts(f.model)}</select></td>
        <td><select aria-label="Legacy ID column for ${esc(f.name)}" onchange="S.files[${i}].key_column = this.value">${keyOpts(f)}</select></td>
      </tr>`
        )
        .join("")}
    </table></div>
    <p class="hint">The legacy ID is the column that uniquely identifies each row in your old system. Odoo uses it to link records between files and to update them if you import again. Without one, the row number is used.</p>
    <p class="hint">Files are always imported in dependency order (categories, then partners, then products), whatever order they are listed here.</p>`
    : "";
  $("#view").innerHTML = `
    <h2>Upload your export</h2>
    <p class="lead">Upload a ZIP with .csv or .xlsx files. Then tell the tool which Odoo records each file contains.</p>
    <div id="drop" class="drop" tabindex="0" role="button" aria-label="Choose a ZIP file">
      <strong>${S.files.length ? "Upload a different ZIP" : "Drop your ZIP here or click to choose"}</strong>
      <span class="hint">Up to 50 MB</span>
      <input id="file" type="file" accept=".zip" hidden>
    </div>
    <div id="msg"></div>
    <h3>${S.files.length ? "Files found" : ""}</h3>${table}
    <div class="row-actions">
      <button type="button" onclick="go(0)">Back</button>
      <button type="button" class="primary" id="next" ${assigned().length ? "" : "disabled"}>Continue →</button>
    </div>`;
  const drop = $("#drop"),
    input = $("#file");
  drop.onclick = () => input.click();
  drop.onkeydown = (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      input.click();
    }
  };
  input.onchange = () => input.files[0] && upload(input.files[0]);
  drop.ondragover = (e) => {
    e.preventDefault();
    drop.classList.add("over");
  };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = (e) => {
    e.preventDefault();
    drop.classList.remove("over");
    e.dataTransfer.files[0] && upload(e.dataTransfer.files[0]);
  };
  $("#next").onclick = () => {
    S.tab = 0;
    go(2);
  };
}

function setModel(i, m) {
  S.files[i].model = m;
  S.files[i].map = null;
  S.files[i].fixed = [];
  viewUpload();
}

/* ---------- step 3: map columns ---------- */
function autoMap(f) {
  const fl = S.fields[f.model].fields,
    used = new Set();
  f.map = {};
  f.columns.forEach((c) => {
    const n = norm(c);
    let hit = fl.find((x) => norm(x.name) === n || norm(x.label) === n);
    if (!hit && ALIASES[n]) hit = fl.find((x) => x.name === ALIASES[n]);
    if (hit && !used.has(hit.name)) {
      used.add(hit.name);
      f.map[c] = { field: hit.name, match: "name" };
    } else {
      f.map[c] = { field: "", match: "name" };
    }
  });
}

async function viewMap() {
  const files = assigned();
  const need = [...new Set(files.map((f) => f.model))].filter((m) => !S.fields[m]);
  if (need.length) {
    $("#view").innerHTML =
      "<h2>Map columns</h2><p class='lead'>Loading the fields of your Odoo database…</p>";
    try {
      await Promise.all(
        need.map(async (m) => {
          S.fields[m] = await api("/api/fields", { connection: S.conn, model: m });
        })
      );
    } catch (e) {
      $("#view").innerHTML = `<h2>Map columns</h2><div class="msg err">${esc(
        e.message
      )}</div><div class="row-actions"><button type="button" onclick="go(1)">Back</button></div>`;
      return;
    }
  }
  files.forEach((f) => {
    if (!f.map) autoMap(f);
  });
  if (S.tab >= files.length) S.tab = 0;
  const f = files[S.tab],
    info = S.fields[f.model];
  const byName = Object.fromEntries(info.fields.map((x) => [x.name, x]));
  const modelsInUse = new Set(files.map((x) => x.model));
  const fieldOpts = (sel) =>
    `<option value="">Don't import</option>` +
    info.fields
      .map(
        (x) =>
          `<option value="${esc(x.name)}" ${x.name === sel ? "selected" : ""}>${esc(x.label)}${
            x.required ? " *" : ""
          }</option>`
      )
      .join("");

  const rows = f.columns
    .map((c, ci) => {
      const m = f.map[c],
        meta = byName[m.field];
      let extra = "";
      if (meta && (meta.type === "many2one" || meta.type === "many2many")) {
        extra = modelsInUse.has(meta.relation)
          ? `<select aria-label="How to match ${esc(c)}" onchange="setMatch(${ci}, this.value)">
             <option value="name" ${m.match === "name" ? "selected" : ""}>Match by name</option>
             <option value="legacy" ${
               m.match === "legacy" ? "selected" : ""
             }>Match by legacy ID from the ${esc(modelLabel(meta.relation))} file</option></select>`
          : `<div class="hint">Matched by name. The record must already exist in Odoo.</div>`;
      } else if (meta && meta.selection.length) {
        extra = `<div class="hint">Allowed: ${esc(meta.selection.slice(0, 6).join(", "))}${
          meta.selection.length > 6 ? "…" : ""
        }</div>`;
      }
      return `<tr>
      <td class="colname">${esc(c)}</td>
      <td class="samples">${f.samples[ci].map(esc).join("<br>") || "<em>empty</em>"}</td>
      <td><select aria-label="Odoo field for ${esc(c)}" onchange="setField(${ci}, this.value)">${fieldOpts(
        m.field
      )}</select>${extra}</td></tr>`;
    })
    .join("");

  const mapped = new Set(
    Object.values(f.map)
      .map((m) => m.field)
      .filter(Boolean)
  );
  f.fixed.forEach((x) => mapped.add(x.field));
  const missing = info.missing_required
    .filter((n) => !mapped.has(n))
    .map((n) => (byName[n] || {}).label || n);

  const fixedRows = f.fixed
    .map(
      (x, k) => `<div class="fixed-row">
      <select aria-label="Field" onchange="f_(${k}).field = this.value; viewMap()">${fieldOpts(
        x.field
      )}</select>
      <input type="text" aria-label="Value" value="${esc(
        x.value
      )}" placeholder="Value for every row" oninput="f_(${k}).value = this.value">
      <button type="button" onclick="activeFile().fixed.splice(${k},1); viewMap()">Remove</button></div>`
    )
    .join("");

  $("#view").innerHTML = `
    <h2>Map columns</h2>
    <p class="lead">Choose which Odoo field each column goes to. Fields marked * are required in Odoo. We matched the obvious ones for you.</p>
    <div class="tabs">${files
      .map(
        (x, i) =>
          `<button type="button" class="tab ${i === S.tab ? "active" : ""}" onclick="S.tab=${i}; viewMap()">${esc(
            x.name
          )}</button>`
      )
      .join("")}</div>
    <p class="hint" style="margin-top:-6px">Importing as <strong>${esc(modelLabel(f.model))}</strong></p>
    ${
      missing.length
        ? `<div class="msg warn">Odoo expects a value for: ${esc(
            missing.join(", ")
          )}. Map a column or add a fixed value below, or those rows will be rejected.</div>`
        : ""
    }
    <div class="scroll" style="margin-top:14px"><table>
      <tr><th>Column in your file</th><th>Example values</th><th>Odoo field</th></tr>${rows}</table></div>
    <h3>Fixed values</h3>
    <p class="hint" style="margin-top:-6px">Set a value for every row, such as Product type = Goods. Relations are matched by name.</p>
    ${fixedRows}
    <button type="button" onclick="activeFile().fixed.push({field:'', value:''}); viewMap()">Add a fixed value</button>
    <div id="msg"></div>
    <div class="row-actions"><button type="button" onclick="go(1)">Back</button><button type="button" class="primary" onclick="nextFromMap()">Review →</button></div>`;
}

const activeFile = () => assigned()[S.tab];
const f_ = (k) => activeFile().fixed[k];
function setField(ci, v) {
  const f = activeFile();
  f.map[f.columns[ci]] = { field: v, match: "name" };
  viewMap();
}
function setMatch(ci, v) {
  const f = activeFile();
  f.map[f.columns[ci]].match = v;
}

function buildSpec() {
  return {
    files: assigned().map((f) => ({
      file: f.name,
      model: f.model,
      key_column: f.key_column || null,
      columns: Object.entries(f.map)
        .filter(([, m]) => m.field)
        .map(([column, m]) => ({ column, field: m.field, match: m.match || "name" })),
      fixed: f.fixed.filter((x) => x.field && x.value !== ""),
    })),
  };
}

function nextFromMap() {
  for (const fs of buildSpec().files) {
    const seen = new Set();
    for (const c of fs.columns) {
      if (seen.has(c.field)) {
        return msg(
          "err",
          `${fs.file}: two columns are mapped to the same Odoo field. Pick "Don't import" for one of them.`
        );
      }
      seen.add(c.field);
    }
    if (!fs.columns.length) return msg("err", `${fs.file}: map at least one column.`);
  }
  go(3);
}

/* ---------- step 4: review & import ---------- */
async function viewReview() {
  $("#view").innerHTML = "<h2>Review</h2><p class='lead'>Checking your mapping against Odoo…</p>";
  let data;
  try {
    data = await api("/api/preview", {
      connection: S.conn,
      session_id: S.sessionId,
      spec: buildSpec(),
    });
  } catch (e) {
    $("#view").innerHTML = `<h2>Review</h2><div class="msg err">${esc(
      e.message
    )}</div><div class="row-actions"><button type="button" onclick="go(2)">Back to mapping</button></div>`;
    return;
  }
  const cards = data
    .map(
      (p) => `
    <div class="card">
      <h4>${esc(p.label)} <span class="pill">${esc(p.file)}</span></h4>
      <div class="hint">${p.importable} of ${p.total} rows ready${
        p.problem_count ? `, <span class="bad">${p.problem_count} with problems</span>` : ""
      }</div>
      ${
        p.problems.length
          ? `<div class="msg warn">${p.problems.map(esc).join("<br>")}${
              p.problem_count > p.problems.length ? "<br>…" : ""
            }</div>`
          : ""
      }
      <div class="scroll" style="margin-top:10px"><table>
        <tr>${p.fields.map((x) => `<th>${esc(x)}</th>`).join("")}</tr>
        ${p.sample
          .map((r) => `<tr>${r.map((v) => `<td class="samples">${esc(v)}</td>`).join("")}</tr>`)
          .join("")}
      </table></div></div>`
    )
    .join("");
  $("#view").innerHTML = `
    <h2>Review and import</h2>
    <p class="lead">Files will be imported in this order. The first column shows the external ID each record gets, so re-importing updates records instead of duplicating them. Nothing has been sent to Odoo yet.</p>
    ${cards}
    <div class="msg warn">Importing writes to your Odoo database. Try it on a staging copy first if you can.</div>
    <div id="progress"></div>
    <div class="row-actions" id="actions"><button type="button" onclick="go(2)">Back</button><button type="button" class="primary" id="run" onclick="startImport()">Import now</button></div>`;
}

async function startImport() {
  $("#run").disabled = true;
  try {
    const r = await api("/api/import", {
      connection: S.conn,
      session_id: S.sessionId,
      spec: buildSpec(),
    });
    S.jobId = r.job_id;
  } catch (e) {
    $("#progress").innerHTML = `<div class="msg err">${esc(e.message)}</div>`;
    $("#run").disabled = false;
    return;
  }
  const tick = async () => {
    try {
      const j = await api(`/api/jobs/${S.jobId}`);
      renderJob(j);
      if (j.status !== "running") clearInterval(S.timer);
    } catch (e) {
      clearInterval(S.timer);
      $("#progress").innerHTML = `<div class="msg err">${esc(e.message)}</div>`;
    }
  };
  S.timer = setInterval(tick, 1000);
  tick();
}

function renderJob(j) {
  const pct = j.total ? Math.round((j.done / j.total) * 100) : 0;
  const failed = j.results.reduce((a, r) => a + r.failed, 0);
  let head = "";
  if (j.status === "running") {
    head = `<p>Importing ${esc(j.current)}… ${j.done} of ${j.total} rows</p><div class="bar"><i style="width:${pct}%"></i></div>`;
  } else if (j.status === "failed") {
    head = `<div class="msg err">${esc(j.message)}</div>`;
  } else {
    head = failed
      ? `<div class="msg warn">Import finished with ${failed} row${
          failed === 1 ? "" : "s"
        } rejected. The rest were imported.</div>`
      : `<div class="msg ok">Import finished. All rows were imported.</div>`;
  }
  const results = j.results.length
    ? `<h3>Results</h3><div class="scroll"><table>
      <tr><th>File</th><th>Created</th><th>Updated</th><th>Rejected</th></tr>
      ${j.results
        .map(
          (r) =>
            `<tr><td class="colname">${esc(r.file)}</td><td class="num">${r.created}</td><td class="num">${
              r.updated
            }</td><td class="num ${r.failed ? "bad" : ""}">${r.failed}</td></tr>`
        )
        .join("")}
    </table></div>`
    : "";
  const errors = j.error_count
    ? `<h3>Rejected rows</h3>
    <p class="hint">Row numbers match your spreadsheet (the header is row 1). <a href="/api/jobs/${esc(
      S.jobId
    )}/errors.csv">Download all ${j.error_count} as CSV</a>, fix them and import again.</p>
    <div class="scroll"><table><tr><th>File</th><th>Row</th><th>Field</th><th>Reason</th></tr>
    ${j.errors
      .map(
        (e) =>
          `<tr><td>${esc(e.file)}</td><td class="num">${e.row}</td><td>${esc(
            e.field
          )}</td><td>${esc(e.message)}</td></tr>`
      )
      .join("")}
    </table></div>${
      j.error_count > j.errors.length
        ? `<p class="hint">Showing the first ${j.errors.length}.</p>`
        : ""
    }`
    : "";
  $("#progress").innerHTML = head + results + errors;
  if (j.status !== "running") {
    const run = $("#run");
    if (run) {
      run.textContent = "Import again";
      run.disabled = false;
    }
  }
}

/* ---------- boot ---------- */
(async function init() {
  const resetBtn = $("#reset");
  if (resetBtn) {
    resetBtn.onclick = () => {
      clearInterval(S.timer);
      location.reload();
    };
  }
  render();
  try {
    S.models = await api("/api/models");
  } catch (e) {
    /* shown later */
  }
})();
