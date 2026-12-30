"use strict";

const state = {
  tab: "overview",
  period: "monthly",
  scope: "elec",
  billMode: "supplier",
  compareId: null,
  monthlyChartMode: "cost",
  dailyChartMode: "cost",
  dailyMonth: "last30",
  drilledFromMonthly: false,
  drillView: "chart",
  spotSort: "time",
  spotDayFilter: "upcoming",
  cloudMode: null,
  lastLiveFetchTs: 0,
  liveTimerId: null,
  contracts: [],
  contractHistory: [],
  auditLog: [],
  presets: [],
  taxes: [],
  activeContract: null,
  lastOverview: null,
  lastSpot: null,
  lastDayDetail: null,
  pendingRestoreFile: null,
  deleteConfirmArmed: false,
};

const $ = (id) => document.getElementById(id);

function fmtNum(v, d = 1) {
  if (v == null || Number.isNaN(Number(v))) return "—";
  return Number(v).toLocaleString("en-US", {
    minimumFractionDigits: d,
    maximumFractionDigits: d,
  });
}

function fmtEur(v, d = 2) {
  if (v == null || Number.isNaN(Number(v))) return "—";
  const n = Number(v);
  const abs = Math.abs(n).toLocaleString("en-US", {
    minimumFractionDigits: d,
    maximumFractionDigits: d,
  });
  return n < 0 ? `-€${abs}` : `€${abs}`;
}

function fmtUnit(v, unit) {
  if (v == null || Number.isNaN(Number(v))) return "—";
  return `€${Number(v).toFixed(4)}/${unit}`;
}

function esc(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function unitLabel() {
  return state.scope === "gas" ? "m³" : "kWh";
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

function addDaysIso(dateStr, days) {
  const d = new Date(`${dateStr}T12:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

function formatWindowShort(w, todayDate) {
  if (!w) return "—";
  const startParts = String(w.start_label || "").split(" ");
  const endParts = String(w.end_label || "").split(" ");
  const dayPrefix = startParts[0] && todayDate && startParts[0] !== todayDate ? "Tmrw " : "";
  const sTime = startParts[1] || w.start_label;
  const eTime = endParts[1] || w.end_label;
  return `${dayPrefix}${sTime}–${eTime}`;
}

function classifyPrice(allIn, avg, spotEx) {
  if (spotEx != null && spotEx < 0) return { label: "NEGATIVE", cls: "cheap" };
  if (avg == null || allIn == null) return { label: "NORMAL", cls: "normal" };
  if (allIn <= avg * 0.9) return { label: "CHEAP", cls: "cheap" };
  if (allIn >= avg * 1.12) return { label: "PEAK", cls: "peak" };
  return { label: "NORMAL", cls: "normal" };
}

function fmtDiffBadge(diff, pct) {
  if (diff == null || Math.abs(diff) < 0.005) {
    return `<span class="muted">Same (€0.00)</span>`;
  }
  const pctTxt = pct != null && Number.isFinite(pct) ? ` (${Math.abs(pct).toFixed(1)}%)` : "";
  if (diff > 0) {
    return `<span class="good">Saved ${fmtEur(diff)}${pctTxt}</span>`;
  }
  return `<span class="bad">+${fmtEur(Math.abs(diff))} pricier${pctTxt}</span>`;
}

function toast(msg, isError = false) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.toggle("error", isError);
  el.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.add("hidden"), 3800);
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  if (res.status === 401) {
    window.location.href = "/login";
    throw new Error("Session expired");
  }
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
  const x = Math.min(window.innerWidth - 280, evt.clientX + 14);
  const y = Math.min(window.innerHeight - 140, evt.clientY + 14);
  tip.style.left = `${Math.max(8, x)}px`;
  tip.style.top = `${Math.max(8, y)}px`;
}

function hideTooltip() {
  $("chart-tooltip").classList.add("hidden");
}

function svgEl(tag, attrs = {}) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) {
    el.setAttribute(k, String(v));
  }
  return el;
}

/* ==================== CHARTS ==================== */

function renderGroupedBarChart(container, series, opts) {
  container.innerHTML = "";
  if (!series || !series.length) {
    container.innerHTML = `<div class="muted" style="padding:36px;text-align:center;">No records for this period yet.</div>`;
    return;
  }

  const width = Math.max(container.clientWidth || 720, 480);
  const height = opts.height || 250;
  const pad = { top: 18, right: 16, bottom: 36, left: 58 };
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
  if (opts.refLine != null) {
    if (opts.refLine > maxVal) maxVal = opts.refLine;
    if (opts.refLine < minVal) minVal = opts.refLine;
  }
  if (opts.mode === "stacked") {
    maxVal = Math.max(0.01, ...series.map((s) => opts.values(s).reduce((a, b) => a + b, 0)));
    minVal = 0;
  }
  const range = Math.max(0.01, maxVal - minVal) * 1.14;
  const yMax = maxVal >= 0 ? minVal + range : 0;
  const yMin = minVal < 0 ? minVal * 1.14 : 0;
  const yScale = (val) => pad.top + ((yMax - val) / (yMax - yMin || 1)) * plotH;
  const yZero = yScale(0);

  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}` });

  svg.appendChild(
    svgEl("rect", {
      x: pad.left,
      y: pad.top,
      width: plotW,
      height: plotH,
      fill: "#ffffff",
      stroke: "#000000",
      "stroke-width": 1,
    })
  );

  for (let i = 0; i <= 4; i++) {
    const val = yMin + ((yMax - yMin) * i) / 4;
    const y = yScale(val);
    svg.appendChild(
      svgEl("line", {
        x1: pad.left,
        y1: y,
        x2: width - pad.right,
        y2: y,
        stroke: "#d0d0d0",
        "stroke-dasharray": "3 3",
        "stroke-width": 1,
      })
    );
    const t = svgEl("text", {
      x: pad.left - 6,
      y: y + 3.5,
      fill: "#000000",
      "font-size": 10.5,
      "text-anchor": "end",
    });
    t.textContent = opts.yFmt(val);
    svg.appendChild(t);
  }

  if (yMin < 0) {
    svg.appendChild(
      svgEl("line", {
        x1: pad.left,
        y1: yZero,
        x2: width - pad.right,
        y2: yZero,
        stroke: "#000000",
        "stroke-width": 1,
      })
    );
  }

  const slotW = plotW / series.length;
  const labelEvery = Math.max(1, Math.ceil(series.length / 12));

  if (opts.dividerIdx != null && opts.dividerIdx > 0 && opts.dividerIdx < series.length) {
    const dx = pad.left + opts.dividerIdx * slotW;
    svg.appendChild(
      svgEl("line", {
        x1: dx,
        y1: pad.top,
        x2: dx,
        y2: pad.top + plotH,
        stroke: "#000080",
        "stroke-dasharray": "4 3",
        "stroke-width": 1.2,
      })
    );
    if (opts.dividerLabel) {
      const dt = svgEl("text", {
        x: dx + 5,
        y: pad.top + 12,
        fill: "#000080",
        "font-size": 10.5,
        "font-weight": 700,
      });
      dt.textContent = opts.dividerLabel;
      svg.appendChild(dt);
    }
  }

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
        svg.appendChild(
          svgEl("rect", {
            x: cx - bw / 2,
            y: Math.min(y0, y1),
            width: bw,
            height: Math.max(1, Math.abs(y1 - y0)),
            fill: colors[vi],
            stroke: "#000000",
            "stroke-width": 0.75,
          })
        );
      });
    } else {
      const gap = 2;
      const n = vals.length;
      const bw = Math.max(3, Math.min(24, (slotW * 0.74 - gap * (n - 1)) / n));
      const totalW = n * bw + (n - 1) * gap;
      vals.forEach((v, vi) => {
        const yVal = yScale(v);
        svg.appendChild(
          svgEl("rect", {
            x: cx - totalW / 2 + vi * (bw + gap),
            y: Math.min(yVal, yZero),
            width: bw,
            height: Math.max(1, Math.abs(yZero - yVal)),
            fill: colors[vi],
            stroke: "#000000",
            "stroke-width": 0.75,
          })
        );
      });
    }

    if (opts.highlightNow && opts.highlightNow(item)) {
      const nt = svgEl("text", {
        x: cx,
        y: pad.top - 4,
        fill: "#cc5500",
        "font-size": 9.5,
        "font-weight": 700,
        "text-anchor": "middle",
      });
      nt.textContent = "NOW";
      svg.appendChild(nt);
    }

    const hit = svgEl("rect", {
      x: pad.left + idx * slotW,
      y: pad.top,
      width: slotW,
      height: plotH,
      fill: "transparent",
      class: opts.onClick ? "bar-hit" : "",
    });
    hit.addEventListener("mousemove", (e) => showTooltip(e, opts.tooltip(item)));
    hit.addEventListener("mouseleave", hideTooltip);
    if (opts.onClick) hit.addEventListener("click", () => opts.onClick(item));
    svg.appendChild(hit);

    if (idx % labelEvery === 0 || idx === series.length - 1) {
      const tx = svgEl("text", {
        x: cx,
        y: height - 13,
        fill: "#000000",
        "font-size": 10.5,
        "text-anchor": "middle",
      });
      tx.textContent = opts.xLabel(item);
      svg.appendChild(tx);
    }
  });

  if (opts.refLine != null) {
    const ry = yScale(opts.refLine);
    svg.appendChild(
      svgEl("line", {
        x1: pad.left,
        y1: ry,
        x2: width - pad.right,
        y2: ry,
        stroke: "#333333",
        "stroke-dasharray": "5 3",
        "stroke-width": 1.4,
      })
    );
    if (opts.refLabel) {
      const rt = svgEl("text", {
        x: width - pad.right - 4,
        y: ry - 4,
        fill: "#333333",
        "font-size": 10,
        "font-weight": 700,
        "text-anchor": "end",
      });
      rt.textContent = opts.refLabel;
      svg.appendChild(rt);
    }
  }

  container.appendChild(svg);
}

function renderDayDrillChart(container, hours, scope) {
  container.innerHTML = "";
  if (!hours || !hours.length) {
    container.innerHTML = `<div class="muted" style="padding:24px;text-align:center;">No hourly records for this day.</div>`;
    return;
  }
  const width = Math.max(container.clientWidth || 720, 480);
  const height = 215;
  const pad = { top: 14, right: 58, bottom: 30, left: 48 };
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
  svg.appendChild(
    svgEl("rect", {
      x: pad.left,
      y: pad.top,
      width: plotW,
      height: plotH,
      fill: "#ffffff",
      stroke: "#000000",
      "stroke-width": 1,
    })
  );
  const slotW = plotW / hours.length;
  const bw = Math.max(4, Math.min(20, slotW * 0.62));

  for (let i = 0; i <= 3; i++) {
    const val = (maxU * i) / 3;
    const y = yU(val);
    svg.appendChild(
      svgEl("line", {
        x1: pad.left,
        y1: y,
        x2: width - pad.right,
        y2: y,
        stroke: "#d0d0d0",
        "stroke-dasharray": "3 3",
        "stroke-width": 1,
      })
    );
    const lt = svgEl("text", {
      x: pad.left - 5,
      y: y + 3,
      fill: "#000000",
      "font-size": 10,
      "text-anchor": "end",
    });
    lt.textContent = val.toFixed(1);
    svg.appendChild(lt);

    const pv = minP + ((maxP - minP) * i) / 3;
    const rt = svgEl("text", {
      x: width - pad.right + 5,
      y: y + 3,
      fill: "#000000",
      "font-size": 10,
      "text-anchor": "start",
    });
    rt.textContent = `€${pv.toFixed(2)}`;
    svg.appendChild(rt);
  }

  let dynPath = "";
  let compPath = "";
  hours.forEach((h, i) => {
    const cx = pad.left + i * slotW + slotW / 2;
    const u = scope === "gas" ? h.gas_m3 : h.elec_total_kwh;
    svg.appendChild(
      svgEl("rect", {
        x: cx - bw / 2,
        y: yU(u),
        width: bw,
        height: Math.max(1, pad.top + plotH - yU(u)),
        fill: h.is_partial ? "#808080" : "#008080",
        stroke: "#000000",
        "stroke-width": 0.75,
      })
    );
    dynPath += `${i === 0 ? "M" : "L"}${cx},${yP(h.active_unit_inc)} `;
    compPath += `${i === 0 ? "M" : "L"}${cx},${yP(h.comp_unit_inc)} `;

    if (i % 3 === 0 || i === hours.length - 1) {
      const tx = svgEl("text", {
        x: cx,
        y: height - 10,
        fill: "#000000",
        "font-size": 10,
        "text-anchor": "middle",
      });
      tx.textContent = h.hour_label.slice(0, 2);
      svg.appendChild(tx);
    }

    const hit = svgEl("rect", {
      x: pad.left + i * slotW,
      y: pad.top,
      width: slotW,
      height: plotH,
      fill: "transparent",
    });
    hit.addEventListener("mousemove", (e) => {
      const uTxt =
        scope === "gas" ? `${h.gas_m3.toFixed(3)} m³` : `${h.elec_total_kwh.toFixed(3)} kWh`;
      const diff = h.comp_cost - h.active_cost;
      showTooltip(
        e,
        `<strong>${h.hour_label}</strong>${h.is_partial ? " (partial)" : ""}<br>` +
          `Usage: ${uTxt}<br>` +
          `Your cost: ${fmtEur(h.active_cost, 3)} (€${h.active_unit_inc.toFixed(4)}/${unitLabel()})<br>` +
          `Compare: ${fmtEur(h.comp_cost, 3)} (€${h.comp_unit_inc.toFixed(4)}/${unitLabel()})<br>` +
          `Diff: ${diff >= 0 ? `Saved ${fmtEur(diff, 3)}` : `+${fmtEur(Math.abs(diff), 3)} pricier`}`
      );
    });
    hit.addEventListener("mouseleave", hideTooltip);
    svg.appendChild(hit);
  });

  svg.appendChild(svgEl("path", { d: dynPath, fill: "none", stroke: "#000080", "stroke-width": 2 }));
  svg.appendChild(
    svgEl("path", {
      d: compPath,
      fill: "none",
      stroke: "#990000",
      "stroke-width": 1.8,
      "stroke-dasharray": "5 3",
    })
  );
  container.appendChild(svg);
}

function renderKpis(container, cards) {
  container.innerHTML = cards
    .map(
      (c) => `
      <div class="kpi-card">
        <div class="kpi-label">${esc(c.label)}</div>
        <div class="kpi-value ${c.cls || ""}">${c.htmlValue ? c.htmlValue : esc(c.value)}</div>
        <div class="kpi-sub">${esc(c.sub || "")}</div>
      </div>`
    )
    .join("");
}

/* ==================== LIVE GLANCE STRIP ==================== */

async function loadLive() {
  try {
    const data = await api("/api/live");
    state.cloudMode = Boolean(data.cloud_mode);
    state.lastLiveFetchTs = Date.now();
    state.activeContract = data.active_contract;

    const cp = data.current_price;
    if (cp) {
      const tier = classifyPrice(cp.all_in_inc_vat, data.avg_today_all_in, cp.spot_ex_vat);
      $("gl-price").innerHTML =
        `<span>€${cp.all_in_inc_vat.toFixed(3)}/kWh</span>` +
        `<span class="type-tag ${tier.cls}">${tier.label}</span>`;
      $("gl-price-sub").textContent =
        data.avg_today_all_in != null
          ? `Today avg €${data.avg_today_all_in.toFixed(3)}/kWh · Click for 48h`
          : "All-in incl. BTW & EB · Click for 48h";
    } else {
      $("gl-price").textContent = "—";
      $("gl-price-sub").textContent = "Click Refresh to fetch spot prices";
    }

    const w2 = data.best_window_2h;
    const todayDate = data.today?.date;
    if (w2) {
      $("gl-win").textContent = formatWindowShort(w2, todayDate);
      const saveVsNow = cp ? cp.all_in_inc_vat - w2.avg_all_in_inc_vat : null;
      const saveTxt =
        saveVsNow != null && saveVsNow > 0.01 ? ` · saves €${saveVsNow.toFixed(2)}/kWh` : "";
      $("gl-win-sub").textContent = `€${w2.avg_all_in_inc_vat.toFixed(3)}/kWh avg${saveTxt}`;
    } else {
      $("gl-win").textContent = "Pending";
      $("gl-win-sub").textContent = "Tomorrow's prices publish ~14:00";
    }

    const td = data.today || {};
    $("gl-today").textContent = `${fmtNum(td.elec_kwh, 1)} kWh · ${fmtEur(td.elec_cost_eur)}`;
    const watts = data.p1?.power_consumed_w;
    if (watts != null) {
      $("gl-today-sub").textContent = data.cloud_mode
        ? `Last reading: ${watts} W (${relTime(data.last_ha_sync)})`
        : `Live meter: ${watts} W`;
    } else {
      $("gl-today-sub").textContent =
        td.gas_m3 > 0 ? `Gas today: ${fmtNum(td.gas_m3, 2)} m³` : `Synced ${relTime(data.last_ha_sync)}`;
    }

    const ac = data.active_contract;
    if (ac) {
      $("gl-contract").innerHTML =
        `<span>${esc(ac.name)}</span>` +
        `<span class="type-tag ${ac.contract_type}">${esc(ac.contract_type.toUpperCase())}</span>`;
      $("gl-contract-sub").textContent = ac.end_date
        ? `Ends ${ac.end_date} (${ac.days_left >= 0 ? `${ac.days_left}d left` : "ended"})`
        : `Open-ended · ${ac.elapsed_days}d active (${ac.notice_days}d notice)`;
    }

    $("btn-logout").classList.toggle("hidden", !data.auth_enabled);
    $("btn-sync").textContent = data.cloud_mode ? "↻ Refresh Prices" : "↻ Sync Now";
    $("sb-sync").textContent = `Meter push: ${relTime(data.last_ha_sync)}`;
    $("sb-prices").textContent = `Spot prices: ${relTime(data.last_price_sync)}`;
    $("sb-backup").textContent = `Backup: ${relTime(data.last_backup)}`;
    $("sb-mode").textContent = data.cloud_mode
      ? "Cloud mode (auto-sleep friendly)"
      : "Local Home Assistant mode";

    const warn = $("global-warning");
    if (data.contract_overlap_warnings && data.contract_overlap_warnings.length) {
      warn.textContent = data.contract_overlap_warnings.join(" ");
      warn.classList.remove("hidden");
    } else {
      warn.classList.add("hidden");
    }

    if (!data.cloud_mode && !state.liveTimerId) {
      state.liveTimerId = setInterval(() => {
        if (document.visibilityState === "visible") loadLive();
      }, 30000);
    }

    renderCurrentContractCard();
  } catch (err) {
    $("sb-mode").textContent = `Connection issue: ${err.message}`;
  }
}

/* ==================== TAB 1: COSTS & USAGE ==================== */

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

function updateOverviewPeriodUI() {
  $("period-toggle").querySelectorAll("button").forEach((b) => {
    b.classList.toggle("active", b.dataset.period === state.period);
  });
  $("daily-month-select").classList.toggle("hidden", state.period !== "daily");
  $("overview-series-section").classList.toggle("hidden", state.period === "yearly");
  $("overview-yearly-section").classList.toggle("hidden", state.period !== "yearly");
  $("btn-back-monthly").classList.toggle(
    "hidden",
    !(state.period === "daily" && state.drilledFromMonthly)
  );
  if (state.period !== "daily") {
    $("day-drill-card").classList.add("hidden");
  }

  const cm = $("chart-mode-toggle");
  if (state.period === "daily") {
    cm.innerHTML = [
      ["cost", "Cost (€)"],
      ["cumulative", "Running Savings"],
      ["usage", "Usage"],
    ]
      .map(
        ([m, lbl]) =>
          `<button type="button" class="btn btn-sm ${state.dailyChartMode === m ? "active" : ""}" data-cmode="${m}">${lbl}</button>`
      )
      .join("");
  } else {
    cm.innerHTML = [
      ["cost", "Cost (€)"],
      ["usage", "Usage"],
    ]
      .map(
        ([m, lbl]) =>
          `<button type="button" class="btn btn-sm ${state.monthlyChartMode === m ? "active" : ""}" data-cmode="${m}">${lbl}</button>`
      )
      .join("");
  }
  cm.querySelectorAll("button").forEach((b) =>
    b.addEventListener("click", () => {
      if (state.period === "daily") state.dailyChartMode = b.dataset.cmode;
      else state.monthlyChartMode = b.dataset.cmode;
      cm.querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      renderOverviewChart();
    })
  );
}

function renderVerdict(data) {
  const s = data.summary;
  const activeName = data.active_contract.name;
  const compName = data.comparison_contract.name;
  const sameContract = data.active_contract.id === data.comparison_contract.id;
  const box = $("verdict-box");
  box.classList.remove("verdict-good", "verdict-bad");

  const basisTxt = state.billMode === "full_bill" ? "Full NL bill" : "Supplier rates";
  const periodTxt =
    state.period === "daily"
      ? state.dailyMonth === "last30"
        ? `the last ${s.days} days`
        : `${state.dailyMonth} (${s.days} days)`
      : `${s.days} recorded days`;

  if (!s.days) {
    $("verdict-headline").textContent = "No usage data recorded for this period yet.";
    $("verdict-detail").textContent = "Wait for your P1 meter sync or pick another period.";
    $("verdict-side").innerHTML = "";
    return;
  }

  if (sameContract) {
    $("verdict-headline").textContent = `Showing ${activeName} (${fmtEur(s.active_cost)} over ${periodTxt})`;
    $("verdict-detail").textContent =
      "Pick a fixed offer in 'Compare to' above to see whether dynamic pricing is saving you money.";
  } else if (s.diff >= 0.005) {
    box.classList.add("verdict-good");
    $("verdict-headline").textContent = `You saved ${fmtEur(s.diff)} (${Math.abs(s.diff_pct).toFixed(1)}%) on ${activeName}`;
    $("verdict-detail").textContent = `Compared to ${compName} over ${periodTxt} · ${basisTxt}.`;
  } else if (s.diff <= -0.005) {
    box.classList.add("verdict-bad");
    $("verdict-headline").textContent = `${activeName} cost ${fmtEur(Math.abs(s.diff))} more (+${Math.abs(s.diff_pct).toFixed(1)}%)`;
    $("verdict-detail").textContent = `Compared to ${compName} over ${periodTxt} · ${basisTxt}.`;
  } else {
    $("verdict-headline").textContent = `Same total cost as ${compName} over ${periodTxt}`;
    $("verdict-detail").textContent = `${basisTxt} · ${fmtEur(s.active_cost)} total.`;
  }

  if (s.breakeven_fixed_kwh != null && state.scope !== "gas") {
    $("verdict-side").innerHTML = `
      <div class="verdict-side-label">Break-Even Fixed Rate</div>
      <div class="verdict-side-val">€${s.breakeven_fixed_kwh.toFixed(4)}/kWh</div>
      <div class="verdict-side-sub">A fixed offer below this beats dynamic</div>`;
  } else if (state.scope === "gas" && s.active_avg_unit != null) {
    $("verdict-side").innerHTML = `
      <div class="verdict-side-label">Your Avg Gas Rate</div>
      <div class="verdict-side-val">€${s.active_avg_unit.toFixed(4)}/m³</div>
      <div class="verdict-side-sub">Compare avg: ${fmtUnit(s.comp_avg_unit, "m³")}</div>`;
  } else {
    $("verdict-side").innerHTML = "";
  }
}

function renderOverviewKpis(data) {
  const s = data.summary;
  const u = unitLabel();
  const usageMain =
    state.scope === "gas"
      ? `${fmtNum(s.gas_m3, 1)} m³`
      : state.scope === "both"
        ? `${fmtNum(s.elec_total_kwh, 0)} kWh + ${fmtNum(s.gas_m3, 0)} m³`
        : `${fmtNum(s.elec_total_kwh, 1)} kWh`;
  const usageSub =
    state.scope === "gas"
      ? `${s.days} days recorded`
      : `Off-peak T1: ${fmtNum(s.elec_t1_kwh, 0)} · Peak T2: ${fmtNum(s.elec_t2_kwh, 0)} kWh`;

  renderKpis($("overview-kpis"), [
    {
      label: `Your Cost (${data.active_contract.name})`,
      value: fmtEur(s.active_cost),
      sub: `Average ${fmtUnit(s.active_avg_unit, u)}`,
    },
    {
      label: `If On ${data.comparison_contract.name}`,
      value: fmtEur(s.comp_cost),
      sub: `Average ${fmtUnit(s.comp_avg_unit, u)}`,
    },
    {
      label: `Total Usage (${s.days} days)`,
      value: usageMain,
      sub: usageSub,
    },
  ]);
}

async function loadOverview() {
  updateOverviewPeriodUI();
  const extra = state.period === "daily" ? `month=${state.dailyMonth || "last30"}` : "";
  const data = await api(buildOverviewUrl(state.period, extra));
  state.lastOverview = data;

  if (data.available_months && data.available_months.length) {
    const dSel = $("daily-month-select");
    const curVal = state.dailyMonth || "last30";
    dSel.innerHTML =
      `<option value="last30">Last 30 Days</option>` +
      data.available_months.map((m) => `<option value="${m}">${m}</option>`).join("");
    dSel.value = data.available_months.includes(curVal) ? curVal : "last30";
    state.dailyMonth = dSel.value;
  }

  const csvBase =
    `/api/export/csv?granularity=${state.period}&scope=${state.scope}&bill_mode=${state.billMode}` +
    (state.compareId ? `&compare_id=${state.compareId}` : "");
  $("overview-csv-link").href = csvBase;
  $("yearly-csv-link").href =
    `/api/export/csv?granularity=yearly&scope=${state.scope}&bill_mode=${state.billMode}` +
    (state.compareId ? `&compare_id=${state.compareId}` : "");

  renderVerdict(data);
  renderOverviewKpis(data);

  if (state.period === "yearly") {
    renderYearlySection(data);
  } else {
    if (state.period === "monthly") {
      $("overview-chart-legend").textContent = "Monthly Comparison";
      $("overview-table-legend").textContent = "Monthly Breakdown (click a row for daily view)";
      $("chart-click-hint").textContent = "Click any month to zoom into days";
    } else {
      const pLabel = state.dailyMonth === "last30" ? "Last 30 Days" : state.dailyMonth;
      $("overview-chart-legend").textContent = `Daily Comparison — ${pLabel}`;
      $("overview-table-legend").textContent = `Daily Breakdown — ${pLabel} (click a day for 24h detail)`;
      $("chart-click-hint").textContent = "Click any day for 24-hour detail";
    }
    renderOverviewChart();
    renderOverviewTable(data.series);
  }
}

function renderOverviewChart() {
  const data = state.lastOverview;
  if (!data || state.period === "yearly") return;
  const legend = $("overview-legend");
  const isDaily = state.period === "daily";
  const mode = isDaily ? state.dailyChartMode : state.monthlyChartMode;
  const xFmt = (b) => (isDaily ? b.label.slice(5) : b.label);
  const onClick = isDaily
    ? (b) => openDayDrill(b.label)
    : (b) => {
        state.dailyMonth = b.label;
        state.period = "daily";
        state.drilledFromMonthly = true;
        loadOverview().catch((e) => toast(e.message, true));
      };

  if (mode === "cost") {
    legend.innerHTML =
      `<span><i class="sw sw-active"></i>${esc(data.active_contract.name)}</span>` +
      `<span><i class="sw sw-comp"></i>${esc(data.comparison_contract.name)}</span>`;
    renderGroupedBarChart($("overview-chart"), data.series, {
      mode: "grouped",
      values: (b) => [b.active_cost, b.comp_cost],
      colors: () => ["#000080", "#008080"],
      yFmt: (v) => `€${v.toFixed(isDaily ? 1 : 0)}`,
      xLabel: xFmt,
      tooltip: (b) =>
        `<strong>${b.label}</strong>${!isDaily ? ` (${b.days}d)` : ""}<br>` +
        `Your cost: <strong>${fmtEur(b.active_cost)}</strong><br>` +
        `Compare: ${fmtEur(b.comp_cost)}<br>` +
        `${b.diff >= 0 ? `Saved ${fmtEur(b.diff)}` : `+${fmtEur(Math.abs(b.diff))} pricier`}`,
      onClick,
    });
  } else if (mode === "cumulative" && isDaily) {
    let run = 0;
    const enriched = data.series.map((b) => {
      run += b.diff;
      return { ...b, cum: run };
    });
    legend.innerHTML =
      `<span><i class="sw sw-cheap"></i>Running Savings (above €0 = your contract is cheaper)</span>`;
    renderGroupedBarChart($("overview-chart"), enriched, {
      mode: "grouped",
      values: (b) => [b.cum],
      colors: (b) => [b.cum >= 0 ? "#007a00" : "#990000"],
      yFmt: (v) => fmtEur(v, 0),
      xLabel: xFmt,
      tooltip: (b) =>
        `<strong>${b.label}</strong><br>` +
        `Running total: <strong>${b.cum >= 0 ? `Saved ${fmtEur(b.cum)}` : `+${fmtEur(Math.abs(b.cum))} pricier`}</strong>`,
      onClick,
    });
  } else if (state.scope === "gas") {
    legend.innerHTML = `<span><i class="sw sw-gas"></i>Gas (m³)</span>`;
    renderGroupedBarChart($("overview-chart"), data.series, {
      mode: "stacked",
      values: (b) => [b.gas_m3],
      colors: () => ["#8a6d00"],
      yFmt: (v) => `${v.toFixed(0)}`,
      xLabel: xFmt,
      tooltip: (b) => `<strong>${b.label}</strong><br>Gas: ${fmtNum(b.gas_m3, 2)} m³`,
      onClick,
    });
  } else {
    legend.innerHTML =
      `<span><i class="sw sw-t1"></i>Off-peak T1 (kWh)</span>` +
      `<span><i class="sw sw-t2"></i>Peak T2 (kWh)</span>`;
    renderGroupedBarChart($("overview-chart"), data.series, {
      mode: "stacked",
      values: (b) => [b.elec_t1_kwh, b.elec_t2_kwh],
      colors: () => ["#008080", "#000080"],
      yFmt: (v) => `${v.toFixed(0)}`,
      xLabel: xFmt,
      tooltip: (b) =>
        `<strong>${b.label}</strong><br>Total: ${fmtNum(b.elec_total_kwh, 1)} kWh<br>` +
        `Off-peak T1: ${fmtNum(b.elec_t1_kwh, 1)} · Peak T2: ${fmtNum(b.elec_t2_kwh, 1)} kWh`,
      onClick,
    });
  }
}

function renderOverviewTable(series) {
  const isDaily = state.period === "daily";
  const u = unitLabel();
  const rows = [...series].reverse();
  const usageColHeader =
    state.scope === "gas" ? "Gas (m³)" : state.scope === "both" ? "Elec / Gas" : "Electricity";

  const usageCell = (b) => {
    if (state.scope === "gas") return `${fmtNum(b.gas_m3, isDaily ? 2 : 1)} m³`;
    if (state.scope === "both") {
      return `${fmtNum(b.elec_total_kwh, isDaily ? 1 : 0)} kWh · ${fmtNum(b.gas_m3, 1)} m³`;
    }
    return `${fmtNum(b.elec_total_kwh, isDaily ? 2 : 1)} kWh`;
  };

  if (isDaily) {
    $("overview-table").innerHTML =
      `<thead><tr>
        <th>Date</th><th class="num">${usageColHeader}</th><th class="num">Your Cost</th><th class="num">Compare</th><th class="num">Difference</th><th class="num">Avg Rate</th>
      </tr></thead><tbody>` +
      rows
        .map(
          (b) => `<tr class="clickable" data-key="${b.label}">
            <td><strong>${b.label}</strong>${b.hours < 24 ? ` <span class="muted">(${b.hours}h)</span>` : ""}</td>
            <td class="num">${usageCell(b)}</td>
            <td class="num"><strong>${fmtEur(b.active_cost)}</strong></td>
            <td class="num">${fmtEur(b.comp_cost)}</td>
            <td class="num">${fmtDiffBadge(b.diff, null)}</td>
            <td class="num">${fmtUnit(b.active_avg_unit, u)}</td>
          </tr>`
        )
        .join("") +
      `</tbody>`;
    $("overview-table").querySelectorAll("tr[data-key]").forEach((tr) => {
      tr.addEventListener("click", () => openDayDrill(tr.dataset.key));
    });
  } else {
    $("overview-table").innerHTML =
      `<thead><tr>
        <th>Month</th><th class="num">${usageColHeader}</th><th class="num">Your Cost</th><th class="num">Compare</th><th class="num">Difference</th><th class="num">Avg Rate</th><th class="num">Break-Even</th>
      </tr></thead><tbody>` +
      rows
        .map(
          (b) => `<tr class="clickable" data-key="${b.label}">
            <td><strong>${b.label}</strong> <span class="muted">(${b.days}d)</span></td>
            <td class="num">${usageCell(b)}</td>
            <td class="num"><strong>${fmtEur(b.active_cost)}</strong></td>
            <td class="num">${fmtEur(b.comp_cost)}</td>
            <td class="num">${fmtDiffBadge(b.diff, b.diff_pct)}</td>
            <td class="num">${fmtUnit(b.active_avg_unit, u)}</td>
            <td class="num">${b.breakeven_fixed_kwh != null && state.scope !== "gas" ? `€${b.breakeven_fixed_kwh.toFixed(4)}` : "—"}</td>
          </tr>`
        )
        .join("") +
      `</tbody>`;
    $("overview-table").querySelectorAll("tr[data-key]").forEach((tr) => {
      tr.addEventListener("click", () => {
        state.dailyMonth = tr.dataset.key;
        state.period = "daily";
        state.drilledFromMonthly = true;
        loadOverview().catch((e) => toast(e.message, true));
      });
    });
  }
}

async function openDayDrill(dateStr) {
  const params = new URLSearchParams({ scope: state.scope });
  if (state.compareId != null) params.set("compare_id", String(state.compareId));
  const detail = await api(`/api/day/${dateStr}?${params.toString()}`);
  state.lastDayDetail = detail;

  const totU = detail.hours.reduce(
    (acc, h) => acc + (state.scope === "gas" ? h.gas_m3 : h.elec_total_kwh),
    0
  );
  const totA = detail.hours.reduce((acc, h) => acc + h.active_cost, 0);
  const totC = detail.hours.reduce((acc, h) => acc + h.comp_cost, 0);

  $("day-drill-card").classList.remove("hidden");
  $("day-drill-title").textContent = `24-Hour Breakdown — ${dateStr}`;
  $("day-drill-sub").textContent =
    `${fmtNum(totU, 2)} ${unitLabel()} · Your cost ${fmtEur(totA)} vs Compare ${fmtEur(totC)}`;

  renderDayDrillView();
  $("day-drill-card").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function renderDayDrillView() {
  const detail = state.lastDayDetail;
  if (!detail) return;
  const isChart = state.drillView === "chart";
  $("day-drill-chart").classList.toggle("hidden", !isChart);
  $("day-drill-legend").classList.toggle("hidden", !isChart);
  $("day-drill-table-wrap").classList.toggle("hidden", isChart);
  $("drill-view-toggle").querySelectorAll("button").forEach((b) => {
    b.classList.toggle("active", b.dataset.drillView === state.drillView);
  });

  if (isChart) {
    renderDayDrillChart($("day-drill-chart"), detail.hours, state.scope);
  } else {
    const u = unitLabel();
    $("day-drill-table").innerHTML =
      `<thead><tr>
        <th>Hour</th><th class="num">Usage (${u})</th><th class="num">Your Rate</th><th class="num">Your Cost</th><th class="num">Compare Rate</th><th class="num">Compare Cost</th><th class="num">Difference</th>
      </tr></thead><tbody>` +
      detail.hours
        .map((h) => {
          const used = state.scope === "gas" ? h.gas_m3 : h.elec_total_kwh;
          const diff = h.comp_cost - h.active_cost;
          return `<tr>
            <td><strong>${h.hour_label}</strong>${h.is_partial ? ' <span class="muted">(partial)</span>' : ""}</td>
            <td class="num">${used.toFixed(3)}</td>
            <td class="num">€${h.active_unit_inc.toFixed(4)}</td>
            <td class="num"><strong>${fmtEur(h.active_cost, 3)}</strong></td>
            <td class="num">€${h.comp_unit_inc.toFixed(4)}</td>
            <td class="num">${fmtEur(h.comp_cost, 3)}</td>
            <td class="num">${fmtDiffBadge(diff, null)}</td>
          </tr>`;
        })
        .join("") +
      `</tbody>`;
  }
}

function renderYearlySection(data) {
  const proj = data.annual_projection;
  $("yearly-projection").innerHTML = proj
    ? `<div>
        <strong>Estimated Annual Run-Rate</strong> (extrapolated from ${proj.recorded_days} recorded days):
        <strong>${fmtNum(proj.elec_kwh, 0)} kWh</strong> &amp; <strong>${fmtNum(proj.gas_m3, 0)} m³</strong> per year.
      </div>
      <div>
        Your Contract: <strong>${fmtEur(proj.active_annual_eur, 0)}/yr (~${fmtEur(proj.active_monthly_eur, 0)}/mo)</strong>
        &nbsp;|&nbsp;
        Compare: <strong>${fmtEur(proj.comp_annual_eur, 0)}/yr (~${fmtEur(proj.comp_monthly_eur, 0)}/mo)</strong>
      </div>`
    : "No history recorded yet.";

  $("yearly-table").innerHTML =
    `<thead><tr>
      <th>Year</th><th class="num">Usage</th><th class="num">Your Cost</th><th class="num">Compare</th><th class="num">Difference</th><th class="num">Break-Even</th>
    </tr></thead><tbody>` +
    data.series
      .map(
        (b) => `<tr class="clickable" data-year="${b.label}">
          <td><strong>${b.label}</strong> <span class="muted">(${b.days}d)</span></td>
          <td class="num">${fmtNum(b.elec_total_kwh, 0)} kWh · ${fmtNum(b.gas_m3, 0)} m³</td>
          <td class="num"><strong>${fmtEur(b.active_cost)}</strong></td>
          <td class="num">${fmtEur(b.comp_cost)}</td>
          <td class="num">${fmtDiffBadge(b.diff, b.diff_pct)}</td>
          <td class="num">${b.breakeven_fixed_kwh != null ? `€${b.breakeven_fixed_kwh.toFixed(4)}` : "—"}</td>
        </tr>`
      )
      .join("") +
    `</tbody>`;

  $("yearly-table").querySelectorAll("tr[data-year]").forEach((tr) => {
    tr.addEventListener("click", () => {
      state.period = "monthly";
      state.drilledFromMonthly = false;
      loadOverview().catch((e) => toast(e.message, true));
    });
  });

  const br = data.summary.breakdown;
  const items = [];
  if (state.scope !== "gas") {
    items.push(["Electricity energy (spot / supply)", br.elec_spot_or_supply]);
    items.push(["Supplier markup (inkoopvergoeding)", br.elec_markup]);
    items.push(["Dutch energy tax (Energiebelasting)", br.elec_eb]);
    items.push(["Supplier monthly fee (electricity)", br.elec_fixed_fee]);
    if (br.elec_bonus !== 0) items.push(["Welcome bonus (electricity)", br.elec_bonus]);
  }
  if (state.scope !== "elec") {
    items.push(["Gas energy (spot / supply)", br.gas_spot_or_supply]);
    items.push(["Supplier markup (gas)", br.gas_markup]);
    items.push(["Dutch energy tax (gas)", br.gas_eb]);
    items.push(["Supplier monthly fee (gas)", br.gas_fixed_fee]);
  }
  if (state.billMode === "full_bill") {
    if (state.scope !== "gas") {
      items.push(["Grid fee (Netbeheer electricity)", br.netbeheer_elec]);
      items.push(["Annual tax credit (Vermindering EB)", br.tax_credit]);
    }
    if (state.scope !== "elec") {
      items.push(["Grid fee (Netbeheer gas)", br.netbeheer_gas]);
    }
  }

  const maxAbs = Math.max(1, ...items.map(([, v]) => Math.abs(v || 0)));
  $("yearly-bill-breakdown").innerHTML =
    items
      .map(([label, val]) => {
        const pct = Math.min(100, (Math.abs(val || 0) / maxAbs) * 100);
        const isCredit = val < 0;
        return `<div class="breakdown-item">
          <div class="breakdown-row">
            <span>${esc(label)}</span>
            <strong class="${isCredit ? "good" : ""}">${fmtEur(val)}</strong>
          </div>
          <div class="breakdown-bar-track">
            <div class="breakdown-bar-fill ${isCredit ? "credit" : ""}" style="width:${pct.toFixed(1)}%"></div>
          </div>
        </div>`;
      })
      .join("") +
    `<div class="breakdown-row total">
      <span>Total (${state.billMode === "full_bill" ? "Full NL Bill" : "Supplier Basis"})</span>
      <span>${fmtEur(data.summary.active_cost)}</span>
    </div>
    <div class="muted" style="margin-top:6px;font-size:11px;">
      Includes ${fmtEur(br.vat_included_share)} in 21% BTW.
      ${state.billMode === "supplier" ? "Switch to Full NL Bill above to include Netbeheer & tax credit." : ""}
    </div>`;
}

/* ==================== TAB 2: TODAY'S PRICES ==================== */

async function loadPrices() {
  const data = await api("/api/spot-forecast");
  state.lastSpot = data;

  const cur = data.current;
  const curTier = cur
    ? classifyPrice(cur.all_in_inc_vat, data.avg_today_all_in, cur.spot_ex_vat)
    : null;

  const w2 = data.best_window_2h;
  const w3 = data.best_window_3h;
  const save2 = cur && w2 ? cur.all_in_inc_vat - w2.avg_all_in_inc_vat : null;
  const save3 = cur && w3 ? cur.all_in_inc_vat - w3.avg_all_in_inc_vat : null;

  renderKpis($("spot-kpis"), [
    {
      label: cur ? `Right Now (${cur.hour_label})` : "Right Now",
      htmlValue: cur
        ? `<span>€${cur.all_in_inc_vat.toFixed(4)}/kWh</span><span class="type-tag ${curTier.cls}">${curTier.label}</span>`
        : "—",
      sub:
        data.avg_today_all_in != null
          ? `Today avg €${data.avg_today_all_in.toFixed(4)} · Range €${Number(data.min_all_in).toFixed(2)}–€${Number(data.max_all_in).toFixed(2)}`
          : "",
    },
    {
      label: "Best 2h Window (Dishwasher / Laundry)",
      value: w2 ? formatWindowShort(w2, data.today_date) : "Pending",
      cls: w2 ? "good" : "",
      sub: w2
        ? `Avg €${w2.avg_all_in_inc_vat.toFixed(4)}/kWh` +
          (save2 != null && save2 > 0.005 ? ` · saves €${save2.toFixed(2)}/kWh vs now` : "")
        : "Not enough upcoming hours published yet",
    },
    {
      label: "Best 3h Window (EV / Dryer)",
      value: w3 ? formatWindowShort(w3, data.today_date) : "Pending",
      cls: w3 ? "good" : "",
      sub: w3
        ? `Avg €${w3.avg_all_in_inc_vat.toFixed(4)}/kWh` +
          (save3 != null && save3 > 0.005 ? ` · saves €${save3.toFixed(2)}/kWh vs now` : "")
        : "Not enough upcoming hours published yet",
    },
  ]);

  $("spot-sub").textContent =
    `Using ${data.active_contract} (+€${data.markup_inc_vat.toFixed(4)}/kWh markup) · ` +
    (data.has_tomorrow
      ? `Tomorrow published (avg €${Number(data.avg_tomorrow_all_in).toFixed(3)}/kWh)`
      : "Tomorrow's prices publish ~13:00–15:00 CET") +
    (data.negative_spot_hours > 0 ? ` · ${data.negative_spot_hours} negative spot hours!` : "");

  const tomorrowStartIdx = data.hours.findIndex((h) => h.day_tag === "tomorrow");
  renderGroupedBarChart($("spot-chart"), data.hours, {
    mode: "grouped",
    values: (h) => [h.all_in_inc_vat],
    colors: (h) => {
      if (h.is_current) return ["#d95f00"];
      const tier = classifyPrice(h.all_in_inc_vat, data.avg_today_all_in, h.spot_ex_vat);
      if (tier.cls === "cheap") return ["#007a00"];
      if (tier.cls === "peak") return ["#990000"];
      return ["#000080"];
    },
    highlightNow: (h) => h.is_current,
    dividerIdx: tomorrowStartIdx > 0 ? tomorrowStartIdx : null,
    dividerLabel: tomorrowStartIdx > 0 ? `Tomorrow (${data.tomorrow_date.slice(5)}) →` : null,
    refLine: data.avg_today_all_in,
    refLabel: data.avg_today_all_in != null ? `Today avg €${data.avg_today_all_in.toFixed(3)}` : null,
    yFmt: (v) => `€${v.toFixed(2)}`,
    xLabel: (h) => (h.hour_label === "00:00" ? h.date.slice(5) : h.hour_label.slice(0, 2)),
    tooltip: (h) => {
      const tier = classifyPrice(h.all_in_inc_vat, data.avg_today_all_in, h.spot_ex_vat);
      return (
        `<strong>${h.day_tag === "today" ? "Today" : "Tomorrow"} ${h.hour_label}</strong>` +
        `${h.is_current ? " (NOW)" : ""}<br>` +
        `All-in: <strong>€${h.all_in_inc_vat.toFixed(4)}/kWh</strong> (${tier.label})<br>` +
        `Bare spot ex BTW: €${h.spot_ex_vat.toFixed(5)}<br>` +
        `Energy tax incl BTW: €${h.eb_inc_vat.toFixed(4)}`
      );
    },
  });

  renderSpotTable();
}

function renderSpotTable() {
  const data = state.lastSpot;
  if (!data) return;
  let rows = [...(data.hours || [])];
  if (state.spotDayFilter === "upcoming") {
    rows = rows.filter((h) => !h.is_past);
  }
  if (state.spotSort === "cheapest") {
    rows.sort((a, b) => a.all_in_inc_vat - b.all_in_inc_vat);
  } else {
    rows.sort((a, b) => a.hour_ts - b.hour_ts);
  }
  $("spot-table-meta").textContent = `${rows.length} hours shown`;

  $("spot-table").innerHTML =
    `<thead><tr>
      <th>When</th><th class="num">All-In (€/kWh)</th><th>Level</th><th class="num">Bare Spot (ex BTW)</th><th class="num">Energy Tax + Markup</th>
    </tr></thead><tbody>` +
    (rows.length
      ? rows
          .map((h) => {
            const tier = classifyPrice(h.all_in_inc_vat, data.avg_today_all_in, h.spot_ex_vat);
            const dayTxt = h.day_tag === "today" ? "Today" : "Tomorrow";
            const rowCls = h.is_current ? "row-now" : "";
            return `<tr class="${rowCls}">
              <td>${dayTxt} <strong>${h.hour_label}</strong>${h.is_current ? ' <span class="type-tag now">NOW</span>' : ""}</td>
              <td class="num"><strong>€${h.all_in_inc_vat.toFixed(4)}</strong></td>
              <td><span class="type-tag ${tier.cls}">${tier.label}</span></td>
              <td class="num muted">€${h.spot_ex_vat.toFixed(5)}</td>
              <td class="num muted">€${(h.eb_inc_vat + h.markup_inc_vat).toFixed(4)}</td>
            </tr>`;
          })
          .join("")
      : `<tr><td colspan="5" class="muted" style="text-align:center;">No hours available.</td></tr>`) +
    `</tbody>`;
}

/* ==================== TAB 3: CONTRACTS ==================== */

function tariffSummary(c) {
  if (c.contract_type === "dynamic") {
    return `EPEX spot + €${Number(c.dynamic_markup_elec_inc_vat).toFixed(4)}/kWh · Fixed fee €${Number(c.monthly_fee_elec_inc_vat).toFixed(2)}/mo`;
  }
  return `Off-peak €${Number(c.fixed_rate_t1_inc_vat).toFixed(4)} / Peak €${Number(c.fixed_rate_t2_inc_vat).toFixed(4)} · Gas €${Number(c.fixed_gas_rate_inc_vat).toFixed(3)}`;
}

function renderCurrentContractCard() {
  const c = state.activeContract;
  if (!c) return;
  const tag = $("cc-type");
  tag.textContent = c.contract_type.toUpperCase();
  tag.className = `type-tag ${c.contract_type}`;
  $("cc-name").textContent = c.name;
  $("cc-supplier").textContent = c.supplier ? `— ${c.supplier}` : "";

  const track = $("cc-progress-track");
  if (c.end_date) {
    const leftTxt =
      c.days_left >= 0 ? `${c.days_left} days left` : `Ended ${Math.abs(c.days_left)} days ago`;
    $("cc-period-meta").textContent =
      `Contract period: ${c.start_date} to ${c.end_date} (${leftTxt}) · Notice deadline: ${c.notice_deadline}`;
    track.classList.remove("hidden");
    $("cc-progress-fill").style.width = `${Math.max(2, Math.min(100, c.progress_pct || 0))}%`;
  } else {
    $("cc-period-meta").textContent =
      `Started ${c.start_date} · Open-ended (${c.elapsed_days} days active, ${c.notice_days} days notice)`;
    track.classList.add("hidden");
  }

  $("cc-rates-meta").textContent = tariffSummary(c);
  $("cc-default-tip").classList.toggle("hidden", c.name !== "My Dynamic Contract");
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

function renderContractsTab(overlaps) {
  const box = $("contract-overlap-box");
  if (overlaps.length) {
    box.textContent = overlaps.join(" ");
    box.classList.remove("hidden");
  } else {
    box.classList.add("hidden");
  }

  renderCurrentContractCard();

  $("contract-history-table").innerHTML =
    `<thead><tr>
      <th>Status</th><th>Contract</th><th>Period</th><th class="num">Usage</th><th class="num">Realized Spend</th><th class="num">Avg Rate</th><th></th>
    </tr></thead><tbody>` +
    (state.contractHistory.length
      ? state.contractHistory
          .map((h) => {
            const st = h.stats || {};
            const tagCls = h.timeline_state === "current" ? "" : h.timeline_state;
            const periodStr = `${h.start_date} → ${h.end_date || "present"}`;
            return `<tr>
              <td><span class="type-tag ${tagCls}">${esc(h.timeline_state.toUpperCase())}</span></td>
              <td>
                <strong>${esc(h.name)}</strong>${h.supplier ? ` <span class="muted">(${esc(h.supplier)})</span>` : ""}
                <span class="cell-sub">${esc(tariffSummary(h))}</span>
              </td>
              <td>${esc(periodStr)}<span class="cell-sub">${st.recorded_days || 0} days recorded</span></td>
              <td class="num">${fmtNum(st.elec_kwh, 0)} kWh<span class="cell-sub">${fmtNum(st.gas_m3, 1)} m³ gas</span></td>
              <td class="num"><strong>${fmtEur(st.total_supplier_eur)}</strong></td>
              <td class="num">${st.elec_kwh > 0 ? `€${Number(st.avg_elec_eur_kwh).toFixed(4)}/kWh` : "—"}</td>
              <td class="actions">
                <button class="btn btn-sm" type="button" data-edit-id="${h.id}">Edit</button>
                <button class="btn btn-sm" type="button" data-dup-id="${h.id}">Copy</button>
              </td>
            </tr>`;
          })
          .join("")
      : `<tr><td colspan="7" class="muted" style="text-align:center;">No active contracts recorded yet.</td></tr>`) +
    `</tbody>`;

  const comps = state.contracts.filter((c) => c.role === "comparison");
  $("comparison-contracts-table").innerHTML =
    `<thead><tr>
      <th>Offer</th><th>Type</th><th>Rates</th><th class="num">Fixed Fee (E / G)</th><th class="num">Bonus</th><th></th>
    </tr></thead><tbody>` +
    (comps.length
      ? comps
          .map(
            (c) => `<tr>
              <td>
                <strong>${esc(c.name)}</strong>${c.is_default_comparison ? ` <span class="type-tag fixed">DEFAULT</span>` : ""}
                ${c.supplier ? `<span class="cell-sub">${esc(c.supplier)}</span>` : ""}
              </td>
              <td>${esc(c.contract_type)}</td>
              <td class="muted">${esc(tariffSummary(c))}</td>
              <td class="num">${fmtEur(c.monthly_fee_elec_inc_vat)} / ${fmtEur(c.monthly_fee_gas_inc_vat)}</td>
              <td class="num">${c.welcome_bonus_inc_vat ? fmtEur(c.welcome_bonus_inc_vat, 0) : "—"}</td>
              <td class="actions">
                <button class="btn btn-sm btn-default" type="button" data-compare-id="${c.id}">Compare</button>
                <button class="btn btn-sm" type="button" data-edit-id="${c.id}">Edit</button>
                <button class="btn btn-sm" type="button" data-dup-id="${c.id}">Copy</button>
              </td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="6" class="muted" style="text-align:center;">No comparison offers yet — click "+ Add Offer…" to test a fixed contract against your real usage.</td></tr>`) +
    `</tbody>`;

  $("audit-log-summary").textContent = `Contract Change History (${state.auditLog.length})`;
  $("audit-log-table").innerHTML =
    `<thead><tr><th>Date (UTC)</th><th>Action</th><th>Contract</th><th>Details</th></tr></thead><tbody>` +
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
      : `<tr><td colspan="4" class="muted" style="text-align:center;">No contract changes recorded yet.</td></tr>`) +
    `</tbody>`;

  $("panel-contracts").querySelectorAll("[data-compare-id]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.compareId = Number(btn.dataset.compareId);
      $("compare-select").value = String(state.compareId);
      switchTab("overview");
    });
  });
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

async function loadTaxes() {
  state.taxes = await api("/api/taxes");
  $("taxes-table").innerHTML =
    `<thead><tr>
      <th>Year</th><th>BTW</th><th>EB Elec (ex)</th><th>EB Elec (incl)</th>
      <th>EB Gas (ex)</th><th>EB Gas (incl)</th><th>Tax Credit (ex)</th><th>Grid Elec/yr</th><th>Grid Gas/yr</th><th></th>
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
        toast(`Saved NL tax rules for ${yr}.`);
        await Promise.all([loadTaxes(), refreshActiveData()]);
      } catch (err) {
        toast(err.message, true);
      }
    });
  });
}

/* ==================== CONTRACT & SWITCH MODALS ==================== */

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
  $("cf-default-wrap").classList.toggle("hidden", $("cf-role").value === "active");
}

function resetDeleteConfirm() {
  state.deleteConfirmArmed = false;
  $("cf-delete-btn").textContent = "Delete";
}

function openContractModal(contract = null, duplicate = false, defaults = {}) {
  resetDeleteConfirm();
  $("modal-title").textContent = contract
    ? duplicate
      ? "Copy Contract"
      : `Edit Contract — ${contract.name}`
    : defaults.role === "active"
      ? "New Active Contract"
      : "New Comparison Offer";

  $("cf-id").value = contract && !duplicate ? String(contract.id) : "";
  $("cf-name").value = contract ? (duplicate ? `${contract.name} (Copy)` : contract.name) : "";
  $("cf-supplier").value = contract ? contract.supplier : "";
  $("cf-type").value = contract ? contract.contract_type : defaults.contract_type || "fixed";
  $("cf-role").value = contract
    ? duplicate
      ? "comparison"
      : contract.role
    : defaults.role || "comparison";
  $("cf-start").value = contract
    ? contract.start_date
    : defaults.start_date || new Date().toISOString().slice(0, 10);
  $("cf-end").value = contract && contract.end_date ? contract.end_date : "";
  $("cf-notice").value = contract ? contract.notice_days : 30;
  $("cf-default-comp").checked =
    contract && !duplicate ? Boolean(contract.is_default_comparison) : false;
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
  $("cf-name").focus();
}

function closeAllModals() {
  $("contract-modal").classList.add("hidden");
  $("switch-modal").classList.add("hidden");
  $("restore-modal").classList.add("hidden");
  state.pendingRestoreFile = null;
  resetDeleteConfirm();
}

function getCurrentActiveContract() {
  const openActive = state.contracts.find((c) => c.role === "active" && !c.end_date);
  return openActive || state.contracts.find((c) => c.role === "active") || null;
}

function updateSwitchPreview() {
  const endVal = $("sw-end-date").value;
  if (!endVal) {
    $("sw-preview").textContent = "Pick the last day of your current contract.";
    return;
  }
  const nextDay = addDaysIso(endVal, 1);
  $("sw-preview").innerHTML =
    `Current contract ends <strong>${esc(endVal)}</strong>. New contract will start <strong>${esc(nextDay)}</strong>.`;
}

function openSwitchModal() {
  const current = getCurrentActiveContract();
  if (!current) {
    openContractModal(null, false, { role: "active", contract_type: "dynamic" });
    return;
  }
  $("sw-current-name").textContent = current.name;
  const today = new Date().toISOString().slice(0, 10);
  $("sw-end-date").min = current.start_date;
  $("sw-end-date").value = today >= current.start_date ? today : current.start_date;
  updateSwitchPreview();
  $("switch-modal").classList.remove("hidden");
  $("sw-end-date").focus();
}

/* ==================== TAB 4: BACKUPS ==================== */

async function loadBackups() {
  const data = await api("/api/backups");
  const latest = data.latest;
  const ha = data.home_assistant_backups || {};
  const timer = data.timer || {};
  const mirror = data.pi_offsite_mirror || {};
  const rc = data.row_counts || {};

  const dbSub =
    rc.hourly_usage != null
      ? `${fmtNum(rc.hourly_usage, 0)} meter hours · ${fmtNum(rc.spot_prices, 0)} spot prices`
      : latest
        ? `Latest snapshot ${(latest.archive_size_bytes / 1024).toFixed(0)} KB`
        : "Connected";

  const offsiteCard = data.cloud_mode
    ? {
        label: "Off-Site Pi Backup",
        value: mirror.last_pull_ts ? `Verified (${relTime(mirror.last_pull_ts)})` : "Waiting for 03:15",
        cls: mirror.last_pull_ts ? "good" : "warn",
        sub: mirror.archive_name ? mirror.archive_name : "Pulled nightly by Raspberry Pi",
      }
    : {
        label: "Automatic Backup Timer",
        value: timer.active ? "Active" : timer.state || "Inactive",
        cls: timer.active ? "good" : "warn",
        sub: timer.next_run ? `Next run: ${timer.next_run}` : "Local systemd timer",
      };

  renderKpis($("backup-kpis"), [
    {
      label: "Primary Database",
      value: data.db_engine || "SQLite",
      cls: "good",
      sub: dbSub,
    },
    offsiteCard,
    {
      label: "Home Assistant Backup",
      value: ha.latest ? `${ha.latest.age_days}d old` : "Not found",
      cls: ha.warning ? "warn" : "good",
      sub: ha.latest ? `${ha.latest.size_mib} MiB (${ha.count} file)` : ha.warning || "No HA backups detected",
    },
  ]);

  $("backup-policy-sub").textContent =
    `Every .tar.gz archive contains a portable SQLite database, CSV/JSON exports, and a SHA-256 checksum manifest. Retention: ${data.retention_policy}.`;

  $("btn-dl-latest").href = latest
    ? `/api/backups/download/${encodeURIComponent(latest.archive_name)}`
    : "/api/backups/download/latest";

  $("backups-table").innerHTML =
    `<thead><tr><th>Snapshot</th><th>Trigger</th><th class="num">Data Rows</th><th class="num">Size</th><th>SHA-256</th><th></th></tr></thead><tbody>` +
    ((data.snapshots || []).length
      ? (data.snapshots || [])
          .map(
            (s) => `<tr>
              <td><strong>${esc(s.archive_name)}</strong></td>
              <td>${esc(s.reason || "manual")}</td>
              <td class="num">${s.counts ? `${fmtNum(s.counts.hourly_usage, 0)}h / ${fmtNum(s.counts.spot_prices, 0)}p` : "—"}</td>
              <td class="num">${((s.archive_size_bytes || 0) / 1024).toFixed(0)} KB</td>
              <td class="muted">${esc((s.archive_sha256 || "").slice(0, 12))}</td>
              <td class="actions"><a class="btn btn-sm" href="/api/backups/download/${encodeURIComponent(s.archive_name)}">Download</a></td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="6" class="muted" style="text-align:center;">Snapshots are generated on demand in cloud mode — click <strong>Create Backup Now</strong> or <strong>Download Latest</strong>.</td></tr>`) +
    `</tbody>`;

  $("backup-paths").innerHTML = `
    <div class="breakdown-row"><strong>Storage &amp; Mirror Paths</strong></div>
    <div class="breakdown-row"><span>Vault directory</span><code>${esc(data.backups_dir)}</code></div>
    <div class="breakdown-row"><span>Local mirror</span><code>${esc(data.mirror_dir)}</code></div>
    <div class="breakdown-row"><span>Last Pi archive</span><code>${esc(mirror.archive_name || "—")}</code></div>`;

  $("ha-backup-box").innerHTML = ha.latest
    ? `<div class="breakdown-row"><strong>Home Assistant Native Backup</strong></div>
       <div class="breakdown-row"><span>Latest file</span><strong>${esc(ha.latest.filename)}</strong></div>
       <div class="breakdown-row"><span>Size</span><strong>${ha.latest.size_mib} MiB</strong></div>
       <div class="breakdown-row"><span>Modified</span><strong>${esc(ha.latest.modified_at.slice(0, 19).replace("T", " "))}</strong></div>
       ${ha.warning ? `<div class="warn-banner" style="margin-top:6px;">${esc(ha.warning)}</div>` : `<div class="good" style="margin-top:6px;">OK — recent HA backup present.</div>`}`
    : `<div class="breakdown-row"><strong>Home Assistant Native Backup</strong></div>
       <div class="warn-banner" style="margin-top:6px;">${esc(ha.warning || "No HA backups detected")}</div>`;
}

/* ==================== NAVIGATION & EVENTS ==================== */

async function refreshActiveData() {
  if (state.tab === "overview") await loadOverview();
  else if (state.tab === "prices") await loadPrices();
  else if (state.tab === "contracts") {
    await loadContractsMeta();
    await loadTaxes();
  } else if (state.tab === "backups") {
    await loadBackups();
  }
}

function switchTab(tabName) {
  state.tab = tabName;
  document.querySelectorAll(".tab").forEach((t) => {
    const active = t.dataset.tab === tabName;
    t.classList.toggle("active", active);
    t.setAttribute("aria-selected", active ? "true" : "false");
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `panel-${tabName}`);
  });
  refreshActiveData().catch((err) => toast(err.message, true));
}

function wireEvents() {
  document.querySelectorAll(".tab").forEach((t) =>
    t.addEventListener("click", () => switchTab(t.dataset.tab))
  );
  document.querySelectorAll("[data-jump-tab]").forEach((b) =>
    b.addEventListener("click", () => switchTab(b.dataset.jumpTab))
  );
  document.querySelectorAll("[data-jump-daily]").forEach((b) =>
    b.addEventListener("click", () => {
      state.period = "daily";
      state.dailyMonth = "last30";
      state.drilledFromMonthly = false;
      switchTab("overview");
    })
  );

  $("period-toggle").querySelectorAll("button").forEach((b) =>
    b.addEventListener("click", () => {
      state.period = b.dataset.period;
      if (state.period !== "daily") state.drilledFromMonthly = false;
      loadOverview().catch((e) => toast(e.message, true));
    })
  );

  $("btn-back-monthly").addEventListener("click", () => {
    state.period = "monthly";
    state.drilledFromMonthly = false;
    loadOverview().catch((e) => toast(e.message, true));
  });

  $("daily-month-select").addEventListener("change", (e) => {
    state.dailyMonth = e.target.value;
    state.drilledFromMonthly = false;
    loadOverview().catch((err) => toast(err.message, true));
  });

  $("scope-toggle").querySelectorAll("button").forEach((b) =>
    b.addEventListener("click", () => {
      state.scope = b.dataset.scope;
      $("scope-toggle").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      loadOverview().catch((e) => toast(e.message, true));
    })
  );

  $("bill-toggle").querySelectorAll("button").forEach((b) =>
    b.addEventListener("click", () => {
      state.billMode = b.dataset.bill;
      $("bill-toggle").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      loadOverview().catch((e) => toast(e.message, true));
    })
  );

  $("btn-bill-help").addEventListener("click", () => {
    $("bill-help-note").classList.toggle("hidden");
  });

  $("compare-select").addEventListener("change", (e) => {
    state.compareId = Number(e.target.value);
    loadOverview().catch((err) => toast(err.message, true));
  });

  $("close-day-drill").addEventListener("click", () => $("day-drill-card").classList.add("hidden"));
  $("drill-view-toggle").querySelectorAll("button").forEach((b) =>
    b.addEventListener("click", () => {
      state.drillView = b.dataset.drillView;
      renderDayDrillView();
    })
  );

  $("spot-sort-toggle").querySelectorAll("button").forEach((b) =>
    b.addEventListener("click", () => {
      state.spotSort = b.dataset.sort;
      $("spot-sort-toggle").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      renderSpotTable();
    })
  );
  $("spot-day-toggle").querySelectorAll("button").forEach((b) =>
    b.addEventListener("click", () => {
      state.spotDayFilter = b.dataset.day;
      $("spot-day-toggle").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      renderSpotTable();
    })
  );

  $("btn-sync").addEventListener("click", async () => {
    $("btn-sync").disabled = true;
    try {
      const res = await api("/api/sync", { method: "POST" });
      toast(`Updated ${fmtNum(res.ha_sync.total_hours, 0)}h usage & ${fmtNum(res.price_sync.elec_rows, 0)} spot prices.`);
      await Promise.all([loadLive(), refreshActiveData()]);
    } catch (err) {
      toast(`Refresh failed: ${err.message}`, true);
    } finally {
      $("btn-sync").disabled = false;
    }
  });

  $("btn-logout").addEventListener("click", async () => {
    await fetch("/api/auth/logout", { method: "POST" });
    window.location.href = "/login";
  });

  $("btn-switch-contract").addEventListener("click", openSwitchModal);
  $("btn-edit-current").addEventListener("click", () => {
    const cur = getCurrentActiveContract();
    if (cur) openContractModal(cur, false);
    else openContractModal(null, false, { role: "active", contract_type: "dynamic" });
  });
  $("btn-add-active-contract").addEventListener("click", () =>
    openContractModal(null, false, { role: "active", contract_type: "dynamic" })
  );
  $("btn-new-offer").addEventListener("click", () =>
    openContractModal(null, false, { role: "comparison", contract_type: "fixed" })
  );

  $("modal-close").addEventListener("click", closeAllModals);
  $("cf-cancel-btn").addEventListener("click", closeAllModals);
  $("switch-close").addEventListener("click", closeAllModals);
  $("switch-cancel").addEventListener("click", closeAllModals);
  $("restore-close").addEventListener("click", closeAllModals);
  $("restore-cancel-btn").addEventListener("click", closeAllModals);

  document.querySelectorAll(".modal-backdrop").forEach((bd) => {
    bd.addEventListener("click", (e) => {
      if (e.target === bd) closeAllModals();
    });
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeAllModals();
  });

  $("cf-type").addEventListener("change", syncModalTypeVisibility);
  $("cf-role").addEventListener("change", syncModalTypeVisibility);
  $("sw-end-date").addEventListener("input", updateSwitchPreview);

  $("switch-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const current = getCurrentActiveContract();
    const endClean = $("sw-end-date").value;
    if (!current || !endClean) return;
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
      closeAllModals();
      toast(`Ended "${current.name}" on ${endClean}. Now enter your new contract.`);
      await Promise.all([loadContractsMeta(), loadLive()]);
      openContractModal(null, false, {
        role: "active",
        contract_type: "dynamic",
        start_date: addDaysIso(endClean, 1),
      });
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("contract-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = $("cf-id").value;
    const payload = {
      name: $("cf-name").value.trim(),
      supplier: $("cf-supplier").value.trim(),
      contract_type: $("cf-type").value,
      role: $("cf-role").value,
      is_default_comparison: $("cf-role").value === "comparison" && $("cf-default-comp").checked,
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
      closeAllModals();
      toast(res.overlap_warnings?.length ? res.overlap_warnings[0] : "Contract saved.");
      await Promise.all([loadContractsMeta(), loadLive(), refreshActiveData()]);
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("cf-delete-btn").addEventListener("click", async () => {
    const id = $("cf-id").value;
    if (!id) return;
    if (!state.deleteConfirmArmed) {
      state.deleteConfirmArmed = true;
      $("cf-delete-btn").textContent = "Confirm Delete?";
      return;
    }
    try {
      await api(`/api/contracts/${id}`, { method: "DELETE" });
      closeAllModals();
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

  $("restore-file-input").addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    state.pendingRestoreFile = file;
    $("restore-filename").textContent = file.name;
    $("restore-filesize").textContent = `${Math.max(1, Math.round(file.size / 1024))} KB`;
    $("restore-modal").classList.remove("hidden");
  });

  $("restore-confirm-btn").addEventListener("click", async () => {
    const file = state.pendingRestoreFile;
    if (!file) return;
    $("restore-confirm-btn").disabled = true;
    try {
      const buf = await file.arrayBuffer();
      const res = await api("/api/backups/restore", {
        method: "POST",
        headers: { "Content-Type": "application/gzip" },
        body: buf,
      });
      closeAllModals();
      toast(`Backup restored (safety copy: ${res.pre_restore_backup}).`);
      await Promise.all([loadContractsMeta(), loadLive(), loadBackups()]);
    } catch (err) {
      toast(`Restore failed: ${err.message}`, true);
    } finally {
      $("restore-confirm-btn").disabled = false;
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && Date.now() - state.lastLiveFetchTs > 10 * 60 * 1000) {
      loadLive();
    }
  });
}

async function init() {
  wireEvents();
  try {
    await loadContractsMeta();
    await Promise.all([loadLive(), loadOverview()]);
  } catch (err) {
    toast(`Startup error: ${err.message}`, true);
  }
}

init();
