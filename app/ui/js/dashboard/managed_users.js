import { apiRequest } from "../api.js?v=20261225-10";
import { setButtonLoading, showSettingsToast } from "./feedback.js?v=20261225-10";

export function initializeManagedUsers({ getData, postData, showError }) {
    const userForm = document.getElementById("managedUserForm");
    if (!userForm) return;
    const userList = document.getElementById("managedUsersList");
    const userActionsTemplate = document.getElementById("managedUserActionsTemplate");
    const userActionsModal = document.getElementById("managedUserActionsModal");
    const userActionsPanelTemplate = document.getElementById("managedUserActionsPanelTemplate");

    function openUserActions(user, features, trigger, syncRow) {
        const panel = userActionsPanelTemplate.content.firstElementChild.cloneNode(true);
        const admin = panel.querySelector("#managedUserAdmin");
        const list = panel.querySelector("[data-permission-list]");
        const inputs = features.map((feature) => {
            const label = document.createElement("label");
            label.className = "form-check field-choice";
            const copy = document.createElement("span");
            copy.className = "settings-entry-copy";
            const title = document.createElement("strong");
            title.id = `managed-feature-${feature.key}-label`;
            title.textContent = feature.label;
            const description = document.createElement("small");
            description.id = `managed-feature-${feature.key}-description`;
            description.textContent = feature.description;
            copy.append(title, description);
            const input = document.createElement("input");
            input.className = "form-check-input";
            input.type = "checkbox";
            input.value = feature.key;
            input.setAttribute("aria-labelledby", title.id);
            input.setAttribute("aria-describedby", description.id);
            label.append(input, copy);
            list.append(label);
            return input;
        });
        const saveUser = panel.querySelector("[data-save-user]");
        const syncChoices = () => {
            admin.checked = user.role === "admin";
            inputs.forEach((input) => {
                input.checked = !user.disabled_features.includes(input.value);
            });
        };
        const changedChoices = () => {
            const changes = {};
            const role = admin.checked ? "admin" : "user";
            if (role !== user.role) changes.role = role;
            const wasEnabled = (input) => !user.disabled_features.includes(input.value);
            if (inputs.some((input) => input.checked !== wasEnabled(input))) {
                changes.disabled_features = inputs
                    .filter((input) => !input.checked)
                    .map((input) => input.value);
            }
            return changes;
        };
        const updateSave = () => {
            saveUser.disabled = !Object.keys(changedChoices()).length;
        };
        const waitForSave = (event) => event.preventDefault();
        panel.addEventListener("change", updateSave);
        saveUser.addEventListener("click", async () => {
            if (saveUser.disabled) return;
            const changes = changedChoices();
            panel.disabled = true;
            userActionsModal.addEventListener("hide.bs.modal", waitForSave);
            setButtonLoading(saveUser, true, "Kaydediliyor...");
            try {
                Object.assign(user, await postData(`/settings/users/${user.id}/permissions`, changes));
                syncChoices();
                syncRow();
                showSettingsToast("Kullanıcı ayarları kaydedildi.");
            } catch (error) {
                showError(error);
            } finally {
                userActionsModal.removeEventListener("hide.bs.modal", waitForSave);
                panel.disabled = false;
                setButtonLoading(saveUser, false);
                updateSave();
                (saveUser.disabled ? admin : saveUser).focus();
            }
        });
        syncChoices();
        document.getElementById("managedUserActionsName").textContent = user.username;
        document.getElementById("managedUserActionsBody").replaceChildren(panel);
        bootstrap.Modal.getOrCreateInstance(userActionsModal, { focus: false }).show(trigger);
    }

    const addUser = document.getElementById("addManagedUser");
    const overview = document.getElementById("managedOverview");
    const search = document.getElementById("managedSearch");
    const rowTemplate = document.getElementById("managedRowTemplate");
    const rows = new Map();

    function toggleUserForm(open) {
        addUser.setAttribute("aria-expanded", String(open));
        addUser.querySelector("i").className = open ? "bi bi-x-lg" : "bi bi-person-plus";
        addUser.lastChild.textContent = open ? " Vazgeç" : " Kullanıcı ekle";
        userForm.hidden = !open;
        overview.hidden = open;
        if (open) userForm.elements.username.focus();
        else userForm.reset();
    }

    function filterUsers() {
        const query = search.value.trim().toLowerCase();
        let total = 0;
        let active = 0;
        for (const [user, row] of rows) {
            row.hidden = !user.username.toLowerCase().includes(query);
            if (row.hidden) continue;
            total++;
            if (user.active) active++;
        }
        document.getElementById("managedUsersEmpty").hidden = total > 0;
        document.getElementById("managedUsersCount").textContent =
            `${total} kullanıcı · ${active} aktif · ${total - active} pasif`;
    }

    search.addEventListener("input", filterUsers);
    addUser.addEventListener("click", () => toggleUserForm(userForm.hidden));
    document.querySelectorAll('[data-settings-tab]:not([data-settings-tab="users"])')
        .forEach((tab) => tab.addEventListener("click", () => toggleUserForm(false)));
    document.getElementById("settingsModal").addEventListener("hidden.bs.modal", () => {
        loadVersion++;
        toggleUserForm(false);
    });

    let loadVersion = 0;
    async function loadUsers() {
        const version = ++loadVersion;
        try {
            const data = await getData("/settings/users");
            if (version === loadVersion) renderUsers(data);
        } catch (error) {
            if (version === loadVersion) showError(error);
        }
    }

    function renderUsers({ items, features }) {
        userList.querySelectorAll('[data-bs-toggle="dropdown"]').forEach((button) =>
            bootstrap.Dropdown.getInstance(button)?.dispose(),
        );
        rows.clear();
        userList.replaceChildren();
        for (const user of items) {
            userList.append(createUserRow(user, features));
        }
        filterUsers();
    }

    function createUserRow(user, features) {
        const row = rowTemplate.content.firstElementChild.cloneNode(true);
        rows.set(user, row);
        const label = row.querySelector("strong");
        label.textContent = user.username;
        if (user.username === userList.dataset.currentUser) {
            const self = document.createElement("span");
            self.className = "managed-self";
            self.textContent = "Siz";
            label.append(self);
        }
        const status = row.querySelector(".managed-user-status");
        const menu = user.protected
            ? null
            : userActionsTemplate.content.firstElementChild.cloneNode(true);
        const statusAction = menu?.querySelector("[data-user-status]");
        const syncRow = () => {
            const admin = user.role === "admin";
            row.querySelector(".settings-option-icon i").className = admin ? "bi bi-person-gear" : "bi bi-person";
            row.querySelector(".managed-role").textContent = admin ? "Yönetici" : "Kullanıcı";
            status.className = `managed-user-status ${user.active ? "is-active" : "is-inactive"}`;
            status.textContent = user.deletion_pending ? "Silme bekliyor" : user.active ? "Aktif" : "Pasif";
            if (statusAction) {
                statusAction.textContent = user.active ? "Pasife al" : "Aktif et";
                statusAction.classList.toggle("text-danger", user.active);
            }
        };
        syncRow();
        const refresh = () => {
            if (!row.isConnected) return loadUsers();
            loadVersion++;
            syncRow();
            filterUsers();
        };
        if (menu) {
            bindActions(menu, user, features, refresh);
            row.querySelector(".managed-lock").replaceWith(menu);
        }
        return row;
    }

    function bindActions(menu, user, features, refresh) {
        const statusAction = menu.querySelector("[data-user-status]");
        const trigger = menu.querySelector('[data-bs-toggle="dropdown"]');
        const operations = menu.querySelector("[data-user-operations]");
        const remove = menu.querySelector("[data-user-delete]");
        trigger.setAttribute("aria-label", `${user.username} için kullanıcı işlemleri`);
        remove.addEventListener("click", () => {
            bootstrap.Dropdown.getOrCreateInstance(trigger).hide();
            requestApproval(user, trigger);
        });
        if (user.deletion_pending) {
            statusAction.closest("li").hidden = true;
            operations.closest("li").hidden = true;
            menu.querySelector(".dropdown-divider").closest("li").hidden = true;
            remove.textContent = "Silmeyi tekrar dene";
            return;
        }
        operations.addEventListener("click", () => {
            bootstrap.Dropdown.getOrCreateInstance(trigger).hide();
            openUserActions(user, features, trigger, refresh);
        });
        statusAction.addEventListener("click", async () => {
            bootstrap.Dropdown.getOrCreateInstance(trigger).hide();
            trigger.disabled = true;
            try {
                Object.assign(
                    user,
                    await postData(`/settings/users/${user.id}/status`, { active: !user.active }),
                );
                refresh();
                showSettingsToast(
                    user.active ? "Kullanıcı aktif edildi." : "Kullanıcı pasife alındı.",
                );
            } catch (error) {
                showError(error);
            } finally {
                trigger.disabled = false;
                if (trigger.isConnected) (trigger.closest("[hidden]") ? search : trigger).focus();
            }
        });
    }

    document.querySelector('[data-settings-tab="users"]')?.addEventListener("click", () => {
        loadUsers();
    });
    const approval = document.getElementById("userApproval");
    const modal = bootstrap.Modal.getOrCreateInstance(approval);
    const confirm = document.getElementById("confirmUserAction");
    const cancel = approval.querySelector("[data-bs-dismiss]");
    let pendingDelete = null;
    let returnFocus;

    function requestApproval(user, trigger) {
        pendingDelete = user;
        returnFocus = trigger;
        document.getElementById("userApprovalTitle").textContent = user
            ? "Kullanıcı kalıcı olarak silinsin mi?"
            : "Kullanıcı oluşturmak istiyor musunuz?";
        document.getElementById("userApprovalHelp").textContent = user
            ? `“${user.username}” hesabı, entegrasyon ayarları, tüm PDF dosyaları, banka logoları ve ekstre veritabanı kalıcı olarak silinecek. Tüm oturumları kapatılacak. Bu işlem geri alınamaz.`
            : `“${userForm.elements.username.value}” adıyla standart bir kullanıcı oluşturulacak.`;
        confirm.className = user ? "btn btn-modal-danger" : "btn btn-modal-submit";
        confirm.textContent = user ? "Kalıcı olarak sil" : "Kullanıcı oluştur";
        modal.show(trigger);
    }

    userForm.addEventListener("submit", (event) => {
        if (event.defaultPrevented) return;
        event.preventDefault();
        requestApproval(null, event.submitter);
    });
    approval.addEventListener("shown.bs.modal", () => cancel.focus());
    approval.addEventListener("hide.bs.modal", (event) => {
        if (confirm.disabled) event.preventDefault();
    });
    approval.addEventListener("hidden.bs.modal", () => {
        returnFocus?.focus({ preventScroll: true });
        pendingDelete = null;
    });
    confirm.addEventListener("click", async () => {
        if (confirm.disabled || !approval.classList.contains("show")) return;
        cancel.disabled = true;
        setButtonLoading(confirm, true, pendingDelete ? "Siliniyor..." : "Oluşturuluyor...");
        try {
            if (pendingDelete) {
                await apiRequest(`/settings/users/${pendingDelete.id}`, { method: "DELETE" });
                returnFocus = search;
                showSettingsToast("Kullanıcı silindi.");
            } else {
                await postData("/settings/users", Object.fromEntries(new FormData(userForm)));
                toggleUserForm(false);
                search.value = "";
                returnFocus = addUser;
                showSettingsToast("Kullanıcı oluşturuldu.");
            }
            await loadUsers();
        } catch (error) {
            showError(error);
            if (pendingDelete) {
                returnFocus = search;
                await loadUsers();
            }
        } finally {
            cancel.disabled = false;
            setButtonLoading(confirm, false);
            modal.hide();
        }
    });
}
