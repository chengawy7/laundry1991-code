/* 1991 Laundry — Customer Service Management Controller */
const state = {
  cases: [],
  kpis: {},
  globalKpis: {},
  periodLabel: "All Dates",
  totalAll: 0,
  hasSamples: false,
  viewMode: "table", // 'table' | 'cards'
  entryMode: "auto", // 'auto' | 'manual'
  activePasteSlot: "before",
  uploadedBefore: "",
  uploadedAfter: "",
  currentDetailCase: null,
  currentCloseCaseId: null,
  dailyReports: [],
  dailyCustomFields: [],
  dailyDetails: { signal_details: [], campaign_breakdown: [] },
  pinnedDailyFields: [],
  weeklyData: null,
  weeklySelectedCaseIds: new Set(),
  syncStatus: null,
};

const $ = (id) => document.getElementById(id);

function showToast(msg, duration = 3200) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.add("hidden"), duration);
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatBhd(val) {
  const num = Number(val || 0);
  return `${num.toFixed(3)} BHD`;
}

function buildWaLink(phone) {
  const digits = String(phone || "").replace(/\D/g, "");
  if (!digits) return "";
  if (digits.length === 8) return `https://wa.me/973${digits}`;
  if (digits.startsWith("00")) return `https://wa.me/${digits.slice(2)}`;
  return `https://wa.me/${digits}`;
}

function getDashboardFilters() {
  return {
    search: $("fSearch").value.trim(),
    date_mode: $("fDateMode").value,
    month: $("fMonth").value,
    date_from: $("fDateFrom").value,
    date_to: $("fDateTo").value,
    statuses: $("fStatus").value,
    issue_type: $("fIssue").value,
    item_category: $("fCategory").value,
    alert_filter: $("fAlert").value,
    sort_by: $("fSort").value,
  };
}

function buildQueryString(params) {
  const sp = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && String(v).trim() !== "") {
      sp.set(k, String(v));
    }
  });
  return sp.toString();
}

async function fetchCases() {
  const qs = buildQueryString(getDashboardFilters());
  const res = await fetch(`/api/cases?${qs}`);
  const data = await res.json();
  state.cases = data.cases || [];
  state.kpis = data.kpis || {};
  state.globalKpis = data.global_kpis || {};
  state.periodLabel = data.period_label || "All Dates";
  state.totalAll = data.total_all || 0;
  state.hasSamples = Boolean(data.has_samples);

  renderAll();
}

function renderAll() {
  renderTopButtons();
  renderUrgentBanner();
  renderKpis();
  renderFilterCount();
  renderCases();
}

function renderTopButtons() {
  $("btnClearSamples").classList.toggle("hidden", !state.hasSamples);
}

function renderUrgentBanner() {
  const g = state.globalKpis;
  const overdueCount = g.sla_overdue_open || 0;
  const dueSoonCount = Math.max(0, (g.sla_warning_open || 0) - overdueCount);
  const angryCount = g.angry_open || 0;
  const followCount = g.followup_open || 0;

  const banner = $("urgentBanner");
  if (overdueCount === 0 && dueSoonCount === 0 && angryCount === 0 && followCount === 0) {
    banner.classList.add("hidden");
    return;
  }

  const msgs = [];
  if (overdueCount > 0) msgs.push(`${overdueCount} Overdue (> 21 days)`);
  if (dueSoonCount > 0) msgs.push(`${dueSoonCount} Due within 7 days`);
  if (angryCount > 0) msgs.push(`${angryCount} Angry Customer(s)`);
  if (followCount > 0) msgs.push(`${followCount} Need Follow-up Call`);

  $("urgentBannerText").textContent = `⚠️ Attention Needed: ${msgs.join("  ·  ")}`;
  banner.classList.remove("hidden");
}

function renderKpis() {
  const k = state.kpis;
  $("kpiOpen").textContent = k.open_total ?? 0;
  $("kpiOpenBreak").textContent = `Pending: ${k.pending ?? 0} · Repair: ${k.under_repair ?? 0} · Comp: ${k.awaiting_compensation ?? 0}`;

  const overdueCount = k.sla_overdue_open ?? 0;
  const dueSoon = Math.max(0, (k.sla_warning_open ?? 0) - overdueCount);
  $("kpiOverdue").textContent = overdueCount;
  $("kpiOverdueSub").textContent = `Due in ≤ 7 days: ${dueSoon} · Critical (≤3d): ${k.sla_critical_open ?? 0}`;
  $("kpiOverdueCard").classList.toggle("has-overdue", overdueCount > 0);

  $("kpiAngry").textContent = k.followup_open ?? 0;
  $("kpiAngrySub").textContent = `Angry Customers: ${k.angry_open ?? 0} · Need Call: ${k.followup_open ?? 0}`;

  $("kpiClosed").textContent = (k.closed ?? 0) + (k.rejected ?? 0);
  $("kpiClosedSub").textContent = `Resolved ≤ 21d: ${k.sla_compliance_pct ?? 100}% · Avg: ${k.avg_resolution_days ?? 0}d`;

  const repCnt = k.repair_paid_count ?? 0;
  $("kpiRepairCost").textContent = k.repair_cost_formatted || "0.000 BHD";
  $("kpiRepairSub").textContent = `${repCnt} repaired case${repCnt === 1 ? "" : "s"} · ${state.periodLabel}`;

  const compCnt = k.comp_paid_count ?? 0;
  $("kpiTotalCost").textContent = k.total_cost_formatted || "0.000 BHD";
  $("kpiCompCost").textContent = `Comp (${compCnt}): ${k.compensation_cost_formatted || "0.000 BHD"} · Repair: ${k.repair_cost_formatted || "0.000 BHD"}`;
}

function renderFilterCount() {
  $("filterCount").textContent = `Showing ${state.cases.length} of ${state.totalAll} cases (${state.periodLabel})`;
}

function renderCases() {
  const tbody = $("casesTableBody");
  const cardsWrap = $("cardsViewWrap");
  const emptyTable = $("emptyStateTable");

  if (state.viewMode === "table") {
    $("tableViewWrap").classList.remove("hidden");
    cardsWrap.classList.add("hidden");
  } else {
    $("tableViewWrap").classList.add("hidden");
    cardsWrap.classList.remove("hidden");
  }

  if (!state.cases.length) {
    tbody.innerHTML = "";
    emptyTable.classList.remove("hidden");
    cardsWrap.innerHTML = `<div class="card empty-state" style="grid-column:1/-1;">No cases match the selected filters.</div>`;
    return;
  }

  emptyTable.classList.add("hidden");

  tbody.innerHTML = state.cases
    .map((c) => {
      const wa = buildWaLink(c.customer_phone);
      const rowCls =
        c.sla_level === "overdue" ? "row-overdue" : c.sla_level === "critical" ? "row-critical" : "";
      const beforeThumb = c.before_image
        ? `<img src="/${escapeHtml(c.before_image)}" alt="Before" />`
        : `<span>Before</span>`;
      const afterThumb = c.after_image
        ? `<img src="/${escapeHtml(c.after_image)}" alt="After" />`
        : `<span>After</span>`;

      return `
        <tr class="${rowCls}">
          <td>
            <div class="case-num">${escapeHtml(c.case_number)}</div>
            <div class="order-num">${escapeHtml(c.order_number || "—")}</div>
          </td>
          <td>
            <div class="cust-name">${escapeHtml(c.customer_name)}</div>
            <div class="phone-row">
              <span class="mono">${escapeHtml(c.customer_phone || "—")}</span>
              ${wa ? `<a class="wa-link" href="${wa}" target="_blank" rel="noopener">WA</a>` : ""}
            </div>
            <div class="tag-row">
              ${c.is_angry ? `<span class="mini-tag tag-angry">Angry</span>` : ""}
              ${c.needs_followup ? `<span class="mini-tag tag-call">Need Call</span>` : ""}
            </div>
          </td>
          <td>
            <div dir="auto" style="font-weight:600;">${escapeHtml(c.item_description || c.category_label)}</div>
            <div class="tag-row">
              <span class="mini-tag ${c.item_category === "shoes" ? "tag-shoes" : "tag-clothes"}">${c.item_category === "shoes" ? "👟 Shoes" : "👕 Clothes"}</span>
              <span class="mini-tag ${c.issue_type === "damage" ? "tag-damage" : "tag-loss"}">${c.issue_type === "damage" ? "Damage" : "Loss"}</span>
            </div>
          </td>
          <td>
            <div class="thumb-pair">
              <div class="thumb-box" title="Compare Before & After" onclick="openLightbox(${c.id})">${beforeThumb}</div>
              <div class="thumb-box" title="Compare Before & After" onclick="openLightbox(${c.id})">${afterThumb}</div>
            </div>
          </td>
          <td>
            <div class="sla-wrap">
              <div class="sla-label sla-${escapeHtml(c.sla_level)}">${escapeHtml(c.sla_label)}</div>
              <div class="sla-bar"><div class="sla-fill fill-${escapeHtml(c.sla_level)}" style="width:${c.sla_progress_pct}%"></div></div>
              <div class="sla-dates">${escapeHtml(c.complaint_date)} → ${escapeHtml(c.due_date)}</div>
            </div>
          </td>
          <td>
            <span class="status-badge st-${escapeHtml(c.status)}">${escapeHtml(c.status_label)}</span>
          </td>
          <td>
            <span class="mono" style="font-weight:700;">${escapeHtml(c.cost_bhd_formatted)}</span>
            ${c.resolution_type !== "none" ? `<div class="order-num">${escapeHtml(c.resolution_label)}</div>` : ""}
          </td>
          <td>
            <div class="action-cell">
              <button class="btn btn-sm btn-ghost" onclick="openCaseDetail(${c.id})">View</button>
              ${c.is_active ? `<button class="btn btn-sm btn-primary" onclick="openQuickClose(${c.id})">Close</button>` : ""}
            </div>
          </td>
        </tr>
      `;
    })
    .join("");

  cardsWrap.innerHTML = state.cases
    .map((c) => {
      const wa = buildWaLink(c.customer_phone);
      return `
        <div class="case-card">
          <div class="case-card-head">
            <div>
              <div class="case-num">${escapeHtml(c.case_number)} <span class="order-num">(${escapeHtml(c.order_number || "No Order")})</span></div>
              <div class="cust-name">${escapeHtml(c.customer_name)}</div>
              <div class="phone-row">
                <span class="mono">${escapeHtml(c.customer_phone || "—")}</span>
                ${wa ? `<a class="wa-link" href="${wa}" target="_blank" rel="noopener">WhatsApp</a>` : ""}
              </div>
            </div>
            <span class="status-badge st-${escapeHtml(c.status)}">${escapeHtml(c.status_label)}</span>
          </div>

          <div class="tag-row">
            <span class="mini-tag ${c.item_category === "shoes" ? "tag-shoes" : "tag-clothes"}">${c.item_category === "shoes" ? "👟 Shoes" : "👕 Clothes"}</span>
            <span class="mini-tag ${c.issue_type === "damage" ? "tag-damage" : "tag-loss"}">${c.issue_type === "damage" ? "Damage" : "Loss"}</span>
            ${c.is_angry ? `<span class="mini-tag tag-angry">Angry</span>` : ""}
            ${c.needs_followup ? `<span class="mini-tag tag-call">Need Call</span>` : ""}
          </div>

          <div dir="auto" style="font-size:14px;font-weight:600;">${escapeHtml(c.item_description || "—")}</div>

          <div class="case-card-photos">
            <div class="card-photo-box" onclick="openLightbox(${c.id})">
              ${c.before_image ? `<img src="/${escapeHtml(c.before_image)}" alt="Before" />` : `<span>No Before Photo</span>`}
            </div>
            <div class="card-photo-box" onclick="openLightbox(${c.id})">
              ${c.after_image ? `<img src="/${escapeHtml(c.after_image)}" alt="After" />` : `<span>No After Photo</span>`}
            </div>
          </div>

          <div class="sla-wrap">
            <div class="sla-label sla-${escapeHtml(c.sla_level)}">${escapeHtml(c.sla_label)}</div>
            <div class="sla-bar"><div class="sla-fill fill-${escapeHtml(c.sla_level)}" style="width:${c.sla_progress_pct}%"></div></div>
          </div>

          <div style="display:flex;justify-content:space-between;align-items:center;">
            <span class="mono" style="font-weight:800;">${escapeHtml(c.cost_bhd_formatted)}</span>
            <div class="action-cell">
              <button class="btn btn-sm btn-ghost" onclick="openCaseDetail(${c.id})">Details</button>
              ${c.is_active ? `<button class="btn btn-sm btn-primary" onclick="openQuickClose(${c.id})">Close</button>` : ""}
            </div>
          </div>
        </div>
      `;
    })
    .join("");
}

// ---------------------------------------------------------------------------
// Entry Mode Switching (Auto Extract vs Manual Entry)
// ---------------------------------------------------------------------------
function setEntryMode(mode) {
  state.entryMode = mode;
  $("modeBtnAuto").classList.toggle("active", mode === "auto");
  $("modeBtnManual").classList.toggle("active", mode === "manual");
  $("modeBtnAuto").setAttribute("aria-selected", String(mode === "auto"));
  $("modeBtnManual").setAttribute("aria-selected", String(mode === "manual"));
  $("panelAuto").classList.toggle("hidden", mode !== "auto");
  $("panelManual").classList.toggle("hidden", mode !== "manual");

  if (mode === "manual" && !$("manDate").value) {
    $("manDate").value = new Date().toISOString().slice(0, 10);
  }
}

// ---------------------------------------------------------------------------
// Image Upload (Browse, Drag-Drop, and Ctrl+V Clipboard Paste)
// ---------------------------------------------------------------------------
async function uploadImageFile(file) {
  const res = await fetch(`/api/upload?filename=${encodeURIComponent(file.name || "pasted.png")}`, {
    method: "POST",
    headers: { "X-Filename": encodeURIComponent(file.name || "pasted.png") },
    body: file,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.error || "Failed to upload photo");
  }
  const data = await res.json();
  return data.path;
}

function setDropzonePhoto(side, relPath) {
  if (side === "before") {
    state.uploadedBefore = relPath;
    const prev = $("previewBefore");
    const clr = $("clearBefore");
    if (relPath) {
      prev.innerHTML = `<img src="/${escapeHtml(relPath)}" alt="Before" />`;
      clr.classList.remove("hidden");
    } else {
      prev.innerHTML = `<div class="slot-placeholder"><div class="slot-icon">📷</div><div>Drop, click, or <b>Ctrl+V</b></div></div>`;
      clr.classList.add("hidden");
    }
  } else {
    state.uploadedAfter = relPath;
    const prev = $("previewAfter");
    const clr = $("clearAfter");
    if (relPath) {
      prev.innerHTML = `<img src="/${escapeHtml(relPath)}" alt="After" />`;
      clr.classList.remove("hidden");
    } else {
      prev.innerHTML = `<div class="slot-placeholder"><div class="slot-icon">📸</div><div>Drop, click, or <b>Ctrl+V</b></div></div>`;
      clr.classList.add("hidden");
    }
  }
}

function bindPhotoSlot(slotId, fileInputId, clearBtnId, side) {
  const slot = $(slotId);
  const input = $(fileInputId);
  const clearBtn = $(clearBtnId);

  slot.addEventListener("click", (e) => {
    if (e.target === clearBtn) return;
    state.activePasteSlot = side;
    document.querySelectorAll(".photo-slot").forEach((el) => el.classList.remove("paste-active"));
    slot.classList.add("paste-active");
    input.click();
  });

  slot.addEventListener("focus", () => {
    state.activePasteSlot = side;
    document.querySelectorAll(".photo-slot").forEach((el) => el.classList.remove("paste-active"));
    slot.classList.add("paste-active");
  });

  slot.addEventListener("dragover", (e) => {
    e.preventDefault();
    slot.classList.add("drag-over");
  });
  slot.addEventListener("dragleave", () => slot.classList.remove("drag-over"));
  slot.addEventListener("drop", async (e) => {
    e.preventDefault();
    slot.classList.remove("drag-over");
    const file = e.dataTransfer.files[0];
    if (file && file.type.startsWith("image/")) {
      try {
        const path = await uploadImageFile(file);
        setDropzonePhoto(side, path);
        showToast(side === "before" ? "Before Wash photo uploaded ✓" : "After Wash photo uploaded ✓");
      } catch (err) {
        showToast(err.message);
      }
    }
  });

  input.addEventListener("change", async () => {
    const file = input.files[0];
    if (!file) return;
    try {
      const path = await uploadImageFile(file);
      setDropzonePhoto(side, path);
      showToast(side === "before" ? "Before Wash photo uploaded ✓" : "After Wash photo uploaded ✓");
    } catch (err) {
      showToast(err.message);
    }
    input.value = "";
  });

  clearBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    setDropzonePhoto(side, "");
  });
}

document.addEventListener("paste", async (e) => {
  const items = e.clipboardData?.items;
  if (!items) return;
  for (const item of items) {
    if (item.type && item.type.startsWith("image/")) {
      const file = item.getAsFile();
      if (!file) continue;
      e.preventDefault();
      let targetSide = state.activePasteSlot || "before";
      if (targetSide === "before" && state.uploadedBefore && !state.uploadedAfter) {
        targetSide = "after";
      }
      try {
        const path = await uploadImageFile(file);
        setDropzonePhoto(targetSide, path);
        showToast(targetSide === "before" ? "Before Wash photo pasted ✓" : "After Wash photo pasted ✓");
      } catch (err) {
        showToast(err.message);
      }
      break;
    }
  }
});

// ---------------------------------------------------------------------------
// New Case Actions (Auto & Manual)
// ---------------------------------------------------------------------------
function clearAllEntryForms() {
  $("rawComplaintInput").value = "";
  $("manName").value = "";
  $("manPhone").value = "";
  $("manOrder").value = "";
  $("manDate").value = new Date().toISOString().slice(0, 10);
  $("manCategory").value = "shoes";
  $("manItem").value = "";
  $("manIssue").value = "damage";
  $("manStatus").value = "pending";
  $("manCost").value = "0.000";
  $("manComments").value = "";
  $("manAngry").checked = false;
  $("manFollowup").checked = false;
  setDropzonePhoto("before", "");
  setDropzonePhoto("after", "");
}

async function handleAutoAdd() {
  const raw = $("rawComplaintInput").value.trim();
  if (!raw && !state.uploadedBefore && !state.uploadedAfter) {
    showToast("Please paste complaint details or attach a photo first.");
    return;
  }
  const res = await fetch("/api/cases", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      raw_text: raw || "New case with attached photos",
      before_image: state.uploadedBefore,
      after_image: state.uploadedAfter,
    }),
  });
  const data = await res.json();
  if (!res.ok) {
    showToast(data.error || "Error saving case");
    return;
  }
  clearAllEntryForms();
  showToast(`Case ${data.case.case_number} added automatically ✓`);
  await fetchCases();
}

async function handleFillManualForm() {
  const raw = $("rawComplaintInput").value.trim();
  if (!raw) {
    setEntryMode("manual");
    return;
  }
  const res = await fetch("/api/parse", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ raw_text: raw }),
  });
  const { parsed } = await res.json();
  $("manName").value = parsed.customer_name || "";
  $("manPhone").value = parsed.customer_phone || "";
  $("manOrder").value = parsed.order_number || "";
  $("manDate").value = parsed.complaint_date || new Date().toISOString().slice(0, 10);
  $("manCategory").value = parsed.item_category || "shoes";
  $("manItem").value = parsed.item_description || "";
  $("manIssue").value = parsed.issue_type || "damage";
  $("manStatus").value = parsed.status || "pending";
  $("manCost").value = Number(parsed.cost_bhd || 0).toFixed(3);
  $("manAngry").checked = Boolean(parsed.is_angry);
  $("manFollowup").checked = Boolean(parsed.needs_followup);
  $("manComments").value = raw;
  setEntryMode("manual");
  showToast("Extracted details into Manual Entry form — review & save.");
}

async function handleSaveManual() {
  const name = $("manName").value.trim();
  if (!name && !$("manComments").value.trim()) {
    showToast("Please enter at least a Customer Name or Comment.");
    return;
  }
  const payload = {
    skip_auto_parse: true,
    raw_text: $("rawComplaintInput").value.trim(),
    customer_name: name || "Customer",
    customer_phone: $("manPhone").value.trim(),
    order_number: $("manOrder").value.trim(),
    complaint_date: $("manDate").value || new Date().toISOString().slice(0, 10),
    item_category: $("manCategory").value,
    item_description: $("manItem").value.trim(),
    issue_type: $("manIssue").value,
    status: $("manStatus").value,
    cost_bhd: parseFloat($("manCost").value || "0") || 0,
    is_angry: $("manAngry").checked ? 1 : 0,
    needs_followup: $("manFollowup").checked ? 1 : 0,
    before_image: state.uploadedBefore,
    after_image: state.uploadedAfter,
    comments: $("manComments").value.trim(),
  };
  const res = await fetch("/api/cases", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    showToast(data.error || "Error saving case");
    return;
  }
  clearAllEntryForms();
  showToast(`Case ${data.case.case_number} saved ✓`);
  await fetchCases();
}

// ---------------------------------------------------------------------------
// Case Detail Modal & Before/After Lightbox
// ---------------------------------------------------------------------------
function openLightbox(caseId) {
  const c = state.cases.find((x) => x.id === caseId) || state.currentDetailCase;
  if (!c) return;
  $("lbTitle").textContent = `Before vs After — ${c.case_number} (${c.customer_name})`;
  $("lbBefore").innerHTML = c.before_image
    ? `<img src="/${escapeHtml(c.before_image)}" alt="Before" />`
    : `<div class="empty-state">No Before Wash photo uploaded</div>`;
  $("lbAfter").innerHTML = c.after_image
    ? `<img src="/${escapeHtml(c.after_image)}" alt="After" />`
    : `<div class="empty-state">No After Wash photo uploaded</div>`;
  $("lightboxModal").classList.remove("hidden");
}

async function openCaseDetail(caseId) {
  const res = await fetch(`/api/cases/${caseId}`);
  if (!res.ok) {
    showToast("Failed to load case details");
    return;
  }
  const { case: c, comments_history } = await res.json();
  state.currentDetailCase = c;
  populateDetailModal(c, comments_history || []);
  $("detailModal").classList.remove("hidden");
}

function populateDetailModal(c, history) {
  $("detTitle").textContent = `${c.case_number} — ${c.customer_name}`;
  $("detSub").textContent = `21-Day Limit: ${c.sla_label}  |  Due Date: ${c.due_date}  |  Cost: ${c.cost_bhd_formatted}`;

  $("detBeforeWrap").innerHTML = c.before_image
    ? `<img src="/${escapeHtml(c.before_image)}" alt="Before" onclick="openLightbox(${c.id})" />`
    : `<div class="muted-hint">No Before Wash photo</div>`;
  $("detAfterWrap").innerHTML = c.after_image
    ? `<img src="/${escapeHtml(c.after_image)}" alt="After" onclick="openLightbox(${c.id})" />`
    : `<div class="muted-hint">No After Wash photo</div>`;

  $("detName").value = c.customer_name || "";
  $("detPhone").value = c.customer_phone || "";
  $("detOrder").value = c.order_number || "";
  $("detDate").value = c.complaint_date || "";
  $("detCategory").value = c.item_category || "shoes";
  $("detItem").value = c.item_description || "";
  $("detIssue").value = c.issue_type || "damage";
  $("detStatus").value = c.status || "pending";
  $("detResolution").value = c.resolution_type || "none";
  $("detCost").value = Number(c.cost_bhd || 0).toFixed(3);
  $("detAngry").checked = Boolean(c.is_angry);
  $("detFollowup").checked = Boolean(c.needs_followup);
  $("detFollowupNote").value = c.followup_note || "";
  $("detComments").value = c.comments || "";

  renderCommentsList(history);
}

function renderCommentsList(history) {
  const box = $("commentsList");
  if (!history.length) {
    box.innerHTML = `<div class="muted-hint">No updates recorded yet.</div>`;
    return;
  }
  box.innerHTML = history
    .map(
      (h) => `
      <div class="comment-item">
        <div class="comment-meta">${escapeHtml(h.author)} · ${escapeHtml(h.created_at)}</div>
        <div dir="auto">${escapeHtml(h.note)}</div>
      </div>
    `
    )
    .join("");
}

async function saveDetailChanges() {
  const c = state.currentDetailCase;
  if (!c) return;
  const payload = {
    customer_name: $("detName").value.trim(),
    customer_phone: $("detPhone").value.trim(),
    order_number: $("detOrder").value.trim(),
    complaint_date: $("detDate").value,
    item_category: $("detCategory").value,
    item_description: $("detItem").value.trim(),
    issue_type: $("detIssue").value,
    status: $("detStatus").value,
    resolution_type: $("detResolution").value,
    cost_bhd: parseFloat($("detCost").value || "0") || 0,
    is_angry: $("detAngry").checked ? 1 : 0,
    needs_followup: $("detFollowup").checked ? 1 : 0,
    followup_note: $("detFollowupNote").value.trim(),
    comments: $("detComments").value.trim(),
  };
  const res = await fetch(`/api/cases/${c.id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    showToast(data.error || "Failed to save changes");
    return;
  }
  state.currentDetailCase = data.case;
  populateDetailModal(data.case, data.comments_history || []);
  showToast("Changes saved ✓");
  await fetchCases();
}

// ---------------------------------------------------------------------------
// Quick Close Modal
// ---------------------------------------------------------------------------
function openQuickClose(caseId) {
  const c = state.cases.find((x) => x.id === caseId) || state.currentDetailCase;
  if (!c) return;
  state.currentCloseCaseId = c.id;
  $("closeModalTitle").textContent = `Close ${c.case_number} (${c.customer_name})`;
  $("closeResolution").value = c.issue_type === "loss" ? "compensated" : "repaired";
  $("closeCost").value = Number(c.cost_bhd || 0).toFixed(3);
  $("closeNote").value = "";
  $("closeModal").classList.remove("hidden");
}

async function confirmQuickClose() {
  const cid = state.currentCloseCaseId;
  if (!cid) return;
  const resolution = $("closeResolution").value;
  const cost = parseFloat($("closeCost").value || "0") || 0;
  const note = $("closeNote").value.trim();
  const status = resolution === "rejected_preexisting" ? "rejected" : "closed";

  const res = await fetch(`/api/cases/${cid}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      status,
      resolution_type: resolution,
      cost_bhd: cost,
      needs_followup: 0,
      comment_note: note || `Closed (${resolution}) — Cost: ${formatBhd(cost)}`,
    }),
  });
  if (!res.ok) {
    showToast("Failed to close case");
    return;
  }
  $("closeModal").classList.add("hidden");
  $("detailModal").classList.add("hidden");
  showToast("Case closed and cost recorded ✓");
  await fetchCases();
}

// ---------------------------------------------------------------------------
// Export Modal (Custom Date / Month / Status / Flags + Live Preview)
// ---------------------------------------------------------------------------
function syncExportDateInputs() {
  const mode = $("expDateMode").value;
  $("expMonthRow").classList.toggle("hidden", mode !== "month");
  $("expCustomRow").classList.toggle("hidden", mode !== "custom");
}

function getExportParams() {
  const checkedStatuses = Array.from(document.querySelectorAll(".exp-status:checked")).map((el) => el.value);
  return {
    title: $("expTitle").value.trim() || "1991 Laundry — Damage & Loss Report",
    date_mode: $("expDateMode").value,
    date_field: $("expDateField").value,
    month: $("expMonth").value,
    date_from: $("expFrom").value,
    date_to: $("expTo").value,
    statuses: checkedStatuses.length ? checkedStatuses.join(",") : "none",
    issue_type: $("expIssue").value,
    item_category: $("expCategory").value,
    angry_only: $("expAngryOnly").checked ? "1" : "0",
    sla_urgent_only: $("expSlaOnly").checked ? "1" : "0",
    include_kpis: $("expIncludeKpis").checked ? "1" : "0",
    include_comments: $("expIncludeComments").checked ? "1" : "0",
    include_photos: $("expIncludePhotos").checked ? "1" : "0",
  };
}

async function updateExportLivePreview() {
  const params = getExportParams();
  const qs = buildQueryString(params);
  const res = await fetch(`/api/cases?${qs}`);
  const data = await res.json();
  const count = (data.cases || []).length;
  const totalBhd = data.kpis?.total_cost_formatted || "0.000 BHD";
  $("expPreviewSummary").textContent = `Matching Cases: ${count}  |  Total Cost: ${totalBhd}`;
}

function openExportModal() {
  const df = getDashboardFilters();
  $("expDateMode").value = df.date_mode || "all";
  $("expMonth").value = df.month || new Date().toISOString().slice(0, 7);
  $("expFrom").value = df.date_from || "";
  $("expTo").value = df.date_to || "";
  $("expIssue").value = df.issue_type || "all";
  $("expCategory").value = df.item_category || "all";
  $("expAngryOnly").checked = df.alert_filter === "angry";
  $("expSlaOnly").checked = df.alert_filter === "sla_urgent" || df.alert_filter === "overdue";

  document.querySelectorAll(".exp-status").forEach((chk) => {
    if (df.statuses === "all") chk.checked = true;
    else if (df.statuses === "open") chk.checked = ["pending", "under_repair", "awaiting_compensation"].includes(chk.value);
    else chk.checked = df.statuses.split(",").includes(chk.value);
  });

  syncExportDateInputs();
  $("exportModal").classList.remove("hidden");
  updateExportLivePreview();
}

// ---------------------------------------------------------------------------
// Wire Up Events
// ---------------------------------------------------------------------------
function initEvents() {
  // Module tabs
  document.querySelectorAll(".mod-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".mod-tab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const mod = btn.dataset.module;
      $("moduleDamage").classList.toggle("hidden", mod !== "damage");
      $("moduleDaily").classList.toggle("hidden", mod !== "daily");
      $("moduleWeekly").classList.toggle("hidden", mod !== "weekly");
      if (mod === "daily") fetchDailyReports();
      if (mod === "weekly") fetchWeeklyReport();
    });
  });

  // Daily & Weekly Report Events
  initDailyWeeklyEvents();

  // Entry mode switcher
  $("modeBtnAuto").addEventListener("click", () => setEntryMode("auto"));
  $("modeBtnManual").addEventListener("click", () => setEntryMode("manual"));

  $("btnToggleNewCase").addEventListener("click", () => {
    $("newCaseBody").classList.toggle("hidden");
  });

  bindPhotoSlot("slotBefore", "fileBefore", "clearBefore", "before");
  bindPhotoSlot("slotAfter", "fileAfter", "clearAfter", "after");

  $("btnAutoAdd").addEventListener("click", handleAutoAdd);
  $("btnFillManual").addEventListener("click", handleFillManualForm);
  $("btnClearAuto").addEventListener("click", clearAllEntryForms);
  $("btnSaveManual").addEventListener("click", handleSaveManual);
  $("btnClearManual").addEventListener("click", clearAllEntryForms);

  // Topbar actions
  $("btnClearSamples").addEventListener("click", async () => {
    if (!confirm("Clear demo sample cases and keep only your real cases?")) return;
    const res = await fetch("/api/samples/clear", { method: "POST" });
    const data = await res.json();
    showToast(`Cleared ${data.deleted} demo cases ✓`);
    await fetchCases();
  });

  $("btnImportInbox").addEventListener("click", async () => {
    const res = await fetch("/api/inbox/import", { method: "POST" });
    const data = await res.json();
    if (data.imported_count > 0) {
      showToast(`Imported ${data.imported_count} case(s) from inbox ✓`);
      await fetchCases();
    } else {
      showToast("Inbox folder is currently empty.");
    }
  });

  $("btnOpenExport").addEventListener("click", openExportModal);

  // Urgent quick filter buttons
  $("btnQuickOverdue").addEventListener("click", () => {
    $("fAlert").value = "overdue";
    $("fStatus").value = "open";
    fetchCases();
  });
  $("btnQuickDueSoon").addEventListener("click", () => {
    $("fAlert").value = "sla_urgent";
    $("fStatus").value = "open";
    fetchCases();
  });
  $("btnQuickAngry").addEventListener("click", () => {
    $("fAlert").value = "angry";
    $("fStatus").value = "open";
    fetchCases();
  });
  $("btnQuickFollowup").addEventListener("click", () => {
    $("fAlert").value = "followup";
    $("fStatus").value = "open";
    fetchCases();
  });

  // Filters
  const syncFilterDateUI = () => {
    const mode = $("fDateMode").value;
    $("wrapMonth").classList.toggle("hidden", mode !== "month");
    $("wrapFrom").classList.toggle("hidden", mode !== "custom");
    $("wrapTo").classList.toggle("hidden", mode !== "custom");
    if (mode === "month" && !$("fMonth").value) {
      $("fMonth").value = new Date().toISOString().slice(0, 7);
    }
  };

  $("fDateMode").addEventListener("change", () => {
    syncFilterDateUI();
    fetchCases();
  });
  ["fMonth", "fDateFrom", "fDateTo", "fStatus", "fIssue", "fCategory", "fAlert", "fSort"].forEach((id) => {
    $(id).addEventListener("change", fetchCases);
  });

  let searchTimer = null;
  $("fSearch").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(fetchCases, 220);
  });

  $("btnResetFilters").addEventListener("click", () => {
    $("fSearch").value = "";
    $("fDateMode").value = "all";
    $("fMonth").value = "";
    $("fDateFrom").value = "";
    $("fDateTo").value = "";
    $("fStatus").value = "all";
    $("fIssue").value = "all";
    $("fCategory").value = "all";
    $("fAlert").value = "all";
    $("fSort").value = "sla_urgency";
    syncFilterDateUI();
    fetchCases();
  });

  $("btnViewTable").addEventListener("click", () => {
    state.viewMode = "table";
    $("btnViewTable").classList.add("active");
    $("btnViewCards").classList.remove("active");
    renderCases();
  });
  $("btnViewCards").addEventListener("click", () => {
    state.viewMode = "cards";
    $("btnViewCards").classList.add("active");
    $("btnViewTable").classList.remove("active");
    renderCases();
  });

  // Detail modal buttons
  $("btnSaveDetail").addEventListener("click", saveDetailChanges);
  $("btnDeleteDetail").addEventListener("click", async () => {
    const c = state.currentDetailCase;
    if (!c || !confirm(`Delete ${c.case_number} permanently?`)) return;
    await fetch(`/api/cases/${c.id}`, { method: "DELETE" });
    $("detailModal").classList.add("hidden");
    showToast(`Deleted ${c.case_number}`);
    await fetchCases();
  });

  $("btnDetSinglePdf").addEventListener("click", () => {
    if (!state.currentDetailCase) return;
    window.location.href = `/api/cases/${state.currentDetailCase.id}/pdf`;
  });

  $("btnDetQuickClose").addEventListener("click", () => {
    if (state.currentDetailCase) openQuickClose(state.currentDetailCase.id);
  });

  document.querySelectorAll("[data-quick-status]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const c = state.currentDetailCase;
      if (!c) return;
      const st = btn.dataset.quickStatus;
      const res = await fetch(`/api/cases/${c.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          status: st,
          fault_source: st === "rejected" ? "pre_existing" : "our_fault",
        }),
      });
      const data = await res.json();
      state.currentDetailCase = data.case;
      populateDetailModal(data.case, data.comments_history || []);
      showToast("Status updated ✓");
      await fetchCases();
    });
  });

  ["detUploadBefore", "detUploadAfter"].forEach((id) => {
    $(id).addEventListener("change", async (e) => {
      const file = e.target.files[0];
      if (!file || !state.currentDetailCase) return;
      const field = id === "detUploadBefore" ? "before_image" : "after_image";
      try {
        const path = await uploadImageFile(file);
        const res = await fetch(`/api/cases/${state.currentDetailCase.id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ [field]: path }),
        });
        const data = await res.json();
        state.currentDetailCase = data.case;
        populateDetailModal(data.case, data.comments_history || []);
        showToast("Photo updated ✓");
        await fetchCases();
      } catch (err) {
        showToast(err.message);
      }
      e.target.value = "";
    });
  });

  $("btnAddComment").addEventListener("click", async () => {
    const c = state.currentDetailCase;
    const note = $("newCommentInput").value.trim();
    if (!c || !note) return;
    const res = await fetch(`/api/cases/${c.id}/comments`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ note }),
    });
    const data = await res.json();
    $("newCommentInput").value = "";
    renderCommentsList(data.comments_history || []);
    showToast("Comment added ✓");
  });

  // Quick Close confirm
  $("btnConfirmClose").addEventListener("click", confirmQuickClose);

  // Export modal events
  $("expDateMode").addEventListener("change", () => {
    syncExportDateInputs();
    updateExportLivePreview();
  });
  ["expDateField", "expMonth", "expFrom", "expTo", "expIssue", "expCategory", "expAngryOnly", "expSlaOnly"].forEach((id) => {
    $(id).addEventListener("change", updateExportLivePreview);
  });
  document.querySelectorAll(".exp-status").forEach((chk) => chk.addEventListener("change", updateExportLivePreview));

  $("expStAll").addEventListener("click", () => {
    document.querySelectorAll(".exp-status").forEach((c) => (c.checked = true));
    updateExportLivePreview();
  });
  $("expStOpen").addEventListener("click", () => {
    document.querySelectorAll(".exp-status").forEach((c) => {
      c.checked = ["pending", "under_repair", "awaiting_compensation"].includes(c.value);
    });
    updateExportLivePreview();
  });
  $("expStClosed").addEventListener("click", () => {
    document.querySelectorAll(".exp-status").forEach((c) => {
      c.checked = ["closed", "rejected"].includes(c.value);
    });
    updateExportLivePreview();
  });

  $("btnDownloadExcel").addEventListener("click", () => {
    const qs = buildQueryString(getExportParams());
    window.location.href = `/api/export/excel?${qs}`;
    showToast("Downloading Excel (.xlsx)...");
  });

  $("btnDownloadPdf").addEventListener("click", () => {
    const qs = buildQueryString(getExportParams());
    window.location.href = `/api/export/pdf?${qs}`;
    showToast("Downloading PDF (.pdf)...");
  });

  // Modal close buttons & backdrop clicks
  document.querySelectorAll("[data-close]").forEach((btn) => {
    btn.addEventListener("click", () => $(btn.dataset.close).classList.add("hidden"));
  });
  document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) backdrop.classList.add("hidden");
    });
  });
}

window.openCaseDetail = openCaseDetail;
window.openQuickClose = openQuickClose;
window.openLightbox = openLightbox;

// ---------------------------------------------------------------------------
// Daily Report Module (WhatsApp Formatter + Logger)
// ---------------------------------------------------------------------------
function formatCustomWaLine(cf) {
  const label = String(cf.label || "").trim();
  const value = String(cf.value || "").trim();
  if (!label) return null;
  if (cf.pinned && value === "") return null;
  const section = cf.section === "bottom" ? "bottom" : "top";
  const labelClean = label.replace(/[\s:]+$/, "").trim();
  if (!labelClean) return null;
  if (section === "top") {
    if (label.includes(":")) return value ? `${labelClean} : ${value}` : labelClean;
    return value ? `${labelClean} ${value}` : labelClean;
  }
  return value !== "" ? `${labelClean} : ${value}`.replace(/[\s:]+$/, "") : labelClean;
}

function buildLiveDailyWhatsapp() {
  const orders = parseInt($("dOrders").value || "0", 10) || 0;
  const reservice = parseInt($("dReservice").value || "0", 10) || 0;
  const refix = parseInt($("dRefix").value || "0", 10) || 0;
  const refixOld = $("dRefixOld").checked;
  const other = parseInt($("dOther").value || "0", 10) || 0;
  const totalComplaints = reservice + refix + other;
  const complaintSummary = ($("dComplaintSummary") ? $("dComplaintSummary").value : "").trim();
  const conv = parseInt($("dConversations").value || "0", 10) || 0;
  const wipes = parseInt($("dWipes").value || "0", 10) || 0;
  const offers = parseInt($("dOffers").value || "0", 10) || 0;
  const numbers = $("dNumbers").value.trim() || "-";

  const topLines = [];
  const bottomLines = [];
  for (const cf of state.dailyCustomFields) {
    const line = formatCustomWaLine(cf);
    if (!line) continue;
    if (cf.section === "bottom") bottomLines.push(line);
    else topLines.push(line);
  }

  const parts = [];
  if (reservice > 0) parts.push(`${reservice} re-service`);
  if (refix > 0) parts.push(`${refix} ${refixOld ? "old refix" : "refix"}`);
  if (other > 0) parts.push(complaintSummary || `${other} other`);
  const breakdown = totalComplaints > 0 && parts.length ? ` (${parts.join(", ")})` : "";

  const lines = [`orders ${orders}`, `re-service ${reservice}`];
  if (refix > 0 && !refixOld) lines.push(`refix ${refix}`);
  lines.push(
    `complaints ${totalComplaints}${breakdown}`,
    ...topLines,
    "",
    `conversations ${conv}`,
    `wipes inquires : ${wipes}`,
    `offers : ${offers}`,
    `numbers ${numbers}`,
    ...bottomLines
  );
  return lines.join("\n");
}

function buildLiveDetailedDailyReport() {
  const reportDate = $("dDate").value || new Date().toISOString().slice(0, 10);
  const orders = parseInt($("dOrders").value || "0", 10) || 0;
  const reservice = parseInt($("dReservice").value || "0", 10) || 0;
  const refix = parseInt($("dRefix").value || "0", 10) || 0;
  const refixOld = $("dRefixOld").checked;
  const other = parseInt($("dOther").value || "0", 10) || 0;
  const totalComplaints = reservice + refix + other;
  const complaintSummary = ($("dComplaintSummary") ? $("dComplaintSummary").value : "").trim();
  const conv = parseInt($("dConversations").value || "0", 10) || 0;
  const wipes = parseInt($("dWipes").value || "0", 10) || 0;
  const offers = parseInt($("dOffers").value || "0", 10) || 0;
  const numbers = $("dNumbers").value.trim() || "-";

  const parts = [];
  if (reservice > 0) parts.push(`${reservice} re-service`);
  if (refix > 0) parts.push(`${refix} ${refixOld ? "old refix" : "refix"}`);
  if (other > 0) parts.push(complaintSummary || `${other} other`);
  const breakdown = totalComplaints > 0 && parts.length ? ` (${parts.join(", ")})` : "";

  const det = state.dailyDetails || { signal_details: [], campaign_breakdown: [] };
  const sigs = Array.isArray(det.signal_details) ? det.signal_details : [];
  const campBreak = Array.isArray(det.campaign_breakdown) ? det.campaign_breakdown : [];

  const lines = [
    `📋 التقرير اليومي التفصيلي (نسخة حازم) — ${reportDate}`,
    "━━━━━━━━━━━━━━━━━━━━",
    `orders ${orders}`,
    `re-service ${reservice}`,
    `refix ${refix}${refix > 0 && refixOld ? " (old refix)" : ""}`,
    `complaints ${totalComplaints}${breakdown}`,
    "",
    `conversations ${conv}`,
    `wipes inquires : ${wipes}`,
    `offers : ${offers}`,
    `numbers ${numbers}`,
    "",
    "🎯 تفاصيل أرقام العروض (Offers Breakdown):",
  ];
  if (campBreak.length) {
    campBreak.forEach((cb) => lines.push(`• ${cb}`));
  } else if (offers > 0 && numbers !== "-") {
    lines.push(`• الأرقام: ${numbers}`);
  } else {
    lines.push("• لا يوجد");
  }

  const compItems = sigs.filter((it) => String(it.category || "").toLowerCase() !== "wipes");
  const wipesItems = sigs.filter((it) => String(it.category || "").toLowerCase() === "wipes");
  const catLabels = {
    "re-service": "Re-service",
    reservice: "Re-service",
    refix: "Refix - تلف",
    other: "Complaint",
    complaint: "Complaint",
  };
  lines.push("", "⚠️ تفاصيل الشكاوى والـ Re-service والـ Refix (أرقام العملاء ونص الشكوى):");
  if (compItems.length) {
    compItems.forEach((it) => {
      const catLbl = catLabels[String(it.category || "other").toLowerCase()] || it.category || "Complaint";
      const cname = it.name || "عميل";
      const cphone = it.phone || it.full_phone || "—";
      const reasonPart = it.brief_reason ? ` — ${it.brief_reason}` : "";
      const quote = it.quote || it.snippet || "";
      lines.push(`• [${catLbl}] ${cname} (${cphone})${reasonPart}`);
      if (quote) lines.push(`  💬 نص رسالة العميل: "${quote}"`);
    });
  } else if (totalComplaints === 0) {
    lines.push("• لا توجد شكاوى مسجلة في هذا اليوم");
  } else {
    lines.push("• (اضغط Auto-Extract Day لسحب أرقام ونصوص الشكاوى)");
  }

  if (wipesItems.length) {
    lines.push("", "🧻 استفسارات الـ Wipes:");
    wipesItems.forEach((it) => {
      lines.push(`• ${it.name || "عميل"} (${it.phone || it.full_phone || "—"})`);
      if (it.quote || it.snippet) lines.push(`  💬 "${it.quote || it.snippet}"`);
    });
  }
  return lines.join("\n");
}

function renderDailyDetailsPanel() {
  const panel = $("dailyDetailsPanel");
  if (!panel) return;
  const det = state.dailyDetails || { signal_details: [], campaign_breakdown: [] };
  const sigs = Array.isArray(det.signal_details) ? det.signal_details : [];
  const campBreak = Array.isArray(det.campaign_breakdown) ? det.campaign_breakdown : [];
  if (!sigs.length && !campBreak.length) {
    panel.classList.add("hidden");
    panel.innerHTML = "";
    return;
  }
  panel.classList.remove("hidden");
  let html = "";
  if (campBreak.length) {
    html += `<div class="dd-section-title">🎯 Offers Campaign Breakdown</div><div class="dd-chips">${campBreak
      .map((cb) => `<span class="cf-tag">${escapeHtml(cb)}</span>`)
      .join("")}</div>`;
  }
  if (sigs.length) {
    html += `<div class="dd-section-title" style="margin-top:8px;">⚠️ Detected Customer Chats (${sigs.length})</div>`;
    html += sigs
      .map((it) => {
        const cat = String(it.category || "other").toLowerCase();
        const badgeCls =
          cat === "refix" ? "tag-angry" : cat === "re-service" ? "tag-call" : cat === "wipes" ? "tag-clothes" : "tag-damage";
        const phone = it.phone || it.full_phone || "—";
        const waHref = buildWaLink(phone);
        const phoneHtml = waHref
          ? `<a href="${waHref}" target="_blank" class="wa-link mono">${escapeHtml(phone)}</a>`
          : `<span class="mono">${escapeHtml(phone)}</span>`;
        return `
          <div class="dd-item" dir="auto">
            <div class="dd-item-head">
              <span class="mini-tag ${badgeCls}">${escapeHtml(it.category || "complaint")}</span>
              <strong>${escapeHtml(it.name || "عميل")}</strong>
              ${phoneHtml}
              ${it.brief_reason ? `<span class="muted-inline">— ${escapeHtml(it.brief_reason)}</span>` : ""}
            </div>
            <div class="dd-item-quote">${escapeHtml(it.quote || it.snippet || "")}</div>
          </div>
        `;
      })
      .join("");
  }
  panel.innerHTML = html;
}

function updateLiveWaPreview() {
  $("waPreviewBox").textContent = buildLiveDailyWhatsapp();
  if ($("waDetailedPreviewBox")) {
    $("waDetailedPreviewBox").textContent = buildLiveDetailedDailyReport();
  }
  renderDailyDetailsPanel();
}

function mergePinnedIntoCustomFields(existingFields) {
  const out = (existingFields || []).map((f) => ({
    label: String(f.label || ""),
    value: String(f.value || ""),
    section: f.section === "bottom" ? "bottom" : "top",
    pinned: Boolean(
      state.pinnedDailyFields.some(
        (p) =>
          p.label.toLowerCase() === String(f.label || "").trim().toLowerCase() &&
          p.section === (f.section === "bottom" ? "bottom" : "top")
      )
    ),
  }));
  for (const p of state.pinnedDailyFields) {
    const exists = out.some(
      (f) => f.label.trim().toLowerCase() === p.label.toLowerCase() && f.section === p.section
    );
    if (!exists) {
      out.push({ label: p.label, value: "", section: p.section, pinned: true });
    }
  }
  return out;
}

async function syncPinnedDailyFields() {
  const pinnedList = state.dailyCustomFields
    .filter((f) => f.pinned && String(f.label || "").trim())
    .map((f) => ({ label: f.label.trim(), section: f.section === "bottom" ? "bottom" : "top" }));
  state.pinnedDailyFields = pinnedList;
  try {
    const res = await fetch("/api/daily/pinned-fields", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pinned_fields: pinnedList }),
    });
    if (res.ok) {
      const data = await res.json();
      state.pinnedDailyFields = data.pinned_fields || pinnedList;
    }
  } catch (err) {
    showToast("Failed to save pinned fields");
  }
}

function renderCustomFieldRows() {
  const container = $("dailyCustomFieldsList");
  if (!container) return;
  container.innerHTML = "";
  state.dailyCustomFields.forEach((cf, idx) => {
    const row = document.createElement("div");
    row.className = "cf-row";

    const lblInput = document.createElement("input");
    lblInput.type = "text";
    lblInput.dir = "auto";
    lblInput.placeholder = "Field Name (e.g. pickup, VIP)";
    lblInput.value = cf.label || "";
    lblInput.addEventListener("input", () => {
      state.dailyCustomFields[idx].label = lblInput.value;
      updateLiveWaPreview();
    });
    lblInput.addEventListener("change", () => {
      if (state.dailyCustomFields[idx].pinned) syncPinnedDailyFields();
    });

    const valInput = document.createElement("input");
    valInput.type = "text";
    valInput.dir = "auto";
    valInput.placeholder = "Value (number or text)";
    valInput.value = cf.value || "";
    valInput.addEventListener("input", () => {
      state.dailyCustomFields[idx].value = valInput.value;
      updateLiveWaPreview();
    });

    const secSelect = document.createElement("select");
    secSelect.innerHTML = `
      <option value="top">With Orders (Top)</option>
      <option value="bottom">With Conversations (Bottom)</option>
    `;
    secSelect.value = cf.section === "bottom" ? "bottom" : "top";
    secSelect.addEventListener("change", () => {
      state.dailyCustomFields[idx].section = secSelect.value;
      updateLiveWaPreview();
      if (state.dailyCustomFields[idx].pinned) syncPinnedDailyFields();
    });

    const pinBtn = document.createElement("button");
    pinBtn.type = "button";
    pinBtn.className = `cf-pin${cf.pinned ? " pinned" : ""}`;
    pinBtn.title = cf.pinned ? "Unpin recurring field" : "Pin to keep every day";
    pinBtn.textContent = "📌";
    pinBtn.addEventListener("click", async () => {
      if (!state.dailyCustomFields[idx].label.trim()) {
        showToast("Enter a field name first before pinning.");
        return;
      }
      state.dailyCustomFields[idx].pinned = !state.dailyCustomFields[idx].pinned;
      pinBtn.classList.toggle("pinned", state.dailyCustomFields[idx].pinned);
      await syncPinnedDailyFields();
      updateLiveWaPreview();
      showToast(
        state.dailyCustomFields[idx].pinned
          ? "Pinned for future days 📌"
          : "Unpinned field"
      );
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn btn-sm btn-danger-outline";
    delBtn.title = "Remove field";
    delBtn.textContent = "✕";
    delBtn.addEventListener("click", async () => {
      const wasPinned = state.dailyCustomFields[idx].pinned;
      state.dailyCustomFields.splice(idx, 1);
      renderCustomFieldRows();
      updateLiveWaPreview();
      if (wasPinned) await syncPinnedDailyFields();
    });

    row.appendChild(lblInput);
    row.appendChild(valInput);
    row.appendChild(secSelect);
    row.appendChild(pinBtn);
    row.appendChild(delBtn);
    container.appendChild(row);
  });
}

function addCustomFieldRow(initial = { label: "", value: "", section: "top", pinned: false }) {
  state.dailyCustomFields.push({
    label: initial.label || "",
    value: initial.value || "",
    section: initial.section === "bottom" ? "bottom" : "top",
    pinned: Boolean(initial.pinned),
  });
  renderCustomFieldRows();
  updateLiveWaPreview();
}

async function fetchDailyReports() {
  const res = await fetch("/api/daily");
  const data = await res.json();
  state.dailyReports = data.reports || [];
  state.pinnedDailyFields = data.pinned_fields || [];
  if (!state.dailyCustomFields.length && state.pinnedDailyFields.length) {
    state.dailyCustomFields = mergePinnedIntoCustomFields([]);
    renderCustomFieldRows();
    updateLiveWaPreview();
  }
  renderDailyLogTable();
}

function renderDailyLogTable() {
  const body = $("dailyLogBody");
  $("dailyLogCount").textContent = `${state.dailyReports.length} days`;
  if (!state.dailyReports.length) {
    body.innerHTML = `<tr><td colspan="10" class="empty-state">No daily reports saved yet.</td></tr>`;
    return;
  }
  body.innerHTML = state.dailyReports
    .map((r) => {
      const refixDisp = r.refix_count > 0 && r.refix_is_old ? `${r.refix_count} (Old Refix)` : r.refix_count;
      const cfTags = (r.custom_fields || [])
        .map((cf) => `<span class="cf-tag">${escapeHtml(cf.label)}: ${escapeHtml(cf.value || "—")}</span>`)
        .join("");
      return `
        <tr>
          <td class="mono">${escapeHtml(r.date_dmy)}</td>
          <td>${escapeHtml(r.weekday_ar)}</td>
          <td class="mono" style="font-weight:700;">${r.orders_count}</td>
          <td class="mono">${r.conversations_count.toLocaleString()}</td>
          <td class="mono">${r.reservice_count}</td>
          <td>${escapeHtml(String(refixDisp))}</td>
          <td class="mono" style="font-weight:700;">${r.total_complaints}</td>
          <td class="mono">${r.wipes_inquiries} / ${r.offers_inquiries}</td>
          <td class="mono">
            ${escapeHtml(r.contact_numbers || "—")}
            ${cfTags ? `<div class="cf-tags">${cfTags}</div>` : ""}
          </td>
          <td>
            <div class="action-cell">
              <button class="btn btn-sm btn-ghost" onclick="copyDailyWa(${r.id})" title="Copy Manager Version">📋 Manager</button>
              <button class="btn btn-sm btn-ghost" onclick="copyDailyDetailed(${r.id})" title="Copy Detailed Version">🔍 Detail</button>
              <button class="btn btn-sm btn-secondary-outline" onclick="loadDailyIntoForm(${r.id})">Edit</button>
              <button class="btn btn-sm btn-danger-outline" onclick="deleteDailyRow(${r.id})">✕</button>
            </div>
          </td>
        </tr>
      `;
    })
    .join("");
}

window.copyDailyWa = async (id) => {
  const r = state.dailyReports.find((x) => x.id === id);
  if (!r) return;
  await navigator.clipboard.writeText(r.whatsapp_text);
  showToast(`Copied Manager WhatsApp Report (${r.date_dmy}) ✓`);
};

window.copyDailyDetailed = async (id) => {
  const r = state.dailyReports.find((x) => x.id === id);
  if (!r) return;
  await navigator.clipboard.writeText(r.detailed_text || r.whatsapp_text);
  showToast(`Copied My Detailed Copy (${r.date_dmy}) ✓`);
};

window.loadDailyIntoForm = (id) => {
  const r = state.dailyReports.find((x) => x.id === id);
  if (!r) return;
  $("dDate").value = r.report_date;
  $("dOrders").value = r.orders_count;
  $("dConversations").value = r.conversations_count;
  $("dReservice").value = r.reservice_count;
  $("dRefix").value = r.refix_count;
  $("dRefixOld").checked = Boolean(r.refix_is_old);
  $("dOther").value = r.other_complaints;
  $("dWipes").value = r.wipes_inquiries;
  $("dOffers").value = r.offers_inquiries;
  $("dNumbers").value = r.contact_numbers || "";
  if ($("dComplaintSummary")) $("dComplaintSummary").value = r.complaint_summary || "";
  state.dailyDetails = r.details || { signal_details: [], campaign_breakdown: [] };
  state.dailyCustomFields = mergePinnedIntoCustomFields(r.custom_fields || []);
  renderCustomFieldRows();
  updateLiveWaPreview();
  showToast(`Loaded ${r.date_dmy} into editor.`);
};

window.deleteDailyRow = async (id) => {
  if (!confirm("Delete this daily report row?")) return;
  await fetch(`/api/daily/${id}`, { method: "DELETE" });
  showToast("Deleted daily report");
  await fetchDailyReports();
};

// ---------------------------------------------------------------------------
// Weekly Report Module (Sections 1, 2, 3 + Official PDF & Excel Export)
// ---------------------------------------------------------------------------
function getWeeklyDates() {
  if (!$("wFrom").value || !$("wTo").value) {
    // Default to sample week if sample data exists, else last 7 days
    if (state.hasSamples) {
      $("wFrom").value = "2026-12-07";
      $("wTo").value = "2026-12-14";
    } else {
      const today = new Date();
      const weekAgo = new Date(today);
      weekAgo.setDate(today.getDate() - 7);
      $("wFrom").value = weekAgo.toISOString().slice(0, 10);
      $("wTo").value = today.toISOString().slice(0, 10);
    }
  }
  return { date_from: $("wFrom").value, date_to: $("wTo").value };
}

async function fetchWeeklyReport(preserveCaseSelection = false) {
  const { date_from, date_to } = getWeeklyDates();
  const qs = buildQueryString({ date_from, date_to });
  const res = await fetch(`/api/weekly?${qs}`);
  const data = await res.json();
  state.weeklyData = data;
  if (!preserveCaseSelection) {
    state.weeklySelectedCaseIds = new Set((data.doc_cases || []).map((c) => c.id));
  }
  renderWeeklyReport();
}

function renderWeeklyReport() {
  const w = state.weeklyData;
  if (!w) return;
  const s = w.summary;

  $("wkOrders").textContent = (s.total_orders || 0).toLocaleString();
  $("wkDaysSub").textContent = `${s.days_count || 0} days logged`;
  $("wkConv").textContent = (s.total_conversations || 0).toLocaleString();
  $("wkPeriodSub").textContent = `${w.date_from_dmy} – ${w.date_to_dmy}`;
  $("wkComplaints").textContent = s.total_complaints || 0;
  $("wkComplaintRate").textContent = `Reservice: ${s.reservice_pct}% · Refix: ${s.refix_pct}%`;
  $("wkReservice").textContent = s.total_reservice || 0;
  $("wkReservicePct").textContent = `${s.reservice_pct}% of complaints`;
  $("wkRefix").textContent = s.total_refix || 0;
  $("wkLostSub").textContent = `Lost cases: ${s.lost_count || 0}`;
  $("wkCallsCount").textContent = (w.followups || []).length;

  $("wLostLine").value = w.default_lost_line || "";
  $("wRefixLine").value = w.default_refix_line || "";

  // Case photo picker
  const picker = $("weeklyCasePicker");
  const allCases = w.all_cases || [];
  if (!allCases.length) {
    picker.innerHTML = `<div class="muted-hint">No Damage & Loss cases available yet.</div>`;
  } else {
    picker.innerHTML = allCases
      .map((c) => {
        const checked = state.weeklySelectedCaseIds.has(c.id) ? "checked" : "";
        const img = c.after_image || c.before_image;
        return `
          <label class="wk-case-chip">
            <input type="checkbox" class="wk-case-chk" value="${c.id}" ${checked} />
            ${img ? `<img src="/${escapeHtml(img)}" class="wk-case-thumb" alt="Case" />` : `<div class="wk-case-thumb" style="display:grid;place-items:center;font-size:10px;color:#94a3b8;">No Img</div>`}
            <div>
              <div style="font-weight:700;font-size:13px;">${escapeHtml(c.case_number)} — ${escapeHtml(c.customer_name)}</div>
              <div class="order-num">${escapeHtml(c.item_description || c.issue_label)} · ${escapeHtml(c.complaint_date)}</div>
            </div>
          </label>
        `;
      })
      .join("");
    picker.querySelectorAll(".wk-case-chk").forEach((chk) => {
      chk.addEventListener("change", () => {
        const id = parseInt(chk.value, 10);
        if (chk.checked) state.weeklySelectedCaseIds.add(id);
        else state.weeklySelectedCaseIds.delete(id);
      });
    });
  }

  // Daily breakdown table
  const dBody = $("weeklyDailyBody");
  const dFoot = $("weeklyDailyFoot");
  const rows = w.daily_rows || [];
  if (!rows.length) {
    dBody.innerHTML = `<tr><td colspan="8" class="empty-state">No daily reports logged in this period yet. Use the Daily Report tab to add days.</td></tr>`;
    dFoot.innerHTML = "";
  } else {
    dBody.innerHTML = rows
      .map((r) => {
        const refixDisp = r.refix_count > 0 && r.refix_is_old ? `${r.refix_count} (Old Refix)` : r.refix_count;
        return `
          <tr>
            <td class="mono">${escapeHtml(r.date_dmy)}</td>
            <td>${escapeHtml(r.weekday_ar)}</td>
            <td class="mono">${r.orders_count}</td>
            <td class="mono">${r.conversations_count.toLocaleString()}</td>
            <td class="mono">${r.reservice_count}</td>
            <td>${escapeHtml(String(refixDisp))}</td>
            <td>${r.other_complaints > 0 ? r.other_complaints : "—"}</td>
            <td class="mono" style="font-weight:700;">${r.total_complaints}</td>
          </tr>
        `;
      })
      .join("");
    dFoot.innerHTML = `
      <tr class="weekly-total-row">
        <td>الإجمالي</td>
        <td>${s.days_count} أيام</td>
        <td class="mono">${s.total_orders.toLocaleString()}</td>
        <td class="mono">${s.total_conversations.toLocaleString()}</td>
        <td class="mono">${s.total_reservice}</td>
        <td class="mono">${s.total_refix}</td>
        <td>${s.total_other > 0 ? s.total_other : "—"}</td>
        <td class="mono">${s.total_complaints}</td>
      </tr>
    `;
  }

  // Customer Follow-ups table
  const fBody = $("weeklyFupBody");
  const fups = w.followups || [];
  if (!fups.length) {
    fBody.innerHTML = `<tr><td colspan="5" class="empty-state">No customer follow-up calls logged in this date range.</td></tr>`;
  } else {
    fBody.innerHTML = fups
      .map(
        (f, i) => `
        <tr>
          <td class="mono">${i + 1}</td>
          <td class="mono">${escapeHtml(f.call_date)}</td>
          <td class="mono" style="font-weight:700;">${escapeHtml(f.customer_phone)}</td>
          <td dir="auto">${escapeHtml(f.feedback_text)}</td>
          <td><button class="btn btn-sm btn-danger-outline" onclick="deleteFupRow(${f.id})">✕</button></td>
        </tr>
      `
      )
      .join("");
  }
}

window.deleteFupRow = async (id) => {
  await fetch(`/api/followups/${id}`, { method: "DELETE" });
  showToast("Deleted call entry");
  await fetchWeeklyReport(true);
};

function initDailyWeeklyEvents() {
  const todayIso = new Date().toISOString().slice(0, 10);
  $("dDate").value = todayIso;
  $("fupDate").value = todayIso;

  ["dDate", "dOrders", "dConversations", "dReservice", "dRefix", "dRefixOld", "dOther", "dWipes", "dOffers", "dNumbers", "dComplaintSummary"].forEach((id) => {
    if (!$(id)) return;
    $(id).addEventListener("input", updateLiveWaPreview);
    $(id).addEventListener("change", updateLiveWaPreview);
  });
  updateLiveWaPreview();

  if ($("tabWaManager") && $("tabWaDetailed")) {
    $("tabWaManager").addEventListener("click", () => {
      $("tabWaManager").classList.add("active");
      $("tabWaDetailed").classList.remove("active");
      $("wrapWaManager").classList.remove("hidden");
      $("wrapWaDetailed").classList.add("hidden");
    });
    $("tabWaDetailed").addEventListener("click", () => {
      $("tabWaDetailed").classList.add("active");
      $("tabWaManager").classList.remove("active");
      $("wrapWaDetailed").classList.remove("hidden");
      $("wrapWaManager").classList.add("hidden");
    });
  }

  $("btnDailyExtract").addEventListener("click", async () => {
    const raw = $("dailyRawInput").value.trim();
    if (!raw) return;
    const res = await fetch("/api/daily/parse", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ raw_text: raw }),
    });
    const { parsed } = await res.json();
    $("dDate").value = parsed.report_date || todayIso;
    $("dOrders").value = parsed.orders_count ?? 0;
    $("dConversations").value = parsed.conversations_count ?? 0;
    $("dReservice").value = parsed.reservice_count ?? 0;
    $("dRefix").value = parsed.refix_count ?? 0;
    $("dRefixOld").checked = Boolean(parsed.refix_is_old);
    $("dOther").value = parsed.other_complaints ?? 0;
    $("dWipes").value = parsed.wipes_inquiries ?? 0;
    $("dOffers").value = parsed.offers_inquiries ?? 0;
    $("dNumbers").value = parsed.contact_numbers || "";
    state.dailyCustomFields = mergePinnedIntoCustomFields(parsed.custom_fields || []);
    renderCustomFieldRows();
    updateLiveWaPreview();
    showToast("Daily report extracted — review & save ✓");
  });

  $("btnAddCustomField").addEventListener("click", () => {
    addCustomFieldRow({ label: "", value: "", section: "top", pinned: false });
  });

  $("btnDailyReset").addEventListener("click", () => {
    $("dailyRawInput").value = "";
    $("dDate").value = todayIso;
    $("dOrders").value = 0;
    $("dConversations").value = 0;
    $("dReservice").value = 0;
    $("dRefix").value = 0;
    $("dRefixOld").checked = false;
    $("dOther").value = 0;
    $("dWipes").value = 0;
    $("dOffers").value = 0;
    $("dNumbers").value = "";
    if ($("dComplaintSummary")) $("dComplaintSummary").value = "";
    state.dailyDetails = { signal_details: [], campaign_breakdown: [] };
    state.dailyCustomFields = mergePinnedIntoCustomFields([]);
    renderCustomFieldRows();
    updateLiveWaPreview();
  });

  $("btnDailySave").addEventListener("click", async () => {
    const customFieldsToSave = state.dailyCustomFields
      .filter((cf) => String(cf.label || "").trim() && !(cf.pinned && !String(cf.value || "").trim()))
      .map((cf) => ({
        label: String(cf.label || "").trim(),
        value: String(cf.value || "").trim(),
        section: cf.section === "bottom" ? "bottom" : "top",
      }));
    const payload = {
      skip_auto_parse: true,
      report_date: $("dDate").value || todayIso,
      orders_count: parseInt($("dOrders").value || "0", 10) || 0,
      conversations_count: parseInt($("dConversations").value || "0", 10) || 0,
      reservice_count: parseInt($("dReservice").value || "0", 10) || 0,
      refix_count: parseInt($("dRefix").value || "0", 10) || 0,
      refix_is_old: $("dRefixOld").checked ? 1 : 0,
      other_complaints: parseInt($("dOther").value || "0", 10) || 0,
      complaint_summary: ($("dComplaintSummary") ? $("dComplaintSummary").value : "").trim(),
      wipes_inquiries: parseInt($("dWipes").value || "0", 10) || 0,
      offers_inquiries: parseInt($("dOffers").value || "0", 10) || 0,
      contact_numbers: $("dNumbers").value.trim(),
      custom_fields: customFieldsToSave,
      details: state.dailyDetails || { signal_details: [], campaign_breakdown: [] },
    };
    const res = await fetch("/api/daily", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) {
      showToast(data.error || "Failed to save daily report");
      return;
    }
    $("waPreviewBox").textContent = data.report.whatsapp_text;
    if ($("waDetailedPreviewBox")) {
      $("waDetailedPreviewBox").textContent = data.report.detailed_text || buildLiveDetailedDailyReport();
    }
    showToast(`Saved Daily Report (${data.report.date_dmy}) ✓`);
    await fetchDailyReports();
  });

  $("btnCopyWa").addEventListener("click", async () => {
    await navigator.clipboard.writeText($("waPreviewBox").textContent);
    showToast("Copied Manager WhatsApp report to clipboard ✓");
  });

  if ($("btnCopyDetailedWa")) {
    $("btnCopyDetailedWa").addEventListener("click", async () => {
      await navigator.clipboard.writeText($("waDetailedPreviewBox").textContent);
      showToast("Copied My Detailed Copy to clipboard ✓");
    });
  }

  // Weekly buttons
  $("btnWeeklyRefresh").addEventListener("click", () => fetchWeeklyReport(false));
  $("btnGoDailyTab").addEventListener("click", () => $("tabDaily").click());

  $("btnFupBulkAdd").addEventListener("click", async () => {
    const raw = $("fupBulkText").value.trim();
    if (!raw) {
      showToast("Paste customer phones and feedback lines first.");
      return;
    }
    const callDate = $("fupDate").value || $("wTo").value || todayIso;
    const res = await fetch("/api/followups/bulk", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ call_date: callDate, raw_text: raw }),
    });
    const data = await res.json();
    $("fupBulkText").value = "";
    showToast(`Added ${data.added_count} customer calls ✓`);
    await fetchWeeklyReport(true);
  });

  $("btnFupSingleAdd").addEventListener("click", async () => {
    const phone = $("fupSinglePhone").value.trim();
    const feedback = $("fupSingleFeedback").value.trim();
    if (!phone && !feedback) return;
    const callDate = $("fupDate").value || $("wTo").value || todayIso;
    await fetch("/api/followups", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ call_date: callDate, customer_phone: phone, feedback_text: feedback }),
    });
    $("fupSinglePhone").value = "";
    $("fupSingleFeedback").value = "";
    showToast("Customer call added ✓");
    await fetchWeeklyReport(true);
  });

  const buildWeeklyExportQs = () => {
    const { date_from, date_to } = getWeeklyDates();
    return buildQueryString({
      date_from,
      date_to,
      prepared_by: $("wAuthor").value.trim() || "حازم",
      case_ids: Array.from(state.weeklySelectedCaseIds).join(","),
      lost_line: $("wLostLine").value.trim(),
      refix_line: $("wRefixLine").value.trim(),
    });
  };

  $("btnWeeklyPdf").addEventListener("click", () => {
    window.location.href = `/api/weekly/export/pdf?${buildWeeklyExportQs()}`;
    showToast("Downloading 1991 Weekly Report PDF...");
  });

  $("btnOpenSync").addEventListener("click", () => openSyncModal());
  $("btnDailySyncPull").addEventListener("click", () => openSyncModal($("dDate").value));
  $("btnSyncDateToday").addEventListener("click", () => {
    $("syncTargetDate").value = new Date().toISOString().slice(0, 10);
  });
  $("btnSyncDateYesterday").addEventListener("click", () => {
    const d = new Date();
    d.setDate(d.getDate() - 1);
    $("syncTargetDate").value = d.toISOString().slice(0, 10);
  });
  $("btnSyncRunNow").addEventListener("click", runSyncNow);
  $("btnSyncApplyDaily").addEventListener("click", applySyncedToDailyReport);
  $("btnSyncOpenLogin").addEventListener("click", async () => {
    const res = await fetch("/api/sync/open-login", { method: "POST" });
    const data = await res.json();
    if (!res.ok) {
      showToast(data.error || "Could not open login browser");
      return;
    }
    showToast("Opening login browser window — sign in to both portals & close it when done.");
  });
  $("btnCopySyncPrompt").addEventListener("click", async () => {
    const promptText =
      "ادخل على whatsapp.dilmun-erp.com و deliverymanagement.dilmun-erp.com واسحب أرقام اليوم (conversations, orders, untagged, latest tag, latest campaign) وسجلهم عبر cli.py sync-record وحدث لي التقرير اليومي.";
    await navigator.clipboard.writeText(promptText);
    showToast("Copied Agent Sync Prompt ✓");
  });

  $("btnWeeklyExcel").addEventListener("click", () => {
    window.location.href = `/api/weekly/export/excel?${buildWeeklyExportQs()}`;
    showToast("Downloading 1991 Weekly Report Excel...");
  });

  $("btnAutoExtractDay").addEventListener("click", async () => {
    const btn = $("btnAutoExtractDay");
    const target_date = $("dDate").value || new Date().toISOString().slice(0, 10);
    const campaign_tag = $("dCampaignTag").value.trim();
    btn.disabled = true;
    btn.textContent = "Extracting...";
    showToast(`Auto-extracting ${target_date} from WhatsApp & DMS (read-only)...`, 5000);
    try {
      const res = await fetch("/api/daily/auto-extract", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target_date, campaign_tag }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        showToast(data.error || "Session expired — click Synchronize → Login Browser.", 6000);
        return;
      }
      const r = data.report;
      const sig = data.signals || {};
      $("dDate").value = r.report_date;
      $("dOrders").value = r.orders_count;
      $("dConversations").value = r.conversations_count;
      $("dReservice").value = r.reservice_count;
      $("dRefix").value = r.refix_count;
      $("dOther").value = r.other_complaints;
      $("dWipes").value = r.wipes_inquiries;
      $("dOffers").value = r.offers_inquiries;
      $("dNumbers").value = r.contact_numbers || "";
      if ($("dComplaintSummary")) $("dComplaintSummary").value = r.complaint_summary || "";
      state.dailyDetails = r.details || {
        signal_details: sig.signal_details || [],
        campaign_breakdown: (sig.match && sig.match.campaign_breakdown) || [],
      };
      updateLiveWaPreview();
      await fetchDailyReports();
      const extra = (sig.notes || []).length ? ` (${sig.notes.join(", ")})` : "";
      showToast(`Auto-extracted & saved ${r.date_dmy} ✓${extra}`, 6000);
    } catch (err) {
      showToast("Auto-extract failed — check dashboard connection.");
    } finally {
      btn.disabled = false;
      btn.textContent = "⚡ Auto-Extract Day";
    }
  });

  $("btnRunOffersMatch").addEventListener("click", async () => {
    const campaign_text = $("matchCampaignPhones").value.trim();
    const orders_text = $("matchOrderPhones").value.trim();
    if (!campaign_text || !orders_text) {
      showToast("Paste both Campaign numbers and Order numbers first.");
      return;
    }
    const res = await fetch("/api/daily/match-offers", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ campaign_text, orders_text }),
    });
    const data = await res.json();
    const box = $("offersMatchResult");
    box.classList.remove("hidden");
    box.textContent =
      `Matched Offers: ${data.offers_count} / ${data.campaign_total} campaign recipients (${data.conversion_rate_pct}%)` +
      (data.numbers_text ? `  |  Numbers: ${data.numbers_text}` : "  |  No matching numbers found");
    $("dOffers").value = data.offers_count || 0;
    $("dNumbers").value = data.numbers_text || "";
    updateLiveWaPreview();
    showToast(`Matched ${data.offers_count} offer order(s) and updated preview ✓`);
  });
}

// ---------------------------------------------------------------------------
// Sync Center (Local Hub + Inbox + Dilmun ERP Snapshot + Connectors Status)
// ---------------------------------------------------------------------------
function renderSyncModal(data) {
  state.syncStatus = data;
  const s = data.snapshot || {};
  const c = data.connectors || {};
  const k = data.damage_kpis || {};

  const waBadge = $("syncWaBadge");
  const hasWaData = s.whatsapp_conversations_1d !== null && s.whatsapp_conversations_1d !== undefined;
  if (s.whatsapp_connected) {
    waBadge.textContent = "Live ✓";
    waBadge.className = "sync-badge sync-ok";
  } else if (hasWaData) {
    waBadge.textContent = "Re-login Needed";
    waBadge.className = "sync-badge sync-wait";
  } else {
    waBadge.textContent = "Not Synced";
    waBadge.className = "sync-badge sync-wait";
  }
  if (hasWaData) {
    $("syncWaStats").innerHTML = [
      `Conversations (1d): <b>${s.whatsapp_conversations_1d}</b>`,
      `Conversations (7d): <b>${s.whatsapp_conversations_7d ?? "—"}</b>`,
      `Untagged: <b>${s.whatsapp_untagged_count ?? "—"}</b> · Next Tag: <b>${s.next_tag || "—"}</b>`,
      `Latest Campaign: <b>${s.latest_campaign || "—"}</b> → Next: <b>${s.next_campaign || "—"}</b>`,
    ].join("<br>");
  } else {
    $("syncWaStats").textContent = "No WhatsApp snapshot recorded yet.";
  }

  const dmsBadge = $("syncDmsBadge");
  const hasDmsData = s.dms_orders_1d !== null && s.dms_orders_1d !== undefined;
  if (s.dms_connected && hasDmsData) {
    dmsBadge.textContent = "Live ✓";
    dmsBadge.className = "sync-badge sync-ok";
    $("syncDmsStats").innerHTML = `Orders Today: <b>${s.dms_orders_1d}</b>`;
  } else if (hasDmsData) {
    dmsBadge.textContent = "Re-login Needed";
    dmsBadge.className = "sync-badge sync-wait";
    $("syncDmsStats").innerHTML = `Last saved Orders: <b>${s.dms_orders_1d}</b><br><small style="color:#b45309;">Session expired — click Login Browser</small>`;
  } else {
    dmsBadge.textContent = "Login Needed";
    dmsBadge.className = "sync-badge sync-wait";
    $("syncDmsStats").textContent = "Sign in to deliverymanagement.dilmun-erp.com to pull daily orders.";
  }

  $("syncLocalMeta").textContent = `Last local sync: ${s.last_local_sync_at || "Never"}`;
  $("syncLocalStats").innerHTML = [
    `Pending Inbox Files: <b>${data.inbox_pending_count ?? 0}</b>`,
    `Open Damage/Loss: <b>${k.open_total ?? 0}</b> (Overdue: <b>${k.sla_overdue_open ?? 0}</b>)`,
    `Today Daily Report: <b>${data.today_daily_report ? "Saved ✓" : "Not logged yet"}</b>`,
  ].join("<br>");

  $("syncConnStats").innerHTML = [
    `Playwright Auto-Browser: <b>${c.playwright_installed ? "Installed ✓" : "Not Installed"}</b>`,
    `Saved ERP Login Session: <b>${c.playwright_profile_ready ? "Ready ✓" : "Click Login Browser"}</b>`,
    `Telegram Approval Bot: <b>${c.telegram_configured ? "Paired ✓" : "Send /start to @laundry1991_bot"}</b>`,
  ].join("<br>");

  const erpTs = s.last_erp_sync_at ? `Last Dilmun ERP pull: ${s.last_erp_sync_at}` : "Last Dilmun ERP pull: None yet";
  const srcNote = s.notes ? ` · ${s.notes}` : "";
  $("syncTimestamps").textContent = `${erpTs}${srcNote}`;
}

async function openSyncModal(preferredDate = "") {
  $("syncModal").classList.remove("hidden");
  $("syncTargetDate").value = preferredDate || $("dDate").value || new Date().toISOString().slice(0, 10);
  const res = await fetch("/api/sync/status");
  if (!res.ok) {
    showToast("Failed to load sync status");
    return;
  }
  const data = await res.json();
  renderSyncModal(data);
}

async function runSyncNow() {
  const btn = $("btnSyncRunNow");
  const targetDate = $("syncTargetDate").value || new Date().toISOString().slice(0, 10);
  btn.disabled = true;
  btn.textContent = "Syncing...";
  try {
    const res = await fetch("/api/sync/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_date: targetDate }),
    });
    const data = await res.json();
    renderSyncModal(data);
    await fetchCases();
    await fetchDailyReports();
    if (!$("moduleWeekly").classList.contains("hidden")) await fetchWeeklyReport(true);
    const syncedRow = data.synced_daily_report || data.today_daily_report;
    if (syncedRow) {
      $("dDate").value = syncedRow.report_date;
      $("dOrders").value = syncedRow.orders_count;
      $("dConversations").value = syncedRow.conversations_count;
      updateLiveWaPreview();
    }
    const imp = data.imported_inbox_count || 0;
    const note = data.erp_pull_note ? ` · ${data.erp_pull_note}` : "";
    const dailyTag = data.daily_auto_updated ? ` · Daily Report (${targetDate}) updated ✓` : "";
    showToast(imp > 0 ? `Synced! Imported ${imp} case(s)${dailyTag}${note}` : `Synced!${dailyTag}${note}`, 5000);
  } catch (err) {
    showToast("Sync failed");
  } finally {
    btn.disabled = false;
    btn.textContent = "🔄 Sync Now";
  }
}

function applySyncedToDailyReport() {
  const snap = state.syncStatus?.snapshot || {};
  $("syncModal").classList.add("hidden");
  $("tabDaily").click();
  const todayIso = new Date().toISOString().slice(0, 10);
  if (snap.snapshot_date) $("dDate").value = snap.snapshot_date;
  else $("dDate").value = todayIso;
  if (snap.whatsapp_conversations_1d !== null && snap.whatsapp_conversations_1d !== undefined) {
    $("dConversations").value = snap.whatsapp_conversations_1d;
  }
  if (snap.dms_orders_1d !== null && snap.dms_orders_1d !== undefined) {
    $("dOrders").value = snap.dms_orders_1d;
  }
  updateLiveWaPreview();
  showToast("Loaded synced counters into Daily Report ✓");
}

document.addEventListener("DOMContentLoaded", () => {
  initEvents();
  fetchCases();
});
