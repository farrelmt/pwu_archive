(() => {
    const toggle = document.getElementById("monitor-menu-toggle");
    const sidebar = document.getElementById("monitor-sidebar");
    const backdrop = document.getElementById("monitor-sidebar-backdrop");
    const content = document.getElementById("monitor-content");
    const desktop = window.matchMedia("(min-width: 1024px)");
    const storageKey = "monitoringSidebarOpen";
    let desktopOpen = true;
    let mobileOpen = false;

    try {
        desktopOpen = localStorage.getItem(storageKey) !== "0";
    } catch {
        // Navigation remains available when browser storage is disabled.
    }

    function render() {
        const open = desktop.matches ? desktopOpen : mobileOpen;
        if (!open && sidebar.contains(document.activeElement)) toggle.focus();
        toggle.setAttribute("aria-expanded", String(open));
        toggle.setAttribute("aria-label", open ? "Tutup menu" : "Buka menu");
        sidebar.hidden = !open;
        backdrop.hidden = desktop.matches || !open;
        content.inert = !desktop.matches && open;
        document.body.classList.toggle("monitor-sidebar-open", open);
    }

    function closeMobileMenu() {
        if (desktop.matches || !mobileOpen) return;
        mobileOpen = false;
        render();
        toggle.focus();
    }

    toggle.addEventListener("click", () => {
        if (desktop.matches) {
            desktopOpen = !desktopOpen;
            try {
                localStorage.setItem(storageKey, desktopOpen ? "1" : "0");
            } catch {
                // The menu can still be toggled for the current page.
            }
        } else {
            mobileOpen = !mobileOpen;
        }
        render();
        if (!desktop.matches && mobileOpen) {
            (sidebar.querySelector("[aria-current]") || sidebar.querySelector("a")).focus();
        }
    });
    backdrop.addEventListener("click", closeMobileMenu);
    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape") closeMobileMenu();
    });
    desktop.addEventListener("change", () => {
        mobileOpen = false;
        render();
    });
    render();
})();
