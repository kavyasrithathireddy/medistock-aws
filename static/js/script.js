const state = {
  items: [],
  movements: [],
  notifications: [],
  status: "",
  category: "",
  search: "",
  editingId: null,
  adjustingId: null
};

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, character => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[character]);
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) }
  });
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error("The server returned an invalid response.");
  }
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status}).`);
  return data;
}

function toast(message, type = "success") {
  const element = document.createElement("div");
  element.className = `toast toast-${type}`;
  element.textContent = message;
  $("#toast-region").append(element);
  window.setTimeout(() => element.remove(), 4200);
}

function dateLabel(value) {
  if (!value) return "—";
  const date = new Date(`${value}T00:00:00`);
  return Number.isNaN(date.valueOf()) ? escapeHtml(value) : date.toLocaleDateString("en", { day: "numeric", month: "short", year: "numeric" });
}

function timeLabel(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? escapeHtml(value) : date.toLocaleString("en", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
}

function itemStatus(item) {
  const today = new Date().toISOString().slice(0, 10);
  const expiry = item.expiry_date;
  if (expiry < today) return { label: "Expired", css: "status-expired" };
  if (item.quantity <= item.reorder_level) return { label: "Low stock", css: "status-low" };
  const days = (new Date(`${expiry}T00:00:00`) - new Date(`${today}T00:00:00`)) / 86400000;
  if (days <= 45) return { label: "Expiring soon", css: "status-expiring" };
  return { label: "In stock", css: "status-healthy" };
}

function stockCell(item) {
  const percent = item.reorder_level > 0 ? Math.min(100, Math.round(item.quantity / (item.reorder_level * 2) * 100)) : 100;
  const status = itemStatus(item);
  return `<div class="stock-cell"><div class="stock-number">${item.quantity} <span>${escapeHtml(item.unit)}</span></div><div class="stock-bar"><i class="${status.css}" style="width:${percent}%"></i></div></div>`;
}

function itemMenu(item) {
  return `<div class="row-actions"><button class="row-action" data-action="adjust" data-id="${escapeHtml(item.item_id)}" title="Adjust stock" aria-label="Adjust stock">±</button><button class="row-action" data-action="edit" data-id="${escapeHtml(item.item_id)}" title="Edit item" aria-label="Edit item">✎</button><button class="row-action" data-action="delete" data-id="${escapeHtml(item.item_id)}" title="Delete item" aria-label="Delete item">×</button></div>`;
}

function renderDashboard(data) {
  $("#metric-products").textContent = data.metrics.products.toLocaleString();
  $("#metric-units").textContent = data.metrics.units.toLocaleString();
  $("#metric-low").textContent = data.metrics.low_stock.toLocaleString();
  $("#metric-expiring").textContent = data.metrics.expiring.toLocaleString();
  $("#nav-item-count").textContent = data.metrics.products;
  const items = state.items.slice(0, 5);
  $("#dashboard-inventory").innerHTML = items.map(item => {
    const status = itemStatus(item);
    return `<tr><td><div class="item-name">${escapeHtml(item.name)}</div><div class="muted-cell">Batch ${escapeHtml(item.batch_number)}</div></td><td>${stockCell(item)}</td><td class="date-cell">${dateLabel(item.expiry_date)}</td><td><span class="status-pill ${status.css}">${status.label}</span></td><td>${itemMenu(item)}</td></tr>`;
  }).join("");
  $("#dashboard-empty").classList.toggle("hidden", items.length > 0);
  const alerts = [
    ...data.low_stock.map(item => ({ item, kind: "low" })),
    ...data.expiring.filter(item => !data.low_stock.some(low => low.item_id === item.item_id)).map(item => ({ item, kind: "expiry" }))
  ].slice(0, 5);
  $("#attention-count").textContent = alerts.length;
  $("#attention-list").innerHTML = alerts.map(({ item, kind }) => `
    <button class="alert-row" data-action="edit" data-id="${escapeHtml(item.item_id)}">
      <span class="alert-icon ${kind === "low" ? "alert-icon-low" : "alert-icon-expiry"}">${kind === "low" ? "!" : "◷"}</span>
      <span class="alert-copy"><strong>${escapeHtml(item.name)}</strong><small>${kind === "low" ? `${item.quantity} ${escapeHtml(item.unit)} left · reorder at ${item.reorder_level}` : `Expires ${dateLabel(item.expiry_date)}`}</small></span>
      <span class="alert-arrow">›</span>
    </button>`).join("");
  $("#attention-empty").classList.toggle("hidden", alerts.length > 0);
  $("#dashboard-movements").innerHTML = data.recent_movements.map(movement => movementRow(movement, false)).join("");
  $("#dashboard-movements-empty").classList.toggle("hidden", data.recent_movements.length > 0);
}

function movementRow(movement, full) {
  const positive = movement.delta > 0;
  const amount = `${positive ? "+" : ""}${movement.delta}`;
  if (!full) {
    return `<tr><td><div class="item-name">${escapeHtml(movement.item_name)}</div></td><td><span class="movement-type ${positive ? "movement-in" : "movement-out"}">${positive ? "Stock received" : "Stock used"}</span></td><td class="movement-amount ${positive ? "positive" : "negative"}">${amount}</td><td class="date-cell">${timeLabel(movement.created_at)}</td></tr>`;
  }
  return `<tr><td><div class="item-name">${escapeHtml(movement.item_name)}</div><div class="muted-cell">Batch activity</div></td><td><span class="movement-type ${positive ? "movement-in" : "movement-out"}">${positive ? "Stock received" : "Stock removed"}</span></td><td class="movement-amount ${positive ? "positive" : "negative"}">${amount}</td><td>${escapeHtml(movement.reason)}</td><td>${movement.resulting_quantity}</td><td class="date-cell">${timeLabel(movement.created_at)}</td></tr>`;
}

function renderInventory() {
  const query = state.search.toLocaleLowerCase();
  const items = state.items.filter(item => {
    const matchesQuery = !query || ["name", "category", "batch_number", "supplier", "location"].some(key => String(item[key]).toLocaleLowerCase().includes(query));
    const status = itemStatus(item);
    const matchesStatus = !state.status ||
      (state.status === "low" && item.quantity <= item.reorder_level) ||
      (state.status === "expiring" && status.label === "Expiring soon") ||
      (state.status === "expired" && status.label === "Expired");
    const matchesCategory = !state.category || item.category === state.category;
    return matchesQuery && matchesStatus && matchesCategory;
  });
  $("#inventory-table").innerHTML = items.map(item => {
    const status = itemStatus(item);
    return `<tr><td><div class="item-name">${escapeHtml(item.name)}</div><div class="muted-cell">Batch ${escapeHtml(item.batch_number)}</div></td><td><span class="category-tag">${escapeHtml(item.category)}</span></td><td>${stockCell(item)}</td><td>${item.reorder_level} ${escapeHtml(item.unit)}</td><td class="date-cell">${dateLabel(item.expiry_date)}</td><td>${escapeHtml(item.location)}</td><td><span class="status-pill ${status.css}">${status.label}</span></td><td>${itemMenu(item)}</td></tr>`;
  }).join("");
  $("#inventory-empty").classList.toggle("hidden", items.length > 0);
  $("#filter-all-count").textContent = state.items.length;
  const categories = [...new Set(state.items.map(item => item.category))].sort();
  if (!categories.includes(state.category)) state.category = "";
  $("#category-filter").innerHTML = `<option value="">All categories</option>${categories.map(category => `<option value="${escapeHtml(category)}">${escapeHtml(category)}</option>`).join("")}`;
  $("#category-filter").value = state.category;
}

function renderActivity() {
  $("#activity-table").innerHTML = state.movements.map(movement => movementRow(movement, true)).join("");
  $("#activity-empty").classList.toggle("hidden", state.movements.length > 0);
  $("#notification-list").innerHTML = state.notifications.length
    ? state.notifications.map(notification => `<article class="notification-row"><span class="alert-icon alert-icon-low">!</span><div><strong>${escapeHtml(notification.subject)}</strong><p>${escapeHtml(notification.message)}</p><small>${timeLabel(notification.created_at)}</small></div></article>`).join("")
    : `<p class="muted-cell notification-empty">${document.body.dataset.mode === "aws" ? "SNS alerts are published to the configured topic." : "Low-stock alert simulations will appear here."}</p>`;
  $("#notification-dot").classList.toggle("hidden", state.notifications.length === 0);
}

async function loadData() {
  try {
    const [inventory, dashboard, movements, notifications] = await Promise.all([
      api("/api/inventory"),
      api("/api/dashboard"),
      api("/api/movements?limit=100"),
      api("/api/notifications")
    ]);
    state.items = inventory.items;
    state.movements = movements.movements;
    state.notifications = notifications.notifications;
    document.body.dataset.mode = inventory.mode;
    $("#mode-label").textContent = inventory.mode === "aws" ? "AWS connected" : "Demo mode";
    $("#mode-description").textContent = inventory.mode === "aws" ? "DynamoDB · Amazon SNS" : "Local, persistent storage";
    renderDashboard(dashboard);
    renderInventory();
    renderActivity();
  } catch (error) {
    toast(error.message, "error");
  }
}

function switchView(name) {
  $$(".view-panel").forEach(panel => panel.classList.toggle("active", panel.id === `view-${name}`));
  $$(".nav-link").forEach(link => link.classList.toggle("active", link.dataset.view === name));
  $("#breadcrumb-current").textContent = name === "dashboard" ? "Overview" : name === "activity" ? "Stock activity" : "Inventory";
  $("#sidebar").classList.remove("mobile-open");
  if (name === "inventory") renderInventory();
  if (name === "activity") renderActivity();
}

function openItemModal(item = null) {
  state.editingId = item?.item_id || null;
  const form = $("#item-form");
  form.reset();
  $("#item-form-error").classList.add("hidden");
  $("#item-modal-title").textContent = item ? "Edit inventory item" : "Add inventory item";
  $("#item-submit").textContent = item ? "Save changes" : "Save item";
  if (item) {
    for (const [key, value] of Object.entries(item)) {
      if (form.elements[key]) form.elements[key].value = value;
    }
  }
  $("#item-modal").showModal();
}

function openAdjustModal(item) {
  state.adjustingId = item.item_id;
  $("#adjust-form").reset();
  $("#adjust-form-error").classList.add("hidden");
  $("#adjust-item-name").textContent = `${item.name} · ${item.quantity} ${item.unit} on hand`;
  $("#adjust-modal").showModal();
}

async function handleRowAction(event) {
  const button = event.target.closest("[data-action]");
  if (!button) return;
  const item = state.items.find(candidate => candidate.item_id === button.dataset.id);
  if (!item) return;
  if (button.dataset.action === "edit") {
    openItemModal(item);
  } else if (button.dataset.action === "adjust") {
    openAdjustModal(item);
  } else if (button.dataset.action === "delete") {
    if (!window.confirm(`Delete ${item.name} from inventory? Its movement history will be retained.`)) return;
    try {
      await api(`/api/inventory/${encodeURIComponent(item.item_id)}`, { method: "DELETE" });
      toast("Inventory item deleted.");
      await loadData();
    } catch (error) {
      toast(error.message, "error");
    }
  }
}

function formPayload(form) {
  const data = Object.fromEntries(new FormData(form));
  for (const key of ["quantity", "reorder_level", "amount"]) {
    if (key in data) data[key] = Number(data[key]);
  }
  return data;
}

$$(".nav-link").forEach(link => link.addEventListener("click", () => switchView(link.dataset.view)));
$$("[data-open-view]").forEach(button => button.addEventListener("click", () => switchView(button.dataset.openView)));
$("#add-item-top").addEventListener("click", () => openItemModal());
$("#add-item-inventory").addEventListener("click", () => openItemModal());
$("#mobile-menu").addEventListener("click", () => $("#sidebar").classList.toggle("mobile-open"));
$("#global-search").addEventListener("input", event => {
  state.search = event.target.value.trim();
  if (state.search) switchView("inventory");
  renderInventory();
});
$("#category-filter").addEventListener("change", event => {
  state.category = event.target.value;
  renderInventory();
});
$$(".filter-tab").forEach(button => button.addEventListener("click", () => {
  state.status = button.dataset.status;
  $$(".filter-tab").forEach(tab => tab.classList.toggle("selected", tab === button));
  renderInventory();
}));
$("#dashboard-inventory").addEventListener("click", handleRowAction);
$("#inventory-table").addEventListener("click", handleRowAction);
$("#attention-list").addEventListener("click", handleRowAction);
$("#dashboard-movements").addEventListener("click", handleRowAction);
$("#refresh-activity").addEventListener("click", loadData);
$("#notification-trigger").addEventListener("click", () => switchView("activity"));
$$("[data-close-modal]").forEach(button => button.addEventListener("click", () => button.closest("dialog").close()));
$$("dialog").forEach(dialog => dialog.addEventListener("click", event => {
  if (event.target === dialog) dialog.close();
}));

$("#item-form").addEventListener("submit", async event => {
  event.preventDefault();
  const button = $("#item-submit");
  button.disabled = true;
  $("#item-form-error").classList.add("hidden");
  const path = state.editingId ? `/api/inventory/${encodeURIComponent(state.editingId)}` : "/api/inventory";
  try {
    const data = await api(path, {
      method: state.editingId ? "PUT" : "POST",
      body: JSON.stringify(formPayload(event.currentTarget))
    });
    $("#item-modal").close();
    toast(state.editingId ? "Inventory item updated." : "Inventory item added.");
    if (data.notification?.status === "simulated" || data.notification?.status === "sent") toast("Low-stock alert sent.");
    if (data.notification?.status === "failed" || data.notification?.status === "not_configured") toast(data.notification.message, "error");
    await loadData();
  } catch (error) {
    $("#item-form-error").textContent = error.message;
    $("#item-form-error").classList.remove("hidden");
  } finally {
    button.disabled = false;
  }
});

$("#adjust-form").addEventListener("submit", async event => {
  event.preventDefault();
  const button = $("#adjust-submit");
  button.disabled = true;
  $("#adjust-form-error").classList.add("hidden");
  try {
    const data = await api(`/api/inventory/${encodeURIComponent(state.adjustingId)}/adjust`, {
      method: "POST",
      body: JSON.stringify(formPayload(event.currentTarget))
    });
    $("#adjust-modal").close();
    toast("Stock adjustment recorded.");
    if (data.notification?.status === "simulated" || data.notification?.status === "sent") toast("Low-stock alert sent.");
    if (data.notification?.status === "failed" || data.notification?.status === "not_configured") toast(data.notification.message, "error");
    await loadData();
  } catch (error) {
    $("#adjust-form-error").textContent = error.message;
    $("#adjust-form-error").classList.remove("hidden");
  } finally {
    button.disabled = false;
  }
});

loadData();
