const $ = (selector) => document.querySelector(selector);
const escapeHTML = (value) =>
  String(value).replace(/[&<>"']/g, (c) => "&#" + c.charCodeAt(0) + ";");
const statusOf = (n) =>
  !n.online
    ? "Offline"
    : Object.values(n.services).includes(false)
      ? "Degraded"
      : "Healthy";
const uptime = (s) =>
  s < 3600
    ? Math.floor(s / 60) + "m"
    : Math.floor(s / 86400) + "d " + (Math.floor(s / 3600) % 24) + "h";
const badge = (n) =>
  '<span class="badge ' + statusOf(n) + '">' + statusOf(n) + "</span>";
const metric = (title, value, caption) =>
  '<article><div class="label">' +
  title +
  "</div><strong>" +
  value +
  "</strong><small>" +
  caption +
  "</small></article>";
let nodes = [],
  loading = false,
  busy = false,
  selected;
function render() {
  const active = nodes.filter((n) => n.online);
  const sum = (fn) => active.reduce((a, n) => a + fn(n), 0);
  const healthy = sum((n) => Number(statusOf(n) === "Healthy"));
  $("#metrics").innerHTML =
    metric(
      "Online servers",
      active.length + "<span> / " + nodes.length + "</span>",
      healthy + " healthy",
    ) +
    metric(
      "Needs attention",
      nodes.length - healthy,
      active.length -
        healthy +
        " degraded · " +
        (nodes.length - active.length) +
        " offline",
    ) +
    metric(
      "Memory used",
      active.length
        ? Math.round((sum((n) => n.used) * 100) / sum((n) => n.total)) + "%"
        : "—",
      sum((n) => n.used) + " MiB across online hosts",
    ) +
    metric(
      "Proxy credentials",
      sum((n) => n.users.length),
      "On reachable servers",
    );
  const shown = nodes
    .filter(
      (n) =>
        $("#filter").value === statusOf(n) ||
        $("#filter").value === "All statuses",
    )
    .filter((n) =>
      [n.name, n.ip, n.region]
        .join(" ")
        .toLowerCase()
        .includes($("#search").value.trim().toLowerCase()),
    );
  $("#count").textContent = shown.length;
  $("#empty").hidden = shown.length > 0;
  $("tbody").innerHTML = shown
    .map(
      (n) =>
        '<tr><td><div class="node">' +
        escapeHTML(n.name) +
        "</div><small>" +
        escapeHTML(n.region) +
        " · " +
        escapeHTML(n.ip) +
        "</small></td><td>" +
        badge(n) +
        "</td>" +
        (n.online
          ? '<td><meter low="0" high="0.8" optimum="0.3" value="' +
            Number(n.used / n.total) +
            '"></meter><small>' +
            Number(n.used) +
            " / " +
            Number(n.total) +
            " MiB</small></td><td>" +
            Number(n.disk) +
            "%</td><td>" +
            uptime(n.uptime) +
            "</td><td>" +
            n.users.length +
            "</td>"
          : "<td>—</td>".repeat(4)) +
        '<td><button data-node="' +
        escapeHTML(n.name) +
        '">' +
        (n.online ? "Manage" : "Details") +
        " ›</button></td></tr>",
    )
    .join("");
}
async function load() {
  if (loading) return;
  loading = $("#refresh").disabled = true;
  try {
    const r = await fetch("/api/nodes");
    if (!r.ok) throw Error();
    const result = await r.json();
    nodes = result.nodes;
    $("#mode").textContent = result.demo
      ? "Demo · Sample fleet"
      : "Tailnet · Live";
    $("#stamp").textContent = "Updated " + new Date().toLocaleTimeString();
    render();
  } catch {
    $("#stamp").textContent = "Refresh failed. Data may be stale.";
  } finally {
    loading = $("#refresh").disabled = false;
  }
}
function details() {
  const n = nodes.find((x) => x.name === selected);
  $("#name").textContent = n.name;
  const row = (a, b) =>
    '<div class="line"><span>' +
    escapeHTML(a) +
    "</span><b>" +
    escapeHTML(b) +
    "</b></div>";
  $("#details").innerHTML =
    row(n.region, n.ip) +
    (!n.online
      ? "<p>SSH unavailable. Check the node, host key and tailnet access.</p>"
      : row("Load · 1 min", n.load) +
        row("WARP", n.warp) +
        row("Protocols", n.protocols.join(", ") || "None") +
        Object.entries(n.services)
          .map(([service, up]) => row(service, up ? "Running" : "Inactive"))
          .join("") +
        (!n.protocols.length
          ? ""
          : '<div class="line"><b>Proxy configuration</b><button data-action="refresh">Reload</button></div>' +
            '<div class="line"><b>Credentials (' +
            n.users.length +
            ')</b><button class="primary" data-action="add">+ Add user</button></div>' +
            n.users
              .map(
                (u) =>
                  '<div class="line">' +
                  escapeHTML(u) +
                  (n.users.length > 1
                    ? '<button class="danger" data-action="revoke" data-user="' +
                      escapeHTML(u) +
                      '">Revoke</button>'
                    : "Last user") +
                  "</div>",
              )
              .join("")));
}
$("tbody").onclick = (e) => {
  if (!e.target.dataset.node || busy || loading) return;
  selected = e.target.dataset.node;
  details();
  $("#message").textContent =
    "Retrieve QR codes on the server with vps-kit qr.";
  $("dialog").showModal();
};
$("#details").onclick = async (e) => {
  const { action, user } = e.target.dataset;
  if (
    !action ||
    busy ||
    !confirm(
      {
        add: "Add a user",
        refresh: "Reload configuration",
        revoke: "Revoke " + user,
      }[action] +
        " on " +
        selected +
        "? This restarts the proxy and disconnects clients.",
    )
  )
    return;
  busy = true;
  $("#message").textContent = "Applying change…";
  try {
    const r = await fetch("/api/manage", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: selected, action, user }),
    });
    if (!r.ok) throw Error();
    $("#message").textContent = "Change applied.";
  } catch {
    $("#message").textContent =
      "Could not confirm change. Check the server before retrying.";
  }
  await load();
  details();
  busy = false;
};
$("#close").onclick = () => $("dialog").close();
$("#refresh").onclick = load;
$("#search").oninput = $("#filter").onchange = render;
setInterval(() => {
  if (!$("dialog").open && !busy) load();
}, 60000);
load();
