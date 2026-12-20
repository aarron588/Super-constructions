const form = document.querySelector("#admin-login-form");
const errorMessage = document.querySelector("#admin-login-error");

fetch("/api/admin/session").then((response) => response.json()).then((session) => {
  if (session.authenticated) window.location.replace("/");
}).catch((error) => console.error("Could not check admin session", error));

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  errorMessage.textContent = "";
  try {
    const response = await fetch("/api/admin/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        login_id: document.querySelector("#admin-login-id").value.trim(),
        password: document.querySelector("#admin-password").value,
      }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Could not sign in");
    window.location.replace("/");
  } catch (error) {
    errorMessage.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});
