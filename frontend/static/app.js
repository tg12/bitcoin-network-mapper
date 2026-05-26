/* ── DOM refs ───────────────────────────────────────────────── */
const summaryGrid    = document.getElementById("summary-grid");
const snapshotList   = document.getElementById("snapshot-list");
const cycleCountLabel= document.getElementById("cycle-count-label");
const nodeTableBody  = document.getElementById("node-table-body");
const nodeCountLabel = document.getElementById("node-count-label");
const nodeStatusPanel = document.getElementById("node-status-panel");
const bwCanvas       = document.getElementById("bw-canvas");
const predCanvas     = document.getElementById("pred-canvas");
const bwTrendBadge   = document.getElementById("bw-trend-badge");
const signalBadge    = document.getElementById("signal-badge");
const predMeta       = document.getElementById("pred-meta");
const conditionBar   = document.getElementById("condition-bar");
const collectButton  = document.getElementById("collect-button");
const staleBanner    = document.getElementById("stale-banner");
const readinessBanner = document.getElementById("readiness-banner");
const sbNetwork      = document.getElementById("sb-network");
const sbSignal       = document.getElementById("sb-signal");
const sbCountries    = document.getElementById("sb-countries");
const sbTrading      = document.getElementById("sb-trading");
const tradeModeBadge = document.getElementById("trade-mode-badge");
const portfolioStrip = document.getElementById("portfolio-strip");
const openPositionWrap = document.getElementById("open-position-wrap");
const tradeTableBody = document.getElementById("trade-table-body");

/* ── Formatters ─────────────────────────────────────────────── */

function fmtBytes(v) {
  if (v == null) return "-";
  if (v >= 1e9) return `${(v / 1e9).toFixed(2)} GB`;
  if (v >= 1e6) return `${(v / 1e6).toFixed(2)} MB`;
  if (v >= 1e3) return `${(v / 1e3).toFixed(1)} KB`;
  return `${v.toFixed(0)} B`;
}

function fmtNum(v) {
  return v == null ? "-" : new Intl.NumberFormat().format(v);
}

function fmtLatency(v) {
  return v == null ? "-" : `${v.toFixed(1)} ms`;
}

function fmtPrice(v) {
  if (v == null) return "-";
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 }).format(v);
}

function fmtTimeShort(v) {
  if (!v) return "-";
  const d = new Date(v);
  return `${String(d.getHours()).padStart(2,"0")}:${String(d.getMinutes()).padStart(2,"0")}:${String(d.getSeconds()).padStart(2,"0")}`;
}

function fmtAgo(isoStr) {
  if (!isoStr) return "-";
  const sec = Math.round((Date.now() - new Date(isoStr).getTime()) / 1000);
  if (sec < 60) return `${sec}s ago`;
  if (sec < 3600) return `${Math.round(sec / 60)}m ago`;
  return `${Math.round(sec / 3600)}h ago`;
}

function fmtPctPlain(v, digits = 1) {
  if (v == null) return "-";
  return `${(v * 100).toFixed(digits)}%`;
}

/* ── Stale banner ───────────────────────────────────────────── */

function fmtAgeShort(sec) {
  if (sec == null) return "unknown";
  if (sec < 60) return `${Math.round(sec)}s`;
  if (sec < 3600) return `${Math.round(sec / 60)}m`;
  if (sec < 86400) return `${(sec / 3600).toFixed(1)}h`;
  return `${(sec / 86400).toFixed(1)}d`;
}

const CHECK_LABELS = {
  snapshot: "collector",
  rpc:      "bitcoind RPC",
  block:    "chain tip",
};

function renderStaleBanner(health) {
  if (!staleBanner) return;
  if (!health || health.ok) {
    staleBanner.hidden = true;
    staleBanner.innerHTML = "";
    return;
  }
  const failed = (health.checks || []).filter(c => !c.ok);
  const parts = failed.map(c => {
    const label = CHECK_LABELS[c.name] || c.name;
    if (c.age_seconds == null || c.threshold_seconds == null) {
      return `<span><strong>${label}</strong> ${c.detail || "unavailable"}</span>`;
    }
    const age   = fmtAgeShort(c.age_seconds);
    const thr   = fmtAgeShort(c.threshold_seconds);
    return `<span><strong>${label}</strong> stale for ${age} (limit ${thr})</span>`;
  });
  const mapperUnreachable = failed.some(c => c.name === "service_unreachable");
  const headline = mapperUnreachable
    ? "MAPPER UNREACHABLE"
    : health.startup_grace
    ? "STARTUP &middot; awaiting first healthy cycle"
    : "STACK UNHEALTHY";
  staleBanner.innerHTML =
    `<span class="stale-banner-title">${headline}</span>` +
    `<span class="stale-banner-detail">${parts.join('<span class="stale-banner-sep">&middot;</span>')}</span>`;
  staleBanner.hidden = false;
}

function renderReadinessBanner(health) {
  if (!readinessBanner) return;
  const advisories = health && Array.isArray(health.advisories) ? health.advisories : [];
  if (advisories.length === 0) {
    readinessBanner.hidden = true;
    readinessBanner.innerHTML = "";
    return;
  }
  const primary = advisories[0];
  readinessBanner.innerHTML =
    `<span class="readiness-banner-title">${primary.title || "Readiness Advisory"}</span>` +
    `<span class="readiness-banner-detail">${primary.detail || ""}</span>`;
  readinessBanner.hidden = false;
}

async function refreshHealth() {
  try {
    // /api/health returns 503 when stale, but the body is still valid JSON
    // and we want to render the banner regardless of status code.
    const res = await fetch("/api/health", { cache: "no-store" });
    const data = await res.json();
    renderStaleBanner(data);
    renderReadinessBanner(data);
  } catch (err) {
    // If the fetch itself fails (network error, server down), show a
    // synthetic "mapper unreachable" banner — better than silent failure.
    renderStaleBanner({
      ok: false,
      startup_grace: false,
      checks: [{
        name: "service_unreachable",
        ok: false,
        age_seconds: null,
        threshold_seconds: null,
        detail: "health endpoint could not be reached",
      }],
    });
    renderReadinessBanner({ advisories: [] });
    console.error("Health fetch failed:", err);
  }
}

/* ── Topbar condition bar ───────────────────────────────────── */

function renderCondition(summary, status, pred) {
  const snap   = summary.latest_snapshot || {};
  const totals = summary.totals || {};
  const running = status && status.status === "running";

  const dotColor    = running ? "var(--accent)" : "var(--up)";
  const stateLabel  = running ? "COLLECTING" : "LIVE";
  const stateClass  = running ? "cond-collect" : "cond-live";

  /* Regime pill shown after the collection status */
  let regimePill = "";
  if (pred && pred.trained) {
    const z       = pred.zscore || 0;
    const persist = pred.persistence || 0;
    const gate    = 1.5;
    const short   = pred.signal_short || "NEUTRAL";
    if (Math.abs(z) >= gate && persist >= 2 && short !== "NEUTRAL") {
      const col = short === "BULLISH" ? "var(--up)" : "var(--down)";
      regimePill = `<span class="cond-sep">&middot;</span>` +
        `<span style="color:${col};font-weight:700;letter-spacing:0.06em">${short} signal active</span>` +
        `<span style="color:var(--muted-mid)"> Z=${z > 0 ? "+" : ""}${z.toFixed(2)} · ${persist} bars</span>`;
    } else if (Math.abs(z) >= gate && persist < 2) {
      regimePill = `<span class="cond-sep">&middot;</span>` +
        `<span style="color:var(--accent);font-weight:700">Anomaly · 1 bar</span>` +
        `<span style="color:var(--muted-mid)"> Z=${z > 0 ? "+" : ""}${z.toFixed(2)} — waiting for persistence</span>`;
    } else {
      regimePill = `<span class="cond-sep">&middot;</span>` +
        `<span style="color:var(--muted-mid)">Watching — Z=${z > 0 ? "+" : ""}${z.toFixed(2)}</span>`;
    }
  }

  conditionBar.innerHTML =
    `<span class="cond-dot" style="background:${dotColor}"></span>` +
    `<span class="${stateClass}">${stateLabel}</span>` +
    `<span class="cond-sep">&middot;</span>Last cycle <strong>${fmtAgo(snap.created_at)}</strong>` +
    `<span class="cond-sep">&middot;</span>${fmtNum(snap.node_count || 0)} examined` +
    regimePill +
    `<span class="cond-sep">&middot;</span>Snapshot <strong>#${snap.id || "-"}</strong>`;
}

/* ── Stats strip (4 cells) ──────────────────────────────────── */

function renderSummary(summary) {
  const snap   = summary.latest_snapshot || {};
  const totals = summary.totals || {};
  const items = [
    { val: fmtNum(totals.total_nodes || 0),    lbl: "Known Nodes",  meta: snap.source_node_host || "-" },
    { val: fmtNum(totals.reachable_nodes || 0), lbl: "Reachable",    meta: `of ${fmtNum(snap.node_count || 0)} examined` },
    { val: fmtLatency(snap.avg_latency_ms),     lbl: "Avg Latency",  meta: "latest cycle" },
    { val: fmtPrice(snap.price_usd),            lbl: "BTC / USD",    meta: fmtAgo(snap.created_at) },
  ];
  summaryGrid.innerHTML = items.map(it => `
    <div class="stat-item">
      <div class="stat-val">${it.val}</div>
      <div class="stat-lbl">${it.lbl}</div>
      <div class="stat-meta">${it.meta}</div>
    </div>
  `).join("");
}

/* ── Sidebar: network status ────────────────────────────────── */

function renderSidebarNetwork(summary, status, node) {
  const snap   = summary.latest_snapshot || {};
  const totals = summary.totals || {};
  const running = status && status.status === "running";
  const txReady = !!(node && node.capabilities && node.capabilities.price_proxy_ready);
  const txLabel = !node || !node.reachable
    ? "-"
    : txReady
    ? "READY"
    : node.initial_block_download
    ? "SYNCING"
    : "WAIT";

  const dotColor = running ? "var(--accent)" : "var(--up)";
  const stateLabel = running ? "COLLECTING" : "LIVE";

  sbNetwork.innerHTML = `
    <div class="sb-net-row">
      <span class="sb-status-dot" style="background:${dotColor}"></span>
      <span class="sb-net-label">${stateLabel}</span>
      <span class="sb-net-val">${fmtAgo(snap.created_at)}</span>
    </div>
    <div class="sb-net-row">
      <span class="sb-net-label">Known nodes</span>
      <span class="sb-net-val">${fmtNum(totals.total_nodes || 0)}</span>
    </div>
    <div class="sb-net-row">
      <span class="sb-net-label">Reachable</span>
      <span class="sb-net-val">${fmtNum(totals.reachable_nodes || 0)}</span>
    </div>
    <div class="sb-net-row">
      <span class="sb-net-label">Snapshot</span>
      <span class="sb-net-val">#${snap.id || "-"}</span>
    </div>
    <div class="sb-net-row">
      <span class="sb-net-label">BTC/USD</span>
      <span class="sb-net-val">${fmtPrice(snap.price_usd)}</span>
    </div>
    <div class="sb-net-row">
      <span class="sb-net-label">Tx signal</span>
      <span class="sb-net-val">${txLabel}</span>
    </div>
  `;
}

/* ── Sidebar: ML signal ─────────────────────────────────────── */

/* ── Z-score meter: visual gauge from -4 to +4 with gate markers ── */
function _zMeterHtml(z, gate) {
  const MIN = -4.0, MAX = 4.0;
  const clamp = v => Math.max(MIN, Math.min(MAX, v));
  const pct   = v => ((clamp(v) - MIN) / (MAX - MIN)) * 100;

  const gateL = pct(-gate), gateR = pct(gate), pos = pct(z);
  const absZ  = Math.abs(z);
  const dotColor = absZ < gate ? "var(--muted-mid)"
                 : absZ < 2.5 ? "var(--accent)"
                 : "var(--down)";

  return `
    <div class="z-meter">
      <div class="z-meter-track">
        <!-- normal zone (between gates) -->
        <div class="z-meter-normal" style="left:${gateL}%;width:${gateR - gateL}%"></div>
        <!-- gate lines -->
        <div class="z-meter-gate" style="left:${gateL}%"></div>
        <div class="z-meter-gate" style="left:${gateR}%"></div>
        <!-- current position -->
        <div class="z-meter-dot" style="left:${pos}%;background:${dotColor}"></div>
      </div>
      <div class="z-meter-labels">
        <span style="color:var(--muted)">−4</span>
        <span style="color:var(--muted)">gate ±${gate}</span>
        <span style="color:var(--muted)">+4</span>
      </div>
    </div>`;
}

function renderSidebarSignal(pred) {
  if (!pred || !pred.trained) {
    const have = pred ? pred.n_samples || 0 : 0;
    const need = (pred && pred.lookahead) ? 40 + pred.lookahead : 46;
    sbSignal.innerHTML = `
      <div class="sb-signal-block">
        <span class="sb-signal-badge sb-wait">ACCUMULATING</span>
        <div class="sb-signal-meta">${have} / ${need} cycles needed</div>
      </div>
    `;
    return;
  }

  const short   = pred.signal_short || "NEUTRAL";
  const sigCls  = { BULLISH: "sb-bullish", BEARISH: "sb-bearish", NEUTRAL: "sb-neutral" }[short] || "sb-neutral";
  const la      = pred.lookahead || 6;
  const z       = pred.zscore || 0;
  const persist = pred.persistence != null ? pred.persistence : 0;
  const gate    = 1.5;

  /* ── Regime state machine ─────────────────────────────────── */
  let regimeLabel, regimeColor, regimeDesc;
  if (Math.abs(z) < gate) {
    regimeLabel = "WATCHING";
    regimeColor = "var(--muted-mid)";
    regimeDesc  = `Z = ${z > 0 ? "+" : ""}${z.toFixed(2)} — normal regime, no signal`;
  } else if (persist < 2) {
    regimeLabel = "ANOMALY · 1 BAR";
    regimeColor = "var(--accent)";
    regimeDesc  = `Z = ${z > 0 ? "+" : ""}${z.toFixed(2)} — waiting for 2nd bar to confirm`;
  } else if (short === "NEUTRAL") {
    regimeLabel = "ANOMALY · NO EDGE";
    regimeColor = "var(--accent)";
    regimeDesc  = `Z = ${z > 0 ? "+" : ""}${z.toFixed(2)} · ${persist} bars — anomaly present, direction ambiguous`;
  } else {
    regimeLabel = `SIGNAL · ${short}`;
    regimeColor = short === "BULLISH" ? "var(--up)" : "var(--down)";
    regimeDesc  = `Z = ${z > 0 ? "+" : ""}${z.toFixed(2)} · ${persist} bars · P(up in ${la}) = ${(pred.proba_up * 100).toFixed(1)}%`;
  }

  const edge      = pred.wf_accuracy_mean != null && pred.baseline_accuracy != null
    ? ((pred.wf_accuracy_mean - pred.baseline_accuracy) * 100).toFixed(0) : "?";
  const edgeSign  = parseFloat(edge) >= 0 ? `+${edge}` : edge;
  const firedPrec = pred.wf_fired_prec != null ? (pred.wf_fired_prec * 100).toFixed(0) + "%" : "?";
  const firedRet  = pred.wf_fired_ret_pct != null
    ? (parseFloat(pred.wf_fired_ret_pct) >= 0 ? "+" : "") + parseFloat(pred.wf_fired_ret_pct).toFixed(3) + "%"
    : "?";

  sbSignal.innerHTML = `
    <div class="sb-signal-block">
      <div class="sb-regime-label" style="color:${regimeColor}">${regimeLabel}</div>
      <div class="sb-regime-desc">${regimeDesc}</div>
      ${_zMeterHtml(z, gate)}
      <div class="sb-signal-divider"></div>
      <span class="sb-signal-badge ${sigCls}">${short}</span>
      <div class="sb-signal-meta">
        <strong>P(up in ${la})</strong> ${pred.proba_up != null ? (pred.proba_up * 100).toFixed(1) : "?"}%<br>
        <strong>WF acc</strong> ${pred.wf_accuracy_mean != null ? (pred.wf_accuracy_mean * 100).toFixed(0) : "?"}% (${edgeSign}pp vs majority)<br>
        <strong>Fired prec / P&amp;L</strong> ${firedPrec} / ${firedRet}<br>
        <strong>n</strong> ${pred.n_samples} cycles · ${pred.n_train} usable
      </div>
    </div>
  `;
}

/* ── Sidebar: top countries ─────────────────────────────────── */

function flagUrl(iso, w = 20) {
  if (!iso) return null;
  return `https://flagcdn.com/w${w}/${iso.toLowerCase()}.png`;
}

function flagImg(iso, cls = "flag-sm") {
  const url = flagUrl(iso);
  if (!url) return '<span class="flag-placeholder"></span>';
  return `<img class="${cls}" src="${url}" alt="${iso}" loading="lazy" onerror="this.style.display='none'">`;
}

function renderSidebarCountries(summary) {
  const countries = summary.top_countries || [];
  if (!countries.length) {
    sbCountries.innerHTML = '<div class="sb-placeholder">No data</div>';
    return;
  }
  sbCountries.innerHTML = countries.map(c => `
    <div class="sb-country-row">
      ${flagImg(c.country_iso, "flag-sm")}
      <span class="sb-country-name">${c.country_name}</span>
      <span class="sb-country-count">${c.node_count}</span>
    </div>
  `).join("");
}

/* ── Recent cycles ──────────────────────────────────────────── */

function renderSnapshots(snapshots) {
  if (cycleCountLabel) cycleCountLabel.textContent = `last ${snapshots.length}`;
  snapshotList.innerHTML = snapshots.map(s => `
    <div class="cycle-row">
      <span class="cycle-id">#${s.id}</span>
      <span class="cycle-time">${fmtTimeShort(s.created_at)}</span>
      <span class="cycle-reach">${fmtNum(s.reachable_count)}/${fmtNum(s.node_count)}</span>
      <span class="cycle-price">${s.price_usd != null ? fmtPrice(s.price_usd) : "—"}</span>
      <span class="cycle-lat">${fmtLatency(s.avg_latency_ms)}</span>
    </div>
  `).join("");
}

/* ── Node table ─────────────────────────────────────────────── */

function renderNodes(nodes) {
  if (nodeCountLabel) nodeCountLabel.textContent = `${fmtNum(nodes.length)} records`;
  nodeTableBody.innerHTML = nodes.map(n => `
    <tr>
      <td>${n.address}:${n.port}</td>
      <td><span class="status-pill ${n.reachable ? "status-up" : "status-down"}">${n.reachable ? "UP" : "DOWN"}</span></td>
      <td>${fmtLatency(n.latency_ms)}</td>
      <td>${n.protocol_version || "-"}</td>
      <td>${n.user_agent || "-"}</td>
      <td class="td-country">${n.country_iso ? flagImg(n.country_iso, "flag-xs") : ""} ${n.country_name || "-"}</td>
      <td>${n.city_name || "-"}</td>
      <td>${n.asn ? `AS${n.asn} ${n.asn_org || ""}` : "-"}</td>
    </tr>
  `).join("");
}

/* ── Local node panel ───────────────────────────────────────── */

function renderNodePanel(node) {
  if (!nodeStatusPanel) return;
  const nodeLabel = node && node.managed ? "Embedded node" : "Bitcoin node RPC";
  if (!node || !node.configured) {
    nodeStatusPanel.innerHTML = '<div class="node-placeholder">Bitcoin node RPC not configured.</div>';
    return;
  }
  if (!node.reachable) {
    const host = node.node_host || "configured host";
    nodeStatusPanel.innerHTML =
      `<div class="node-placeholder">${nodeLabel} on ${host} is unreachable or still starting.</div>`;
    return;
  }

  const syncRatio = node.headers > 0 ? Math.min(1, (node.blocks || 0) / node.headers) : null;
  const syncLabel = node.initial_block_download ? "SYNCING" : "READY";
  const syncClass = node.initial_block_download ? "node-syncing" : "node-ready";
  const syncWidth = syncRatio == null ? 0 : Math.max(2, Math.round(syncRatio * 100));
  const sizeOnDisk = fmtBytes(node.size_on_disk_bytes);
  const trafficIn = fmtBytes(node.traffic_in_bytes);
  const trafficOut = fmtBytes(node.traffic_out_bytes);
  const uptimeHours = node.uptime_seconds == null ? "-" : `${(node.uptime_seconds / 3600).toFixed(1)}h`;
  const pruneLabel = node.pruned ? `${fmtNum(node.prune_target_mib)} MiB target` : "full history";
  const caps = node.capabilities || {};
  const readinessNotice = !caps.price_proxy_ready
    ? `
      <div class="node-readiness">
        <div class="node-readiness-title">Transaction Signal Not Ready</div>
        <div class="node-readiness-detail">${
          caps.notes && caps.notes.length
            ? caps.notes[0]
            : "This node is not yet suitable for transaction-derived price discovery."
        }</div>
        <div class="node-readiness-meta">
          <span>Mempool signal ${caps.transaction_observation_ready ? "ready" : "disabled"}</span>
          <span>Historical tx lookup ${caps.historical_tx_lookup_ready ? "ready" : "not ready"}</span>
        </div>
      </div>`
    : "";

  const stat = (label, value, meta = "") => `
    <div class="node-stat">
      <div class="node-stat-label">${label}</div>
      <div class="node-stat-value">${value}</div>
      <div class="node-stat-meta">${meta}</div>
    </div>`;

  nodeStatusPanel.innerHTML = `
    ${readinessNotice}
    <div class="node-hero">
      <div>
        <div class="node-badge ${syncClass}">${syncLabel}</div>
        <div class="node-title">${node.subversion || "Bitcoin Core"}</div>
        <div class="node-subtitle">${node.chain || "main"} chain · ${pruneLabel} · host ${node.node_host || "-"}</div>
      </div>
      <div class="node-hero-metric">
        <span>${fmtPctPlain(node.verification_progress, 2)} verified</span>
        <span>${fmtNum(node.connections || 0)} peers</span>
      </div>
    </div>
    <div class="node-progress">
      <div class="node-progress-bar">
        <div class="node-progress-fill" style="width:${syncWidth}%"></div>
      </div>
      <div class="node-progress-meta">
        <span>Blocks ${fmtNum(node.blocks || 0)}</span>
        <span>Headers ${fmtNum(node.headers || 0)}</span>
      </div>
    </div>
    <div class="node-stats">
      ${stat("Disk", sizeOnDisk, "chainstate + pruned blocks")}
      ${stat("Traffic In", trafficIn, "lifetime recv")}
      ${stat("Traffic Out", trafficOut, "lifetime sent")}
      ${stat("Uptime", uptimeHours, "since last restart")}
      ${stat("Protocol", fmtNum(node.protocol_version || 0), node.local_services || "services unknown")}
      ${stat("Reachable Peers", fmtNum(node.reachable_peers || 0), "from getpeerinfo")}
    </div>`;
}

/* ── Bandwidth canvas ───────────────────────────────────────── */

function renderBandwidth(data) {
  const history   = data.history || [];
  const direction = data.trend_direction || "flat";
  const pct       = data.trend_pct || 0;

  const trendColor = { up: "#3fb578", down: "#d94f4f", flat: "#527a96" };
  const trendArrow = { up: "↑", down: "↓", flat: "→" };
  const classMap   = { up: "trend-up", down: "trend-down", flat: "trend-flat" };
  const fillRgba   = { up: "rgba(63,181,120,0.09)", down: "rgba(217,79,79,0.09)", flat: "rgba(82,122,150,0.07)" };

  bwTrendBadge.className = `trend-badge ${classMap[direction]}`;
  bwTrendBadge.textContent = `${trendArrow[direction]} ${Math.abs(pct).toFixed(1)}%`;

  const ctx = bwCanvas.getContext("2d");
  const W = bwCanvas.width, H = bwCanvas.height;
  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = "#050d15";
  ctx.fillRect(0, 0, W, H);

  if (history.length < 2) {
    ctx.fillStyle = "rgba(82,122,150,0.5)";
    ctx.font = "13px -apple-system,sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("Bandwidth data accumulates after RPC cycles", W / 2, H / 2);
    ctx.textAlign = "left";
    return;
  }

  const PAD_L = 64, PAD_R = 18, PAD_T = 16, PAD_B = 28;
  const cW = W - PAD_L - PAD_R, cH = H - PAD_T - PAD_B;

  const allV = history.flatMap(r => [r.total_bandwidth, r.ma5, r.ma10]).filter(v => v > 0);
  const maxV = allV.length ? Math.max(...allV) * 1.08 : 1;

  function xOf(i) { return PAD_L + (i / (history.length - 1)) * cW; }
  function yOf(v) { return PAD_T + cH - (v / maxV) * cH; }

  ctx.strokeStyle = "rgba(255,255,255,0.04)";
  ctx.lineWidth = 1;
  for (let g = 0; g <= 4; g++) {
    const y = yOf((maxV / 4) * g);
    ctx.beginPath(); ctx.moveTo(PAD_L, y); ctx.lineTo(PAD_L + cW, y); ctx.stroke();
    ctx.fillStyle = "rgba(82,122,150,0.6)";
    ctx.font = "9.5px monospace";
    ctx.textAlign = "right";
    ctx.fillText(fmtBytes((maxV / 4) * g), PAD_L - 5, y + 3.5);
  }
  ctx.textAlign = "left";

  const step = Math.max(1, Math.floor(history.length / 7));
  ctx.fillStyle = "rgba(82,122,150,0.6)";
  ctx.font = "9.5px monospace";
  ctx.textAlign = "center";
  for (let i = 0; i < history.length; i += step) {
    const ts = new Date(history[i].created_at);
    const label = `${String(ts.getHours()).padStart(2,"0")}:${String(ts.getMinutes()).padStart(2,"0")}`;
    ctx.fillText(label, xOf(i), H - 8);
  }
  ctx.textAlign = "left";

  function drawLine(key, color, lw, alpha, dash) {
    const pts = history.map((r, i) => [xOf(i), yOf(r[key] || 0)]);
    ctx.beginPath();
    ctx.strokeStyle = color; ctx.lineWidth = lw; ctx.globalAlpha = alpha;
    if (dash) ctx.setLineDash(dash);
    pts.forEach(([x, y], i) => i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y));
    ctx.stroke();
    ctx.setLineDash([]); ctx.globalAlpha = 1;
  }

  ctx.fillStyle = fillRgba[direction];
  ctx.beginPath();
  history.forEach((r, i) => {
    const x = xOf(i), y = yOf(r.total_bandwidth || 0);
    i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
  });
  ctx.lineTo(xOf(history.length - 1), PAD_T + cH);
  ctx.lineTo(xOf(0), PAD_T + cH);
  ctx.closePath(); ctx.fill();

  drawLine("ma10", "#38bdf8", 1.5, 0.55, [5, 4]);
  drawLine("ma5",  "#38bdf8", 1.5, 0.9, []);
  drawLine("total_bandwidth", trendColor[direction], 2, 1.0, []);

  const last = history[history.length - 1];
  const lx = xOf(history.length - 1), ly = yOf(last.total_bandwidth || 0);
  ctx.fillStyle = trendColor[direction];
  ctx.beginPath(); ctx.arc(lx, ly, 3.5, 0, Math.PI * 2); ctx.fill();

  const trendLabel = `${trendArrow[direction]} ${Math.abs(pct).toFixed(1)}%`;
  ctx.font = "bold 26px -apple-system,sans-serif";
  ctx.fillStyle = trendColor[direction];
  ctx.globalAlpha = 0.14;
  ctx.textAlign = "right";
  ctx.fillText(trendLabel, PAD_L + cW - 8, PAD_T + cH - 10);
  ctx.globalAlpha = 1;
  ctx.font = "bold 12px -apple-system,sans-serif";
  ctx.fillText(trendLabel, PAD_L + cW - 8, PAD_T + 16);
  ctx.textAlign = "left";
}

/* ── Prediction canvas ──────────────────────────────────────── */

function renderPrediction(pred) {
  const trained = pred.trained;
  const proba   = pred.proba_up || 0.5;
  const short   = pred.signal_short || "WAIT";

  const classMap = { BULLISH:"signal-bullish", BEARISH:"signal-bearish", NEUTRAL:"signal-neutral", WAIT:"signal-wait" };
  signalBadge.className = `signal-badge ${classMap[short] || "signal-wait"}`;
  signalBadge.textContent = trained ? `${short} ${(proba * 100).toFixed(0)}%` : "ACCUMULATING";

  if (trained) {
    const la = pred.lookahead || 6;
    const basePct = pred.baseline_accuracy != null ? (pred.baseline_accuracy * 100).toFixed(0) : "?";
    const wfPct   = pred.wf_accuracy_mean != null ? (pred.wf_accuracy_mean * 100).toFixed(0) : "?";
    const edge    = pred.wf_accuracy_mean != null && pred.baseline_accuracy != null
      ? ((pred.wf_accuracy_mean - pred.baseline_accuracy) * 100).toFixed(0) : "?";
    const edgeFmt = parseFloat(edge) >= 0 ? `+${edge}pp` : `${edge}pp`;
    predMeta.textContent =
      `P(up in ${la} cycles) = ${(proba * 100).toFixed(1)}%  ·  ` +
      `WF acc ${wfPct}% vs baseline ${basePct}% (${edgeFmt})  ·  ` +
      `Z = ${pred.zscore > 0 ? "+" : ""}${pred.zscore}  ·  n = ${pred.n_samples}`;
  } else {
    predMeta.textContent = pred.message || "Waiting for price data…";
  }

  const rolling = pred.rolling || [];
  const ctx = predCanvas.getContext("2d");
  const W = predCanvas.width, H = predCanvas.height;
  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = "#040910";
  ctx.fillRect(0, 0, W, H);

  const PAD_L = 60, PAD_R = 18, PAD_T = 7, PAD_B = 14;
  const cW = W - PAD_L - PAD_R, cH = H - PAD_T - PAD_B;
  const midY = PAD_T + cH / 2;

  if (!trained || rolling.length < 2) {
    ctx.fillStyle = "rgba(82,122,150,0.4)";
    ctx.font = "10px monospace";
    ctx.textAlign = "center";
    ctx.fillText(pred.message || "Accumulating price data…", W / 2, H / 2 + 4);
    ctx.textAlign = "left";
    return;
  }

  ctx.strokeStyle = "rgba(255,255,255,0.07)";
  ctx.lineWidth = 1; ctx.setLineDash([4,4]);
  ctx.beginPath(); ctx.moveTo(PAD_L, midY); ctx.lineTo(PAD_L + cW, midY); ctx.stroke();
  ctx.setLineDash([]);

  ctx.fillStyle = "rgba(82,122,150,0.5)";
  ctx.font = "9px monospace"; ctx.textAlign = "right";
  ctx.fillText("100%", PAD_L - 4, PAD_T + 8);
  ctx.fillText("50%",  PAD_L - 4, midY + 4);
  ctx.fillText("0%",   PAD_L - 4, PAD_T + cH + 4);
  ctx.textAlign = "left";

  function xOf(i) { return PAD_L + (i / (rolling.length - 1)) * cW; }
  function yOf(p) { return PAD_T + cH - p * cH; }

  for (let i = 0; i < rolling.length - 1; i++) {
    const x0 = xOf(i), x1 = xOf(i+1);
    const p0 = rolling[i].proba_up, p1 = rolling[i+1].proba_up;
    const aboveMid = (p0 + p1) / 2 > 0.5;
    ctx.fillStyle = aboveMid ? "rgba(63,181,120,0.32)" : "rgba(217,79,79,0.32)";
    ctx.beginPath();
    ctx.moveTo(x0, yOf(p0)); ctx.lineTo(x1, yOf(p1));
    ctx.lineTo(x1, midY);    ctx.lineTo(x0, midY);
    ctx.closePath(); ctx.fill();
  }

  ctx.beginPath(); ctx.lineWidth = 1.5;
  rolling.forEach((r, i) => {
    const x = xOf(i), y = yOf(r.proba_up);
    i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
  });
  ctx.strokeStyle = "rgba(255,255,255,0.55)"; ctx.stroke();

  const lastP = rolling[rolling.length - 1].proba_up;
  ctx.fillStyle = lastP > 0.5 ? "#3fb578" : "#d94f4f";
  ctx.beginPath(); ctx.arc(xOf(rolling.length - 1), yOf(lastP), 3, 0, Math.PI * 2); ctx.fill();

  if (Math.abs(pred.zscore) > 2.0) {
    ctx.fillStyle = "rgba(244,163,0,0.9)";
    ctx.font = "bold 9.5px monospace"; ctx.textAlign = "right";
    ctx.fillText(`ANOMALY Z=${pred.zscore > 0 ? "+" : ""}${pred.zscore}`, PAD_L + cW - 4, PAD_T + 10);
    ctx.textAlign = "left";
  }
}

/* ── Event study ─────────────────────────────────────────────── */

const esBody = document.getElementById("event-study-body");
let _predData = null;
let _activeHorizon = 1;
let _activePersist = 1;

function renderEventStudy(pred, horizon, persist) {
  if (!esBody) return;
  const rows = (pred.event_study || []).filter(r => r.horizon === horizon && r.persist === persist);

  if (!rows.length) {
    const hint = persist > 1
      ? `No observations with ${persist}+ consecutive anomaly bars yet.`
      : "Event study populates once enough priced snapshots are collected.";
    esBody.innerHTML = `<div style="padding:16px 14px;font-size:11px;color:var(--muted)">${hint}</div>`;
    renderBenchmarks(pred);
    return;
  }

  const BUCKETS       = ["Z < -1", "-1 to +1", "+1 to +2", "+2 to +3", "Z > +3"];
  const BUCKET_COLORS = ["#d94f4f", "#e87c3e", "#527a96", "#3fb578", "#4caf82"];

  const cells = BUCKETS.map((b, bi) => {
    const r = rows.find(x => x.bucket === b);
    if (!r || r.count === 0) {
      return `<div class="es-cell">
        <div class="es-bucket">${b}</div>
        <div class="es-no-data">No observations</div>
      </div>`;
    }

    const meanPct  = r.mean_return_pct;
    const hitRate  = r.hit_rate;
    const hitPct   = Math.round(hitRate * 100);
    const meanCls  = meanPct > 0.01 ? "es-positive" : meanPct < -0.01 ? "es-negative" : "es-neutral";
    const hitCls   = hitPct > 55 ? "es-positive" : hitPct < 45 ? "es-negative" : "es-neutral";
    const fillColor = hitPct >= 50 ? "var(--up)" : "var(--down)";

    return `<div class="es-cell">
      <div class="es-bucket" style="color:${BUCKET_COLORS[bi]}">${b}</div>
      <div class="es-count">${r.count} obs</div>
      <div class="es-stat">
        <span class="es-stat-lbl">Hit rate</span>
        <span class="es-stat-val ${hitCls}">${hitPct}%</span>
      </div>
      <div class="es-stat">
        <span class="es-stat-lbl">Mean return</span>
        <span class="es-stat-val ${meanCls}">${meanPct > 0 ? "+" : ""}${meanPct.toFixed(3)}%</span>
      </div>
      <div class="es-stat">
        <span class="es-stat-lbl">Median</span>
        <span class="es-stat-val">${r.median_return_pct > 0 ? "+" : ""}${r.median_return_pct.toFixed(3)}%</span>
      </div>
      <div class="es-stat">
        <span class="es-stat-lbl">Vol</span>
        <span class="es-stat-val es-neutral">±${r.vol_pct.toFixed(3)}%</span>
      </div>
      <div class="es-hit-bar">
        <div class="es-hit-fill" style="width:${hitPct}%;background:${fillColor}"></div>
      </div>
    </div>`;
  });

  esBody.innerHTML = `<div class="event-study-grid">${cells.join("")}</div>`;
  renderBenchmarks(pred);
}

function renderBenchmarks(pred) {
  if (!pred || !pred.trained) return;

  function fmt(v, decimals = 1, suffix = "%") {
    return v != null ? `${parseFloat(v).toFixed(decimals)}${suffix}` : "?";
  }
  function fmtRet(v) {
    if (v == null) return "?";
    const pct = parseFloat(v);
    const sign = pct >= 0 ? "+" : "";
    return `<strong class="bench-val ${pct > 0 ? "bench-edge-pos" : pct < 0 ? "bench-edge-neg" : ""}">${sign}${pct.toFixed(3)}%</strong>`;
  }

  const wfAcc = fmt(pred.wf_accuracy_mean != null ? pred.wf_accuracy_mean * 100 : null);
  const wfStd = fmt(pred.wf_accuracy_std  != null ? pred.wf_accuracy_std  * 100 : null);
  const brier = fmt(pred.wf_brier_mean, 3, "");
  const maj   = fmt(pred.baseline_accuracy  != null ? pred.baseline_accuracy  * 100 : null);
  const mom   = fmt(pred.momentum_accuracy  != null ? pred.momentum_accuracy  * 100 : null);
  const edge  = pred.wf_accuracy_mean != null && pred.baseline_accuracy != null
    ? ((pred.wf_accuracy_mean - pred.baseline_accuracy) * 100) : null;
  const edgeFmt = edge != null
    ? `<strong class="bench-val ${edge > 2 ? "bench-edge-pos" : edge < 0 ? "bench-edge-neg" : ""}">${edge >= 0 ? "+" : ""}${edge.toFixed(1)}pp</strong>`
    : "?";

  const firedN    = pred.wf_fired_n    != null ? pred.wf_fired_n    : "?";
  const firedPrec = fmt(pred.wf_fired_prec != null ? pred.wf_fired_prec * 100 : null);
  const firedRet  = fmtRet(pred.wf_fired_ret_pct);
  const firedMed  = fmtRet(pred.wf_fired_med_pct);
  const firedWorst = pred.wf_fired_worst != null
    ? `<strong class="bench-val ${parseFloat(pred.wf_fired_worst) < 0 ? "bench-edge-neg" : ""}">${parseFloat(pred.wf_fired_worst).toFixed(3)}%</strong>`
    : "?";
  const bullRet   = fmtRet(pred.wf_bull_ret_pct);
  const bearRet   = fmtRet(pred.wf_bear_ret_pct);
  const coverage  = fmt(pred.wf_coverage != null ? pred.wf_coverage * 100 : null);
  const dz        = pred.dead_zone_pct != null ? `${parseFloat(pred.dead_zone_pct).toFixed(3)}%` : "?";

  const fw = pred.feature_weights || {};
  const topFeature = Object.entries(fw).sort((a,b) => Math.abs(b[1]) - Math.abs(a[1]))[0];

  const bench = document.createElement("div");
  bench.className = "benchmarks-row";
  bench.innerHTML =
    `<span class="bench-label">Model</span>` +
    `<span class="bench-item">WF acc <strong class="bench-val">${wfAcc} ±${wfStd}</strong></span>` +
    `<span class="bench-item">Brier <strong class="bench-val">${brier}</strong></span>` +
    `<span class="bench-item">vs majority ${edgeFmt}</span>` +
    `<span class="bench-item">vs momentum <strong class="bench-val">${mom}</strong></span>` +
    `<span class="bench-label">Fired signals</span>` +
    `<span class="bench-item">n=${firedN} cov=${coverage}</span>` +
    `<span class="bench-item">Prec <strong class="bench-val">${firedPrec}</strong></span>` +
    `<span class="bench-item">Mean ${firedRet}</span>` +
    `<span class="bench-item">Median ${firedMed}</span>` +
    `<span class="bench-item">Worst ${firedWorst}</span>` +
    `<span class="bench-item">Bull ${bullRet} Bear ${bearRet}</span>` +
    `<span class="bench-label">Setup</span>` +
    `<span class="bench-item">Dead zone <strong class="bench-val">${dz}</strong></span>` +
    `<span class="bench-item">Gate <strong class="bench-val">|Z|≥${1.5}</strong></span>` +
    (topFeature ? `<span class="bench-item">Top weight <strong class="bench-val">${topFeature[0]} ${topFeature[1] >= 0 ? "+" : ""}${topFeature[1]}</strong></span>` : "");

  const existing = esBody.querySelector(".benchmarks-row");
  if (existing) existing.remove();
  esBody.appendChild(bench);
}

function initHorizonTabs() {
  document.querySelectorAll(".htab").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".htab").forEach(b => {
        b.classList.remove("active");
        b.setAttribute("aria-selected", "false");
      });
      btn.classList.add("active");
      btn.setAttribute("aria-selected", "true");
      _activeHorizon = parseInt(btn.dataset.h, 10);
      if (_predData) renderEventStudy(_predData, _activeHorizon, _activePersist);
    });
  });
}

function initPersistTabs() {
  document.querySelectorAll(".ptab").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".ptab").forEach(b => {
        b.classList.remove("active");
        b.setAttribute("aria-selected", "false");
      });
      btn.classList.add("active");
      btn.setAttribute("aria-selected", "true");
      _activePersist = parseInt(btn.dataset.p, 10);
      if (_predData) renderEventStudy(_predData, _activeHorizon, _activePersist);
    });
  });
}

/* ── Active nav link (scroll-based) ────────────────────────── */

function updateActiveNav() {
  const sections = ["section-overview","section-bw","section-evidence","section-trading","section-nodes"];
  const links = document.querySelectorAll(".sb-navlink");
  const scrollY = document.querySelector(".content-area").scrollTop + 60;
  let active = sections[0];
  for (const id of sections) {
    const el = document.getElementById(id);
    if (el && el.offsetTop <= scrollY) active = id;
  }
  links.forEach(l => {
    const href = l.getAttribute("href").replace("#", "");
    const matches = href === active
      || (active === "section-overview" && href === "section-node")
      || (active === "section-evidence" && href === "section-evidence");
    l.classList.toggle("active", matches);
  });
}

/* ── Trading renderers ──────────────────────────────────────── */

function fmtGBP(v) {
  if (v == null) return "-";
  const abs = Math.abs(v);
  const str = abs >= 1000
    ? new Intl.NumberFormat("en-GB", { maximumFractionDigits: 2 }).format(abs)
    : abs.toFixed(2);
  return (v < 0 ? "-" : "") + "\xA3" + str;
}

function fmtPct(v) {
  if (v == null) return "-";
  return (v >= 0 ? "+" : "") + v.toFixed(2) + "%";
}

function fmtBTC(v) {
  if (v == null) return "-";
  return parseFloat(v).toFixed(8) + " BTC";
}

function fmtReason(r) {
  const map = {
    profit_target:          "Profit",
    stop_loss:              "Stop",
    signal_bearish:         "Signal",
    max_hold:               "Timeout",
    rotation_take_profit:   "Rotation",
    manual:                 "Manual",
  };
  return map[r] || r || "-";
}

function fmtEntrySignal(trade) {
  const label = trade.opened_signal || "-";
  const snap = trade.opened_snapshot_id != null ? `#${trade.opened_snapshot_id}` : "#-";
  const proba = trade.opened_proba_up != null ? `${(parseFloat(trade.opened_proba_up) * 100).toFixed(0)}%` : "-";
  const z = trade.opened_zscore != null ? `Z=${parseFloat(trade.opened_zscore).toFixed(2)}` : "Z=-";
  return `${label}<br><span style="color:var(--muted-mid)">${snap} · ${proba} · ${z}</span>`;
}

function renderSidebarTrading(portfolio) {
  if (!sbTrading) return;
  if (!portfolio || !portfolio.configured) {
    sbTrading.innerHTML = `<div class="sb-placeholder" style="font-size:9.5px;line-height:1.6">
      Set PAPER_TRADE=true<br>to simulate.<br>Keys only needed<br>for live orders.</div>`;
    return;
  }
  const stats = portfolio.stats || {};
  const openCount = portfolio.position_count || 0;
  const pnl      = stats.total_pnl_gbp || 0;
  const pnlColor = pnl >= 0 ? "var(--up)" : "var(--down)";

  sbTrading.innerHTML = `
    <div class="sb-net-row">
      <span class="sb-net-label">GBP Balance</span>
      <span class="sb-net-val">${portfolio.gbp_balance != null ? fmtGBP(portfolio.gbp_balance) : "-"}</span>
    </div>
    <div class="sb-net-row">
      <span class="sb-net-label">Total P&amp;L</span>
      <span class="sb-net-val" style="color:${pnlColor}">${fmtGBP(pnl)}</span>
    </div>
    <div class="sb-net-row">
      <span class="sb-net-label">Closed / win</span>
      <span class="sb-net-val">${stats.total_trades || 0} &middot; ${Math.round((stats.win_rate||0)*100)}% win</span>
    </div>
    <div class="sb-net-row">
      <span class="sb-net-label">Open trades</span>
      <span class="sb-net-val" style="${openCount ? "color:var(--accent)" : ""}">${openCount} / ${portfolio.max_open_trades || "-"}</span>
    </div>`;
}

function renderPortfolio(portfolio, trades) {
  if (!portfolioStrip) return;

  if (!portfolio || !portfolio.configured) {
    portfolioStrip.innerHTML = "";
    if (tradeModeBadge) tradeModeBadge.textContent = "";
    const openWrap = document.getElementById("open-position-wrap");
    if (openWrap) openWrap.innerHTML = `<div class="trade-not-configured">
      <strong>Live trading disabled.</strong> <code>PAPER_TRADE=false</code> requires
      <code>COINBASE_API_KEY_NAME</code> + <code>COINBASE_API_KEY_SECRET</code> in <code>.env</code>.<br><br>
      <strong>Paper simulation requires no keys.</strong>
      Keep <code>PAPER_TRADE=true</code> (the default) to simulate trades
      against a virtual GBP pot &mdash; no Coinbase account needed.</div>`;
    if (tradeTableBody) tradeTableBody.innerHTML =
      `<tr><td colspan="12" style="color:var(--muted-mid);text-align:center;padding:16px">No trades yet.</td></tr>`;
    return;
  }

  // Mode badge
  if (tradeModeBadge) {
    if (portfolio.paper_trade) {
      tradeModeBadge.innerHTML = `<span class="paper-badge">PAPER MODE</span>`;
    } else {
      tradeModeBadge.innerHTML = `<span class="live-badge">LIVE</span>`;
    }
  }

  const stats = portfolio.stats || {};
  const pnlPos = (stats.total_pnl_gbp || 0) >= 0;

  // Portfolio strip
  const stripItems = [
    { label: "GBP Balance",  value: portfolio.gbp_balance != null ? fmtGBP(portfolio.gbp_balance) : "-", cls: "" },
    { label: "BTC Held",     value: portfolio.btc_balance != null ? fmtBTC(portfolio.btc_balance) : "-",  cls: "" },
    { label: "Total P&L",    value: fmtGBP(stats.total_pnl_gbp || 0), cls: pnlPos ? "pos" : "neg" },
    { label: "Open P&L",     value: portfolio.total_unrealised_pnl_gbp != null ? fmtGBP(portfolio.total_unrealised_pnl_gbp) : "-", cls: portfolio.total_unrealised_pnl_gbp == null ? "" : portfolio.total_unrealised_pnl_gbp >= 0 ? "pos" : "neg" },
    { label: "Total Fees",   value: fmtGBP(stats.total_fees_gbp || 0), cls: "neg" },
    { label: "Closed Trades",value: String(stats.total_trades || 0), cls: "" },
    { label: "Open Trades",  value: `${portfolio.position_count || 0} / ${portfolio.max_open_trades || "-"}`, cls: "" },
    { label: "Win Rate",     value: stats.total_trades ? Math.round((stats.win_rate||0)*100) + "%" : "-", cls: "" },
    { label: "Quote / Trade",value: fmtGBP(portfolio.trade_quote_gbp), cls: "muted" },
    { label: "Target (net)", value: "+" + (portfolio.profit_target_pct || 0).toFixed(1) + "%", cls: "muted" },
    { label: "Stop Loss",    value: "-" + (portfolio.stop_loss_pct || 0).toFixed(1) + "%", cls: "muted" },
  ];
  portfolioStrip.innerHTML = stripItems.map(it =>
    `<div class="trade-strip-item">
       <div class="trade-strip-label">${it.label}</div>
       <div class="trade-strip-value ${it.cls}">${it.value}</div>
     </div>`
  ).join("");

  // Open position card
  const openWrap = document.getElementById("open-position-wrap");
  if (openWrap) {
    const positions = portfolio.positions || [];
    if (positions.length > 0) {
      openWrap.innerHTML = positions.map(pos => {
        const upnlPct = pos.unrealised_pnl_pct;
        const upnlGbp = pos.unrealised_pnl_gbp;
        const pnlCls  = upnlGbp == null ? "" : upnlGbp >= 0 ? "pos" : "neg";
        return `
        <div class="open-position-card">
          <div>
            <div class="pos-field-label">Trade</div>
            <div class="pos-field-value">#${pos.id}</div>
          </div>
          <div>
            <div class="pos-field-label">Entry Price</div>
            <div class="pos-field-value">${fmtGBP(pos.entry_price)}</div>
          </div>
          <div>
            <div class="pos-field-label">Current Price</div>
            <div class="pos-field-value">${pos.current_price_gbp != null ? fmtGBP(pos.current_price_gbp) : "-"}</div>
          </div>
          <div>
            <div class="pos-field-label">Qty</div>
            <div class="pos-field-value">${fmtBTC(pos.quantity_btc)}</div>
          </div>
          <div>
            <div class="pos-field-label">Quote</div>
            <div class="pos-field-value">${fmtGBP(pos.quote_gbp)}</div>
          </div>
          <div>
            <div class="pos-field-label">Unrealised P&amp;L</div>
            <div class="pos-field-value ${pnlCls}">
              ${upnlGbp != null ? fmtGBP(upnlGbp) : "-"}
              ${upnlPct != null ? " (" + fmtPct(upnlPct) + ")" : ""}
            </div>
          </div>
          <div>
            <div class="pos-field-label">Opened</div>
            <div class="pos-field-value" style="font-size:11px">${fmtAgo(pos.opened_at)}</div>
          </div>
          <div>
            <div class="pos-field-label">Mode</div>
            <div class="pos-field-value">${pos.paper_trade ? '<span class="paper-badge">PAPER</span>' : '<span class="live-badge">LIVE</span>'}</div>
          </div>
        </div>`;
      }).join("");
    } else {
      openWrap.innerHTML = `<div class="no-position-msg">No open trades. Waiting for a confirmed BULLISH signal.</div>`;
    }
  }

  // Trade history table
  if (tradeTableBody) {
    if (!trades || trades.length === 0) {
      tradeTableBody.innerHTML = `<tr><td colspan="12" style="color:var(--muted-mid);text-align:center;padding:16px">No trades recorded yet.</td></tr>`;
    } else {
      tradeTableBody.innerHTML = trades.map(t => {
        const pnlGbp = t.pnl_gbp;
        const pnlCls = pnlGbp == null ? "" : pnlGbp >= 0 ? "color:var(--up)" : "color:var(--down)";
        const rowCls = pnlGbp == null ? "" : pnlGbp > 0 ? "tr-win" : pnlGbp < 0 ? "tr-loss" : "";
        return `<tr class="${rowCls}">
          <td>${t.id}</td>
          <td>${t.opened_at ? fmtTimeShort(t.opened_at) : "-"}</td>
          <td>${t.closed_at ? fmtTimeShort(t.closed_at) : '<span style="color:var(--accent)">OPEN</span>'}</td>
          <td>${t.entry_price != null ? fmtGBP(t.entry_price) : "-"}</td>
          <td>${t.exit_price  != null ? fmtGBP(t.exit_price)  : "-"}</td>
          <td style="font-size:10px">${t.quantity_btc != null ? parseFloat(t.quantity_btc).toFixed(8) : "-"}</td>
          <td>${fmtGBP(t.quote_gbp)}</td>
          <td style="font-size:10px;line-height:1.35">${fmtEntrySignal(t)}</td>
          <td style="${pnlCls}">${t.pnl_gbp != null ? fmtGBP(t.pnl_gbp) : "-"}</td>
          <td style="${pnlCls}">${t.pnl_pct != null ? fmtPct(t.pnl_pct) : "-"}</td>
          <td>${fmtReason(t.close_reason)}</td>
          <td>${t.paper_trade ? '<span class="paper-badge">P</span>' : '<span class="live-badge">L</span>'}</td>
        </tr>`;
      }).join("");
    }
  }
}

/* ── Load dashboard ─────────────────────────────────────────── */

async function loadDashboard() {
  try {
    const [summaryRes, nodesRes, snapshotsRes, bwRes, statusRes, predRes, portfolioRes, tradesRes, nodeRes] = await Promise.all([
      fetch("/api/summary"),
      fetch("/api/nodes?limit=500"),
      fetch("/api/snapshots?limit=20"),
      fetch("/api/bandwidth/history?limit=100"),
      fetch("/api/status"),
      fetch("/api/prediction?limit=200"),
      fetch("/api/portfolio"),
      fetch("/api/trades?limit=50"),
      fetch("/api/node"),
    ]);
    const summary   = await summaryRes.json();
    const nodes     = await nodesRes.json();
    const snapshots = await snapshotsRes.json();
    const bwData    = await bwRes.json();
    const status    = await statusRes.json();
    const pred      = await predRes.json();
    const portfolio = await portfolioRes.json();
    const trades    = await tradesRes.json();
    const node      = await nodeRes.json();

    renderCondition(summary, status, pred);
    renderSummary(summary);
    renderSidebarNetwork(summary, status, node);
    renderSidebarSignal(pred);
    renderSidebarCountries(summary);
    renderSidebarTrading(portfolio);
    renderSnapshots(snapshots);
    renderNodes(nodes);
    renderNodePanel(node);
    renderBandwidth(bwData);
    renderPrediction(pred);
    renderPortfolio(portfolio, trades);
    _predData = pred;
    renderEventStudy(pred, _activeHorizon, _activePersist);
  } catch (err) {
    console.error("Dashboard load failed:", err);
  }
}

/* ── Event wiring ───────────────────────────────────────────── */

collectButton.addEventListener("click", async () => {
  collectButton.disabled = true;
  collectButton.textContent = "Collecting…";
  try {
    await fetch("/api/collect", { method: "POST" });
    await loadDashboard();
  } finally {
    collectButton.disabled = false;
    collectButton.textContent = "Collect Now";
  }
});

const contentArea = document.querySelector(".content-area");
if (contentArea) contentArea.addEventListener("scroll", updateActiveNav);

/* Smooth scroll for sidebar nav and mobile nav */
document.querySelectorAll(".sb-navlink, .mobile-nav-link").forEach(a => {
  a.addEventListener("click", e => {
    e.preventDefault();
    const target = document.getElementById(a.getAttribute("href").replace("#",""));
    if (target && contentArea) contentArea.scrollTo({ top: target.offsetTop - 52, behavior: "smooth" });
  });
});

initHorizonTabs();
initPersistTabs();
loadDashboard();
refreshHealth();
window.setInterval(loadDashboard, 30000);
window.setInterval(refreshHealth, 15000);
