import { configureNestedModal } from "./modals.js?v=20261225-16";
import { element, renderPages, panelTip, disposeTips } from "./panel_controls.js?v=20261225-10";
import { initializePasswordForm } from "./password.js?v=20261225-16";
import { initializeSecurity } from "./security.js?v=20261225-10";
import { initializeStatistics } from "./statistics.js?v=20261225-10";
import { initializeBanks, bankImage } from "./banks.js?v=20261225-10";
import { apiRequest } from "../api.js?v=20261225-10";
import {
    setButtonLoading,
    setListMessage,
    showAppFeedback,
    showSettingsToast,
} from "./feedback.js?v=20261225-10";
import { APP_FLASH_STORAGE_KEY } from "./navigation.js?v=20261225-10";

const SETTINGS_PAGE_SIZE = 10;
const sortCachedSettingsItems = (items, sortBy, direction) => {
    // Her iki liste de sunucudan azalan ID sırasıyla geliyor.
    if (sortBy === "id") return direction === "desc" ? items : items.toReversed();
    return items.toSorted((left, right) => {
        let result = 0;
        if (sortBy === "status")
            result = Number(left.status !== "active") - Number(right.status !== "active");
        else if (sortBy === "closed_at") {
            if (Boolean(left.closed_at_sort) !== Boolean(right.closed_at_sort))
                return left.closed_at_sort ? -1 : 1;
            result = (left.closed_at_sort || "").localeCompare(right.closed_at_sort || "");
        } else if (sortBy === "created_at")
            result = (left.created_at_sort || "").localeCompare(right.created_at_sort || "");
        else if (sortBy === "owner")
            result = left.owner.localeCompare(right.owner, "tr", { sensitivity: "base" });
        else if (sortBy === "bank")
            result = String(left.bank_name || "").localeCompare(String(right.bank_name || ""), "tr", {
                sensitivity: "base",
                numeric: true,
            });
        else
            result = String(left.card_last_4 || "").localeCompare(String(right.card_last_4 || ""), "tr", {
                numeric: true,
            });
        if (result === 0) result = (Number(left.id) || 0) - (Number(right.id) || 0);
        return direction === "asc" ? result : -result;
    });
};
const cachedPageData = (items, page) => {
    const total = items.length,
        pages = Math.max(1, Math.ceil(total / SETTINGS_PAGE_SIZE)),
        safePage = Math.min(Math.max(1, page), pages);
    return {
        page: safePage,
        pages,
        total,
        items: items.slice((safePage - 1) * SETTINGS_PAGE_SIZE, safePage * SETTINGS_PAGE_SIZE),
    };
};

function bankNameCell(image, name, showTip = false) {
    const cell = element("div", "settings-bank-cell");
    const bank = element("span", "settings-bank-name", name);
    if (showTip) panelTip(bank, name);
    cell.append(bankImage(image), bank);
    return cell;
}

export function initializeSettings({ closeTelegramChat, setupTooltips, loadDiskUsage }) {
    const settingsModal = document.getElementById("settingsModal");
    const settingsModalInstance = settingsModal
        ? bootstrap.Modal.getOrCreateInstance(settingsModal, { focus: false })
        : null;
    const openCardBankSettingsBtn = document.getElementById("openCardBankSettingsBtn");
    const cardBankSettingsModalElement = document.getElementById("cardBankSettingsModal");
    const cardBankSettingsModal = cardBankSettingsModalElement
        ? bootstrap.Modal.getOrCreateInstance(cardBankSettingsModalElement, { focus: false })
        : null;
    const statementSettingsToggle = document.getElementById("statementSettingsToggle");
    const statementSettingsModalElement = document.getElementById("statementSettingsModal");
    const statementSettingsModal = statementSettingsModalElement
        ? bootstrap.Modal.getOrCreateInstance(statementSettingsModalElement, { focus: false })
        : null;
    const statementSettingsList = document.getElementById("statementSettingsList");
    const deleteStatementsBtn = document.getElementById("deleteStatementsBtn");
    const statementDeleteModalElement = document.getElementById("statementDeleteModal");
    const statementDeleteModal = statementDeleteModalElement
        ? bootstrap.Modal.getOrCreateInstance(statementDeleteModalElement)
        : null;
    const statementDeleteSummary = document.getElementById("statementDeleteSummary");
    const confirmStatementDeleteBtn = document.getElementById("confirmStatementDeleteBtn");
    const loadStatistics = initializeStatistics();
    const loadSecurity = initializeSecurity(setupTooltips);
    const cardBankNameList = document.getElementById("cardBankNameList");
    const cardBankPagination = document.getElementById("cardBankPagination");
    const deleteCardBankNamesBtn = document.getElementById("deleteCardBankNamesBtn");
    const settingsDeleteModalElement = document.getElementById("settingsDeleteModal");
    const settingsDeleteModal = settingsDeleteModalElement
        ? bootstrap.Modal.getOrCreateInstance(settingsDeleteModalElement)
        : null;
    const confirmSettingsDeleteBtn = document.getElementById("confirmSettingsDeleteBtn");
    const settingsDeleteSummary = document.getElementById("settingsDeleteSummary");
    const saveAccountSettingsBtn = document.getElementById("saveAccountSettingsBtn");
    const telegramChatEnabledSetting = document.getElementById("telegramChatEnabledSetting");
    const telegramNotificationsEnabledSetting = document.getElementById(
        "telegramNotificationsEnabledSetting",
    );
    const parameterSettingsLoading = document.getElementById("parameterSettingsLoading");
    const parameterSettingsContent = document.getElementById("parameterSettingsContent");
    const parameterSettingsError = document.getElementById("parameterSettingsError");
    const editableParameterList = document.getElementById("editableParameterList");
    const saveParameterSettingsBtn = document.getElementById("saveParameterSettingsBtn");
    const parameterSettingsConfirmModalElement = document.getElementById("parameterSettingsConfirmModal");
    const parameterSettingsConfirmModal = parameterSettingsConfirmModalElement
        ? bootstrap.Modal.getOrCreateInstance(parameterSettingsConfirmModalElement, { focus: false })
        : null;
    const parameterSettingsConfirmSummary = document.getElementById("parameterSettingsConfirmSummary");
    const confirmParameterSettingsBtn = document.getElementById("confirmParameterSettingsBtn");
    const failedNotificationsToggle = document.getElementById("failedNotificationsToggle");
    const failedNotificationsModalElement = document.getElementById("failedNotificationsModal");
    const failedNotificationsModal = failedNotificationsModalElement
        ? bootstrap.Modal.getOrCreateInstance(failedNotificationsModalElement, { focus: false })
        : null;
    const failedNotificationsList = document.getElementById("failedNotificationsList");
    const failedNotificationsPagination = document.getElementById("failedNotificationsPagination");
    const failedSelectedCount = document.getElementById("failedSelectedCount");
    const retryFailedNotificationsBtn = document.getElementById("retryFailedNotificationsBtn");
    const deleteFailedNotificationsBtn = document.getElementById("deleteFailedNotificationsBtn");
    const failedNotificationDeleteModalElement = document.getElementById("failedNotificationDeleteModal");
    const failedNotificationDeleteModal = failedNotificationDeleteModalElement
        ? bootstrap.Modal.getOrCreateInstance(failedNotificationDeleteModalElement)
        : null;
    const confirmFailedNotificationDeleteBtn = document.getElementById("confirmFailedNotificationDeleteBtn");
    const settingsTabs = Array.from(document.querySelectorAll("[data-settings-tab]"));
    const settingsPanels = Array.from(document.querySelectorAll("[data-settings-panel]"));
    const statementPagination = document.getElementById("statementPagination");
    const selectedCardMappings = new Set();
    let cardMappingItems = [];
    let defaultOwner = "";
    let ownerSaving = false;
    let currentSettingsSort = "id";
    let currentSettingsDirection = "desc";
    let currentCardPage = 1;
    let cardMappingsLoaded = false;
    let currentStatementSort = "id";
    let currentStatementDirection = "desc";
    let currentStatementPage = 1;
    let statementSettingsLoaded = false;
    let statementItems = [];
    const selectedStatements = new Set();
    let savedTelegramChatEnabled = Boolean(telegramChatEnabledSetting?.checked);
    let savedTelegramNotificationsEnabled = Boolean(telegramNotificationsEnabledSetting?.checked);
    const reminders = document.getElementById("reminderDays");
    const days = () =>
        Array.from(reminders.querySelectorAll("input:checked"), (input) => Number(input.value));
    let savedDays = days();
    const updateTelegramSaveButton = () => {
        reminders.disabled = !telegramNotificationsEnabledSetting.checked;
        saveAccountSettingsBtn.disabled =
            telegramChatEnabledSetting.checked === savedTelegramChatEnabled &&
            telegramNotificationsEnabledSetting.checked === savedTelegramNotificationsEnabled &&
            String(days()) === String(savedDays);
    };
    let parameterSettingsLoaded = false;
    let savedParameterValues = {};
    let parameterLabels = {};
    let pendingParameterBody = null;
    const selectedFailedNotifications = new Set();
    let failedNotificationKeys = [];
    let currentFailedPage = 1;
    let failedSelectAllCheckbox = null;
    let failedNotificationsLoaded = false;
    const updateCardDeleteButton = () => {
        if (deleteCardBankNamesBtn) deleteCardBankNamesBtn.disabled = selectedCardMappings.size === 0;
    };
    const updateStatementButtons = () => {
        if (deleteStatementsBtn) deleteStatementsBtn.disabled = selectedStatements.size === 0;
    };
    const createSettingsPagination = (data, onPage) => {
        const page = Number(data.page) || 1,
            pages = Number(data.pages) || 1,
            total = Number(data.total) || 0;
        const footer = document.createElement("div");
        footer.className = "settings-pagination";
        const info = document.createElement("span");
        info.className = "settings-pagination-info";
        info.textContent = `${total.toLocaleString("tr-TR")} kayıt · ${page}/${pages}`;
        const controls = document.createElement("nav");
        controls.setAttribute("aria-label", "Kayıt sayfaları");
        footer.append(info, controls);
        const draw = () => renderPages(controls, page, pages, onPage);
        draw();
        new ResizeObserver(draw).observe(controls);
        return footer;
    };
    try {
        const flash = JSON.parse(sessionStorage.getItem(APP_FLASH_STORAGE_KEY) || "null");
        sessionStorage.removeItem(APP_FLASH_STORAGE_KEY);
        if (flash?.message) showSettingsToast(flash.message, flash.type || "success");
    } catch {
        sessionStorage.removeItem(APP_FLASH_STORAGE_KEY);
    }
    function rowSelection(row, id, selected, updateButtons, label) {
        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.value = String(id);
        checkbox.className = "form-check-input";
        checkbox.setAttribute("aria-label", label);
        checkbox.checked = selected.has(id);
        row.classList.toggle("selected", checkbox.checked);
        checkbox.addEventListener("change", () => {
            checkbox.checked ? selected.add(id) : selected.delete(id);
            row.classList.toggle("selected", checkbox.checked);
            updateButtons();
        });
        row.addEventListener("click", (event) => {
            if (!event.target.closest("button,input")) checkbox.click();
        });
        const recordId = document.createElement("span");
        recordId.className = "settings-record-id";
        recordId.textContent = "#" + id;
        return [checkbox, recordId];
    }
    function ownerCell(item) {
        const form = document.getElementById("cardOwnerCell").content.firstElementChild.cloneNode(true);
        const name = form.querySelector(".owner-name");
        const edit = form.querySelector(".owner-edit");
        const input = form.querySelector("input");
        const save = form.querySelector(".save");
        const cancel = form.querySelector(".cancel");
        const label = item.bank_name + " •••• " + item.card_last_4 + " kart sahibi";
        form.addEventListener("click", (event) => event.stopPropagation());
        name.textContent = item.owner || "—";
        if (!item.editable) {
            panelTip(form, "Kart sahibini düzenlemek için doğrulanmış ekstre gerekir.");
            edit.hidden = true;
            return form;
        }
        edit.setAttribute("aria-label", label + " bilgisini düzenle");
        input.setAttribute("aria-label", label);
        input.placeholder = defaultOwner;
        function toggle(open) {
            for (const button of [edit, save, cancel]) bootstrap.Tooltip.getInstance(button)?.hide();
            edit.hidden = name.hidden = open;
            input.hidden = save.hidden = cancel.hidden = !open;
            cardBankPagination.inert = open;
            cardBankSettingsModalElement.querySelector(".settings-mapping-columns").inert = open;
            for (const row of cardBankNameList.querySelectorAll(".settings-mapping-row")) {
                row.inert = open && !row.contains(form);
                const checkbox = row.querySelector(".form-check-input");
                if (checkbox) checkbox.disabled = open || row.classList.contains("protected");
            }
            if (open) {
                deleteCardBankNamesBtn.disabled = true;
                input.value = item.owner;
                input.focus({ preventScroll: true });
                input.select();
            } else {
                updateCardDeleteButton();
                edit.focus({ preventScroll: true });
            }
        }
        edit.addEventListener("click", () => toggle(true));
        cancel.addEventListener("click", () => toggle(false));
        form.addEventListener("keydown", (event) => {
            if (event.key !== "Escape" || input.hidden) return;
            event.stopPropagation();
            if (!ownerSaving) toggle(false);
        });
        form.addEventListener("submit", async (event) => {
            event.preventDefault();
            if (ownerSaving || input.hidden) return;
            const owner = input.value.trim();
            if ((owner || defaultOwner) === item.owner) {
                toggle(false);
                return;
            }
            ownerSaving = input.disabled = cancel.disabled = save.disabled = true;
            try {
                const result = await apiRequest(
                    "/settings/card-bank-names/owner",
                    {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ key: item.key, owner, previous: item.owner }),
                    },
                    "Kart sahibi kaydedilemedi.",
                );
                name.textContent = item.owner = result.owner;
                for (const badge of document.querySelectorAll("[data-card-owner-for]")) {
                    if (badge.dataset.cardOwnerFor !== item.key) continue;
                    badge.textContent = item.owner;
                    badge.hidden = false;
                }
                document.dispatchEvent(new Event("card-owner:updated"));
                toggle(false);
                if (currentSettingsSort === "owner") {
                    const sorted = sortCachedSettingsItems(
                        cardMappingItems,
                        currentSettingsSort,
                        currentSettingsDirection,
                    );
                    const index = sorted.indexOf(item);
                    currentCardPage = Math.floor(index / SETTINGS_PAGE_SIZE) + 1;
                    renderCardBankNames();
                    cardBankNameList.querySelectorAll(".owner-edit")[index % SETTINGS_PAGE_SIZE]?.focus();
                }
                showSettingsToast("Kart sahibi güncellendi.", "success");
            } catch (error) {
                showSettingsToast(error.message, "danger");
            } finally {
                ownerSaving = input.disabled = cancel.disabled = save.disabled = false;
                if (!input.hidden) input.focus();
            }
        });
        return form;
    }
    function renderCardBankNames() {
        if (!cardBankNameList) return;
        disposeTips(cardBankNameList);
        cardBankNameList.replaceChildren();
        if (cardBankPagination) cardBankPagination.replaceChildren();
        const sorted = sortCachedSettingsItems(
            cardMappingItems,
            currentSettingsSort,
            currentSettingsDirection,
        );
        const data = cachedPageData(sorted, currentCardPage);
        currentCardPage = data.page;
        if (!data.total) {
            setListMessage(cardBankNameList, "Henüz kayıtlı kart bulunmuyor.");
            return;
        }
        const table = document.createElement("div");
        table.className = "settings-mapping-table";
        data.items.forEach((item) => {
            const row = document.createElement("div");
            row.className = "settings-mapping-row";
            const [checkbox, recordId] =
                item.id === null
                    ? [document.createElement("span"), document.createElement("span")]
                    : rowSelection(
                          row,
                          item.id,
                          selectedCardMappings,
                          updateCardDeleteButton,
                          `${item.bank_name} •••• ${item.card_last_4} eşlemesini seç`,
                      );
            if (item.id === null) {
                row.classList.add("unmapped");
                recordId.className = "settings-record-id";
                recordId.textContent = "—";
                panelTip(recordId, "Banka eşlemesi yok. Kart doğrulanmış ekstrelerden listeleniyor.");
            }
            const bankCell = bankNameCell(item.bank_icon, item.bank_name);
            const card = element("span", "settings-card-number", `•••• ${item.card_last_4}`);
            const status = document.createElement("span");
            status.className = "badge card-tracking-status";
            status.dataset.status = item.status;
            status.textContent = item.status === "active" ? "Açık" : "Kapalı";
            const closedDate = document.createElement("span");
            closedDate.className = "card-tracking-date";
            if (item.closed_date) {
                const label = document.createElement("span");
                label.className = "visually-hidden";
                label.textContent = "Kapanış zamanı: ";
                closedDate.append(label, item.closed_date);
            }
            const tracking = document.createElement("div");
            tracking.className = "card-tracking-details";
            tracking.append(status, closedDate);
            if (item.id !== null && item.delete_blocked) {
                row.classList.add("protected");
                checkbox.disabled = true;
                const lock = document.createElement("span");
                lock.className = "mapping-lock";
                lock.tabIndex = 0;
                lock.setAttribute("role", "img");
                lock.setAttribute("aria-label", item.delete_blocked);
                panelTip(lock, item.delete_blocked);
                lock.append(checkbox);
                row.append(lock);
            } else row.append(checkbox);
            row.append(recordId, bankCell, card, ownerCell(item), tracking);
            table.appendChild(row);
        });
        cardBankNameList.appendChild(table);
        cardBankPagination?.appendChild(
            createSettingsPagination(data, (page) => {
                currentCardPage = page;
                renderCardBankNames();
            }),
        );
        setupTooltips(table);
    }
    async function loadCardBankNames() {
        disposeTips(cardBankNameList);
        setListMessage(cardBankNameList, "Kartlar yükleniyor…", true);
        if (cardBankPagination) cardBankPagination.replaceChildren();
        selectedCardMappings.clear();
        updateCardDeleteButton();
        try {
            const data = await apiRequest(
                "/settings/card-bank-names?sort_by=id&direction=desc&all_records=true",
                { method: "GET" },
                "Ayarlar yüklenemedi.",
            );
            defaultOwner = data.default_owner;
            cardMappingItems = data.items || [];
            currentCardPage = 1;
            renderCardBankNames();
            return true;
        } catch (error) {
            setListMessage(cardBankNameList, error.message || "Ayarlar yüklenemedi.", false, "error");
            return false;
        }
    }
    function renderStatementSettings() {
        if (!statementSettingsList) return;
        disposeTips(statementSettingsList);
        statementSettingsList.replaceChildren();
        if (statementPagination) statementPagination.replaceChildren();
        const sorted = sortCachedSettingsItems(
            statementItems,
            currentStatementSort,
            currentStatementDirection,
        );
        const data = cachedPageData(sorted, currentStatementPage);
        currentStatementPage = data.page;
        if (!data.total) {
            setListMessage(statementSettingsList, "Kayıtlı ekstre bulunmuyor.");
            return;
        }
        data.items.forEach((item) => {
            const row = document.createElement("div");
            row.className = "settings-statement-row";
            const [checkbox, recordId] = rowSelection(
                row,
                item.id,
                selectedStatements,
                updateStatementButtons,
                `#${item.id} numaralı ekstreyi seç`,
            );
            const bankCell = bankNameCell(item.bank_icon, item.bank_name || "-", true);
            const number = item.card_last_4;
            const card = element(
                "span",
                "settings-card-number",
                number && number !== "-" ? `•••• ${number}` : "-",
            );
            const created = element("span", "settings-created-date", item.created_at || "—");
            row.append(checkbox, recordId, bankCell, card, created);
            statementSettingsList.appendChild(row);
        });
        setupTooltips(statementSettingsList);
        statementPagination?.appendChild(
            createSettingsPagination(data, (page) => {
                currentStatementPage = page;
                renderStatementSettings();
            }),
        );
    }
    async function loadStatementSettings() {
        if (!statementSettingsList) return false;
        disposeTips(statementSettingsList);
        setListMessage(statementSettingsList, "Ekstre kayıtları yükleniyor...", true);
        if (statementPagination) statementPagination.replaceChildren();
        selectedStatements.clear();
        updateStatementButtons();
        try {
            const data = await apiRequest(
                "/settings/statements?sort_by=id&direction=desc&all_records=true",
                { method: "GET" },
                "Ekstre kayıtları alınamadı.",
            );
            statementItems = data.items || [];
            currentStatementPage = 1;
            renderStatementSettings();
            return true;
        } catch (error) {
            setListMessage(
                statementSettingsList,
                error.message || "Ekstre kayıtları alınamadı.",
                false,
                "error",
            );
            return false;
        }
    }
    const parameterFieldNames = {
        MAIL_SCAN_TIME: "mail_scan_time",
        DUE_REMINDER_TIME: "due_reminder_time",
        DELAYED_MAIL_NOTIFICATION_TIME: "delayed_mail_notification_time",
    };
    const closeParameterTimePickers = (except) =>
        document.querySelectorAll(".parameter-time-panel").forEach((panel) => {
            if (panel !== except) {
                panel.hidden = true;
                panel.parentElement
                    ?.querySelector(".parameter-time-control")
                    ?.setAttribute("aria-expanded", "false");
            }
        });
    document.addEventListener("pointerdown", (event) => {
        if (!event.target.closest(".parameter-time-control-wrap")) closeParameterTimePickers();
    });
    const updateParameterSaveButton = () => {
        if (!saveParameterSettingsBtn) return;
        saveParameterSettingsBtn.disabled = !Array.from(
            editableParameterList?.querySelectorAll("[data-parameter-key]") || [],
        ).some((input) => input.value !== savedParameterValues[input.dataset.parameterKey]);
    };
    const appendDefaultNote = (container, value) => {
        if (value == null || value === "") return;
        const note = document.createElement("em");
        note.textContent = `Varsayılan: ${value}`;
        container.append(note);
    };
    let features = JSON.parse(document.body.dataset.features || "{}");
    const renderParameterSettings = (data) => {
        editableParameterList.replaceChildren();
        savedParameterValues = {};
        parameterLabels = {};
        const editable = (data.editable || []).filter(
            (item) => !features.clocks || features.clocks.includes(item.key),
        );
        saveParameterSettingsBtn.parentElement.classList.toggle("d-none", !editable.length);
        if (!editable.length) {
            const note = document.createElement("p");
            note.className = "settings-gmail-notice mb-3";
            note.textContent =
                "Otomatik tarama veya Telegram bildirimleri etkin olduğunda ilgili saatleri burada düzenleyebilirsiniz.";
            editableParameterList.append(note);
        }
        editable.forEach((item) => {
            savedParameterValues[item.key] = item.value;
            parameterLabels[item.key] = item.label;
            const row = document.createElement("div");
            row.className = "parameter-row editable";
            const copy = document.createElement("span");
            copy.className = "parameter-copy";
            const title = document.createElement("strong");
            title.textContent = item.label;
            const description = document.createElement("small");
            description.textContent = item.description;
            copy.append(title, description);
            const controlWrap = document.createElement("div");
            controlWrap.className = "parameter-time-control-wrap";
            const input = document.createElement("button");
            input.type = "button";
            input.className = "parameter-time-control";
            input.value = item.value;
            input.dataset.parameterKey = item.key;
            input.setAttribute("aria-label", `${item.label}: ${item.value}`);
            input.setAttribute("aria-expanded", "false");
            const timeText = document.createElement("span");
            timeText.textContent = item.value;
            const clockIcon = document.createElement("i");
            clockIcon.className = "bi bi-clock";
            clockIcon.setAttribute("aria-hidden", "true");
            input.append(timeText, clockIcon);
            const panel = document.createElement("div");
            panel.className = "parameter-time-panel";
            panel.hidden = true;
            let selectedHour = item.value.split(":")[0];
            const makeColumn = (limit, type) => {
                const column = document.createElement("div");
                column.className = "parameter-time-column";
                column.setAttribute("aria-label", type === "hour" ? "Saat" : "Dakika");
                for (let number = 0; number <= limit; number++) {
                    const value = String(number).padStart(2, "0");
                    const option = document.createElement("button");
                    option.type = "button";
                    option.textContent = value;
                    option.className = "parameter-time-option";
                    if ((type === "hour" ? selectedHour : item.value.split(":")[1]) === value)
                        option.classList.add("selected");
                    option.addEventListener("click", () => {
                        column
                            .querySelectorAll(".selected")
                            .forEach((item) => item.classList.remove("selected"));
                        option.classList.add("selected");
                        if (type === "hour") {
                            selectedHour = value;
                            return;
                        }
                        input.value = `${selectedHour}:${value}`;
                        timeText.textContent = input.value;
                        input.setAttribute("aria-label", `${item.label}: ${input.value}`);
                        panel.hidden = true;
                        input.setAttribute("aria-expanded", "false");
                        updateParameterSaveButton();
                    });
                    column.appendChild(option);
                }
                return column;
            };
            panel.append(makeColumn(23, "hour"), makeColumn(59, "minute"));
            input.addEventListener("click", () => {
                const opening = panel.hidden;
                closeParameterTimePickers(panel);
                panel.hidden = !opening;
                input.setAttribute("aria-expanded", String(opening));
            });
            controlWrap.append(input);
            appendDefaultNote(controlWrap, item.default);
            controlWrap.append(panel);
            row.append(copy, controlWrap);
            editableParameterList.appendChild(row);
        });
        (data.readonly || []).forEach((item) => {
            const row = document.createElement("div");
            row.className = "parameter-row readonly";
            const copy = document.createElement("span");
            copy.className = "parameter-copy";
            const title = document.createElement("strong");
            title.textContent = item.label;
            copy.append(title);
            const value = document.createElement("span");
            value.className = "parameter-value";
            value.textContent = item.value;
            row.append(copy, value);
            editableParameterList.appendChild(row);
        });
        updateParameterSaveButton();
    };
    const loadParameterSettings = async () => {
        if (parameterSettingsLoaded) return;
        parameterSettingsLoading.hidden = false;
        parameterSettingsContent.hidden = true;
        parameterSettingsError.hidden = true;
        try {
            const data = await apiRequest(
                "/settings/parameters",
                { method: "GET" },
                "Çalışma tercihleri yüklenemedi.",
            );
            renderParameterSettings(data);
            parameterSettingsLoaded = true;
            parameterSettingsLoading.hidden = true;
            parameterSettingsContent.hidden = false;
        } catch (error) {
            parameterSettingsLoading.hidden = true;
            parameterSettingsError.querySelector("span").textContent =
                error.message || "Çalışma tercihleri yüklenemedi.";
            parameterSettingsError.hidden = false;
        }
    };
    const activateSettingsTab = async (tabName) => {
        settingsTabs.forEach((item) => {
            const active = item.dataset.settingsTab === tabName;
            item.classList.toggle("active", active);
            item.setAttribute("aria-selected", String(active));
        });
        settingsPanels.forEach((panel) => {
            panel.hidden = panel.dataset.settingsPanel !== tabName;
        });
        if (tabName === "parameters") await loadParameterSettings();
        if (tabName === "storage") await loadDiskUsage();
        if (tabName === "statistics") await loadStatistics();
        if (tabName === "security") await loadSecurity();
    };
    settingsTabs.forEach((button) =>
        button.addEventListener("click", () => activateSettingsTab(button.dataset.settingsTab)),
    );
    const updateSortButtons = (selector, dataKey, activeSort, direction) => {
        document.querySelectorAll(selector).forEach((item) => {
            const active = item.dataset[dataKey] === activeSort;
            item.classList.toggle("active", active);
            item.setAttribute("aria-selected", String(active));
            item.setAttribute(
                "aria-sort",
                active ? (direction === "asc" ? "ascending" : "descending") : "none",
            );
            const icon = item.querySelector(".sort-icon");
            if (icon)
                icon.className = `bi ${active ? (direction === "asc" ? "bi-arrow-up" : "bi-arrow-down") : "bi-arrow-down-up"} sort-icon`;
            const tip = active
                ? `${direction === "asc" ? "Artan" : "Azalan"} sıralama · yönü değiştirmek için tekrar tıklayın`
                : "Bu sütuna göre sırala";
            item.dataset.bsTitle = tip;
            bootstrap.Tooltip.getOrCreateInstance(item, {
                trigger: "hover focus",
                container: "body",
                customClass: "app-tooltip",
                title: () => item.dataset.bsTitle,
                animation: false,
            }).hide();
        });
    };
    updateSortButtons("[data-settings-sort]", "settingsSort", currentSettingsSort, currentSettingsDirection);
    updateSortButtons(
        "[data-statement-sort]",
        "statementSort",
        currentStatementSort,
        currentStatementDirection,
    );
    document.querySelectorAll("[data-settings-sort]").forEach((button) =>
        button.addEventListener("click", async () => {
            const nextSort = button.dataset.settingsSort;
            if (nextSort === currentSettingsSort)
                currentSettingsDirection = currentSettingsDirection === "asc" ? "desc" : "asc";
            else {
                currentSettingsSort = nextSort;
                currentSettingsDirection = nextSort === "id" ? "desc" : "asc";
            }
            currentCardPage = 1;
            updateSortButtons(
                "[data-settings-sort]",
                "settingsSort",
                currentSettingsSort,
                currentSettingsDirection,
            );
            renderCardBankNames();
        }),
    );
    const geminiSetup = document.getElementById("geminiSetup");
    const applyFeatures = (state) => {
        if (!state?.default_tab) return;
        document.body.dataset.features = JSON.stringify(state);
        features = state;
        parameterSettingsLoaded = false;
        const show = (selector, visible) =>
            document
                .querySelectorAll(selector)
                .forEach((element) => element.classList.toggle("d-none", !visible));
        const reveal = (selector, visible) =>
            document.querySelectorAll(selector).forEach((element) => (element.hidden = !visible));
        reveal("#geminiSetup", !state.gemini_ready);
        reveal("#firstStatement", state.gemini_ready);
        reveal("#connectMail,#menuConnectMail", !state.mail_ready);
        reveal("#scanForm,#firstScan", state.can_scan);
        reveal('[data-bs-target="#uploadModal"]', state.can_upload);
        reveal('[data-scan-history="no"]', state.mail_ready);
        show("#telegramSetup", !state.telegram_ready);
        updateTelegramSaveButton();
        reveal("#telegramPreferences", state.telegram_ready);
        show('[data-settings-panel="telegram"] .settings-section-actions', state.telegram_ready);
        show("#failedNotificationsToggle", state.show_failed);
        reveal("#telegramChatToggle", state.chat_visible);
        reveal("#telegramChatForm", state.can_send);
        reveal("#telegramSendingDisabled", !state.can_send);
        if (!state.chat_visible && !document.getElementById("telegramChatPanel").hidden) closeTelegramChat();
        if (retryFailedNotificationsBtn)
            retryFailedNotificationsBtn.disabled = !state.can_send || !selectedFailedNotifications.size;
    };
    document.addEventListener("integrations:updated", (event) => applyFeatures(event.detail.features));
    const openIntegrations = () => settingsModal.querySelector('[data-settings-tab="integrations"]').click();
    document.getElementById("connectTelegram").addEventListener("click", () => {
        openIntegrations();
        document.getElementById("telegramEnabled").focus();
    });
    settingsModal?.addEventListener("shown.bs.modal", (event) => {
        if (["connectMail", "menuConnectMail"].includes(event.relatedTarget?.id))
            document.getElementById("mailEnabled")?.focus();
    });
    applyFeatures(features);
    settingsModal?.addEventListener("show.bs.modal", (event) => {
        if (telegramChatEnabledSetting) telegramChatEnabledSetting.checked = savedTelegramChatEnabled;
        if (telegramNotificationsEnabledSetting)
            telegramNotificationsEnabledSetting.checked = savedTelegramNotificationsEnabled;
        reminders
            .querySelectorAll("input")
            .forEach((input) => (input.checked = savedDays.includes(Number(input.value))));
        updateTelegramSaveButton();
        if (
            geminiSetup?.contains(event.relatedTarget) ||
            ["connectMail", "menuConnectMail"].includes(event.relatedTarget?.id)
        ) {
            settingsModal.querySelector('[data-settings-tab="integrations"]').click();
            return;
        }
        const tab =
            document.body.dataset.passwordError === "true"
                ? "security"
                : features.default_tab || "integrations";
        if (tab === "integrations") openIntegrations();
        else activateSettingsTab(tab);
    });
    [
        failedNotificationsModalElement,
        cardBankSettingsModalElement,
        statementSettingsModalElement,
        document.getElementById("managedUserActionsModal"),
        document.getElementById("bankManager"),
    ].forEach((element) => configureNestedModal(element, 1070, 1060));
    initializeBanks();
    [
        document.getElementById("passwordApproval"),
        document.getElementById("userApproval"),
        document.getElementById("revokeModal"),
        settingsDeleteModalElement,
        statementDeleteModalElement,
        failedNotificationDeleteModalElement,
        parameterSettingsConfirmModalElement,
        document.getElementById("bankConfirm"),
        document.getElementById("bankDeleteModal"),
    ].forEach((element) => configureNestedModal(element, 1090, 1080));
    settingsModal?.addEventListener("hidden.bs.modal", () => {
        selectedCardMappings.clear();
        currentCardPage = 1;
        cardMappingsLoaded = false;
        updateCardDeleteButton();
        selectedStatements.clear();
        currentStatementPage = 1;
        statementSettingsLoaded = false;
        updateStatementButtons();
        currentFailedPage = 1;
        failedNotificationsLoaded = false;
        selectedFailedNotifications.clear();
        updateFailedNotificationActions();
        parameterSettingsLoaded = false;
    });
    saveParameterSettingsBtn?.addEventListener("click", async () => {
        const inputs = Array.from(editableParameterList.querySelectorAll("[data-parameter-key]"));
        if (inputs.some((input) => !/^\d{2}:\d{2}$/.test(input.value))) return;
        const changes = inputs.filter(
            (input) => input.value !== savedParameterValues[input.dataset.parameterKey],
        );
        if (!changes.length) return;
        pendingParameterBody = {};
        parameterSettingsConfirmSummary.replaceChildren();
        changes.forEach((input) => {
            const key = input.dataset.parameterKey;
            pendingParameterBody[parameterFieldNames[key]] = input.value;
            const row = document.createElement("div");
            row.className = "settings-save-summary-item";
            const label = document.createElement("strong");
            label.textContent = parameterLabels[key] || key;
            const values = document.createElement("span");
            values.textContent = `${savedParameterValues[key]} → ${input.value}`;
            row.append(label, values);
            parameterSettingsConfirmSummary.appendChild(row);
        });
        parameterSettingsConfirmModal?.show();
    });
    confirmParameterSettingsBtn?.addEventListener("click", async () => {
        if (!pendingParameterBody) return;
        setButtonLoading(confirmParameterSettingsBtn, true, "Kaydediliyor...");
        try {
            const data = await apiRequest(
                "/settings/parameters",
                {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(pendingParameterBody),
                },
                "Çalışma tercihleri kaydedilemedi.",
            );
            renderParameterSettings(data);
            parameterSettingsConfirmModal?.hide();
            showSettingsToast(data.message || "Çalışma tercihleri kaydedildi.", "success");
            pendingParameterBody = null;
        } catch (error) {
            parameterSettingsConfirmModal?.hide();
            showSettingsToast(error.message || "Çalışma tercihleri kaydedilemedi.", "danger");
        } finally {
            setButtonLoading(confirmParameterSettingsBtn, false);
            updateParameterSaveButton();
        }
    });
    openCardBankSettingsBtn?.addEventListener("click", async () => {
        cardBankSettingsModal?.show();
        if (!cardMappingsLoaded) {
            cardMappingsLoaded = await loadCardBankNames();
        }
    });
    statementSettingsToggle?.addEventListener("click", async () => {
        statementSettingsModal?.show();
        if (!statementSettingsLoaded) statementSettingsLoaded = await loadStatementSettings();
    });
    document.querySelectorAll("[data-statement-sort]").forEach((button) =>
        button.addEventListener("click", async () => {
            const nextSort = button.dataset.statementSort;
            if (nextSort === currentStatementSort)
                currentStatementDirection = currentStatementDirection === "asc" ? "desc" : "asc";
            else {
                currentStatementSort = nextSort;
                currentStatementDirection = nextSort === "id" ? "desc" : "asc";
            }
            currentStatementPage = 1;
            updateSortButtons(
                "[data-statement-sort]",
                "statementSort",
                currentStatementSort,
                currentStatementDirection,
            );
            renderStatementSettings();
        }),
    );
    const updateFailedNotificationActions = () => {
        const disabled = selectedFailedNotifications.size === 0;
        if (retryFailedNotificationsBtn)
            retryFailedNotificationsBtn.disabled = disabled || !features.can_send;
        if (deleteFailedNotificationsBtn) deleteFailedNotificationsBtn.disabled = disabled;
        if (failedSelectedCount)
            failedSelectedCount.textContent = `${selectedFailedNotifications.size} seçili`;
        if (failedSelectAllCheckbox) {
            failedSelectAllCheckbox.checked =
                failedNotificationKeys.length > 0 &&
                selectedFailedNotifications.size === failedNotificationKeys.length;
            failedSelectAllCheckbox.indeterminate =
                selectedFailedNotifications.size > 0 &&
                selectedFailedNotifications.size < failedNotificationKeys.length;
        }
    };
    const loadFailedNotifications = async () => {
        if (!failedNotificationsList) return;
        setListMessage(failedNotificationsList, "Başarısız bildirimler yükleniyor...", true);
        if (failedNotificationsPagination) failedNotificationsPagination.replaceChildren();
        selectedFailedNotifications.clear();
        failedNotificationKeys = [];
        failedSelectAllCheckbox = null;
        updateFailedNotificationActions();
        try {
            const data = await apiRequest(
                `/settings/telegram/failed-notifications?page=${currentFailedPage}`,
                { method: "GET" },
                "Başarısız bildirimler alınamadı.",
            );
            currentFailedPage = Number(data.page) || 1;
            failedNotificationsList.replaceChildren();
            const items = data.items || [];
            if (!items.length) {
                setListMessage(failedNotificationsList, "Kalıcı olarak başarısız bildirim bulunmuyor.");
                failedNotificationsLoaded = true;
                return;
            }
            failedNotificationKeys = items.map((item) => item.key);
            const header = document.createElement("div");
            header.className = "settings-outbox-header";
            failedSelectAllCheckbox = document.createElement("input");
            failedSelectAllCheckbox.type = "checkbox";
            failedSelectAllCheckbox.className = "form-check-input";
            failedSelectAllCheckbox.setAttribute("aria-label", "Tüm başarısız bildirimleri seç");
            header.appendChild(failedSelectAllCheckbox);
            ["Bildirim", "Planlanan", "Başarısız Oldu", "Deneme", "Hata"].forEach((text) => {
                const cell = document.createElement("span");
                cell.textContent = text;
                header.appendChild(cell);
            });
            failedNotificationsList.appendChild(header);
            failedSelectAllCheckbox.addEventListener("change", () => {
                const checked = failedSelectAllCheckbox.checked;
                selectedFailedNotifications.clear();
                failedNotificationsList.querySelectorAll(".settings-outbox-row").forEach((row) => {
                    const checkbox = row.querySelector('input[type="checkbox"]');
                    checkbox.checked = checked;
                    row.classList.toggle("selected", checked);
                    if (checked) selectedFailedNotifications.add(checkbox.value);
                });
                updateFailedNotificationActions();
            });
            items.forEach((item) => {
                const label = document.createElement("div");
                label.className = "settings-outbox-row";
                const checkbox = document.createElement("input");
                checkbox.type = "checkbox";
                checkbox.className = "form-check-input";
                checkbox.value = item.key;
                const title = document.createElement("strong");
                title.className = "settings-outbox-title";
                title.textContent = (item.message || "Telegram bildirimi").split("\n")[0];
                title.title = item.message || "Telegram bildirimi";
                const planned = document.createElement("span");
                planned.className = "settings-outbox-time";
                planned.textContent = item.intended_at_display || "-";
                const failed = document.createElement("span");
                failed.className = "settings-outbox-time failed";
                failed.textContent = item.failed_at_display || "-";
                const attempts = document.createElement("span");
                attempts.className = "settings-outbox-attempts";
                attempts.textContent = `${item.attempts}`;
                const error = document.createElement("button");
                error.type = "button";
                error.className = "settings-outbox-error";
                error.setAttribute("aria-expanded", "false");
                error.setAttribute("title", "Hata detayını aç");
                const errorText = document.createElement("span");
                errorText.textContent =
                    item.status === "uncertain" ? "Teslimi belirsiz" : item.last_error || "Bilinmeyen hata";
                const errorIcon = document.createElement("i");
                errorIcon.className = "bi bi-chevron-down";
                error.append(errorText, errorIcon);
                const detail = document.createElement("div");
                detail.className = "settings-outbox-detail";
                detail.textContent = item.last_error || "Bilinmeyen hata";
                detail.hidden = true;
                if (item.status === "uncertain") {
                    const preview = document.createElement("p");
                    preview.textContent = item.message;
                    const confirm = document.createElement("button");
                    confirm.type = "button";
                    confirm.className = "btn btn-modal-submit";
                    confirm.textContent = "Teslim edildi olarak işaretle";
                    confirm.addEventListener("click", async () => {
                        confirm.disabled = true;
                        try {
                            const data = await apiRequest("/settings/telegram/failed-notifications/confirm", {
                                method: "POST",
                                headers: { "Content-Type": "application/json" },
                                body: JSON.stringify({ keys: [item.key] }),
                            });
                            showSettingsToast(data.message, "success");
                            await loadFailedNotifications();
                        } catch (error) {
                            showSettingsToast(error.message, "error");
                            confirm.disabled = false;
                        }
                    });
                    detail.append(preview, confirm);
                }
                error.addEventListener("click", (event) => {
                    event.stopPropagation();
                    const open = detail.hidden;
                    detail.hidden = !open;
                    label.classList.toggle("detail-open", open);
                    error.setAttribute("aria-expanded", String(open));
                    error.title = open ? "Hata detayını kapat" : "Hata detayını aç";
                    errorIcon.className = `bi bi-chevron-${open ? "up" : "down"}`;
                });
                label.addEventListener("click", (event) => {
                    if (event.target.closest("button,input")) return;
                    checkbox.checked = !checkbox.checked;
                    checkbox.dispatchEvent(new Event("change"));
                });
                label.append(checkbox, title, planned, failed, attempts, error, detail);
                failedNotificationsList.appendChild(label);
                checkbox.addEventListener("change", () => {
                    checkbox.checked
                        ? selectedFailedNotifications.add(item.key)
                        : selectedFailedNotifications.delete(item.key);
                    label.classList.toggle("selected", checkbox.checked);
                    updateFailedNotificationActions();
                });
            });
            failedNotificationsPagination?.appendChild(
                createSettingsPagination(data, async (page) => {
                    currentFailedPage = page;
                    failedNotificationsLoaded = await loadFailedNotifications();
                }),
            );
            failedNotificationsLoaded = true;
        } catch (error) {
            setListMessage(
                failedNotificationsList,
                error.message || "Başarısız bildirimler alınamadı.",
                false,
                "error",
            );
        }
    };
    failedNotificationsToggle?.addEventListener("click", async () => {
        failedNotificationsModal?.show();
        if (!failedNotificationsLoaded) await loadFailedNotifications();
    });
    cardBankSettingsModalElement?.addEventListener("hide.bs.modal", (event) => {
        if (ownerSaving) event.preventDefault();
    });
    cardBankSettingsModalElement?.addEventListener("hidden.bs.modal", () => {
        cardBankPagination.inert = false;
        cardBankSettingsModalElement.querySelector(".settings-mapping-columns").inert = false;
        selectedCardMappings.clear();
        cardMappingItems = [];
        currentCardPage = 1;
        currentSettingsSort = "id";
        currentSettingsDirection = "desc";
        cardMappingsLoaded = false;
        updateCardDeleteButton();
        updateSortButtons(
            "[data-settings-sort]",
            "settingsSort",
            currentSettingsSort,
            currentSettingsDirection,
        );
        if (cardBankNameList) setListMessage(cardBankNameList, "Kartlar yükleniyor…");
        if (cardBankPagination) cardBankPagination.replaceChildren();
    });
    statementSettingsModalElement?.addEventListener("hidden.bs.modal", () => {
        selectedStatements.clear();
        statementItems = [];
        currentStatementPage = 1;
        currentStatementSort = "id";
        currentStatementDirection = "desc";
        statementSettingsLoaded = false;
        updateStatementButtons();
        updateSortButtons(
            "[data-statement-sort]",
            "statementSort",
            currentStatementSort,
            currentStatementDirection,
        );
        if (statementSettingsList) setListMessage(statementSettingsList, "Ekstre kayıtları yükleniyor...");
        if (statementPagination) statementPagination.replaceChildren();
    });
    failedNotificationsModalElement?.addEventListener("hidden.bs.modal", () => {
        currentFailedPage = 1;
        failedNotificationsLoaded = false;
        selectedFailedNotifications.clear();
        failedNotificationKeys = [];
        failedSelectAllCheckbox = null;
        updateFailedNotificationActions();
        if (failedNotificationsList) setListMessage(failedNotificationsList, "Bildirimler yükleniyor...");
        if (failedNotificationsPagination) failedNotificationsPagination.replaceChildren();
    });
    retryFailedNotificationsBtn?.addEventListener("click", async () => {
        setButtonLoading(retryFailedNotificationsBtn, true, "Kuyruğa alınıyor...");
        try {
            const data = await apiRequest(
                "/settings/telegram/failed-notifications/retry",
                {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ keys: Array.from(selectedFailedNotifications) }),
                },
                "Bildirimler yeniden kuyruğa alınamadı.",
            );
            showSettingsToast(data.message || "Bildirimler yeniden kuyruğa alındı.", "success");
            failedNotificationsLoaded = false;
            await loadFailedNotifications();
        } catch (error) {
            showSettingsToast(error.message || "Bildirimler yeniden kuyruğa alınamadı.", "danger");
        } finally {
            setButtonLoading(retryFailedNotificationsBtn, false);
            updateFailedNotificationActions();
        }
    });
    deleteFailedNotificationsBtn?.addEventListener("click", () => failedNotificationDeleteModal?.show());
    confirmFailedNotificationDeleteBtn?.addEventListener("click", async () => {
        setButtonLoading(confirmFailedNotificationDeleteBtn, true, "Siliniyor...");
        try {
            const data = await apiRequest(
                "/settings/telegram/failed-notifications/delete",
                {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ keys: Array.from(selectedFailedNotifications) }),
                },
                "Bildirimler silinemedi.",
            );
            failedNotificationDeleteModal?.hide();
            showSettingsToast(data.message || "Başarısız bildirimler silindi.", "success");
            failedNotificationsLoaded = false;
            await loadFailedNotifications();
        } catch (error) {
            showSettingsToast(error.message || "Bildirimler silinemedi.", "danger");
        } finally {
            setButtonLoading(confirmFailedNotificationDeleteBtn, false);
            updateFailedNotificationActions();
        }
    });
    if (
        document.body.dataset.passwordError === "true" &&
        !document.documentElement.hasAttribute("data-private")
    )
        settingsModalInstance?.show();
    saveAccountSettingsBtn?.addEventListener("click", async () => {
        saveAccountSettingsBtn.disabled = true;
        try {
            const preferences = {
                telegram_chat_enabled: telegramChatEnabledSetting.checked,
                telegram_notifications_enabled: telegramNotificationsEnabledSetting.checked,
                telegram_reminder_days: days(),
            };
            const data = await apiRequest(
                "/settings/account",
                {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(preferences),
                },
                "Hesap ayarları kaydedilemedi.",
            );
            const enabled = Boolean(data.telegram_chat_enabled);
            savedTelegramChatEnabled = enabled;
            savedTelegramNotificationsEnabled = data.telegram_notifications_enabled;
            savedDays = data.telegram_reminder_days;
            applyFeatures(data.features);
            showSettingsToast("Telegram ayarları kaydedildi.");
        } catch (error) {
            showAppFeedback(error.message || "Hesap ayarları kaydedilemedi.", "Ayarlar kaydedilemedi");
        } finally {
            updateTelegramSaveButton();
        }
    });
    telegramChatEnabledSetting?.addEventListener("change", updateTelegramSaveButton);
    reminders.addEventListener("change", updateTelegramSaveButton);
    telegramNotificationsEnabledSetting?.addEventListener("change", updateTelegramSaveButton);
    deleteCardBankNamesBtn?.addEventListener("click", () => {
        if (selectedCardMappings.size) {
            settingsDeleteSummary.replaceChildren();
            cardMappingItems
                .filter((item) => selectedCardMappings.has(item.id))
                .forEach((item) => {
                    const row = document.createElement("div");
                    row.className = "settings-save-summary-item";
                    const card = document.createElement("strong");
                    card.textContent = `•••• ${item.card_last_4}`;
                    const bank = document.createElement("span");
                    bank.textContent = item.bank_name;
                    row.append(card, bank);
                    settingsDeleteSummary.appendChild(row);
                });
            settingsDeleteModal?.show();
        }
    });
    confirmSettingsDeleteBtn?.addEventListener("click", async () => {
        if (!selectedCardMappings.size) return;
        setButtonLoading(confirmSettingsDeleteBtn, true, "Siliniyor...");
        try {
            const cards = Array.from(selectedCardMappings);
            const data = await apiRequest(
                "/settings/card-bank-names/delete",
                {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ cards }),
                },
                "Kayıtlar silinemedi.",
            );
            settingsDeleteModal?.hide();
            cardMappingsLoaded = await loadCardBankNames();
            showSettingsToast(`${data.deleted || cards.length} kart-banka eşlemesi silindi.`, "success");
        } catch (error) {
            showSettingsToast(error.message || "Kayıtlar silinemedi.", "danger");
            updateCardDeleteButton();
        } finally {
            setButtonLoading(confirmSettingsDeleteBtn, false);
        }
    });
    deleteStatementsBtn?.addEventListener("click", () => {
        if (!selectedStatements.size) return;
        statementDeleteSummary.replaceChildren();
        statementItems
            .filter((item) => selectedStatements.has(item.id))
            .forEach((item) => {
                const row = document.createElement("div");
                row.className = "settings-save-summary-item";
                const id = document.createElement("strong");
                id.textContent = `#${item.id}`;
                const info = document.createElement("span");
                info.textContent = `${item.bank_name || "-"} · ${item.card_last_4 && item.card_last_4 !== "-" ? `•••• ${item.card_last_4}` : "Kart bilgisi yok"}`;
                row.append(id, info);
                statementDeleteSummary.appendChild(row);
            });
        statementDeleteModal?.show();
    });
    confirmStatementDeleteBtn?.addEventListener("click", async () => {
        if (!selectedStatements.size) return;
        setButtonLoading(confirmStatementDeleteBtn, true, "Siliniyor...");
        try {
            const ids = Array.from(selectedStatements);
            const data = await apiRequest(
                "/settings/statements/delete",
                {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ ids }),
                },
                "Ekstreler silinemedi.",
            );
            statementDeleteModal?.hide();
            statementSettingsLoaded = await loadStatementSettings();
            showSettingsToast(data.message || `${ids.length} ekstre silindi.`, "success");
        } catch (error) {
            statementDeleteModal?.hide();
            statementSettingsLoaded = await loadStatementSettings();
            showSettingsToast(error.message || "Ekstreler silinemedi.", "danger");
            updateStatementButtons();
        } finally {
            setButtonLoading(confirmStatementDeleteBtn, false);
        }
    });
    initializePasswordForm();
}
