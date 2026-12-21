let customers = [];
let projects = [];
let toastTimer;

const rows = document.querySelector("#customer-rows");
const modal = document.querySelector("#customer-modal");
const form = document.querySelector("#customer-form");
const notice = document.querySelector("#credential-notice");

function escapeHtml(value) {
  const span = document.createElement("span");
  span.textContent = value ?? "";
  return span.innerHTML.replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function showToast(message) {
  const toast = document.querySelector("#toast");
  toast.textContent = message;
  toast.classList.add("visible");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove("visible"), 2500);
}

function renderCustomers() {
  const query = document.querySelector("#customer-search").value.trim().toLowerCase();
  const filtered = customers.filter((customer) =>
    [customer.name, customer.phone, customer.login_id].join(" ").toLowerCase().includes(query)
  );
  document.querySelector("#customer-count").textContent = customers.length;
  document.querySelector("#active-customer-count").textContent = customers.filter((customer) => customer.active).length;
  rows.innerHTML = filtered.length
    ? filtered.map((customer) => {
      const assigned = projects.filter((project) => customer.project_ids.includes(project.id));
      return `<tr>
        <td><div class="project-cell"><span class="customer-avatar" aria-hidden="true">${escapeHtml(customer.name.slice(0, 1).toUpperCase())}</span><div><strong>${escapeHtml(customer.name)}</strong><small>${escapeHtml(customer.phone || "No phone number")}</small></div></div></td>
        <td>${assigned.length ? assigned.map((project) => `<span class="customer-project-tag">${escapeHtml(project.name)}</span>`).join("") : '<span class="muted-copy">No projects assigned</span>'}</td>
        <td><strong class="customer-login-id">${escapeHtml(customer.login_id)}</strong></td>
        <td><span class="project-status ${customer.active ? "green" : "neutral"}">${customer.active ? "Active" : "Disabled"}</span></td>
        <td><div class="row-actions"><button type="button" class="row-button edit" data-edit="${escapeHtml(customer.id)}">Edit</button><button type="button" class="row-button payment" data-reset="${escapeHtml(customer.id)}">Reset password</button></div></td>
      </tr>`;
    }).join("")
    : '<tr><td colspan="5" class="empty-state">No customers match this search.</td></tr>';
}

async function loadData() {
  const [customersResponse, projectsResponse] = await Promise.all([
    fetch("/api/customers"),
    fetch("/api/projects"),
  ]);
  if ([customersResponse, projectsResponse].some((response) => response.status === 401)) {
    window.location.replace("/admin-login");
    return false;
  }
  if (!customersResponse.ok || !projectsResponse.ok) throw new Error("Could not load customers and projects");
  [customers, projects] = await Promise.all([customersResponse.json(), projectsResponse.json()]);
  renderCustomers();
  return true;
}

function selectedProjectIds() {
  return [...document.querySelector("#customer-projects").selectedOptions].map((option) => option.value);
}

function fillProjectOptions(selectedIds = []) {
  const selected = new Set(selectedIds);
  document.querySelector("#customer-projects").innerHTML = projects.map((project) =>
    `<option value="${escapeHtml(project.id)}" ${selected.has(project.id) ? "selected" : ""}>${escapeHtml(project.name)} · ${escapeHtml(project.id)}</option>`
  ).join("");
}

function openModal(customer = null) {
  form.reset();
  document.querySelector("#customer-form-error").textContent = "";
  document.querySelector("#customer-modal-title").textContent = customer ? "Edit customer" : "Add customer";
  document.querySelector("#customer-id").value = customer?.id || "";
  document.querySelector("#customer-name").value = customer?.name || "";
  window.PhoneInputs.set(document.querySelector("#customer-phone"), customer?.phone || "");
  document.querySelector("#customer-active").checked = customer?.active ?? true;
  document.querySelector("#customer-active-field").hidden = !customer;
  document.querySelector("#customer-password-field").hidden = Boolean(customer);
  fillProjectOptions(customer?.project_ids || []);
  form.querySelector('button[type="submit"]').textContent = customer ? "Save changes" : "Create account";
  modal.classList.add("open");
  modal.setAttribute("aria-hidden", "false");
  setTimeout(() => document.querySelector("#customer-name").focus(), 100);
}

function closeModal() {
  modal.classList.remove("open");
  modal.setAttribute("aria-hidden", "true");
}

function showCredentials(credentials) {
  document.querySelector("#issued-login-id").textContent = credentials.login_id;
  document.querySelector("#issued-password").textContent = credentials.initial_password;
  notice.hidden = false;
  notice.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

document.querySelector("#add-customer").addEventListener("click", () => openModal());
document.querySelector("#customer-modal-close").addEventListener("click", closeModal);
document.querySelector("#customer-cancel").addEventListener("click", closeModal);
document.querySelector("#dismiss-credentials").addEventListener("click", () => { notice.hidden = true; });
document.querySelector("#customer-search").addEventListener("input", renderCustomers);
modal.addEventListener("click", (event) => { if (event.target === modal) closeModal(); });
document.addEventListener("keydown", (event) => { if (event.key === "Escape") closeModal(); });

document.querySelector("#copy-credentials").addEventListener("click", async () => {
  const text = `Login ID: ${document.querySelector("#issued-login-id").textContent}\nPassword: ${document.querySelector("#issued-password").textContent}`;
  try {
    await navigator.clipboard.writeText(text);
    showToast("Login details copied.");
  } catch (error) {
    showToast("Copy is unavailable here. Select and copy the login details above.");
  }
});

document.querySelector("#admin-logout").addEventListener("click", async () => {
  await fetch("/api/admin/logout", { method: "POST" });
  window.location.replace("/admin-login");
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  const id = document.querySelector("#customer-id").value;
  try {
    await window.PhoneInputs.ready;
    const payload = {
      name: document.querySelector("#customer-name").value.trim(),
      phone: window.PhoneInputs.value(document.querySelector("#customer-phone")),
      project_ids: selectedProjectIds(),
    };
    if (id) {
      payload.active = document.querySelector("#customer-active").checked;
    } else {
      const password = document.querySelector("#customer-password").value;
      if (password) payload.password = password;
    }
    const response = await fetch(id ? `/api/customers/${encodeURIComponent(id)}` : "/api/customers", {
      method: id ? "PUT" : "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Could not save customer");
    closeModal();
    if (!id) showCredentials({ login_id: result.customer.login_id, initial_password: result.initial_password });
    if (!(await loadData())) return;
    showToast(id ? "Customer details saved." : "Customer account created.");
  } catch (error) {
    document.querySelector("#customer-form-error").textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

rows.addEventListener("click", async (event) => {
  const editButton = event.target.closest("[data-edit]");
  const resetButton = event.target.closest("[data-reset]");
  if (editButton) {
    openModal(customers.find((customer) => customer.id === editButton.dataset.edit));
    return;
  }
  if (!resetButton) return;
  const customer = customers.find((item) => item.id === resetButton.dataset.reset);
  if (!customer || !confirm(`Generate a new temporary password for ${customer.name}? Their current sessions will be signed out.`)) return;
  resetButton.disabled = true;
  try {
    const response = await fetch(`/api/customers/${encodeURIComponent(customer.id)}/reset-password`, { method: "POST" });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Could not reset customer password");
    showCredentials(result);
  } catch (error) {
    showToast(error.message);
  } finally {
    resetButton.disabled = false;
  }
});

loadData().catch((error) => {
  rows.innerHTML = `<tr><td colspan="5" class="empty-state">${escapeHtml(error.message)}</td></tr>`;
});
