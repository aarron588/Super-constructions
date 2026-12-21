let customerProjects = [];
let toastTimer;

const rows = document.getElementById('project-rows');
const modal = document.getElementById('project-modal');
const form = document.getElementById('project-form');
const searchInput = document.getElementById('project-search');
const statusFilter = document.getElementById('project-status-filter');
const credentialNotice = document.getElementById('credential-notice');

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
}

function showToast(message, type = 'success') {
  const toast = document.getElementById('toast');
  toast.textContent = message;
  toast.className = `toast ${type} visible`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.className = 'toast'; }, 3200);
}

function formatCurrency(value) {
  const amount = Number(value || 0);
  return new Intl.NumberFormat('en-IN', {
    style: 'currency', currency: 'INR', maximumFractionDigits: 0,
  }).format(amount);
}

function formatDate(value) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return escapeHtml(value);
  return date.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' });
}

function uniqueProjects() {
  const projects = new Map();
  customerProjects.forEach(record => {
    if (record.project) projects.set(record.project.id, record.project);
  });
  return [...projects.values()];
}

function updateSummary() {
  const projects = uniqueProjects();
  document.getElementById('total-projects').textContent = projects.length;
  document.getElementById('in-progress-projects').textContent = projects.filter(project => project.status === 'In progress').length;
  document.getElementById('on-hold-projects').textContent = projects.filter(project => project.status === 'On hold').length;
  document.getElementById('completed-projects').textContent = projects.filter(project => project.status === 'Completed').length;
}

function renderProjects() {
  const search = searchInput.value.trim().toLowerCase();
  const status = statusFilter.value;
  const visible = customerProjects.filter(record => {
    const customer = record.customer || {};
    const project = record.project || {};
    const searchable = [
      customer.name, customer.phone, customer.id, customer.login_id,
      project.name, project.id, project.location, project.supervisor,
    ].join(' ').toLowerCase();
    return (!search || searchable.includes(search))
      && (status === 'All' || project.status === status);
  });

  if (!visible.length) {
    rows.innerHTML = '<tr><td colspan="9" class="empty-state">No customer projects found.</td></tr>';
    return;
  }

  rows.innerHTML = visible.map(record => {
    const customer = record.customer || null;
    const project = record.project || null;
    const progress = project ? Math.min(100, Math.max(0, Number(project.progress || 0))) : 0;
    const customerMarkup = customer
      ? `<div class="customer-person"><div><strong>${escapeHtml(customer.name || 'Unnamed customer')}</strong><small>${escapeHtml(customer.phone || '')}</small></div></div>`
      : '<span class="muted-text">Customer not linked</span>';
    const projectMarkup = project
      ? `<div class="customer-projects"><strong>${escapeHtml(project.name)}</strong><small>${escapeHtml(project.id)}</small></div>`
      : '<span class="muted-text">No project linked</span>';
    const statusClass = project?.status === 'Completed'
      ? 'green'
      : project?.status === 'In progress'
        ? 'blue'
        : project?.status === 'On hold'
          ? 'orange'
          : 'neutral';
    const statusMarkup = project
      ? `<span class="project-status ${statusClass}">${escapeHtml(project.status || 'Planning')}</span>`
      : '<span class="project-status neutral">Customer only</span>';
    const actions = [
      `<button class="row-button edit" type="button" data-edit="${escapeHtml(record.id)}">Edit</button>`,
      customer ? `<button class="row-button payment" type="button" data-reset="${escapeHtml(customer.id)}">Reset password</button>` : '',
      `<button class="row-button delete" type="button" data-delete="${escapeHtml(record.id)}">Delete</button>`,
    ].join('');
    return `<tr>
      <td>${customerMarkup}</td>
      <td>${customer ? `<span class="customer-login-id">${escapeHtml(customer.id)}</span>` : '—'}</td>
      <td>${projectMarkup}</td>
      <td>${project ? escapeHtml(project.location || '—') : '—'}</td>
      <td>${project ? `<div class="schedule-cell"><strong>${formatDate(project.start_date)}</strong><small>to ${formatDate(project.expected_completion_date)}</small></div>` : '—'}</td>
      <td>${project ? `<div class="amount-cell"><strong>Contract ${formatCurrency(project.contract_amount)}</strong><small>Budget ${formatCurrency(project.budget)}</small></div>` : '—'}</td>
      <td>${project ? `<div class="project-progress"><div class="progress-label"><strong>${progress}%</strong></div><div class="progress-track"><div class="progress-bar" style="width:${progress}%"></div></div></div>` : '—'}</td>
      <td>${statusMarkup}</td>
      <td><div class="row-actions">${actions}</div></td>
    </tr>`;
  }).join('');
}

async function loadProjects() {
  try {
    const response = await fetch('/api/customer-projects');
    if (response.status === 401) {
      window.location.href = '/admin-login';
      return;
    }
    if (!response.ok) throw new Error('Unable to load customer projects.');
    customerProjects = await response.json();
    updateSummary();
    renderProjects();
  } catch (error) {
    rows.innerHTML = '<tr><td colspan="9" class="empty-state">Could not load customer projects. Please try again.</td></tr>';
    showToast(error.message, 'error');
  }
}

function openProjectModal(record = null) {
  form.reset();
  document.getElementById('project-record-id').value = record?.id || '';
  document.getElementById('project-modal-title').textContent = record ? 'Edit customer & project' : 'Add customer & project';
  document.getElementById('project-customer-name').value = record?.customer?.name || '';
  window.PhoneInputs.set(document.getElementById('project-customer-phone'), record?.customer?.phone || '');
  document.getElementById('project-customer-name').required = !record || Boolean(record.customer);
  const passwordField = document.getElementById('project-customer-password-field');
  passwordField.hidden = Boolean(record?.customer);

  const project = record?.project || {};
  document.getElementById('project-name').value = project.name || '';
  document.getElementById('project-location').value = project.location || '';
  document.getElementById('project-supervisor').value = project.supervisor || '';
  document.getElementById('project-budget').value = project.budget ?? '';
  document.getElementById('project-contract').value = project.contract_amount ?? 0;
  document.getElementById('project-start-date').value = project.start_date || '';
  document.getElementById('project-completion-date').value = project.expected_completion_date || '';
  document.getElementById('project-status').value = project.status || 'Planning';
  document.getElementById('project-progress').value = project.progress ?? 0;
  modal.classList.add('open');
  modal.setAttribute('aria-hidden', 'false');
  document.getElementById('project-customer-name').focus();
}

function closeProjectModal() {
  modal.classList.remove('open');
  modal.setAttribute('aria-hidden', 'true');
}

function showCredentials(loginId, password) {
  document.getElementById('issued-login-id').textContent = loginId || '';
  document.getElementById('issued-password').textContent = password || '';
  credentialNotice.hidden = false;
  credentialNotice.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

async function resetCustomerPassword(customerId) {
  const customer = customerProjects.find(record => record.customer?.id === customerId)?.customer;
  if (!customer || !window.confirm(`Generate a new password for ${customer.name || customer.id}?`)) return;
  try {
    const response = await fetch(`/api/customers/${encodeURIComponent(customerId)}/reset-password`, { method: 'POST' });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'Unable to reset the password.');
    showCredentials(result.login_id, result.initial_password);
    showToast('Customer password reset.');
  } catch (error) {
    showToast(error.message, 'error');
  }
}

form.addEventListener('submit', async event => {
  event.preventDefault();
  const submitButton = form.querySelector('button[type="submit"]');
  submitButton.disabled = true;
  try {
    await window.PhoneInputs.ready;
    const recordId = document.getElementById('project-record-id').value;
    const customer = {
      name: document.getElementById('project-customer-name').value.trim(),
      phone: window.PhoneInputs.value(document.getElementById('project-customer-phone')),
    };
    const password = document.getElementById('project-customer-password').value;
    const existingRecord = customerProjects.find(record => record.id === recordId);
    if (password && (!recordId || !existingRecord?.customer)) customer.password = password;

    const project = {
      name: document.getElementById('project-name').value.trim(),
      location: document.getElementById('project-location').value.trim(),
      supervisor: document.getElementById('project-supervisor').value.trim(),
      budget: Number(document.getElementById('project-budget').value || 0),
      contract_amount: Number(document.getElementById('project-contract').value || 0),
      start_date: document.getElementById('project-start-date').value,
      expected_completion_date: document.getElementById('project-completion-date').value,
      status: document.getElementById('project-status').value,
      progress: Number(document.getElementById('project-progress').value || 0),
    };
    const url = recordId
      ? `/api/customer-projects/${encodeURIComponent(recordId)}`
      : '/api/customer-projects';
    const response = await fetch(url, {
      method: recordId ? 'PUT' : 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ customer, project }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'Unable to save customer project.');
    closeProjectModal();
    form.reset();
    if (result.initial_password) {
      showCredentials(result.record?.customer?.login_id, result.initial_password);
    }
    showToast(recordId ? 'Customer project updated.' : 'Customer and project created.');
    await loadProjects();
  } catch (error) {
    showToast(error.message, 'error');
  } finally {
    submitButton.disabled = false;
  }
});

rows.addEventListener('click', async event => {
  const editButton = event.target.closest('[data-edit]');
  const deleteButton = event.target.closest('[data-delete]');
  const resetButton = event.target.closest('[data-reset]');
  if (editButton) {
    const record = customerProjects.find(item => item.id === editButton.dataset.edit);
    if (record) openProjectModal(record);
  } else if (resetButton) {
    await resetCustomerPassword(resetButton.dataset.reset);
  } else if (deleteButton) {
    const record = customerProjects.find(item => item.id === deleteButton.dataset.delete);
    const name = record?.project?.name || record?.customer?.name || 'this record';
    if (!window.confirm(`Delete ${name}? Related project history may prevent deletion.`)) return;
    deleteButton.disabled = true;
    try {
      const response = await fetch(`/api/customer-projects/${encodeURIComponent(deleteButton.dataset.delete)}`, { method: 'DELETE' });
      const result = await response.json();
      if (response.status === 404) {
        await loadProjects();
        showToast('This customer project was already removed. The list has been refreshed.', 'error');
        return;
      }
      if (!response.ok) throw new Error(result.error || 'Unable to delete customer project.');
      showToast('Customer project deleted.');
      await loadProjects();
    } catch (error) {
      showToast(error.message, 'error');
    } finally {
      deleteButton.disabled = false;
    }
  }
});

document.getElementById('add-project').addEventListener('click', () => openProjectModal());
document.getElementById('project-modal-close').addEventListener('click', closeProjectModal);
document.getElementById('project-cancel').addEventListener('click', closeProjectModal);
modal.addEventListener('click', event => {
  if (event.target === modal) closeProjectModal();
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && modal.classList.contains('open')) closeProjectModal();
});
searchInput.addEventListener('input', renderProjects);
statusFilter.addEventListener('change', renderProjects);
document.getElementById('copy-credentials').addEventListener('click', async () => {
  const details = `Customer ID / Login ID: ${document.getElementById('issued-login-id').textContent}\nPassword: ${document.getElementById('issued-password').textContent}`;
  try {
    await navigator.clipboard.writeText(details);
    showToast('Login details copied.');
  } catch (error) {
    showToast('Could not copy login details. Select and copy them manually.', 'error');
  }
});
document.getElementById('dismiss-credentials').addEventListener('click', () => { credentialNotice.hidden = true; });

loadProjects();
