export function initializeModalFocus() {
    const openModals = new Set();
    document.querySelectorAll(".modal").forEach((modal, index) => {
        const title = modal.querySelector(".modal-title");
        if (!title) return;
        if (!title.id) title.id = `modalTitle-${modal.id || index}`;
        modal.setAttribute("aria-labelledby", title.id);
        modal.addEventListener("show.bs.modal", (event) => {
            modal._returnFocus =
                event.relatedTarget instanceof HTMLElement ? event.relatedTarget : document.activeElement;
        });
        modal.addEventListener("shown.bs.modal", () => {
            openModals.add(modal);
            if (!modal.contains(document.activeElement)) modal.focus();
        });
        modal.addEventListener("hidden.bs.modal", () => {
            openModals.delete(modal);
            const trigger = modal._returnFocus;
            if (!(trigger instanceof HTMLElement) || !document.contains(trigger)) return;
            // A menu item is hidden as soon as its modal opens.
            const target = trigger.getClientRects().length
                ? trigger
                : trigger.closest(".dropdown")?.querySelector('[data-bs-toggle="dropdown"]');
            target?.focus();
        });
    });
    document.addEventListener("keydown", (event) => {
        if (event.key !== "Tab" || event.defaultPrevented || !openModals.size) return;
        const modal = Array.from(openModals).at(-1);
        // Bootstrap's focus trap can be disabled for stacked settings dialogs.
        const tabbable = Array.from(
            modal.querySelectorAll("a[href], button, input, select, textarea, summary, [tabindex]"),
        ).filter(
            (element) =>
                element.tabIndex >= 0 &&
                !element.matches(":disabled") &&
                element.getClientRects().length &&
                getComputedStyle(element).visibility === "visible",
        );
        const active = tabbable.indexOf(document.activeElement);
        if (active !== -1 && (event.shiftKey ? active > 0 : active < tabbable.length - 1)) return;
        event.preventDefault();
        (tabbable.at(event.shiftKey ? -1 : 0) || modal).focus();
    });
}

export function configureNestedModal(element, zIndex, backdropZ) {
    element?.addEventListener("shown.bs.modal", () => {
        element.style.zIndex = String(zIndex);
        const backdrops = document.querySelectorAll(".modal-backdrop");
        if (backdrops.length) backdrops[backdrops.length - 1].style.zIndex = String(backdropZ);
    });
    element?.addEventListener("hidden.bs.modal", () => {
        if (document.querySelector(".modal.show")) document.body.classList.add("modal-open");
    });
}
