(() => {
  const POLL_MS = 2000;
  let pollTimer = null;
  let pollingPaused = false;
  let lastOverall = null;
  let lastComponentStates = {};
  let productsById = {};

  const bannerEl = document.getElementById("status-banner");
  const bannerTitle = document.getElementById("banner-title");
  const bannerDetail = document.getElementById("banner-detail");
  const apiTargetEl = document.getElementById("api-target");
  const lastUpdatedEl = document.getElementById("last-updated");
  const toggleBtn = document.getElementById("toggle-poll-btn");
  const refreshBtn = document.getElementById("refresh-now-btn");
  const clearLogBtn = document.getElementById("clear-log-btn");
  const eventLogEl = document.getElementById("event-log");
  const productSelect = document.getElementById("product-select");
  const quantityInput = document.getElementById("quantity-input");
  const testOrderForm = document.getElementById("test-order-form");
  const orderFeedback = document.getElementById("order-feedback");

  function fmtCents(cents) {
    return `$${(Number(cents || 0) / 100).toFixed(2)}`;
  }

  function fmtUptime(seconds) {
    if (seconds === null || seconds === undefined) return "—";
    const s = Math.floor(seconds);
    const mins = Math.floor(s / 60);
    const hrs = Math.floor(mins / 60);
    if (hrs > 0) return `${hrs}h ${mins % 60}m`;
    if (mins > 0) return `${mins}m ${s % 60}s`;
    return `${s}s`;
  }

  function appendEvent(message, severity = "info") {
    const li = document.createElement("li");
    li.className = `event-item ${severity}`;
    const timeStr = new Date().toLocaleTimeString([], { hour12: false });
    li.innerHTML = `<span class="event-time">${timeStr}</span><span></span>`;
    li.lastElementChild.textContent = message;
    eventLogEl.prepend(li);
    while (eventLogEl.children.length > 50) {
      eventLogEl.removeChild(eventLogEl.lastElementChild);
    }
  }

  function updateCard(id, statusVal, badgeText, detailText, footValues) {
    const card = document.getElementById(id);
    if (!card) return;
    card.classList.remove("status-ok", "status-degraded", "status-down", "status-unknown");
    card.classList.add(`status-${statusVal}`);

    const badge = card.querySelector('[data-field="badge"]');
    badge.textContent = badgeText;
    badge.className = `pill pill-${statusVal}`;

    card.querySelector('[data-field="detail"]').textContent = detailText;
    Object.entries(footValues).forEach(([field, value]) => {
      const el = card.querySelector(`[data-field="${field}"]`);
      if (el) el.textContent = value;
    });
  }

  function renderBanner(overall, components) {
    bannerEl.classList.remove("banner-operational", "banner-degraded", "banner-outage", "banner-unknown");
    bannerEl.classList.add(`banner-${overall}`);

    if (overall === "operational") {
      bannerTitle.textContent = "ALL SYSTEMS OPERATIONAL";
      bannerDetail.textContent = "API, PostgreSQL database, background worker, and order pipeline are healthy.";
    } else if (overall === "degraded") {
      bannerTitle.textContent = "SYSTEM DEGRADED";
      bannerDetail.textContent = components.worker.status !== "ok"
        ? components.worker.detail
        : components.pipeline.detail;
    } else {
      bannerTitle.textContent = "OUTAGE DETECTED";
      bannerDetail.textContent = components.api.status !== "ok"
        ? components.api.detail
        : components.database.detail;
    }

    if (lastOverall !== overall) {
      const sev = overall === "operational" ? "ok" : overall === "degraded" ? "warn" : "err";
      const prev = lastOverall ? `${lastOverall.toUpperCase()} -> ` : "";
      appendEvent(`Overall status: ${prev}${overall.toUpperCase()}`, sev);
      lastOverall = overall;
    }
  }

  function trackComponentChanges(components) {
    for (const [name, info] of Object.entries(components)) {
      const prev = lastComponentStates[name];
      if (prev && prev !== info.status) {
        const sev = info.status === "ok" ? "ok" : info.status === "degraded" ? "warn" : "err";
        appendEvent(`${name.toUpperCase()} changed: ${prev} -> ${info.status} (${info.detail})`, sev);
      }
      lastComponentStates[name] = info.status;
    }
  }

  function renderCatalog(products) {
    const grid = document.getElementById("inventory-grid");
    if (!products || products.length === 0) {
      grid.innerHTML = '<div class="empty">Catalog unavailable (API or DB offline).</div>';
      return;
    }

    const currentSelected = productSelect.value;
    productSelect.innerHTML = "";
    productsById = {};

    grid.innerHTML = "";
    for (const p of products) {
      productsById[p.id] = p;
      const opt = document.createElement("option");
      opt.value = String(p.id);
      opt.textContent = `${p.name} (${fmtCents(p.price_cents)} · stock ${p.stock})`;
      productSelect.appendChild(opt);

      const card = document.createElement("div");
      card.className = "inv-card";
      card.innerHTML = `
        <span class="inv-sku"></span>
        <span class="inv-name"></span>
        <div class="inv-meta">
          <span class="inv-price"></span>
          <span class="inv-stock"></span>
        </div>`;
      card.querySelector(".inv-sku").textContent = p.sku;
      card.querySelector(".inv-name").textContent = p.name;
      card.querySelector(".inv-price").textContent = fmtCents(p.price_cents);
      card.querySelector(".inv-stock").textContent = `Stock: ${p.stock}`;
      grid.appendChild(card);
    }

    if (currentSelected && productsById[currentSelected]) {
      productSelect.value = currentSelected;
    }
  }

  function renderOrders(orders) {
    const tbody = document.getElementById("orders-tbody");
    const countEl = document.getElementById("orders-count");
    countEl.textContent = `${orders.length} shown`;

    if (!orders || orders.length === 0) {
      tbody.innerHTML = '<tr><td colspan="5" class="empty">No orders submitted yet.</td></tr>';
      return;
    }

    tbody.innerHTML = "";
    for (const o of orders) {
      const tr = document.createElement("tr");
      const prod = productsById[o.product_id];
      const prodLabel = prod ? prod.sku : `#${o.product_id}`;
      tr.innerHTML = `
        <td>#${o.id}</td>
        <td></td>
        <td>${o.quantity}</td>
        <td>${fmtCents(o.total_cents)}</td>
        <td><span class="pill pill-${o.status}">${o.status}</span></td>`;
      tr.children[1].textContent = prodLabel;
      tbody.appendChild(tr);
    }
  }

  async function pollStatus() {
    try {
      const res = await fetch("/api/status", { cache: "no-store" });
      if (!res.ok) throw new Error(`Dashboard API HTTP ${res.status}`);
      const data = await res.json();

      apiTargetEl.textContent = data.api_target || "http://api:8000";
      lastUpdatedEl.textContent = `Updated ${new Date().toLocaleTimeString([], { hour12: false })}`;

      const { api, database, worker, pipeline } = data.components;
      renderBanner(data.overall_status, data.components);
      trackComponentChanges(data.components);

      updateCard(
        "card-api",
        api.status,
        api.status === "ok" ? "HEALTHY" : "DOWN",
        api.detail,
        {
          latency: api.latency_ms !== null ? `${api.latency_ms} ms` : "—",
          uptime: fmtUptime(api.uptime_seconds),
        }
      );

      const pool = database.pool || {};
      updateCard(
        "card-db",
        database.status,
        database.status === "ok" ? "HEALTHY" : database.status.toUpperCase(),
        database.detail,
        {
          checked_out: pool.checked_out ?? "—",
          pool_size: pool.pool_size ?? "—",
        }
      );

      const primaryWorker = (worker.workers && worker.workers[0]) || null;
      updateCard(
        "card-worker",
        worker.status,
        worker.status === "ok" ? "ACTIVE" : worker.status.toUpperCase(),
        worker.detail,
        {
          hb_age: primaryWorker ? `${primaryWorker.heartbeat_age_seconds}s` : "—",
          processed: primaryWorker ? primaryWorker.jobs_processed : "—",
        }
      );

      const counts = pipeline.counts || {};
      updateCard(
        "card-pipeline",
        pipeline.status,
        pipeline.status === "ok" ? "NOMINAL" : pipeline.status.toUpperCase(),
        pipeline.detail,
        {
          pending: counts.pending ?? 0,
          failed: counts.failed ?? 0,
        }
      );

      const http = data.http_metrics || {};
      document.getElementById("m-total-req").textContent = http.total_requests ?? 0;
      document.getElementById("m-error-rate").textContent = `${((http.error_rate_5xx || 0) * 100).toFixed(1)}%`;
      document.getElementById("m-avg-latency").textContent = `${http.avg_latency_ms ?? 0} ms`;
      document.getElementById("m-completed").textContent = counts.completed ?? 0;
      document.getElementById("m-processing").textContent = counts.processing ?? 0;
      document.getElementById("m-oldest-pending").textContent =
        pipeline.oldest_pending_age_seconds !== null && pipeline.oldest_pending_age_seconds !== undefined
          ? `${pipeline.oldest_pending_age_seconds} s`
          : "0.0 s";

      renderCatalog(data.products);
      renderOrders(data.recent_orders);
    } catch (err) {
      appendEvent(`Dashboard failed to poll /api/status: ${err.message}`, "err");
      lastUpdatedEl.textContent = "Poll failed";
    }
  }

  function startPolling() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(() => {
      if (!pollingPaused) pollStatus();
    }, POLL_MS);
  }

  toggleBtn.addEventListener("click", () => {
    pollingPaused = !pollingPaused;
    toggleBtn.textContent = pollingPaused ? "Resume Polling" : "Pause Polling";
    appendEvent(pollingPaused ? "Live polling paused." : "Live polling resumed.", "info");
  });

  refreshBtn.addEventListener("click", () => pollStatus());
  clearLogBtn.addEventListener("click", () => {
    eventLogEl.innerHTML = "";
    appendEvent("Timeline cleared.", "info");
  });

  testOrderForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    orderFeedback.className = "feedback";
    orderFeedback.textContent = "Submitting order...";
    try {
      const res = await fetch("/api/test-order", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          product_id: Number(productSelect.value),
          quantity: Number(quantityInput.value),
        }),
      });
      const body = await res.json();
      if (!res.ok) {
        orderFeedback.className = "feedback err";
        orderFeedback.textContent = `Order rejected (${res.status}): ${body.detail || "Unknown error"}`;
        appendEvent(`Test order failed (${res.status}): ${body.detail || "error"}`, "err");
      } else {
        orderFeedback.className = "feedback ok";
        orderFeedback.textContent = `Order #${body.id} queued (${fmtCents(body.total_cents)}) — worker will fulfill shortly.`;
        appendEvent(`Submitted Order #${body.id} (qty ${body.quantity}, ${fmtCents(body.total_cents)}).`, "ok");
        setTimeout(pollStatus, 350);
      }
    } catch (err) {
      orderFeedback.className = "feedback err";
      orderFeedback.textContent = `Request failed: ${err.message}`;
    }
  });

  pollStatus();
  startPolling();
})();
