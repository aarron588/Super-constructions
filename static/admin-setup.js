const form = document.querySelector("#admin-setup-form");
const statusMessage = document.querySelector("#admin-setup-status");
const errorMessage = document.querySelector("#admin-setup-error");

async function checkSetupAvailability() {
  try {
    const response = await fetch("/api/admin/config-status", { cache: "no-store" });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Could not check setup availability");
    if (typeof result.setup_available !== "boolean") {
      throw new Error("The admin setup status response was invalid");
    }

    if (!result.setup_available) {
      statusMessage.textContent = "Admin setup is already complete.";
      return;
    }

    statusMessage.textContent = "No admin account exists yet. You can create the first one.";
    form.hidden = false;
  } catch (error) {
    statusMessage.textContent = error.message;
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  errorMessage.textContent = "";

  const password = document.querySelector("#admin-setup-password").value;
  const confirmation = document.querySelector("#admin-setup-password-confirm").value;
  if (password !== confirmation) {
    errorMessage.textContent = "Passwords do not match.";
    return;
  }

  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  try {
    const response = await fetch("/api/admin/setup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        login_id: document.querySelector("#admin-setup-login-id").value.trim(),
        password,
      }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Could not create admin account");
    form.hidden = true;
    statusMessage.textContent = "Admin account created. Redirecting to sign in…";
    window.setTimeout(() => window.location.replace("/admin-login"), 1200);
  } catch (error) {
    errorMessage.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

checkSetupAvailability();
