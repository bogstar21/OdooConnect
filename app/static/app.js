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
    S.conn = { url: $("#url").value.trim(), db: $("#db").value.trim(), api_key: $("#key").value.trim() };
    S.connected = false;
    $("#next").disabled = true;
    msg("", "");
  };
  ["#url", "#db", "#key"].forEach((s) => $(s).addEventListener("input", sync));

  $("#test").onclick = async () => {
    S.conn = { url: $("#url").value.trim(), db: $("#db").value.trim(), api_key: $("#key").value.trim() };
    if (!S.conn.url || !S.conn.db || !S.conn.api_key) return msg("err", "Fill in the URL, database and API key.");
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
