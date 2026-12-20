const loginSection = document.querySelector("#customer-login");
const updatesSection = document.querySelector("#customer-updates");
const loginForm = document.querySelector("#customer-login-form");
const loginError = document.querySelector("#customer-login-error");

function escapeHtml(value) {
  const span = document.createElement("span");
  span.textContent = value ?? "";
  return span.innerHTML.replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function formatDate(value) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", year: "numeric" })
    .format(new Date(`${value}T00:00:00`));
}

function showLogin() {
  loginSection.hidden = false;
  updatesSection.hidden = true;
}

function renderPortal(data) {
  loginSection.hidden = true;
  updatesSection.hidden = false;
  document.querySelector("#portal-greeting").textContent = `Welcome, ${data.customer.name}`;
  document.querySelector("#portal-projects").innerHTML = data.projects.length
    ? data.projects.map((project) => `
      <article class="portal-project-card">
        <div class="portal-project-heading"><div><h2>${escapeHtml(project.name)}</h2><p>${escapeHtml(project.location || "")}</p></div><span class="project-status ${project.status === "Completed" ? "green" : project.status === "On hold" ? "orange" : "blue"}">${escapeHtml(project.status)}</span></div>
        <div class="progress-label"><span>Overall progress</span><strong>${Number(project.progress || 0)}%</strong></div>
        <div class="progress-track" role="progressbar" aria-label="${escapeHtml(project.name)} progress" aria-valuenow="${Number(project.progress || 0)}" aria-valuemin="0" aria-valuemax="100"><div class="progress-bar" style="width:${Number(project.progress || 0)}%"></div></div>
        <p class="portal-project-schedule">Expected completion: ${formatDate(project.expected_completion_date)}</p>
      </article>
    `).join("")
    : '<div class="empty-state">Your administrator has not assigned any projects to your account yet.</div>';
  document.querySelector("#portal-updates").innerHTML = data.updates.length
    ? data.updates.map((update) => `
      <article class="portal-update">
        <div class="portal-update-meta"><strong>${escapeHtml(update.project_name)}</strong><time>${formatDate(update.date)}</time></div>
        <div class="progress-label"><span>Project progress</span><strong>${Number(update.progress)}%</strong></div>
        <div class="progress-track"><div class="progress-bar" style="width:${Number(update.progress)}%"></div></div>
        <p>${escapeHtml(update.summary)}</p>
        <div class="portal-task-groups">
          ${update.completed_tasks.length ? `<div><strong>Completed</strong>${update.completed_tasks.map((task) => `<span class="task-chip completed-task">${escapeHtml(task)}</span>`).join("")}</div>` : ""}
          ${update.pending_tasks.length ? `<div><strong>Coming up</strong>${update.pending_tasks.map((task) => `<span class="task-chip">${escapeHtml(task)}</span>`).join("")}</div>` : ""}
        </div>
      </article>
    `).join("")
    : '<div class="empty-state">There are no work updates yet. New updates will appear here when your team shares them.</div>';
}

async function loadUpdates() {
  const response = await fetch("/api/customer/updates");
  if (response.status === 401) {
    showLogin();
    return;
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Could not load project updates");
  document.querySelector("#portal-error").textContent = "";
  renderPortal(data);
}

async function refreshPortal() {
  const button = document.querySelector("#portal-refresh");
  button.disabled = true;
  try {
    await loadUpdates();
  } catch (error) {
    document.querySelector("#portal-error").textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

loginForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = loginForm.querySelector('button[type="submit"]');
  button.disabled = true;
  loginError.textContent = "";
  try {
    const response = await fetch("/api/customer/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        login_id: document.querySelector("#customer-login-id").value.trim(),
        password: document.querySelector("#customer-password").value,
      }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Could not sign in");
    await loadUpdates();
  } catch (error) {
    loginError.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

document.querySelector("#customer-logout").addEventListener("click", async () => {
  await fetch("/api/customer/logout", { method: "POST" });
  showLogin();
});

document.querySelector("#portal-refresh").addEventListener("click", refreshPortal);
window.setInterval(() => {
  if (!document.hidden && !updatesSection.hidden) refreshPortal();
}, 60000);

loadUpdates().catch((error) => {
  loginError.textContent = error.message;
});
