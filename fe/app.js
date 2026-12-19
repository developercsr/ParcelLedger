(() => {
  "use strict";

  const state = {
    selectedFiles: [],
    batchesById: {},
    errorsBatchId: null,
    errorsOffset: 0,
    errorsLimit: 25,
    merchantOffset: 0,
    merchantLimit: 25,
  };

  const API_BASE_URL = "http://127.0.0.1:8000/api/v1";

  const $ = (id) => document.getElementById(id);

  function apiBase() {
    return API_BASE_URL;
  }

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtInt(n) {
    return Number(n || 0).toLocaleString("en-IN");
  }

  function fmtRupees(paise, signed = false) {
    const val = Number(paise || 0);
    const absRs = (Math.abs(val) / 100).toLocaleString("en-IN", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });
    const sign = val < 0 ? "-" : signed && val > 0 ? "+" : "";
    return `${sign}₹${absRs}`;
  }

  function fmtDate(iso) {
    if (!iso) return "None";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return escapeHtml(iso);
    return d.toISOString().replace("T", " ").replace(".000Z", "Z");
  }

  function statusBadge(status) {
    const s = String(status || "").toUpperCase();
    let cls = "badge-muted";
    if (s === "COMPLETED" || s === "DELIVERED") cls = "badge-success";
    else if (s === "RUNNING" || s === "SCANS_STORED" || s === "IN_TRANSIT" || s === "PICKED_UP") cls = "badge-info";
    else if (s === "PENDING") cls = "badge-warn";
    else if (s === "FAILED" || s === "DELIVERY_FAILED") cls = "badge-danger";
    return `<span class="badge ${cls}">${escapeHtml(s)}</span>`;
  }

  function showAlert(el, msg, type = "info") {
    el.textContent = msg;
    el.className = `alert alert-${type}`;
    el.classList.remove("hidden");
  }

  function hideAlert(el) {
    el.classList.add("hidden");
  }

  async function apiFetch(path, options = {}) {
    const headers = options.body instanceof FormData
      ? { ...(options.headers || {}) }
      : { "Content-Type": "application/json", ...(options.headers || {}) };

    let resp;
    try {
      resp = await fetch(`${apiBase()}${path}`, {
        ...options,
        headers,
      });
    } catch (err) {
      throw new Error(
        `Network/CORS error reaching ${apiBase()}${path}. Ensure backend is running and reachable.`
      );
    }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `HTTP ${resp.status}`);
    }
    return data;
  }

  // ==================== TAB NAVIGATION ====================
  function switchView(viewName) {
    document.querySelectorAll(".tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === viewName);
    });
    document.querySelectorAll(".view").forEach((sec) => {
      sec.classList.toggle("active", sec.id === `view-${viewName}`);
    });
  }

  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  // ==================== HEALTH ====================
  async function checkHealth() {
    const badge = $("healthBadge");
    try {
      const data = await apiFetch("/health");
      badge.textContent = `OK (${data.sql} / ${data.nosql?.backend || "nosql"})`;
      badge.className = "badge badge-success";
    } catch (err) {
      badge.textContent = "Offline";
      badge.className = "badge badge-danger";
    }
  }

  $("checkHealthBtn").addEventListener("click", () => {
    checkHealth();
    loadBatches();
  });

  // ==================== VIEW 1: BATCH MONITOR ====================
  function renderBatchResult(b) {
    const card = $("latestResultCard");
    card.classList.remove("hidden");

    const sum = b.accepted_count + b.duplicate_count + b.rejected_count;
    const sumOk = b.status === "COMPLETED" && sum === b.total_rows;
    const elapsed = b.elapsed_seconds != null ? `${b.elapsed_seconds.toFixed(3)}s` : "None";

    $("latestBatchIdTitle").textContent = b.batch_id;
    $("latestResultSub").textContent = b.error_message
      ? `Error: ${b.error_message}`
      : `Counts sum check: ${fmtInt(sum)} / ${fmtInt(b.total_rows)}`;

    const canRetry = b.status !== "COMPLETED";
    $("latestResultActions").innerHTML = `
      ${statusBadge(b.status)}
      <button type="button" class="btn btn-secondary btn-sm" id="latestErrorsBtn">
        Inspect Errors (${fmtInt(b.rejected_count)})
      </button>
      <button type="button" class="btn btn-secondary btn-sm" id="latestReportBtn">
        Merchant Report
      </button>
      ${
        canRetry
          ? `<button type="button" class="btn btn-primary btn-sm" id="latestRetryBtn">Retry</button>`
          : ""
      }
    `;

    $("latestErrorsBtn").addEventListener("click", () => openBatchErrors(b.batch_id));
    if (canRetry) {
      $("latestRetryBtn").addEventListener("click", (e) => runBatchRetry(b.batch_id, e.currentTarget));
    }
    $("latestReportBtn").addEventListener("click", () => {
      $("filterBatchId").value = b.batch_id;
      state.merchantOffset = 0;
      switchView("merchants");
      if ($("filterMerchantId").value.trim()) {
        loadMerchantReport();
      } else {
        resetMerchantReportView();
        showAlert(
          $("merchantReportMsg"),
          `Enter a Merchant ID to view its credit report for batch '${b.batch_id}'.`,
          "info"
        );
        $("filterMerchantId").focus();
      }
    });

    $("latestResultKpis").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">Input Rows</div>
        <div class="kpi-value">${fmtInt(b.total_rows)}</div>
        <div class="kpi-sub">${b.progress_percent}% (${sumOk ? "Exact match" : `Sum: ${fmtInt(sum)}`})</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Accepted</div>
        <div class="kpi-value pos">${fmtInt(b.accepted_count)}</div>
        <div class="kpi-sub">Stored in NoSQL</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Duplicate</div>
        <div class="kpi-value">${fmtInt(b.duplicate_count)}</div>
        <div class="kpi-sub">Idempotent skips</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Rejected</div>
        <div class="kpi-value ${b.rejected_count > 0 ? "neg" : ""}">${fmtInt(b.rejected_count)}</div>
        <div class="kpi-sub">Recorded in error log</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Elapsed Time</div>
        <div class="kpi-value mono">${elapsed}</div>
        <div class="kpi-sub">End-to-end processing</div>
      </div>
    `;

    const breakdownEntries = Object.entries(b.rejection_breakdown || {});
    const breakdownRow = $("latestBreakdownRow");
    if (breakdownEntries.length) {
      breakdownRow.classList.remove("hidden");
      breakdownRow.innerHTML =
        '<span class="hint"><strong>Rejection Breakdown:</strong></span>' +
        breakdownEntries
          .map(
            ([reason, count]) =>
              `<span class="badge badge-danger">${escapeHtml(reason)}: ${fmtInt(count)}</span>`
          )
          .join("");
    } else {
      breakdownRow.classList.add("hidden");
      breakdownRow.innerHTML = "";
    }
  }

  async function loadBatches() {
    const tbody = $("batchesTableBody");
    try {
      const batches = await apiFetch("/batches?limit=50");
      state.batchesById = {};
      batches.forEach((b) => {
        state.batchesById[b.batch_id] = b;
      });

      if (!batches.length) {
        tbody.innerHTML = '<tr><td colspan="10" class="empty">No batches uploaded yet.</td></tr>';
        return;
      }

      tbody.innerHTML = batches
        .map((b) => {
          const sum = b.accepted_count + b.duplicate_count + b.rejected_count;
          const sumOk = b.status === "COMPLETED" && sum === b.total_rows;
          const elapsed = b.elapsed_seconds != null ? `${b.elapsed_seconds.toFixed(2)}s` : "None";
          const canRetry = b.status !== "COMPLETED";
          const titleErr = b.error_message ? ` title="${escapeHtml(b.error_message)}"` : "";

          return `
            <tr>
              <td class="mono"${titleErr}>${escapeHtml(b.batch_id)}</td>
              <td>${statusBadge(b.status)}</td>
              <td class="progress-box">
                <div class="progress-track">
                  <div class="progress-fill" style="width:${Math.min(100, b.progress_percent)}%"></div>
                </div>
                <span class="hint">${b.progress_percent}%</span>
              </td>
              <td class="num">${fmtInt(b.total_rows)}</td>
              <td class="num">${fmtInt(b.accepted_count)}</td>
              <td class="num">${fmtInt(b.duplicate_count)}</td>
              <td class="num">${fmtInt(b.rejected_count)}</td>
              <td class="num">${sumOk ? '<span class="badge badge-success">OK</span>' : '<span class="badge badge-warn">' + fmtInt(sum) + "</span>"}</td>
              <td class="num">${elapsed}</td>
              <td>
                <div class="field-actions">
                  <button type="button" class="btn btn-secondary btn-sm" data-view-batch="${escapeHtml(b.batch_id)}">
                    Result
                  </button>
                  <button type="button" class="btn btn-secondary btn-sm" data-errors-batch="${escapeHtml(b.batch_id)}">
                    Errors (${fmtInt(b.rejected_count)})
                  </button>
                  ${
                    canRetry
                      ? `<button type="button" class="btn btn-primary btn-sm" data-retry-batch="${escapeHtml(b.batch_id)}">Retry</button>`
                      : ""
                  }
                </div>
              </td>
            </tr>
          `;
        })
        .join("");
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="10" class="empty">${escapeHtml(err.message)}</td></tr>`;
    }
  }

  function openBatchErrors(batchId) {
    state.errorsBatchId = batchId;
    state.errorsOffset = 0;
    $("errorReasonFilter").value = "";
    loadBatchErrors();
  }

  async function runBatchRetry(batchId, triggerBtn) {
    if (triggerBtn) triggerBtn.disabled = true;
    showAlert($("batchFormMsg"), `Retrying batch '${batchId}' (waiting until complete)...`, "info");
    try {
      const res = await apiFetch(`/batches/${encodeURIComponent(batchId)}/retry`, { method: "POST" });
      renderBatchResult(res);
      showAlert(
        $("batchFormMsg"),
        `Batch '${res.batch_id}' finished with status ${res.status}.`,
        res.status === "COMPLETED" ? "success" : "info"
      );
      await loadBatches();
    } catch (err) {
      showAlert($("batchFormMsg"), err.message, "error");
    } finally {
      if (triggerBtn) triggerBtn.disabled = false;
    }
  }

  $("batchesTableBody").addEventListener("click", async (e) => {
    const viewBtn = e.target.closest("[data-view-batch]");
    if (viewBtn) {
      const b = state.batchesById[viewBtn.dataset.viewBatch];
      if (b) {
        renderBatchResult(b);
      }
      return;
    }

    const errBtn = e.target.closest("[data-errors-batch]");
    if (errBtn) {
      openBatchErrors(errBtn.dataset.errorsBatch);
      return;
    }

    const retryBtn = e.target.closest("[data-retry-batch]");
    if (retryBtn) {
      await runBatchRetry(retryBtn.dataset.retryBatch, retryBtn);
    }
  });

  function renderSelectedFiles() {
    const listEl = $("selectedFilesList");
    const clearBtn = $("clearFilesBtn");
    if (!state.selectedFiles.length) {
      listEl.classList.add("hidden");
      listEl.innerHTML = "";
      clearBtn.classList.add("hidden");
      return;
    }
    listEl.classList.remove("hidden");
    clearBtn.classList.remove("hidden");
    listEl.innerHTML = state.selectedFiles
      .map(
        (f, idx) => `
          <span class="file-chip">
            <span class="mono">${escapeHtml(f.name)}</span>
            <button type="button" class="file-chip-remove" data-remove-file="${idx}" title="Remove file">&times;</button>
          </span>
        `
      )
      .join("");
  }

  function addSelectedFiles(fileList) {
    const msgEl = $("batchFormMsg");
    const incoming = Array.from(fileList || []);
    if (!incoming.length) return;

    const invalid = incoming.find((f) => {
      const n = f.name.toLowerCase();
      return !(n.endsWith(".json") || n.endsWith(".jsonl") || n.endsWith(".ndjson"));
    });
    if (invalid) {
      showAlert(
        msgEl,
        `Unsupported file '${invalid.name}'. Allowed extensions: .json, .jsonl, .ndjson.`,
        "error"
      );
      return;
    }

    hideAlert(msgEl);
    incoming.forEach((file) => {
      const existingIdx = state.selectedFiles.findIndex((x) => x.name === file.name);
      if (existingIdx >= 0) {
        state.selectedFiles[existingIdx] = file;
      } else {
        state.selectedFiles.push(file);
      }
    });
    renderSelectedFiles();
  }

  $("batchFileInput").addEventListener("change", (e) => {
    addSelectedFiles(e.target.files);
    e.target.value = "";
  });

  $("uploadDropZone").addEventListener("dragover", (e) => {
    e.preventDefault();
    $("uploadDropZone").classList.add("drag-over");
  });
  $("uploadDropZone").addEventListener("dragleave", () => {
    $("uploadDropZone").classList.remove("drag-over");
  });
  $("uploadDropZone").addEventListener("drop", (e) => {
    e.preventDefault();
    $("uploadDropZone").classList.remove("drag-over");
    addSelectedFiles(e.dataTransfer?.files);
  });

  $("selectedFilesList").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-remove-file]");
    if (!btn) return;
    const idx = Number(btn.dataset.removeFile);
    state.selectedFiles.splice(idx, 1);
    renderSelectedFiles();
  });

  $("clearFilesBtn").addEventListener("click", () => {
    state.selectedFiles = [];
    $("batchFileInput").value = "";
    renderSelectedFiles();
  });

  $("uploadBatchForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msgEl = $("batchFormMsg");
    const submitBtn = $("uploadSubmitBtn");
    const files = state.selectedFiles;

    hideAlert(msgEl);
    if (!files.length) {
      showAlert(msgEl, "Please add at least one .json, .jsonl, or .ndjson file.", "error");
      return;
    }

    const formData = new FormData();
    files.forEach((f) => formData.append("files", f));
    const customId = $("batchIdInput").value.trim();
    if (customId) formData.append("batch_id", customId);

    submitBtn.disabled = true;
    submitBtn.textContent = "Processing...";
    showAlert(
      msgEl,
      `Uploading ${files.length} file(s) and processing batch (waiting until complete)...`,
      "info"
    );

    try {
      const res = await apiFetch("/batches/upload", {
        method: "POST",
        body: formData,
      });
      renderBatchResult(res);
      showAlert(
        msgEl,
        `Batch '${res.batch_id}' ${res.status}: ${fmtInt(res.accepted_count)} accepted, ${fmtInt(res.duplicate_count)} duplicate, ${fmtInt(res.rejected_count)} rejected (${res.elapsed_seconds?.toFixed(2) ?? "None"}s).`,
        res.status === "COMPLETED" ? "success" : "error"
      );
      state.selectedFiles = [];
      $("batchFileInput").value = "";
      renderSelectedFiles();
      await loadBatches();
    } catch (err) {
      showAlert(msgEl, err.message, "error");
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Upload & Process";
    }
  });

  $("refreshBatchesBtn").addEventListener("click", loadBatches);

  async function loadBatchErrors() {
    if (!state.errorsBatchId) return;
    $("batchErrorsCard").classList.remove("hidden");
    $("errorsBatchTitle").textContent = state.errorsBatchId;
    const reason = $("errorReasonFilter").value;
    const params = new URLSearchParams({
      limit: String(state.errorsLimit),
      offset: String(state.errorsOffset),
    });
    if (reason) params.set("reason", reason);

    const tbody = $("errorsTableBody");
    try {
      const data = await apiFetch(
        `/batches/${encodeURIComponent(state.errorsBatchId)}/errors?${params.toString()}`
      );
      $("errorsSummaryText").textContent = `${fmtInt(data.total)} rejected row(s)`;
      if (!data.items.length) {
        tbody.innerHTML = '<tr><td colspan="6" class="empty">No matching rejections.</td></tr>';
      } else {
        tbody.innerHTML = data.items
          .map(
            (r) => `
            <tr>
              <td class="mono">${escapeHtml(r.filename)}</td>
              <td class="num">${fmtInt(r.line_number)}</td>
              <td><span class="badge badge-danger">${escapeHtml(r.reason)}</span></td>
              <td class="mono">${escapeHtml(r.event_id || "None")}</td>
              <td class="mono">${escapeHtml(r.parcel_id || "None")}</td>
              <td>${escapeHtml(r.detail || "")}</td>
            </tr>
          `
          )
          .join("");
      }

      const start = data.total === 0 ? 0 : state.errorsOffset + 1;
      const end = Math.min(state.errorsOffset + data.items.length, data.total);
      $("errorsPageInfo").textContent = `${start}–${end} of ${fmtInt(data.total)}`;
      $("errorsPrevBtn").disabled = state.errorsOffset === 0;
      $("errorsNextBtn").disabled = state.errorsOffset + data.items.length >= data.total;
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="6" class="empty">${escapeHtml(err.message)}</td></tr>`;
    }
  }

  $("errorReasonFilter").addEventListener("change", () => {
    state.errorsOffset = 0;
    loadBatchErrors();
  });
  $("errorsPrevBtn").addEventListener("click", () => {
    state.errorsOffset = Math.max(0, state.errorsOffset - state.errorsLimit);
    loadBatchErrors();
  });
  $("errorsNextBtn").addEventListener("click", () => {
    state.errorsOffset += state.errorsLimit;
    loadBatchErrors();
  });
  $("closeErrorsBtn").addEventListener("click", () => {
    $("batchErrorsCard").classList.add("hidden");
    state.errorsBatchId = null;
  });

  // ==================== VIEW 2: PARCEL SEARCH ====================
  function renderParcelJourney(p) {
    const byKind = {
      PICKED_UP: [],
      IN_TRANSIT: [],
      DELIVERY_FAILED: [],
      DELIVERED: [],
    };
    (p.timeline || []).forEach((s) => {
      if (byKind[s.kind]) byKind[s.kind].push(s);
    });

    const firstPicked = byKind.PICKED_UP[0] || null;
    const latestTransit = byKind.IN_TRANSIT[byKind.IN_TRANSIT.length - 1] || null;
    const latestFailed = byKind.DELIVERY_FAILED[byKind.DELIVERY_FAILED.length - 1] || null;
    const determiningDelivered =
      byKind.DELIVERED.find((s) => s.event_id === p.delivery_event_id) ||
      byKind.DELIVERED[0] ||
      null;

    const steps = [
      {
        title: "Order Placed",
        time: null,
        cls: "step-done",
        sub: `Shipment registered (Promised: ${fmtDate(p.promised_at)})`,
      },
      {
        title: "Picked Up",
        time: firstPicked ? firstPicked.occurred_at : null,
        cls: firstPicked ? "step-done" : "step-missing",
        sub: firstPicked
          ? `${byKind.PICKED_UP.length} scan(s) · ${firstPicked.device_id}`
          : "Missing / Not scanned",
      },
      {
        title: "In Transit",
        time: latestTransit ? latestTransit.occurred_at : null,
        cls: latestTransit ? "step-done" : "step-missing",
        sub: latestTransit
          ? `${byKind.IN_TRANSIT.length} scan(s) · ${latestTransit.device_id}`
          : "Missing / Not scanned",
      },
      {
        title: "Delivery Attempted",
        time: latestFailed ? latestFailed.occurred_at : null,
        cls: latestFailed ? "step-failed" : "step-missing",
        sub: latestFailed
          ? `${byKind.DELIVERY_FAILED.length} failed attempt(s) · ${latestFailed.device_id}`
          : "No failed attempts",
      },
      {
        title: "Delivered",
        time: p.actual_delivered_at || (determiningDelivered ? determiningDelivered.occurred_at : null),
        cls: p.actual_delivered_at || determiningDelivered ? "step-delivered" : "step-missing",
        sub: determiningDelivered
          ? `Event ${determiningDelivered.event_id} · ${determiningDelivered.device_id}`
          : "Pending delivery",
      },
    ];

    $("parcelJourneyTrack").innerHTML = steps
      .map((st) => {
        const formattedTime = st.time ? fmtDate(st.time) : "None";
        return `
          <div class="journey-step ${st.cls}">
            <div class="journey-step-head">
              <span class="journey-dot"></span>
              <span class="journey-title">${escapeHtml(st.title)}</span>
            </div>
            <div class="journey-time ${st.time ? "" : "is-none"}">${escapeHtml(formattedTime)}</div>
            <div class="journey-sub">${escapeHtml(st.sub)}</div>
          </div>
        `;
      })
      .join("");
  }

  async function lookupParcel(parcelId) {
    const msgEl = $("parcelSearchMsg");
    const resultArea = $("parcelResultArea");
    hideAlert(msgEl);

    try {
      const p = await apiFetch(`/parcels/${encodeURIComponent(parcelId)}`);
      resultArea.classList.remove("hidden");

      const netClass = p.net_credit_paise > 0 ? "pos" : p.net_credit_paise < 0 ? "neg" : "";
      $("parcelSummaryGrid").innerHTML = `
        <div class="kpi-card">
          <div class="kpi-label">Parcel / Merchant</div>
          <div class="kpi-value mono">${escapeHtml(p.parcel_id)}</div>
          <div class="kpi-sub">${escapeHtml(p.merchant_id)} (${escapeHtml(p.merchant_name)})</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Current Status</div>
          <div class="kpi-value">${statusBadge(p.current_status)}</div>
          <div class="kpi-sub">Delivery event: <span class="mono">${escapeHtml(p.delivery_event_id || "None")}</span></div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Promised Delivery (UTC)</div>
          <div class="kpi-value mono" style="font-size:0.95rem">${fmtDate(p.promised_at)}</div>
          <div class="kpi-sub">Fee: ${fmtRupees(p.shipping_fee_paise)} (${fmtInt(p.shipping_fee_paise)} paise)</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Actual Delivery (UTC)</div>
          <div class="kpi-value mono" style="font-size:0.95rem">${fmtDate(p.actual_delivered_at)}</div>
          <div class="kpi-sub">Earliest DELIVERED scan</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Net Credit</div>
          <div class="kpi-value ${netClass}">${fmtRupees(p.net_credit_paise)}</div>
          <div class="kpi-sub">${fmtInt(p.net_credit_paise)} paise</div>
        </div>
      `;

      renderParcelJourney(p);

      $("timelineCountHint").textContent = `${p.timeline.length} scan(s)`;
      const timelineEl = $("parcelTimelineList");
      if (!p.timeline.length) {
        timelineEl.innerHTML = '<div class="empty">No accepted scans in MongoDB for this parcel.</div>';
      } else {
        timelineEl.innerHTML = p.timeline
          .map((s) => {
            const isDet = s.event_id === p.delivery_event_id;
            return `
              <div class="timeline-item ${isDet ? "determining" : ""}">
                <div class="timeline-head">
                  <div>
                    ${statusBadge(s.kind)}
                    <strong class="mono">${escapeHtml(s.event_id)}</strong>
                    ${isDet ? '<span class="badge badge-success">Determining Delivery</span>' : ""}
                  </div>
                  <span class="mono">${escapeHtml(fmtDate(s.occurred_at))}</span>
                </div>
                <div class="timeline-meta">
                  Device: <strong class="mono">${escapeHtml(s.device_id)}</strong>
                  &middot; Batch: <span class="mono">${escapeHtml(s.batch_id)}</span>
                  (<span class="mono">${escapeHtml(s.filename)}:${s.line_number}</span>)
                </div>
                <pre class="meta-pre">${escapeHtml(JSON.stringify(s.metadata, null, 2))}</pre>
              </div>
            `;
          })
          .join("");
      }

      $("ledgerCountHint").textContent = `${p.credit_history.length} ledger entry(s)`;
      const ledgerBody = $("parcelLedgerBody");
      if (!p.credit_history.length) {
        ledgerBody.innerHTML = '<tr><td colspan="5" class="empty">No ledger adjustments.</td></tr>';
      } else {
        ledgerBody.innerHTML = p.credit_history
          .map((c) => {
            const cls = c.amount_paise > 0 ? "pos" : "neg";
            return `
              <tr>
                <td class="num">${c.id}</td>
                <td class="mono">${escapeHtml(c.batch_id)}</td>
                <td class="mono">${escapeHtml(c.delivery_event_id)}</td>
                <td class="num ${cls}">${fmtRupees(c.amount_paise, true)}</td>
                <td class="mono">${fmtDate(c.created_at)}</td>
              </tr>
            `;
          })
          .join("");
      }
    } catch (err) {
      resultArea.classList.add("hidden");
      showAlert(msgEl, err.message, "error");
    }
  }

  $("parcelSearchForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const id = $("parcelIdInput").value.trim();
    if (id) lookupParcel(id);
  });

  // ==================== VIEW 3: MERCHANT REPORT ====================
  function resetMerchantReportView(emptyText = "Enter a Merchant ID and click Run Report.") {
    $("merchantKpiGrid").innerHTML = "";
    $("merchantTableHint").textContent = "";
    $("merchantReportBody").innerHTML = `<tr><td colspan="9" class="empty">${escapeHtml(emptyText)}</td></tr>`;
    $("merchantPageInfo").textContent = "";
    $("merchantPrevBtn").disabled = true;
    $("merchantNextBtn").disabled = true;
  }

  async function loadMerchantReport() {
    const msgEl = $("merchantReportMsg");
    hideAlert(msgEl);

    const mId = $("filterMerchantId").value.trim();
    const bId = $("filterBatchId").value.trim();
    if (!mId) {
      resetMerchantReportView();
      showAlert(msgEl, "Please enter a Merchant ID to run the report.", "error");
      return;
    }

    const params = new URLSearchParams({
      merchant_id: mId,
      limit: String(state.merchantLimit),
      offset: String(state.merchantOffset),
    });
    if (bId) params.set("batch_id", bId);

    try {
      const data = await apiFetch(`/merchants/report?${params.toString()}`);

      $("merchantKpiGrid").innerHTML = `
        <div class="kpi-card">
          <div class="kpi-label">Positive Credits</div>
          <div class="kpi-value pos">${fmtRupees(data.positive_credits_paise, true)}</div>
          <div class="kpi-sub">${fmtInt(data.positive_credits_paise)} paise</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Reversals</div>
          <div class="kpi-value neg">${fmtRupees(data.reversals_paise)}</div>
          <div class="kpi-sub">${fmtInt(data.reversals_paise)} paise</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Net Change</div>
          <div class="kpi-value">${fmtRupees(data.net_change_paise, true)}</div>
          <div class="kpi-sub">${fmtInt(data.net_change_paise)} paise</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Affected Parcels</div>
          <div class="kpi-value">${fmtInt(data.affected_parcel_count)}</div>
          <div class="kpi-sub">${fmtInt(data.total_entries)} ledger entries</div>
        </div>
      `;

      $("merchantTableHint").textContent = `${fmtInt(data.total_entries)} matching ledger row(s)`;
      const tbody = $("merchantReportBody");
      if (!data.entries.length) {
        tbody.innerHTML = '<tr><td colspan="9" class="empty">No ledger entries match these filters.</td></tr>';
      } else {
        tbody.innerHTML = data.entries
          .map((row) => {
            const cls = row.amount_paise > 0 ? "pos" : "neg";
            return `
              <tr>
                <td class="num">${row.ledger_id}</td>
                <td>
                  <button type="button" class="btn-link mono" data-drill-parcel="${escapeHtml(row.parcel_id)}">
                    ${escapeHtml(row.parcel_id)}
                  </button>
                </td>
                <td><span class="mono">${escapeHtml(row.merchant_id)}</span> (${escapeHtml(row.merchant_name)})</td>
                <td class="mono">${escapeHtml(row.batch_id)}</td>
                <td class="mono">${escapeHtml(row.delivery_event_id)}</td>
                <td>${statusBadge(row.current_status)}</td>
                <td class="num">${fmtRupees(row.shipping_fee_paise)}</td>
                <td class="num ${cls}">${fmtRupees(row.amount_paise, true)}</td>
                <td class="num">${fmtRupees(row.net_credit_paise)}</td>
              </tr>
            `;
          })
          .join("");
      }

      const start = data.total_entries === 0 ? 0 : state.merchantOffset + 1;
      const end = Math.min(state.merchantOffset + data.entries.length, data.total_entries);
      $("merchantPageInfo").textContent = `${start}–${end} of ${fmtInt(data.total_entries)}`;
      $("merchantPrevBtn").disabled = state.merchantOffset === 0;
      $("merchantNextBtn").disabled = state.merchantOffset + state.merchantLimit >= data.total_entries;
    } catch (err) {
      resetMerchantReportView("No report loaded.");
      showAlert(msgEl, err.message, "error");
    }
  }

  $("merchantFilterForm").addEventListener("submit", (e) => {
    e.preventDefault();
    state.merchantOffset = 0;
    loadMerchantReport();
  });

  $("clearMerchantFiltersBtn").addEventListener("click", () => {
    $("filterMerchantId").value = "";
    $("filterBatchId").value = "";
    state.merchantOffset = 0;
    hideAlert($("merchantReportMsg"));
    resetMerchantReportView();
  });

  $("merchantPrevBtn").addEventListener("click", () => {
    state.merchantOffset = Math.max(0, state.merchantOffset - state.merchantLimit);
    loadMerchantReport();
  });
  $("merchantNextBtn").addEventListener("click", () => {
    state.merchantOffset += state.merchantLimit;
    loadMerchantReport();
  });

  $("merchantReportBody").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-drill-parcel]");
    if (!btn) return;
    const pid = btn.dataset.drillParcel;
    $("parcelIdInput").value = pid;
    switchView("parcels");
    lookupParcel(pid);
  });

  // ==================== INIT ====================
  checkHealth();
  loadBatches();
  resetMerchantReportView();
})();
