import { initializeManagedUsers } from "./managed_users.js?v=20261225-16";
import { apiRequest } from "../api.js?v=20261225-10";
import { setButtonLoading, showSettingsToast } from "./feedback.js?v=20261225-10";

export function initializeAccountSettings() {
    const integrationForm = document.getElementById("personalIntegrationsForm");
    const getData = (url) => apiRequest(url, { method: "GET" });
    const postData = (url, data) =>
        apiRequest(url, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(data),
        });
    const showError = (error) => showSettingsToast(error.message, "danger");

    initializeManagedUsers({ getData, postData, showError });

    const save = document.getElementById("saveIntegrations");
    const mailSwitch = document.getElementById("mailEnabled");
    const mailEditor = document.getElementById("mailEditor");
    const mailPassword = document.getElementById("integration-email_password");
    const gmailAddress = document.getElementById("integration-email_user");
    const gmailError = document.getElementById("gmailAddressError");
    const telegramSwitch = document.getElementById("telegramEnabled");
    const telegramEditor = document.getElementById("telegramEditor");
    const chatId = document.getElementById("integration-telegram_chat_id");
    const botKey = document.getElementById("integration-telegram_bot_token");
    const mailFolder = document.getElementById("integration-mail_folder");
    const configuredSecrets = new Set();
    const revealedSecrets = new Map();
    const clearedSecrets = new Set();
    let saved = null;
    let saving = false;
    let revealVersion = 0;

    function validateGmailAddress(complete = false) {
        if (!gmailAddress) return;
        let value = gmailAddress.value.trim();
        if (complete && value && !value.includes("@")) {
            const caret = gmailAddress.selectionStart;
            value += "@gmail.com";
            gmailAddress.value = value;
            if (caret !== null) gmailAddress.setSelectionRange(caret, caret);
        }
        const error =
            value && !/^[a-z0-9][a-z0-9._+-]*@gmail\.com$/i.test(value)
                ? "Mail taraması için @gmail.com ile biten bir adres girin."
                : "";
        gmailAddress.setCustomValidity(error);
        gmailAddress.setAttribute("aria-invalid", String(Boolean(error)));
        gmailError.textContent = error;
        gmailError.hidden = !error;
    }

    function setSecretVisibility(button, field, visible) {
        field.type = visible ? "text" : "password";
        button.setAttribute("aria-pressed", String(visible));
        button.title = visible ? "Gizle" : "Göster";
        const label = field.labels[0]?.textContent || "Değer";
        button.setAttribute("aria-label", `${label} ${button.title.toLocaleLowerCase("tr-TR")}`);
        button.querySelector("i").className = visible ? "bi bi-eye" : "bi bi-eye-slash";
    }

    const secretButtons = [...(integrationForm?.querySelectorAll("[data-integration-secret]") || [])];

    function hideSecrets() {
        revealVersion += 1;
        for (const button of secretButtons) {
            const name = button.dataset.integrationSecret;
            const field = integrationForm.elements.namedItem(name);
            if (revealedSecrets.get(name) === field.value) field.value = "";
            setSecretVisibility(button, field, false);
        }
        revealedSecrets.clear();
    }

    function readSettings() {
        const values = Object.fromEntries(new FormData(integrationForm));
        const secrets = Object.fromEntries(
            secretButtons
                .map((button) => button.dataset.integrationSecret)
                .filter(
                    (name) =>
                        clearedSecrets.has(name) ||
                        (values[name] && values[name] !== revealedSecrets.get(name)),
                )
                .map((name) => [name, values[name]]),
        );
        for (const button of secretButtons) delete values[button.dataset.integrationSecret];
        if (mailSwitch) {
            values.mail_enabled = mailSwitch.checked;
            if (!mailSwitch.checked) {
                values.email_user = saved?.email_user ?? gmailAddress.value;
                values.mail_folder = saved?.mail_folder ?? mailFolder.value;
                delete secrets.email_password;
            }
        }
        values.telegram_enabled = telegramSwitch.checked;
        if (!values.telegram_enabled) {
            values.telegram_chat_id = saved?.telegram_chat_id ?? chatId.value;
            delete secrets.telegram_bot_token;
        }
        return { values, secrets };
    }

    function needsSecret(field) {
        return !configuredSecrets.has(field.name) || clearedSecrets.has(field.name);
    }

    function updateIntegrationActions() {
        if (!saved) {
            save.disabled = true;
            return;
        }
        const enabled = telegramSwitch.checked;
        telegramEditor.hidden = !enabled;
        chatId.required = enabled;
        botKey.required = enabled && needsSecret(botKey);
        const telegramIncomplete =
            enabled && (!chatId.value.trim() || ((botKey.required || botKey.value) && !botKey.value.trim()));
        if (mailEditor) {
            mailEditor.hidden = mailEditor.disabled = !mailSwitch.checked;
            gmailAddress.required = mailSwitch.checked;
            mailPassword.required = mailSwitch.checked && needsSecret(mailPassword);
            mailPassword.setCustomValidity(
                mailPassword.value && !mailPassword.value.trim() ? "Uygulama parolasını girin." : "",
            );
            mailFolder.setCustomValidity(mailFolder.value.trim() ? "" : "Mail klasörünü boş bırakmayın.");
        }
        const { values, secrets } = readSettings();
        const dirty =
            Object.keys(values).some((key) => values[key] !== saved[key]) || Object.keys(secrets).length > 0;
        save.disabled = saving || telegramIncomplete || !integrationForm.checkValidity() || !dirty;
    }

    function renderIntegrations(data) {
        hideSecrets();
        configuredSecrets.clear();
        clearedSecrets.clear();
        if (data.values.app_name) {
            document.title = data.values.app_name;
            const header = document.querySelector(".brand-title");
            if (header) header.textContent = data.values.app_name;
        }
        for (const [name, value] of Object.entries(data.values)) {
            const field = integrationForm.elements.namedItem(name);
            if (field) field.value = value;
        }
        for (const [name, configured] of Object.entries(data.configured)) {
            const field = integrationForm.elements.namedItem(name);
            if (!field) continue;
            if (configured) configuredSecrets.add(name);
            field.value = "";
            field.placeholder = configured ? "Kayıtlı" : "Tanımlı değil";
        }
        if (mailSwitch) {
            mailSwitch.checked = data.values.mail_enabled;
            mailEditor.disabled = !mailSwitch.checked;
        }
        telegramSwitch.checked = data.values.telegram_enabled ?? data.telegram_configured;
        saved = null;
        saved = readSettings().values;
        validateGmailAddress();
        updateIntegrationActions();
    }

    document.querySelector('[data-settings-tab="integrations"]')?.addEventListener("click", () => {
        if (saving) return;
        saved = null;
        save.disabled = true;
        getData("/settings/integrations").then(renderIntegrations).catch(showError);
    });
    gmailAddress?.addEventListener("input", () => validateGmailAddress(true));
    for (const toggle of [mailSwitch, telegramSwitch]) {
        toggle?.addEventListener("change", () => {
            if (!toggle.checked) hideSecrets();
        });
    }
    integrationForm?.addEventListener("input", updateIntegrationActions);
    integrationForm?.addEventListener("change", updateIntegrationActions);
    for (const button of secretButtons) {
        const name = button.dataset.integrationSecret;
        const field = integrationForm.elements.namedItem(name);
        field.addEventListener("input", () => {
            if (!field.value && revealedSecrets.has(name)) clearedSecrets.add(name);
            if (field.value) clearedSecrets.delete(name);
        });
        button.addEventListener("click", async () => {
            if (field.type === "text") {
                if (revealedSecrets.get(name) === field.value) field.value = "";
                revealedSecrets.delete(name);
                setSecretVisibility(button, field, false);
                updateIntegrationActions();
                return;
            }
            if (!field.value && configuredSecrets.has(name) && !clearedSecrets.has(name)) {
                const version = revealVersion;
                button.disabled = true;
                try {
                    const { value } = await postData(`/settings/integrations/secret/${name}`, {});
                    if (version !== revealVersion || field.value) return;
                    revealedSecrets.set(name, value);
                    field.value = value;
                } catch (error) {
                    showError(error);
                    return;
                } finally {
                    button.disabled = false;
                }
            }
            setSecretVisibility(button, field, true);
        });
    }
    document.getElementById("settingsModal")?.addEventListener("hidden.bs.modal", () => {
        hideSecrets();
        if (save) updateIntegrationActions();
    });
    document
        .querySelectorAll('[data-settings-tab]:not([data-settings-tab="integrations"])')
        .forEach((tab) => {
            tab.addEventListener("click", hideSecrets);
        });
    integrationForm?.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (save.disabled || !integrationForm.reportValidity()) return;
        const { values, secrets } = readSettings();
        const changes = Object.fromEntries(
            Object.entries(values).filter(
                ([key, value]) => JSON.stringify(value) !== JSON.stringify(saved[key]),
            ),
        );
        saving = true;
        setButtonLoading(save, true, "Kaydediliyor...");
        try {
            const data = await postData("/settings/integrations", { ...changes, ...secrets });
            renderIntegrations(data);
            document.dispatchEvent(new CustomEvent("integrations:updated", { detail: data }));
            showSettingsToast("Entegrasyon ayarları kaydedildi.");
        } catch (error) {
            showError(error);
        } finally {
            saving = false;
            setButtonLoading(save, false);
            updateIntegrationActions();
        }
    });
}
