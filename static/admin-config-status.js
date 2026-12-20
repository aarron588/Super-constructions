const statusMessage = document.querySelector("#admin-config-status");
const detailsMessage = document.querySelector("#admin-config-details");
const setupLink = document.querySelector("#admin-setup-link");

async function loadAdminConfigStatus() {
  try {
    const response = await fetch("/api/admin/config-status", { cache: "no-store" });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Could not check admin configuration");
    if (typeof result.configured !== "boolean" || typeof result.setup_available !== "boolean") {
      throw new Error("The admin configuration status response was invalid");
    }

    statusMessage.textContent = result.configured
      ? "An admin account exists in Neon."
      : "No admin account has been created.";
    detailsMessage.textContent = result.configured
      ? "Sign in using the admin credentials created during setup."
      : "Create the first admin account to enable admin sign-in.";
    setupLink.hidden = !result.setup_available;
  } catch (error) {
    statusMessage.textContent = "Could not check admin configuration.";
    detailsMessage.textContent = error.message;
  }
}

loadAdminConfigStatus();
