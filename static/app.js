"use strict";

const state = {
  tab: "monthly",
  scope: "elec",
  billMode: "supplier",
  compareId: null,
  monthlyChartMode: "cost",
  dailyChartMode: "cost",
  dailyMonth: "last30",
  contracts: [],
  contractHistory: [],
  auditLog: [],
  presets: [],
  taxes: [],
  lastMonthly: null,
  lastDaily: null,
  lastYearly: null,
  pendingEndContractId: null,
};

const $ = (id) => document.getElementById(id);
const fmtEur = (v, d = 2) => (v == null || Number.isNaN(v) ? "—" : `EUR ${Number(v).toFixed(d)}`);
const fmtUnit = (v, unit) => (v == null || Number.isNaN(v) ? "—" : `EUR ${Number(v).toFixed(4)}/${unit}`);
const fmtNum = (v, d = 1) => (v == null || Number.isNaN(v) ? "—" : Number(v).toFixed(d));
const esc = (s) =>
  String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");

function toast(msg, isError = false) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.toggle("error", isError);
  el.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.add("hidden"), 3400);
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      msg = data.detail || msg;
    } catch (_) {}
    throw new Error(msg);
  }
  return res.json();
}

function showTooltip(evt, html) {
  const tip = $("chart-tooltip");
  tip.innerHTML = html;
  tip.classList.remove("hidden");
  const x = Math.min(window.innerWidth - 270, evt.clientX + 12);
  const y = Math.min(window.innerHeight - 130, evt.clientY + 12);
  tip.style.left = `${Math.max(8, x)}px`;
  tip.style.top = `${Math.max(8, y)}px`;
}

function hideTooltip() {
  $("chart-tooltip").classList.add("hidden");
}

function relTime(ts) {
  if (!ts) return "never";
  const sec = Math.max(0, Math.round(Date.now() / 1000 - ts));
  if (sec < 60) return `${sec}s ago`;
  if (sec < 3600) return `${Math.floor(sec / 60)}m ago`;
  if (sec < 86400) return `${Math.floor(sec / 3600)}h ago`;
  return `${Math.floor(sec / 86400)}d ago`;
}

function fmtTs(ts) {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  return d.toISOString().slice(0, 16).replace("T", " ");
}

function unitLabel() {
  return state.scope === "gas" ? "m3" : "kWh";
}

function addDaysIso(dateStr, days) {
  const d = new Date(`${dateStr}T12:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

function svgEl(tag, attrs = {}) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) {
    el.setAttribute(k, String(v));
  }
  return el;
}

function renderGroupedBarChart(container, series, opts) {
  container.innerHTML = "";
  if (!series || !series.length) {
    container.innerHTML = `<div class="muted" style="padding:32px;text-align:center;">No records for this period.</div>`;
    return;
  }

  const width = Math.max(container.clientWidth || 720, 480);
  const height = opts.height || 245;
  const pad = { top: 14, right: 14, bottom: 36, left: 56 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  let maxVal = 0.01;
  let minVal = 0;
  for (const item of series) {
    for (const v of opts.values(item)) {
      if (v > maxVal) maxVal = v;
      if (v < minVal) minVal = v;
    }
  }
  if (opts.mode === "stacked") {
    maxVal = Math.max(0.01, ...series.map((s) => opts.values(s).reduce((a, b) => a + b, 0)));
    minVal = 0;
  }
  const range = Math.max(0.01, maxVal - minVal) * 1.12;
  const yMax = maxVal >= 0 ? minVal + range : 0;
  const yMin = minVal < 0 ? minVal * 1.12 : 0;
  const yScale = (val) => pad.top + ((yMax - val) / (yMax - yMin || 1)) * plotH;
  const yZero = yScale(0);

  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}` });

  // Plot frame & Win98 dashed gridlines
  svg.appendChild(svgEl("rect", { x: pad.left, y: pad.top, width: plotW, height: plotH, fill: "#ffffff", stroke: "#000000", "stroke-width": 1 }));
  for (let i = 0; i <= 4; i++) {
    const val = yMin + ((yMax - yMin) * i) / 4;
    const y = yScale(val);
    svg.appendChild(svgEl("line", { x1: pad.left, y1: y, x2: width - pad.right, y2: y, stroke: "#c0c0c0", "stroke-dasharray": "3 3", "stroke-width": 1 }));
    const t = svgEl("text", { x: pad.left - 6, y: y + 3, fill: "#000000", "font-size": 10.5, "text-anchor": "end" });
    t.textContent = opts.yFmt(val);
    svg.appendChild(t);
  }
  if (yMin < 0) {
    svg.appendChild(svgEl("line", { x1: pad.left, y1: yZero, x2: width - pad.right, y2: yZero, stroke: "#000000", "stroke-width": 1 }));
  }

  const slotW = plotW / series.length;
  const labelEvery = Math.max(1, Math.ceil(series.length / 12));

  series.forEach((item, idx) => {
    const cx = pad.left + idx * slotW + slotW / 2;
    const vals = opts.values(item);
    const colors = opts.colors(item);

    if (opts.mode === "stacked") {
      let acc = 0;
      const bw = Math.max(4, Math.min(34, slotW * 0.68));
      vals.forEach((v, vi) => {
        const y0 = yScale(acc);
        const y1 = yScale(acc + v);
        acc += v;
        svg.appendChild(svgEl("rect", {
          x: cx - bw / 2,
          y: Math.min(y0, y1),
          width: bw,
          height: Math.max(1, Math.abs(y1 - y0)),
          fill: colors[vi],
          stroke: "#000000",
          "stroke-width": 0.75,
        }));
      });
    } else {
      const gap = 2;
      const n = vals.length;
      const bw = Math.max(3, Math.min(22, (slotW * 0.74 - gap * (n - 1)) / n));
      const totalW = n * bw + (n - 1) * gap;
      vals.forEach((v, vi) => {
        const yVal = yScale(v);
        svg.appendChild(svgEl("rect", {
          x: cx - totalW / 2 + vi * (bw + gap),
          y: Math.min(yVal, yZero),
          width: bw,
          height: Math.max(1, Math.abs(yZero - yVal)),
          fill: colors[vi],
          stroke: "#000000",
          "stroke-width": 0.75,
        }));
      });
    }

    const hit = svgEl("rect", { x: pad.left + idx * slotW, y: pad.top, width: slotW, height: plotH, fill: "transparent", class: "bar-hit" });
    hit.addEventListener("mousemove", (e) => showTooltip(e, opts.tooltip(item)));
    hit.addEventListener("mouseleave", hideTooltip);
    if (opts.onClick) hit.addEventListener("click", () => opts.onClick(item));
    svg.appendChild(hit);

    if (idx % labelEvery === 0 || idx === series.length - 1) {
      const tx = svgEl("text", { x: cx, y: height - 14, fill: "#000000", "font-size": 10, "text-anchor": "middle" });
      tx.textContent = opts.xLabel(item);
      svg.appendChild(tx);
    }
  });

  container.appendChild(svg);
}

function renderDayDrillChart(container, hours, scope) {
  container.innerHTML = "";
  if (!hours || !hours.length) {
    container.innerHTML = `<div class="muted" style="padding:24px;text-align:center;">No hourly records for this day.</div>`;
    return;
  }
  const width = Math.max(container.clientWidth || 720, 480);
  const height = 210;
  const pad = { top: 14, right: 56, bottom: 30, left: 46 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  const usages = hours.map((h) => (scope === "gas" ? h.gas_m3 : h.elec_total_kwh));
  const prices = hours.flatMap((h) => [h.active_unit_inc, h.comp_unit_inc]);
  const maxU = Math.max(0.1, ...usages) * 1.15;
  const minP = Math.min(0, ...prices);
  const maxP = Math.max(0.1, ...prices) * 1.12;
  const yU = (v) => pad.top + ((maxU - v) / maxU) * plotH;
  const yP = (v) => pad.top + ((maxP - v) / (maxP - minP || 1)) * plotH;

  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}` });
  svg.appendChild(svgEl("rect", { x: pad.left, y: pad.top, width: plotW, height: plotH, fill: "#ffffff", stroke: "#000000", "stroke-width": 1 }));
  const slotW = plotW / hours.length;
  const bw = Math.max(4, Math.min(20, slotW * 0.62));

  for (let i = 0; i <= 3; i++) {
    const val = (maxU * i) / 3;
    const y = yU(val);
    svg.appendChild(svgEl("line", { x1: pad.left, y1: y, x2: width - pad.right, y2: y, stroke: "#c0c0c0", "stroke-dasharray": "3 3", "stroke-width": 1 }));
    const lt = svgEl("text", { x: pad.left - 5, y: y + 3, fill: "#000000", "font-size": 10, "text-anchor": "end" });
    lt.textContent = val.toFixed(1);
    svg.appendChild(lt);
    const pv = minP + ((maxP - minP) * i) / 3;
    const rt = svgEl("text", { x: width - pad.right + 5, y: y + 3, fill: "#000000", "font-size": 10, "text-anchor": "start" });
    rt.textContent = `€${pv.toFixed(2)}`;
    svg.appendChild(rt);
  }

  let dynPath = "";
  let compPath = "";
  hours.forEach((h, i) => {
    const cx = pad.left + i * slotW + slotW / 2;
    const u = scope === "gas" ? h.gas_m3 : h.elec_total_kwh;
    svg.appendChild(svgEl("rect", {
      x: cx - bw / 2,
      y: yU(u),
      width: bw,
      height: Math.max(1, pad.top + plotH - yU(u)),
      fill: h.is_partial ? "#808080" : "#008080",
      stroke: "#000000",
      "stroke-width": 0.75,
    }));
    dynPath += `${i === 0 ? "M" : "L"}${cx},${yP(h.active_unit_inc)} `;
    compPath += `${i === 0 ? "M" : "L"}${cx},${yP(h.comp_unit_inc)} `;

    if (i % 3 === 0 || i === hours.length - 1) {
      const tx = svgEl("text", { x: cx, y: height - 10, fill: "#000000", "font-size": 10, "text-anchor": "middle" });
      tx.textContent = h.hour_label.slice(0, 2);
      svg.appendChild(tx);
    }

    const hit = svgEl("rect", { x: pad.left + i * slotW, y: pad.top, width: slotW, height: plotH, fill: "transparent", class: "bar-hit" });
    hit.addEventListener("mousemove", (e) => {
      const uTxt = scope === "gas" ? `${h.gas_m3.toFixed(3)} m3` : `${h.elec_total_kwh.toFixed(3)} kWh`;
      showTooltip(
        e,
        `<strong>${h.hour_label}</strong>${h.is_partial ? " (partial)" : ""}<br>` +
          `Usage: ${uTxt}<br>` +
          `Active: €${h.active_unit_inc.toFixed(4)} (${fmtEur(h.active_cost, 3)})<br>` +
          `Compare: €${h.comp_unit_inc.toFixed(4)} (${fmtEur(h.comp_cost, 3)})`
      );
    });
    hit.addEventListener("mouseleave", hideTooltip);
    svg.appendChild(hit);
  });

  svg.appendChild(svgEl("path", { d: dynPath, fill: "none", stroke: "#000080", "stroke-width": 2 }));
  svg.appendChild(svgEl("path", { d: compPath, fill: "none", stroke: "#800000", "stroke-width": 1.8, "stroke-dasharray": "5 3" }));
  container.appendChild(svg);
}

function renderKpis(container, cards) {
  container.innerHTML = cards
    .map(
      (c) => `
      <div class="kpi-card">
        <div class="kpi-label">${esc(c.label)}</div>
        <div class="kpi-value ${c.cls || ""}">${esc(c.value)}</div>
        <div class="kpi-sub">${esc(c.sub || "")}</div>
      </div>`
    )
    .join("");
}

function kpisFromSummary(summary, activeName, compName) {
  const u = unitLabel();
  const usageMain =
    state.scope === "gas"
      ? `${fmtNum(summary.gas_m3, 1)} m3`
      : `${fmtNum(summary.elec_total_kwh, 1)} kWh`;
  const usageSub =
    state.scope === "gas"
      ? `${summary.days} days recorded`
      : state.scope === "both"
        ? `T1 ${fmtNum(summary.elec_t1_kwh, 0)} · T2 ${fmtNum(summary.elec_t2_kwh, 0)} · Gas ${fmtNum(summary.gas_m3, 1)} m3`
        : `Dal T1 ${fmtNum(summary.elec_t1_kwh, 1)} · Normaal T2 ${fmtNum(summary.elec_t2_kwh, 1)} kWh`;

  const saved = summary.diff;
  const diffCls = saved >= 0 ? "good" : "bad";
  const diffPrefix = saved >= 0 ? "Active cheaper by " : "Compare cheaper by ";
  const beText =
    summary.breakeven_fixed_kwh != null && state.scope !== "gas"
      ? `Break-even: €${summary.breakeven_fixed_kwh.toFixed(4)}/kWh`
      : `${summary.days} days`;

  return [
    { label: "Total Usage", value: usageMain, sub: usageSub },
    { label: `Active: ${activeName}`, value: fmtEur(summary.active_cost), sub: `Avg ${fmtUnit(summary.active_avg_unit, u)}` },
    { label: `Compare: ${compName}`, value: fmtEur(summary.comp_cost), sub: `Avg ${fmtUnit(summary.comp_avg_unit, u)}` },
    {
      label: "Net Difference",
      value: `${saved >= 0 ? "+" : "-"}EUR ${Math.abs(saved).toFixed(2)}`,
      cls: diffCls,
      sub: `${diffPrefix}${Math.abs(summary.diff_pct).toFixed(1)}% · ${beText}`,
    },
  ];
}

function updateContractBanner(contract) {
  if (!contract) return;
  const pill = $("banner-type");
  pill.textContent = contract.contract_type.toUpperCase();
  pill.className = `type-tag ${contract.contract_type}`;
  $("banner-name").textContent = contract.name;
  $("banner-supplier").textContent = contract.supplier ? `(${contract.supplier})` : "";

  const track = $("banner-progress-track");
  if (contract.end_date) {
    const leftTxt =
      contract.days_left >= 0 ? `${contract.days_left} days left` : `Ended ${Math.abs(contract.days_left)}d ago`;
    $("banner-period-meta").textContent =
      `Period: ${contract.start_date} to ${contract.end_date} | ${leftTxt} | Notice deadline: ${contract.notice_deadline}`;
    track.classList.remove("hidden");
    $("banner-progress-fill").style.width = `${Math.max(2, Math.min(100, contract.progress_pct || 0))}%`;
  } else {
    $("banner-period-meta").textContent =
      `Period: ${contract.start_date} to Open-ended (${contract.elapsed_days}d active, ${contract.notice_days}d notice) | ` +
      `Markup €${Number(contract.dynamic_markup_elec_inc_vat).toFixed(4)}/kWh | €${Number(contract.monthly_fee_elec_inc_vat).toFixed(2)}/mo`;
    track.classList.add("hidden");
  }
}

async function loadLive() {
  try {
    const data = await api("/api/live");
    $("sb-live").textContent =
      data.p1.power_consumed_w != null ? `Live: ${data.p1.power_consumed_w} W` : "Live: — W";
    $("sb-price").textContent =
      data.current_price != null ? `Spot: €${data.current_price.all_in_inc_vat.toFixed(3)}/kWh` : "Spot: —";
    $("sb-today").textContent = `Today: ${data.today.elec_kwh.toFixed(1)} kWh · EUR ${data.today.elec_cost_eur.toFixed(2)}`;
    $("sync-status-line").textContent =
      `HA push ${relTime(data.last_ha_sync)} | Prices ${relTime(data.last_price_sync)} | Backup ${relTime(data.last_backup)}`;
    updateContractBanner(data.active_contract);
    $("btn-logout").classList.toggle("hidden", !data.auth_enabled);
    const warn = $("global-warning");
    if (data.contract_overlap_warnings && data.contract_overlap_warnings.length) {
      warn.textContent = data.contract_overlap_warnings.join(" ");
      warn.classList.remove("hidden");
    } else {
      warn.classList.add("hidden");
    }
  } catch (err) {
    $("sync-status-line").textContent = `Status error: ${err.message}`;
  }
}

async function loadContractsMeta() {
  const [cData, presets] = await Promise.all([api("/api/contracts"), api("/api/presets")]);
  state.contracts = cData.contracts || [];
  state.contractHistory = cData.history || [];
  state.auditLog = cData.audit_log || [];
  state.presets = presets || [];

  const sel = $("compare-select");
  const prev = state.compareId;
  sel.innerHTML = state.contracts
    .map((c) => `<option value="${c.id}">${esc(c.name)} (${c.contract_type})</option>`)
    .join("");
  if (prev && state.contracts.some((c) => c.id === prev)) {
    sel.value = String(prev);
  } else {
    const def =
      state.contracts.find((c) => c.is_default_comparison) ||
      state.contracts.find((c) => c.role === "comparison") ||
      state.contracts[0];
    if (def) {
      state.compareId = def.id;
      sel.value = String(def.id);
    }
  }
  renderContractsTab(cData.overlap_warnings || []);
  renderPresets();
}

function buildOverviewUrl(granularity, extra = "") {
  const params = new URLSearchParams({
    granularity,
    scope: state.scope,
    bill_mode: state.billMode,
  });
  if (state.compareId != null) params.set("compare_id", String(state.compareId));
  if (extra) {
    const [k, v] = extra.split("=");
    if (v) params.set(k, v);
  }
  return `/api/overview?${params.toString()}`;
}

async function loadMonthly() {
  const data = await api(buildOverviewUrl("monthly"));
  state.lastMonthly = data;
  $("monthly-csv-link").href =
    `/api/export/csv?granularity=monthly&scope=${state.scope}&bill_mode=${state.billMode}` +
    (state.compareId ? `&compare_id=${state.compareId}` : "");
  renderKpis($("monthly-kpis"), kpisFromSummary(data.summary, data.active_contract.name, data.comparison_contract.name));

  const dSel = $("daily-month-select");
  const curVal = state.dailyMonth || "last30";
  dSel.innerHTML =
    `<option value="last30">Last 30 Days</option>` +
    data.available_months.map((m) => `<option value="${m}">${m}</option>`).join("");
  dSel.value = data.available_months.includes(curVal) ? curVal : "last30";

  renderMonthlyChart();
  renderMonthlyTable(data.series);
}

function renderMonthlyChart() {
  const data = state.lastMonthly;
  if (!data) return;
  const legend = $("monthly-legend");
  if (state.monthlyChartMode === "cost") {
    legend.innerHTML =
      `<span><i class="sw sw-active"></i>${esc(data.active_contract.name)}</span>` +
      `<span><i class="sw sw-comp"></i>${esc(data.comparison_contract.name)}</span>`;
    renderGroupedBarChart($("monthly-chart"), data.series, {
      mode: "grouped",
      values: (b) => [b.active_cost, b.comp_cost],
      colors: () => ["#000080", "#008080"],
      yFmt: (v) => `€${v.toFixed(0)}`,
      xLabel: (b) => b.label,
      tooltip: (b) =>
        `<strong>${b.label}</strong> (${b.days}d)<br>Active: ${fmtEur(b.active_cost)}<br>Compare: ${fmtEur(b.comp_cost)}<br>` +
        `Diff: <strong>${b.diff >= 0 ? "+" : "-"}EUR ${Math.abs(b.diff).toFixed(2)}</strong>`,
      onClick: (b) => {
        state.dailyMonth = b.label;
        switchTab("daily");
      },
    });
  } else if (state.scope === "gas") {
    legend.innerHTML = `<span><i class="sw sw-gas"></i>Gas (m3)</span>`;
    renderGroupedBarChart($("monthly-chart"), data.series, {
      mode: "stacked",
      values: (b) => [b.gas_m3],
      colors: () => ["#808000"],
      yFmt: (v) => `${v.toFixed(0)}`,
      xLabel: (b) => b.label,
      tooltip: (b) => `<strong>${b.label}</strong><br>Gas: ${b.gas_m3.toFixed(1)} m3`,
      onClick: (b) => {
        state.dailyMonth = b.label;
        switchTab("daily");
      },
    });
  } else {
    legend.innerHTML =
      `<span><i class="sw sw-t1"></i>Dal T1 (kWh)</span>` +
      `<span><i class="sw sw-t2"></i>Normaal T2 (kWh)</span>`;
    renderGroupedBarChart($("monthly-chart"), data.series, {
      mode: "stacked",
      values: (b) => [b.elec_t1_kwh, b.elec_t2_kwh],
      colors: () => ["#008080", "#000080"],
      yFmt: (v) => `${v.toFixed(0)}`,
      xLabel: (b) => b.label,
      tooltip: (b) =>
        `<strong>${b.label}</strong><br>T1: ${b.elec_t1_kwh.toFixed(1)} kWh<br>T2: ${b.elec_t2_kwh.toFixed(1)} kWh`,
      onClick: (b) => {
        state.dailyMonth = b.label;
        switchTab("daily");
      },
    });
  }
}

function renderMonthlyTable(series) {
  const u = unitLabel();
  const rows = [...series].reverse();
  $("monthly-table").innerHTML =
    `<thead><tr>
      <th>Month</th><th>Days</th><th>Elec (kWh)</th><th>Gas (m3)</th>
      <th>Active</th><th>Compare</th><th>Diff</th><th>Avg Active</th><th>Break-Even</th>
    </tr></thead><tbody>` +
    rows
      .map(
        (b) => `<tr class="clickable" data-month="${b.label}">
          <td><strong>${b.label}</strong></td>
          <td>${b.days}</td>
          <td>${b.elec_total_kwh.toFixed(1)}</td>
          <td>${b.gas_m3.toFixed(1)}</td>
          <td>${fmtEur(b.active_cost)}</td>
          <td>${fmtEur(b.comp_cost)}</td>
          <td class="${b.diff >= 0 ? "good" : "bad"}">${b.diff >= 0 ? "+" : "-"}EUR ${Math.abs(b.diff).toFixed(2)} (${b.diff_pct.toFixed(1)}%)</td>
          <td>${fmtUnit(b.active_avg_unit, u)}</td>
          <td>${b.breakeven_fixed_kwh != null ? `€${b.breakeven_fixed_kwh.toFixed(4)}` : "—"}</td>
        </tr>`
      )
      .join("") +
    `</tbody>`;
  $("monthly-table").querySelectorAll("tr[data-month]").forEach((tr) => {
    tr.addEventListener("click", () => {
      state.dailyMonth = tr.dataset.month;
      switchTab("daily");
    });
  });
}

async function loadDaily() {
  const m = state.dailyMonth || "last30";
  const data = await api(buildOverviewUrl("daily", `month=${m}`));
  state.lastDaily = data;
  $("daily-month-select").value = m;
  $("daily-chart-title").textContent =
    m === "last30" ? "Daily Comparison — Last 30 Days" : `Daily Comparison — ${m}`;
  $("daily-csv-link").href =
    `/api/export/csv?granularity=daily&scope=${state.scope}&bill_mode=${state.billMode}` +
    (state.compareId ? `&compare_id=${state.compareId}` : "");
  renderKpis($("daily-kpis"), kpisFromSummary(data.summary, data.active_contract.name, data.comparison_contract.name));
  renderDailyChart();
  renderDailyTable(data.series);
}

function renderDailyChart() {
  const data = state.lastDaily;
  if (!data) return;
  const legend = $("daily-legend");
  if (state.dailyChartMode === "cost") {
    legend.innerHTML = `<span><i class="sw sw-active"></i>Active</span><span><i class="sw sw-comp"></i>Compare</span>`;
    renderGroupedBarChart($("daily-chart"), data.series, {
      mode: "grouped",
      values: (b) => [b.active_cost, b.comp_cost],
      colors: () => ["#000080", "#008080"],
      yFmt: (v) => `€${v.toFixed(1)}`,
      xLabel: (b) => b.label.slice(5),
      tooltip: (b) =>
        `<strong>${b.label}</strong><br>Active: ${fmtEur(b.active_cost)}<br>Compare: ${fmtEur(b.comp_cost)}<br>` +
        `Diff: ${b.diff >= 0 ? "+" : "-"}EUR ${Math.abs(b.diff).toFixed(2)}`,
      onClick: (b) => openDayDrill(b.label),
    });
  } else if (state.dailyChartMode === "cumulative") {
    let run = 0;
    const enriched = data.series.map((b) => {
      run += b.diff;
      return { ...b, cum: run };
    });
    legend.innerHTML = `<span><i class="sw sw-cheap"></i>Cumulative delta (+ means active cheaper)</span>`;
    renderGroupedBarChart($("daily-chart"), enriched, {
      mode: "grouped",
      values: (b) => [b.cum],
      colors: (b) => [b.cum >= 0 ? "#008000" : "#800000"],
      yFmt: (v) => `€${v.toFixed(0)}`,
      xLabel: (b) => b.label.slice(5),
      tooltip: (b) => `<strong>${b.label}</strong><br>Cumulative: ${b.cum >= 0 ? "+" : "-"}EUR ${Math.abs(b.cum).toFixed(2)}`,
      onClick: (b) => openDayDrill(b.label),
    });
  } else {
    const isGas = state.scope === "gas";
    legend.innerHTML = isGas
      ? `<span><i class="sw sw-gas"></i>Gas (m3)</span>`
      : `<span><i class="sw sw-t1"></i>T1 (kWh)</span><span><i class="sw sw-t2"></i>T2 (kWh)</span>`;
    renderGroupedBarChart($("daily-chart"), data.series, {
      mode: "stacked",
      values: (b) => (isGas ? [b.gas_m3] : [b.elec_t1_kwh, b.elec_t2_kwh]),
      colors: () => (isGas ? ["#808000"] : ["#008080", "#000080"]),
      yFmt: (v) => `${v.toFixed(0)}`,
      xLabel: (b) => b.label.slice(5),
      tooltip: (b) =>
        isGas
          ? `<strong>${b.label}</strong><br>Gas: ${b.gas_m3.toFixed(2)} m3`
          : `<strong>${b.label}</strong><br>T1: ${b.elec_t1_kwh.toFixed(2)} · T2: ${b.elec_t2_kwh.toFixed(2)} kWh`,
      onClick: (b) => openDayDrill(b.label),
    });
  }
}

function renderDailyTable(series) {
  const rows = [...series].reverse();
  $("daily-table").innerHTML =
    `<thead><tr>
      <th>Date</th><th>Hours</th><th>Elec (kWh)</th><th>Gas (m3)</th>
      <th>Active</th><th>Compare</th><th>Diff</th><th>Avg EUR/unit</th>
    </tr></thead><tbody>` +
    rows
      .map(
        (b) => `<tr class="clickable" data-day="${b.label}">
          <td><strong>${b.label}</strong></td>
          <td>${b.hours}</td>
          <td>${b.elec_total_kwh.toFixed(2)}</td>
          <td>${b.gas_m3.toFixed(2)}</td>
          <td>${fmtEur(b.active_cost)}</td>
          <td>${fmtEur(b.comp_cost)}</td>
          <td class="${b.diff >= 0 ? "good" : "bad"}">${b.diff >= 0 ? "+" : "-"}EUR ${Math.abs(b.diff).toFixed(2)}</td>
          <td>${fmtUnit(b.active_avg_unit, unitLabel())}</td>
        </tr>`
      )
      .join("") +
    `</tbody>`;
  $("daily-table").querySelectorAll("tr[data-day]").forEach((tr) => {
    tr.addEventListener("click", () => openDayDrill(tr.dataset.day));
  });
}

async function openDayDrill(dateStr) {
  const params = new URLSearchParams({ scope: state.scope });
  if (state.compareId != null) params.set("compare_id", String(state.compareId));
  const detail = await api(`/api/day/${dateStr}?${params.toString()}`);
  $("day-drill-card").classList.remove("hidden");
  $("day-drill-title").textContent = `Hourly Detail — ${dateStr}`;
  $("day-drill-sub").textContent =
    `${detail.hour_count}h | ${detail.active_contract} vs ${detail.comparison_contract}`;
  renderDayDrillChart($("day-drill-chart"), detail.hours, state.scope);
  $("day-drill-card").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function loadYearly() {
  const data = await api(buildOverviewUrl("yearly"));
  state.lastYearly = data;
  renderKpis($("yearly-kpis"), kpisFromSummary(data.summary, data.active_contract.name, data.comparison_contract.name));

  $("yearly-table").innerHTML =
    `<thead><tr>
      <th>Year</th><th>Days</th><th>Elec</th><th>Gas</th>
      <th>Active</th><th>Compare</th><th>Diff</th><th>Break-Even</th>
    </tr></thead><tbody>` +
    data.series
      .map(
        (b) => `<tr>
          <td><strong>${b.label}</strong></td>
          <td>${b.days}</td>
          <td>${b.elec_total_kwh.toFixed(0)} kWh</td>
          <td>${b.gas_m3.toFixed(0)} m3</td>
          <td>${fmtEur(b.active_cost)}</td>
          <td>${fmtEur(b.comp_cost)}</td>
          <td class="${b.diff >= 0 ? "good" : "bad"}">${b.diff >= 0 ? "+" : "-"}EUR ${Math.abs(b.diff).toFixed(2)}</td>
          <td>${b.breakeven_fixed_kwh != null ? `€${b.breakeven_fixed_kwh.toFixed(4)}` : "—"}</td>
        </tr>`
      )
      .join("") +
    `</tbody>`;

  const proj = data.annual_projection;
  $("yearly-projection").innerHTML = proj
    ? `<strong>365-Day Run-Rate Projection</strong> (${proj.recorded_days} recorded days): ` +
      `${proj.elec_kwh} kWh &amp; ${proj.gas_m3} m3/yr | Active: <strong>${fmtEur(proj.active_annual_eur)}/yr</strong> (${fmtEur(proj.active_monthly_eur)}/mo) | ` +
      `Compare: <strong>${fmtEur(proj.comp_annual_eur)}/yr</strong> (${fmtEur(proj.comp_monthly_eur)}/mo)`
    : "No history recorded yet.";

  const br = data.summary.breakdown;
  const rows = [];
  if (state.scope !== "gas") {
    rows.push(["Electricity spot / supply", br.elec_spot_or_supply]);
    rows.push(["Electricity markup (inkoopvergoeding)", br.elec_markup]);
    rows.push(["Energiebelasting electricity", br.elec_eb]);
    rows.push(["Supplier fixed fee (electricity)", br.elec_fixed_fee]);
    if (br.elec_bonus !== 0) rows.push(["Welcome bonus (electricity)", br.elec_bonus]);
  }
  if (state.scope !== "elec") {
    rows.push(["Gas spot / supply", br.gas_spot_or_supply]);
    rows.push(["Gas markup (inkoopvergoeding)", br.gas_markup]);
    rows.push(["Energiebelasting gas", br.gas_eb]);
    rows.push(["Supplier fixed fee (gas)", br.gas_fixed_fee]);
  }
  if (state.billMode === "full_bill") {
    if (state.scope !== "gas") {
      rows.push(["Netbeheer electricity", br.netbeheer_elec]);
      rows.push(["Vermindering energiebelasting", br.tax_credit]);
    }
    if (state.scope !== "elec") rows.push(["Netbeheer gas", br.netbeheer_gas]);
  }
  rows.push(["Of which 21% BTW (included)", br.vat_included_share]);

  $("yearly-bill-breakdown").innerHTML =
    rows.map(([k, v]) => `<div class="breakdown-row"><span>${esc(k)}</span><strong>${fmtEur(v)}</strong></div>`).join("") +
    `<div class="breakdown-row total"><span>Total (${state.billMode === "full_bill" ? "Full NL Bill" : "Supplier Basis"})</span><span>${fmtEur(data.summary.active_cost)}</span></div>`;
}

async function loadSpot() {
  const data = await api("/api/spot-forecast");
  $("spot-sub").textContent =
    `${data.active_contract} (markup €${data.markup_inc_vat.toFixed(4)}/kWh) | ` +
    (data.has_tomorrow ? "Tomorrow published" : "Tomorrow publishes ~13:00-15:00 CET");

  renderKpis($("spot-kpis"), [
    {
      label: "Current Hour All-In",
      value: data.current ? `€${data.current.all_in_inc_vat.toFixed(4)}` : "—",
      sub: data.current ? `Spot ex BTW: €${data.current.spot_ex_vat.toFixed(4)}` : "",
    },
    {
      label: "Today Average",
      value: data.avg_today_all_in != null ? `€${data.avg_today_all_in.toFixed(4)}` : "—",
      sub: data.avg_tomorrow_all_in != null ? `Tomorrow avg: €${data.avg_tomorrow_all_in.toFixed(4)}` : "Tomorrow pending",
    },
    {
      label: "Min / Max",
      value: data.min_all_in != null ? `€${data.min_all_in.toFixed(3)} / €${data.max_all_in.toFixed(3)}` : "—",
      sub: `${data.negative_spot_hours} negative spot hours`,
    },
  ]);

  const prices = data.hours.map((h) => h.all_in_inc_vat);
  const sorted = [...prices].sort((a, b) => a - b);
  const p33 = sorted[Math.floor(sorted.length * 0.33)] ?? 0.25;
  const p70 = sorted[Math.floor(sorted.length * 0.7)] ?? 0.35;

  renderGroupedBarChart($("spot-chart"), data.hours, {
    mode: "grouped",
    values: (h) => [h.all_in_inc_vat],
    colors: (h) => {
      if (h.is_current) return ["#ff8000"];
      if (h.spot_ex_vat < 0 || h.all_in_inc_vat <= p33) return ["#008000"];
      if (h.all_in_inc_vat >= p70) return ["#800000"];
      return ["#000080"];
    },
    yFmt: (v) => `€${v.toFixed(2)}`,
    xLabel: (h) => (h.hour_label === "00:00" ? h.date.slice(5) : h.hour_label.slice(0, 2)),
    tooltip: (h) =>
      `<strong>${h.date} ${h.hour_label}</strong>${h.is_current ? " (NOW)" : ""}<br>` +
      `All-in: <strong>€${h.all_in_inc_vat.toFixed(4)}/kWh</strong><br>` +
      `Spot ex BTW: €${h.spot_ex_vat.toFixed(5)}<br>EB incl BTW: €${h.eb_inc_vat.toFixed(4)}`,
  });

  const winCard = (title, w) => `
    <fieldset class="groupbox">
      <legend>${title}</legend>
      ${
        w
          ? `<div class="kpi-value good">€${w.avg_all_in_inc_vat.toFixed(4)}/kWh</div>
             <div class="kpi-sub">${esc(w.start_label)} to ${esc(w.end_label)}</div>`
          : `<div class="muted">Not enough upcoming hours published yet.</div>`
      }
    </fieldset>`;
  $("spot-windows").innerHTML =
    winCard("Best Upcoming 2-Hour Window", data.best_window_2h) +
    winCard("Best Upcoming 3-Hour Window", data.best_window_3h);
}

function tariffSummary(c) {
  if (c.contract_type === "dynamic") {
    return `Spot + €${Number(c.dynamic_markup_elec_inc_vat).toFixed(4)}/kWh | €${Number(c.monthly_fee_elec_inc_vat).toFixed(2)}/mo`;
  }
  return `T1 €${Number(c.fixed_rate_t1_inc_vat).toFixed(4)} / T2 €${Number(c.fixed_rate_t2_inc_vat).toFixed(4)} | Gas €${Number(c.fixed_gas_rate_inc_vat).toFixed(3)}`;
}

function renderContractsTab(overlaps) {
  const box = $("contract-overlap-box");
  if (overlaps.length) {
    box.textContent = overlaps.join(" ");
    box.classList.remove("hidden");
  } else {
    box.classList.add("hidden");
  }

  // Contract History Table (Active timeline with realized kWh / EUR)
  $("contract-history-table").innerHTML =
    `<thead><tr>
      <th>Status</th><th>Contract</th><th>Supplier</th><th>Type</th><th>Period</th>
      <th>Tariff</th><th>Days</th><th>Elec</th><th>Gas</th><th>Total EUR</th><th>Avg / kWh</th><th></th>
    </tr></thead><tbody>` +
    (state.contractHistory.length
      ? state.contractHistory
          .map((h) => {
            const st = h.stats || {};
            const tagCls = h.timeline_state === "current" ? "" : h.timeline_state;
            return `<tr>
              <td><span class="type-tag ${tagCls}">${esc(h.timeline_state.toUpperCase())}</span></td>
              <td><strong>${esc(h.name)}</strong></td>
              <td>${esc(h.supplier || "—")}</td>
              <td>${esc(h.contract_type)}</td>
              <td>${esc(h.start_date)} to ${esc(h.end_date || "open")}</td>
              <td class="muted">${esc(tariffSummary(h))}</td>
              <td>${st.recorded_days || 0}</td>
              <td>${fmtNum(st.elec_kwh, 1)} kWh</td>
              <td>${fmtNum(st.gas_m3, 1)} m3</td>
              <td><strong>${fmtEur(st.total_supplier_eur)}</strong></td>
              <td>${st.elec_kwh > 0 ? `€${Number(st.avg_elec_eur_kwh).toFixed(4)}` : "—"}</td>
              <td>
                <button class="btn btn-sm" type="button" data-edit-id="${h.id}">Edit</button>
                <button class="btn btn-sm" type="button" data-dup-id="${h.id}">Dup</button>
              </td>
            </tr>`;
          })
          .join("")
      : `<tr><td colspan="12" class="muted" style="text-align:center;">No active contracts recorded.</td></tr>`) +
    `</tbody>`;

  // Comparison Benchmarks Table
  const comps = state.contracts.filter((c) => c.role === "comparison");
  $("comparison-contracts-table").innerHTML =
    `<thead><tr>
      <th>Contract</th><th>Supplier</th><th>Type</th><th>Period</th><th>Tariff</th><th>Fixed Fee (E/G)</th><th>Bonus</th><th></th>
    </tr></thead><tbody>` +
    (comps.length
      ? comps
          .map(
            (c) => `<tr>
              <td><strong>${esc(c.name)}</strong>${c.is_default_comparison ? ` <span class="type-tag fixed">DEFAULT</span>` : ""}</td>
              <td>${esc(c.supplier || "—")}</td>
              <td>${esc(c.contract_type)}</td>
              <td>${esc(c.start_date)} to ${esc(c.end_date || "open")}</td>
              <td class="muted">${esc(tariffSummary(c))}</td>
              <td>€${Number(c.monthly_fee_elec_inc_vat).toFixed(2)} / €${Number(c.monthly_fee_gas_inc_vat).toFixed(2)}</td>
              <td>€${Number(c.welcome_bonus_inc_vat).toFixed(0)}</td>
              <td>
                <button class="btn btn-sm" type="button" data-edit-id="${c.id}">Edit</button>
                <button class="btn btn-sm" type="button" data-dup-id="${c.id}">Dup</button>
              </td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="8" class="muted" style="text-align:center;">No comparison benchmarks.</td></tr>`) +
    `</tbody>`;

  // Audit Log Table
  $("audit-log-table").innerHTML =
    `<thead><tr><th>Timestamp (UTC)</th><th>Action</th><th>Contract</th><th>Summary</th></tr></thead><tbody>` +
    (state.auditLog.length
      ? state.auditLog
          .map(
            (a) => `<tr>
              <td>${esc(fmtTs(a.created_at))}</td>
              <td><span class="type-tag ${a.action === "deleted" || a.action === "ended" ? "past" : "fixed"}">${esc(String(a.action).toUpperCase())}</span></td>
              <td><strong>${esc(a.contract_name)}</strong></td>
              <td style="white-space:normal;text-align:left;">${esc(a.summary)}</td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="4" class="muted" style="text-align:center;">No contract changes logged yet.</td></tr>`) +
    `</tbody>`;

  $("panel-contracts").querySelectorAll("[data-edit-id]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const c = state.contracts.find((x) => x.id === Number(btn.dataset.editId));
      if (c) openContractModal(c, false);
    });
  });
  $("panel-contracts").querySelectorAll("[data-dup-id]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const c = state.contracts.find((x) => x.id === Number(btn.dataset.dupId));
      if (c) openContractModal(c, true);
    });
  });
}

async function startEndAndSwitch() {
  const actives = state.contracts.filter((c) => c.role === "active" && !c.end_date);
  const current =
    actives[0] ||
    state.contracts.find((c) => c.role === "active");
  if (!current) {
    openContractModal(null, false, { role: "active" });
    return;
  }
  const today = new Date().toISOString().slice(0, 10);
  const endDate = window.prompt(
    `End date (YYYY-MM-DD) for "${current.name}":\n(New contract starts the next day.)`,
    today
  );
  if (!endDate || !/^\d{4}-\d{2}-\d{2}$/.test(endDate.trim())) return;
  const endClean = endDate.trim();
  const payload = {
    name: current.name,
    supplier: current.supplier || "",
    contract_type: current.contract_type,
    role: current.role,
    is_default_comparison: Boolean(current.is_default_comparison),
    start_date: current.start_date,
    end_date: endClean,
    notice_days: Number(current.notice_days || 30),
    dynamic_markup_elec_inc_vat: Number(current.dynamic_markup_elec_inc_vat || 0),
    dynamic_markup_gas_inc_vat: Number(current.dynamic_markup_gas_inc_vat || 0),
    fixed_rate_t1_inc_vat: Number(current.fixed_rate_t1_inc_vat || 0),
    fixed_rate_t2_inc_vat: Number(current.fixed_rate_t2_inc_vat || 0),
    fixed_feedin_rate_inc_vat: Number(current.fixed_feedin_rate_inc_vat || 0),
    fixed_gas_rate_inc_vat: Number(current.fixed_gas_rate_inc_vat || 0),
    rates_include_eb: Boolean(current.rates_include_eb),
    monthly_fee_elec_inc_vat: Number(current.monthly_fee_elec_inc_vat || 0),
    monthly_fee_gas_inc_vat: Number(current.monthly_fee_gas_inc_vat || 0),
    welcome_bonus_inc_vat: Number(current.welcome_bonus_inc_vat || 0),
    notes: current.notes || "",
  };
  try {
    await api(`/api/contracts/${current.id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    toast(`Ended "${current.name}" on ${endClean}. Enter new contract.`);
    await loadContractsMeta();
    openContractModal(null, false, {
      role: "active",
      start_date: addDaysIso(endClean, 1),
    });
  } catch (err) {
    toast(err.message, true);
  }
}

async function loadTaxes() {
  state.taxes = await api("/api/taxes");
  $("taxes-table").innerHTML =
    `<thead><tr>
      <th>Year</th><th>BTW</th><th>EB Elec ex</th><th>EB Elec incl</th>
      <th>EB Gas ex</th><th>EB Gas incl</th><th>Credit ex</th><th>Netb. Elec</th><th>Netb. Gas</th><th></th>
    </tr></thead><tbody>` +
    state.taxes
      .map(
        (t) => `<tr data-yr="${t.year}">
          <td><strong>${t.year}</strong></td>
          <td><input class="tax-inp" data-k="vat_rate" value="${t.vat_rate}" /></td>
          <td><input class="tax-inp" data-k="eb_elec_ex_vat" value="${t.eb_elec_ex_vat}" /></td>
          <td class="muted">€${t.eb_elec_inc_vat.toFixed(5)}</td>
          <td><input class="tax-inp" data-k="eb_gas_ex_vat" value="${t.eb_gas_ex_vat}" /></td>
          <td class="muted">€${t.eb_gas_inc_vat.toFixed(5)}</td>
          <td><input class="tax-inp" data-k="tax_credit_ex_vat" value="${t.tax_credit_ex_vat}" /></td>
          <td><input class="tax-inp" data-k="netbeheer_elec_year_inc_vat" value="${t.netbeheer_elec_year_inc_vat}" /></td>
          <td><input class="tax-inp" data-k="netbeheer_gas_year_inc_vat" value="${t.netbeheer_gas_year_inc_vat}" /></td>
          <td><button class="btn btn-sm" type="button" data-save-tax="${t.year}">Save</button></td>
        </tr>`
      )
      .join("") +
    `</tbody>`;
  $("taxes-table").querySelectorAll("[data-save-tax]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const yr = btn.dataset.saveTax;
      const tr = btn.closest("tr");
      const payload = {};
      tr.querySelectorAll("input[data-k]").forEach((inp) => {
        payload[inp.dataset.k] = Number(inp.value);
      });
      try {
        await api(`/api/taxes/${yr}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        toast(`Saved NL tax rules for ${yr}`);
        await Promise.all([loadTaxes(), refreshActiveData()]);
      } catch (err) {
        toast(err.message, true);
      }
    });
  });
}

function renderPresets() {
  $("preset-buttons").innerHTML = state.presets
    .map((p) => `<button type="button" class="btn btn-sm" data-preset="${p.id}">${esc(p.label)}</button>`)
    .join("");
  $("preset-buttons").querySelectorAll("[data-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = state.presets.find((x) => x.id === btn.dataset.preset);
      if (!p) return;
      if (!$("cf-name").value) $("cf-name").value = p.label;
      $("cf-supplier").value = p.supplier || "";
      $("cf-type").value = p.contract_type || "fixed";
      if (p.dynamic_markup_elec_inc_vat != null) $("cf-dyn-e").value = p.dynamic_markup_elec_inc_vat;
      if (p.dynamic_markup_gas_inc_vat != null) $("cf-dyn-g").value = p.dynamic_markup_gas_inc_vat;
      if (p.fixed_rate_t1_inc_vat != null) $("cf-fix-t1").value = p.fixed_rate_t1_inc_vat;
      if (p.fixed_rate_t2_inc_vat != null) $("cf-fix-t2").value = p.fixed_rate_t2_inc_vat;
      if (p.fixed_gas_rate_inc_vat != null) $("cf-fix-g").value = p.fixed_gas_rate_inc_vat;
      if (p.fixed_feedin_rate_inc_vat != null) $("cf-fix-feedin").value = p.fixed_feedin_rate_inc_vat;
      if (p.rates_include_eb != null) $("cf-rates-inc-eb").checked = Boolean(p.rates_include_eb);
      if (p.monthly_fee_elec_inc_vat != null) $("cf-fee-e").value = p.monthly_fee_elec_inc_vat;
      if (p.monthly_fee_gas_inc_vat != null) $("cf-fee-g").value = p.monthly_fee_gas_inc_vat;
      if (p.welcome_bonus_inc_vat != null) $("cf-bonus").value = p.welcome_bonus_inc_vat;
      if (p.notice_days != null) $("cf-notice").value = p.notice_days;
      syncModalTypeVisibility();
    });
  });
}

function syncModalTypeVisibility() {
  const isDyn = $("cf-type").value === "dynamic";
  $("cf-dynamic-fields").classList.toggle("hidden", !isDyn);
  $("cf-fixed-fields").classList.toggle("hidden", isDyn);
}

function openContractModal(contract = null, duplicate = false, defaults = {}) {
  $("modal-title").textContent = contract ? (duplicate ? "Duplicate Contract" : "Contract Properties") : "New Contract";
  $("cf-id").value = contract && !duplicate ? String(contract.id) : "";
  $("cf-name").value = contract ? (duplicate ? `${contract.name} (Copy)` : contract.name) : "";
  $("cf-supplier").value = contract ? contract.supplier : "";
  $("cf-type").value = contract ? contract.contract_type : (defaults.contract_type || "dynamic");
  $("cf-role").value = contract ? (duplicate ? "comparison" : contract.role) : (defaults.role || "comparison");
  $("cf-start").value = contract ? contract.start_date : (defaults.start_date || new Date().toISOString().slice(0, 10));
  $("cf-end").value = contract && contract.end_date ? contract.end_date : "";
  $("cf-notice").value = contract ? contract.notice_days : 30;
  $("cf-default-comp").checked = contract && !duplicate ? Boolean(contract.is_default_comparison) : false;
  $("cf-dyn-e").value = contract ? contract.dynamic_markup_elec_inc_vat : 0.0218;
  $("cf-dyn-g").value = contract ? contract.dynamic_markup_gas_inc_vat : 0.08;
  $("cf-fix-t1").value = contract ? contract.fixed_rate_t1_inc_vat : 0.26;
  $("cf-fix-t2").value = contract ? contract.fixed_rate_t2_inc_vat : 0.275;
  $("cf-fix-g").value = contract ? contract.fixed_gas_rate_inc_vat : 1.32;
  $("cf-fix-feedin").value = contract ? contract.fixed_feedin_rate_inc_vat : 0.05;
  $("cf-rates-inc-eb").checked = contract ? Boolean(contract.rates_include_eb) : true;
  $("cf-fee-e").value = contract ? contract.monthly_fee_elec_inc_vat : 6.5;
  $("cf-fee-g").value = contract ? contract.monthly_fee_gas_inc_vat : 6.5;
  $("cf-bonus").value = contract ? contract.welcome_bonus_inc_vat : 0;
  $("cf-notes").value = contract ? contract.notes : "";
  $("cf-delete-btn").classList.toggle("hidden", !contract || duplicate);
  syncModalTypeVisibility();
  $("contract-modal").classList.remove("hidden");
}

function closeContractModal() {
  $("contract-modal").classList.add("hidden");
}

async function loadBackups() {
  const data = await api("/api/backups");
  $("backup-policy-sub").textContent = `Retention: ${data.retention_policy}`;
  const latest = data.latest;
  const ha = data.home_assistant_backups;
  const timer = data.timer || {};
  const mirror = data.pi_offsite_mirror || {};
  const secondCard = data.cloud_mode
    ? {
        label: "Off-Cloud Pi Mirror",
        value: mirror.last_pull_ts ? "Verified" : "Pending",
        cls: mirror.last_pull_ts ? "good" : "warn",
        sub: mirror.last_pull_ts ? `Pulled ${relTime(mirror.last_pull_ts)}` : "Nightly 03:15 Pi pull",
      }
    : {
        label: "Backup Timer",
        value: timer.active ? "Active" : timer.state || "Inactive",
        cls: timer.active ? "good" : "warn",
        sub: timer.next_run ? `Next: ${timer.next_run}` : "systemd timer",
      };
  renderKpis($("backup-kpis"), [
    {
      label: "Vault Snapshots",
      value: String(data.snapshot_count),
      sub: latest ? `Latest: ${(latest.archive_size_bytes / 1024).toFixed(0)} KB (${latest.integrity_check || "ok"})` : "Generated on demand",
    },
    secondCard,
    {
      label: "Local Staging Mirror",
      value: data.mirror_exists ? "Ready" : "Ephemeral",
      sub: data.mirror_size_bytes ? `${(data.mirror_size_bytes / 1024).toFixed(0)} KB` : "Postgres persistent",
    },
    {
      label: "Home Assistant Backup",
      value: ha.latest ? `${ha.latest.age_days}d old` : "Missing",
      cls: ha.warning ? "warn" : "good",
      sub: ha.latest ? `${ha.latest.size_mib} MiB (${ha.count} file)` : ha.warning || "",
    },
  ]);

  $("btn-dl-latest").href = latest
    ? `/api/backups/download/${encodeURIComponent(latest.archive_name)}`
    : "/api/backups/download/latest";

  $("backup-paths").innerHTML =
    `<div>Vault: <code>${esc(data.backups_dir)}</code></div>` +
    `<div>Mirror: <code>${esc(data.mirror_dir)}</code></div>` +
    `<div>Pi Archive: <code>${esc(mirror.archive_name || "—")}</code></div>`;

  $("backups-table").innerHTML =
    `<thead><tr><th>Snapshot</th><th>Reason</th><th>Rows</th><th>Size</th><th>SHA-256</th><th></th></tr></thead><tbody>` +
    ((data.snapshots || []).length
      ? (data.snapshots || [])
          .map(
            (s) => `<tr>
              <td>${esc(s.archive_name)}</td>
              <td>${esc(s.reason || "—")}</td>
              <td>${s.counts ? `${s.counts.hourly_usage}/${s.counts.spot_prices}` : "—"}</td>
              <td>${((s.archive_size_bytes || 0) / 1024).toFixed(0)} KB</td>
              <td class="muted">${esc((s.archive_sha256 || "").slice(0, 12))}</td>
              <td><a class="btn btn-sm" href="/api/backups/download/${encodeURIComponent(s.archive_name)}">Save</a></td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="6" class="muted" style="text-align:center;">Click "Create Backup Now" or "Download Latest .tar.gz" to export from Postgres.</td></tr>`) +
    `</tbody>`;

  $("ha-backup-box").innerHTML = ha.latest
    ? `<div class="breakdown-row"><span>Directory</span><strong>${esc(ha.path)}</strong></div>
       <div class="breakdown-row"><span>Latest file</span><strong>${esc(ha.latest.filename)}</strong></div>
       <div class="breakdown-row"><span>Size</span><strong>${ha.latest.size_mib} MiB</strong></div>
       <div class="breakdown-row"><span>Modified</span><strong>${esc(ha.latest.modified_at.slice(0, 19).replace("T", " "))}</strong></div>
       ${ha.warning ? `<div class="warn-banner">${esc(ha.warning)}</div>` : `<div class="good" style="margin-top:4px;">OK: Recent HA backup present.</div>`}`
    : `<div class="warn-banner">${esc(ha.warning || "No HA backups detected")}</div>`;
}

async function refreshActiveData() {
  if (state.tab === "monthly") await loadMonthly();
  else if (state.tab === "daily") await loadDaily();
  else if (state.tab === "yearly") await loadYearly();
  else if (state.tab === "spot") await loadSpot();
  else if (state.tab === "contracts") {
    await loadContractsMeta();
    await loadTaxes();
  } else if (state.tab === "backups") await loadBackups();
}

function switchTab(tabName) {
  state.tab = tabName;
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === tabName));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `panel-${tabName}`));
  refreshActiveData().catch((err) => toast(err.message, true));
}

function updateClock() {
  const now = new Date();
  $("tray-clock").textContent = now.toTimeString().slice(0, 5);
}

function wireEvents() {
  document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => switchTab(t.dataset.tab)));
  document.querySelectorAll("[data-jump-tab]").forEach((b) =>
    b.addEventListener("click", () => switchTab(b.dataset.jumpTab))
  );

  $("btn-max").addEventListener("click", () => $("main-window").classList.toggle("maximized"));
  $("btn-min").addEventListener("click", () => $("main-window").classList.toggle("hidden"));
  $("btn-close-win").addEventListener("click", () => toast("Use Sign Out to exit session."));
  $("btn-start").addEventListener("click", () => $("main-window").classList.remove("hidden"));

  $("scope-toggle").querySelectorAll("button").forEach((b) =>
    b.addEventListener("click", () => {
      state.scope = b.dataset.scope;
      $("scope-toggle").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      refreshActiveData().catch((e) => toast(e.message, true));
    })
  );

  $("bill-toggle").querySelectorAll("button").forEach((b) =>
    b.addEventListener("click", () => {
      state.billMode = b.dataset.bill;
      $("bill-toggle").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      refreshActiveData().catch((e) => toast(e.message, true));
    })
  );

  $("compare-select").addEventListener("change", (e) => {
    state.compareId = Number(e.target.value);
    refreshActiveData().catch((err) => toast(err.message, true));
  });

  $("monthly-chart-mode").querySelectorAll("button").forEach((b) =>
    b.addEventListener("click", () => {
      state.monthlyChartMode = b.dataset.mode;
      $("monthly-chart-mode").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      renderMonthlyChart();
    })
  );

  $("daily-chart-mode").querySelectorAll("button").forEach((b) =>
    b.addEventListener("click", () => {
      state.dailyChartMode = b.dataset.mode;
      $("daily-chart-mode").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      renderDailyChart();
    })
  );

  $("daily-month-select").addEventListener("change", (e) => {
    state.dailyMonth = e.target.value;
    loadDaily().catch((err) => toast(err.message, true));
  });

  $("close-day-drill").addEventListener("click", () => $("day-drill-card").classList.add("hidden"));

  $("btn-sync").addEventListener("click", async () => {
    $("btn-sync").disabled = true;
    try {
      const res = await api("/api/sync", { method: "POST" });
      toast(`Synced ${res.ha_sync.total_hours}h usage & ${res.price_sync.elec_rows} spot prices.`);
      await Promise.all([loadLive(), refreshActiveData()]);
    } catch (err) {
      toast(`Sync failed: ${err.message}`, true);
    } finally {
      $("btn-sync").disabled = false;
    }
  });

  $("btn-logout").addEventListener("click", async () => {
    await fetch("/api/auth/logout", { method: "POST" });
    window.location.href = "/login";
  });

  $("btn-new-contract").addEventListener("click", () => openContractModal(null, false));
  $("btn-end-switch").addEventListener("click", startEndAndSwitch);
  $("btn-end-switch-2").addEventListener("click", startEndAndSwitch);
  $("modal-close").addEventListener("click", closeContractModal);
  $("cf-cancel-btn").addEventListener("click", closeContractModal);
  $("cf-type").addEventListener("change", syncModalTypeVisibility);

  $("contract-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = $("cf-id").value;
    const payload = {
      name: $("cf-name").value.trim(),
      supplier: $("cf-supplier").value.trim(),
      contract_type: $("cf-type").value,
      role: $("cf-role").value,
      is_default_comparison: $("cf-default-comp").checked,
      start_date: $("cf-start").value,
      end_date: $("cf-end").value || null,
      notice_days: Number($("cf-notice").value || 30),
      dynamic_markup_elec_inc_vat: Number($("cf-dyn-e").value || 0),
      dynamic_markup_gas_inc_vat: Number($("cf-dyn-g").value || 0),
      fixed_rate_t1_inc_vat: Number($("cf-fix-t1").value || 0),
      fixed_rate_t2_inc_vat: Number($("cf-fix-t2").value || 0),
      fixed_gas_rate_inc_vat: Number($("cf-fix-g").value || 0),
      fixed_feedin_rate_inc_vat: Number($("cf-fix-feedin").value || 0),
      rates_include_eb: $("cf-rates-inc-eb").checked,
      monthly_fee_elec_inc_vat: Number($("cf-fee-e").value || 0),
      monthly_fee_gas_inc_vat: Number($("cf-fee-g").value || 0),
      welcome_bonus_inc_vat: Number($("cf-bonus").value || 0),
      notes: $("cf-notes").value.trim(),
    };
    try {
      const res = await api(id ? `/api/contracts/${id}` : "/api/contracts", {
        method: id ? "PUT" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      closeContractModal();
      toast(res.overlap_warnings?.length ? res.overlap_warnings[0] : "Contract saved.");
      await Promise.all([loadContractsMeta(), loadLive(), refreshActiveData()]);
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("cf-delete-btn").addEventListener("click", async () => {
    const id = $("cf-id").value;
    if (!id) return;
    try {
      await api(`/api/contracts/${id}`, { method: "DELETE" });
      closeContractModal();
      toast("Contract deleted.");
      await Promise.all([loadContractsMeta(), loadLive(), refreshActiveData()]);
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("btn-backup-now").addEventListener("click", async () => {
    $("btn-backup-now").disabled = true;
    try {
      const res = await api("/api/backups/run", { method: "POST" });
      toast(`Backup created: ${res.archive_name}`);
      await Promise.all([loadLive(), loadBackups()]);
    } catch (err) {
      toast(`Backup failed: ${err.message}`, true);
    } finally {
      $("btn-backup-now").disabled = false;
    }
  });

  $("restore-file-input").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const buf = await file.arrayBuffer();
      const res = await api("/api/backups/restore", {
        method: "POST",
        headers: { "Content-Type": "application/gzip" },
        body: buf,
      });
      toast(`Restored (safety copy: ${res.pre_restore_backup})`);
      await Promise.all([loadContractsMeta(), loadLive(), loadBackups()]);
    } catch (err) {
      toast(`Restore failed: ${err.message}`, true);
    } finally {
      e.target.value = "";
    }
  });
}

async function init() {
  updateClock();
  setInterval(updateClock, 30000);
  wireEvents();
  try {
    await loadContractsMeta();
    await Promise.all([loadLive(), loadMonthly()]);
    setInterval(loadLive, 30000);
  } catch (err) {
    toast(`Startup error: ${err.message}`, true);
  }
}

init();
