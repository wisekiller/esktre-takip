import { apiRequest } from "../api.js?v=20261225-10";
import { setButtonLoading, showSettingsToast } from "./feedback.js?v=20261225-10";
import { redirectWithFlash } from "./navigation.js?v=20261225-10";

function initializePasswordPair(form) {
    const [password, repeat] = form.querySelectorAll('[autocomplete="new-password"]');
    const lengthRule = form.querySelector("[data-length-rule]");
    const matchRule = form.querySelector("[data-match-rule]");
    function updateRule(rule, filled, valid) {
        rule.classList.toggle("valid", filled && valid);
        rule.classList.toggle("invalid", filled && !valid);
        rule.querySelector("i").className = !filled
            ? "bi bi-dash-circle"
            : valid ? "bi bi-check-circle-fill" : "bi bi-x-circle-fill";
    }
    function validate() {
        const matches = password.value === repeat.value;
        const length = Array.from(password.value).length;
        const valid = length >= password.minLength && length <= 1024 && !!password.value.trim();
        updateRule(lengthRule, !!password.value, valid);
        password.setCustomValidity(password.value && !valid
            ? `Şifre ${password.minLength}–1024 karakter olmalı ve yalnızca boşluk içermemeli.`
            : "");
        updateRule(matchRule, !!repeat.value, matches);
        repeat.setCustomValidity(repeat.value && !matches ? "Şifreler birbiriyle eşleşmeli." : "");
    }
    password.addEventListener("input", validate);
    repeat.addEventListener("input", validate);
    form.addEventListener("submit", (event) => {
        validate();
        if (!form.reportValidity()) event.preventDefault();
    });
    form.addEventListener("reset", () => {
        password.setCustomValidity("");
        repeat.setCustomValidity("");
        updateRule(lengthRule, false, false);
        updateRule(matchRule, false, false);
        form.querySelectorAll('[data-password-target][aria-pressed="true"]')
            .forEach((button) => button.click());
    });
}

export function initializePasswordForm() {
    document.querySelectorAll("#changePasswordForm, #managedUserForm").forEach(initializePasswordPair);
    const changePasswordForm = document.getElementById("changePasswordForm");
    const edit = document.getElementById("editPassword");
    const overview = document.getElementById("securityOverview");
    const approval = document.getElementById("passwordApproval");
    const modal = bootstrap.Modal.getOrCreateInstance(approval);
    const save = document.getElementById("btnSavePassword");
    const cancel = document.getElementById("cancelPasswordChange");
    const submitButton = document.getElementById("confirmPasswordChange");
    approval.addEventListener("shown.bs.modal", () => cancel.focus());
    approval.addEventListener("hidden.bs.modal", () => save.focus({ preventScroll: true }));
    approval.addEventListener("hide.bs.modal", (event) => {
        if (submitButton.disabled) event.preventDefault();
    });
    function toggle(open) {
        edit.setAttribute("aria-expanded", String(open));
        edit.textContent = open ? "Vazgeç" : "Şifreyi değiştir";
        const icon = document.createElement("i");
        icon.className = open ? "bi bi-x-lg" : "bi bi-key";
        edit.prepend(icon);
        changePasswordForm.hidden = !open;
        overview.hidden = open;
        if (open) document.getElementById("currentPassword").focus();
        else changePasswordForm.reset();
    }
    edit.addEventListener("click", () => toggle(changePasswordForm.hidden));
    document.getElementById("settingsModal").addEventListener("hidden.bs.modal", () => toggle(false));
    document
        .querySelectorAll('[data-settings-tab]:not([data-settings-tab="security"])')
        .forEach((el) => el.addEventListener("click", () => toggle(false)));
    if (document.body.dataset.passwordError === "true") toggle(true);
    changePasswordForm.addEventListener("submit", (event) => {
        if (event.defaultPrevented) return;
        event.preventDefault();
        modal.show(save);
    });
    submitButton.addEventListener("click", async () => {
        if (!approval.classList.contains("show") || submitButton.disabled) return;
        edit.disabled = cancel.disabled = true;
        setButtonLoading(submitButton, true, "Güncelleniyor...");
        try {
            const data = await apiRequest(
                changePasswordForm.action,
                {
                    method: "POST",
                    body: new FormData(changePasswordForm),
                    headers: { "X-Requested-With": "XMLHttpRequest" },
                },
                "Şifre güncellenemedi.",
            );
            redirectWithFlash(
                data.redirect || "/login",
                data.message || "Şifreniz başarıyla güncellendi.",
                "success",
                false,
            );
        } catch (error) {
            edit.disabled = cancel.disabled = false;
            showSettingsToast(error.message || "Şifre güncellenemedi.", "danger");
            setButtonLoading(submitButton, false);
            modal.hide();
        }
    });
    document.querySelectorAll("[data-password-target]").forEach((btn) => {
        const input = document.getElementById(btn.dataset.passwordTarget);
        btn.setAttribute("aria-label", "Şifreyi göster");
        input.addEventListener("keydown", (event) => {
            if (event.altKey && event.key.toLowerCase() === "v") {
                event.preventDefault();
                btn.click();
            }
        });
        btn.addEventListener("click", () => {
            const icon = btn.querySelector("i");
            const isPassword = input.type === "password";
            input.type = isPassword ? "text" : "password";
            icon.classList.toggle("bi-eye-slash", !isPassword);
            icon.classList.toggle("bi-eye", isPassword);
            btn.setAttribute("aria-pressed", String(isPassword));
            const label = isPassword ? "Şifreyi gizle" : "Şifreyi göster";
            btn.setAttribute("aria-label", label);
        });
    });
}
