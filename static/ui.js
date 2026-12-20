(() => {
  const sidebar = document.querySelector("#sidebar");
  const menuButton = document.querySelector("#menu-button");
  if (!sidebar || !menuButton) return;

  let backdrop = document.querySelector(".sidebar-backdrop");
  if (!backdrop) {
    backdrop = document.createElement("button");
    backdrop.type = "button";
    backdrop.className = "sidebar-backdrop";
    backdrop.setAttribute("aria-label", "Close navigation");
    document.body.appendChild(backdrop);
  }

  const syncSidebar = () => {
    const open = sidebar.classList.contains("open");
    backdrop.classList.toggle("visible", open);
    menuButton.setAttribute("aria-expanded", String(open));
    document.body.style.overflow = open ? "hidden" : "";
  };

  menuButton.addEventListener("click", syncSidebar);
  backdrop.addEventListener("click", () => {
    sidebar.classList.remove("open");
    syncSidebar();
  });
  sidebar.querySelectorAll("a.nav-link").forEach((link) => {
    link.addEventListener("click", () => {
      if (window.innerWidth <= 760) {
        sidebar.classList.remove("open");
        syncSidebar();
      }
    });
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      sidebar.classList.remove("open");
      syncSidebar();
      document.querySelectorAll(".modal-backdrop.open").forEach((modal) => {
        modal.classList.remove("open");
        modal.setAttribute("aria-hidden", "true");
      });
    }
  });
  window.addEventListener("resize", syncSidebar);
})();
