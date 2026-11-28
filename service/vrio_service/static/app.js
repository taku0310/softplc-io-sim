"use strict";
const POLL_MS = 200;
const LABELS = { none: "未接続", run: "Run", idle: "Idle", timeout: "タイムアウト" };
const $ = (id) => document.getElementById(id);

function addrText(b) { return `${b.address} (${b.byte}.${b.bit})`; }
function nameText(b) { return b.name ? `${b.name}${b.desc ? " " + b.desc : ""}` : "-"; }

function buildRows(tbody, bits, isInput) {
  tbody.textContent = "";
  for (const b of bits) {
    const tr = document.createElement("tr");
    tr.dataset.addr = b.address;
    const cells = ["addr", "name", "val"].concat(isInput ? ["ovr"] : []);
    for (const c of cells) {
      const td = document.createElement("td");
      td.className = c;
      tr.appendChild(td);
    }
    const val = tr.querySelector(".val");
    if (isInput) {
      const btn = document.createElement("button");
      btn.className = "lamp";
      btn.addEventListener("click", () => toggleInput(b.address));
      val.appendChild(btn);
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.addEventListener("change", () => setOverride(b.address, cb.checked));
      tr.querySelector(".ovr").appendChild(cb);
    } else {
      const sp = document.createElement("span");
      sp.className = "lamp";
      val.appendChild(sp);
    }
    tbody.appendChild(tr);
  }
}

let last = null;
async function post(url, body) {
  try {
    await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  } catch (e) { /* the next poll shows the banner */ }
  tick();
}
function toggleInput(addr) {
  const b = last.inputs[addr];
  if (b.fixed) return;
  if (b.override) post(`/api/inputs/${addr}/override`, { enabled: true, value: !b.value });
  else post(`/api/inputs/${addr}`, { value: !b.value });
}
function setOverride(addr, enabled) {
  const b = last.inputs[addr];
  post(`/api/inputs/${addr}/override`, { enabled, value: b.value });
}

function paint(tbody, bits, isInput) {
  if (tbody.children.length !== bits.length) buildRows(tbody, bits, isInput);
  bits.forEach((b, i) => {
    const tr = tbody.children[i];
    tr.className = (b.name ? "" : "undef") + (b.fixed ? " fixed" : "");
    tr.querySelector(".addr").textContent = addrText(b);
    tr.querySelector(".name").textContent = nameText(b);
    const lamp = tr.querySelector(".lamp");
    lamp.textContent = b.value ? "ON" : "OFF";
    lamp.classList.toggle("on", b.value);
    if (isInput) {
      lamp.disabled = b.fixed;
      const cb = tr.querySelector("input");
      cb.disabled = b.fixed;
      cb.checked = b.override;
    }
  });
}

function badge(el, text, cls) { el.textContent = text; el.className = "badge " + cls; }

function render(d) {
  last = d;
  const s = d.status;
  badge($("conn"), LABELS[s.conn_state_label] || s.conn_state_label, s.conn_state_label);
  $("io-conn").textContent = s.io_conn_count;
  $("fwd").textContent = s.forward_open_count;
  $("timeouts").textContent = s.timeout_count;
  $("rx-age").textContent = s.rx_age_ms === null ? "-" : `${s.rx_age_ms} ms前`;
  badge($("alive"), s.adapter_alive ? "稼働中" : "応答なし", s.adapter_alive ? "ok" : "ng");
  paint($("inputs"), d.inputs, true);
  paint($("outputs"), d.outputs, false);
}

let busy = false;
async function tick() {
  if (busy) return;
  busy = true;
  try {
    const r = await fetch("/api/state", { cache: "no-store" });
    if (!r.ok) throw new Error(r.status);
    render(await r.json());
    $("banner").hidden = true;
  } catch (e) {
    $("banner").hidden = false;
  } finally {
    busy = false;
  }
}
tick();
setInterval(tick, POLL_MS);
