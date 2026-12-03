/**
 * G-10 Self Help Group Management System — Modern UI & HTMX Helper Bundle
 * - Flash-free Light / Dark theme toggle (`Alt+T`, dispatches `g10:themechange` for Chart.js)
 * - Persistent collapsible desktop sidebar rail (`localStorage`)
 * - HTMX automatic CSRF header injection, loading bar, & HX-Trigger toast listener
 * - Live currency (Ksh) & Kenyan phone number input formatting hints
 * - Accessible Bootstrap 5 confirmation dialog modal (`data-g10-confirm`)
 * - Password visibility toggles & PWA service worker registration
 */

(function () {
    const THEME_KEY = "g10-theme";
    const SIDEBAR_KEY = "g10-sidebar-collapsed";

    function getCurrentTheme() {
        return document.documentElement.getAttribute("data-bs-theme") === "dark" ? "dark" : "light";
    }

    function syncThemeButtons(theme) {
        const isDark = theme === "dark";
        document.querySelectorAll("[data-g10-theme-toggle]").forEach(function (btn) {
            btn.setAttribute("aria-pressed", String(isDark));
            btn.setAttribute("title", isDark ? "Switch to Light Theme (Alt+T)" : "Switch to Dark Theme (Alt+T)");
            const icon = btn.querySelector("[data-g10-theme-icon]");
            if (icon) {
                icon.classList.toggle("bi-sun-fill", isDark);
                icon.classList.toggle("bi-moon-stars-fill", !isDark);
            }
        });
    }

    function applyTheme(theme, persist) {
        const normalized = theme === "dark" ? "dark" : "light";
        document.documentElement.setAttribute("data-bs-theme", normalized);
        if (persist) {
            try { localStorage.setItem(THEME_KEY, normalized); } catch (e) {}
        }
        syncThemeButtons(normalized);
        window.dispatchEvent(new CustomEvent("g10:themechange", { detail: { theme: normalized } }));
    }

    function toggleTheme() {
        applyTheme(getCurrentTheme() === "dark" ? "light" : "dark", true);
    }

    // Toast notification helper
    window.g10Toast = function (message, level) {
        const container = document.getElementById("g10ToastContainer");
        if (!container || !message) return;
        const map = {
            success: { bg: "text-bg-success", icon: "bi-check-circle-fill" },
            danger: { bg: "text-bg-danger", icon: "bi-exclamation-octagon-fill" },
            error: { bg: "text-bg-danger", icon: "bi-exclamation-octagon-fill" },
            warning: { bg: "text-bg-warning", icon: "bi-exclamation-triangle-fill" },
            info: { bg: "text-bg-primary", icon: "bi-info-circle-fill" },
        };
        const style = map[(level || "info").toLowerCase()] || map.info;
        const el = document.createElement("div");
        el.className = "toast align-items-center border-0 shadow-sm " + style.bg;
        el.setAttribute("role", "status");
        el.setAttribute("aria-live", "polite");
        el.setAttribute("aria-atomic", "true");
        el.innerHTML =
            '<div class="d-flex">' +
            '<div class="toast-body d-flex align-items-center gap-2 small fw-medium">' +
            '<i class="bi ' + style.icon + '"></i><span></span></div>' +
            '<button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast" aria-label="Close"></button>' +
            "</div>";
        el.querySelector("span").textContent = message;
        container.appendChild(el);
        if (window.bootstrap && window.bootstrap.Toast) {
            const t = new window.bootstrap.Toast(el, { delay: 4500 });
            t.show();
            el.addEventListener("hidden.bs.toast", function () { el.remove(); });
        }
    };

    // Currency & Kenyan phone input helper masks (non-destructive: keeps raw value valid for Django)
    function attachInputMasks(root) {
        const scope = root || document;

        // Money inputs: live Ksh formatted preview underneath
        scope.querySelectorAll('input[type="number"][step="0.01"], input.g10-money-input').forEach(function (inp) {
            if (inp.dataset.g10MaskBound) return;
            inp.dataset.g10MaskBound = "1";
            const hint = document.createElement("small");
            hint.className = "g10-mask-hint g10-money";
            const update = function () {
                const n = parseFloat(inp.value);
                if (!isNaN(n) && inp.value.trim() !== "") {
                    hint.textContent = "Ksh " + n.toLocaleString("en-KE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
                } else {
                    hint.textContent = "";
                }
            };
            inp.insertAdjacentElement("afterend", hint);
            inp.addEventListener("input", update);
            update();
        });

        // Kenyan phone inputs: live normalized preview & validation feedback
        scope.querySelectorAll('input[name*="phone"], input[type="tel"]').forEach(function (inp) {
            if (inp.dataset.g10PhoneBound) return;
            inp.dataset.g10PhoneBound = "1";
            const hint = document.createElement("small");
            hint.className = "g10-mask-hint";
            const update = function () {
                const raw = inp.value.replace(/[\s\-()]/g, "");
                if (!raw) {
                    hint.textContent = "";
                    inp.classList.remove("is-valid", "is-invalid");
                    return;
                }
                const valid = /^(?:\+254|254|0)[17]\d{8}$/.test(raw);
                if (valid) {
                    const normalized = raw.startsWith("+") ? raw : (raw.startsWith("254") ? "+" + raw : "+254" + raw.slice(1));
                    hint.textContent = "Normalized: " + normalized;
                    hint.className = "g10-mask-hint text-success";
                    inp.classList.add("is-valid");
                    inp.classList.remove("is-invalid");
                } else {
                    hint.textContent = "Expected Kenyan mobile: 07XXXXXXXX, 01XXXXXXXX, or +2547XXXXXXXX";
                    hint.className = "g10-mask-hint text-danger";
                    inp.classList.remove("is-valid");
                }
            };
            inp.insertAdjacentElement("afterend", hint);
            inp.addEventListener("input", update);
        });
    }

    // Accessible confirmation modal for destructive POST actions
    function setupConfirmDialogs() {
        const modalEl = document.getElementById("g10ConfirmModal");
        if (!modalEl || !window.bootstrap) return;
        const msgEl = document.getElementById("g10ConfirmMessage");
        const okBtn = document.getElementById("g10ConfirmOkBtn");
        const modal = new window.bootstrap.Modal(modalEl);
        let pendingForm = null;

        document.addEventListener("submit", function (evt) {
            const form = evt.target;
            if (!form || !form.dataset || !form.dataset.g10Confirm || form.dataset.g10Confirmed === "1") {
                return;
            }
            evt.preventDefault();
            pendingForm = form;
            if (msgEl) msgEl.textContent = form.dataset.g10Confirm;
            modal.show();
        });

        if (okBtn) {
            okBtn.addEventListener("click", function () {
                if (pendingForm) {
                    pendingForm.dataset.g10Confirmed = "1";
                    modal.hide();
                    pendingForm.submit();
                    pendingForm = null;
                }
            });
        }
    }

    document.addEventListener("DOMContentLoaded", function () {
        syncThemeButtons(getCurrentTheme());

        // Restore collapsible desktop sidebar state
        try {
            if (localStorage.getItem(SIDEBAR_KEY) === "1") {
                document.body.classList.add("g10-sidebar-collapsed");
            }
        } catch (e) {}

        // Sidebar collapse toggle
        document.querySelectorAll("[data-g10-sidebar-collapse]").forEach(function (btn) {
            btn.addEventListener("click", function () {
                const collapsed = document.body.classList.toggle("g10-sidebar-collapsed");
                btn.setAttribute("aria-expanded", String(!collapsed));
                try { localStorage.setItem(SIDEBAR_KEY, collapsed ? "1" : "0"); } catch (e) {}
            });
        });

        // Theme toggle buttons & Alt+T shortcut
        document.querySelectorAll("[data-g10-theme-toggle]").forEach(function (btn) {
            btn.addEventListener("click", toggleTheme);
        });
        document.addEventListener("keydown", function (evt) {
            if (evt.altKey && !evt.ctrlKey && !evt.metaKey && evt.key && evt.key.toLowerCase() === "t") {
                evt.preventDefault();
                toggleTheme();
            }
        });

        // Respect OS theme changes if user hasn't manually pinned one
        if (window.matchMedia) {
            const media = window.matchMedia("(prefers-color-scheme: dark)");
            if (media.addEventListener) {
                media.addEventListener("change", function (evt) {
                    try {
                        if (!localStorage.getItem(THEME_KEY)) {
                            applyTheme(evt.matches ? "dark" : "light", false);
                        }
                    } catch (e) {}
                });
            }
        }

        // Password visibility toggle
        document.querySelectorAll("[data-toggle-password]").forEach(function (btn) {
            btn.addEventListener("click", function () {
                const input = document.getElementById(btn.getAttribute("data-toggle-password"));
                const icon = btn.querySelector("i");
                if (!input) return;
                const isPwd = input.type === "password";
                input.type = isPwd ? "text" : "password";
                if (icon) {
                    icon.classList.toggle("bi-eye", !isPwd);
                    icon.classList.toggle("bi-eye-slash", isPwd);
                }
            });
        });

        // Close global search results when clicking outside
        document.addEventListener("click", function (evt) {
            const results = document.getElementById("g10GlobalSearchResults");
            const box = document.querySelector(".g10-global-search");
            if (results && box && !box.contains(evt.target)) {
                results.innerHTML = "";
            }
        });

        // Auto-show rendered Django message toasts
        if (window.bootstrap && window.bootstrap.Toast) {
            document.querySelectorAll("#g10ToastContainer .toast").forEach(function (el) {
                new window.bootstrap.Toast(el, { delay: 4800 }).show();
            });
        }

        // Input masks & confirmation dialogs
        attachInputMasks(document);
        setupConfirmDialogs();

        // HTMX hooks: CSRF header, global loading progress bar, re-bind masks & toast triggers
        document.body.addEventListener("htmx:configRequest", function (evt) {
            const csrfMeta = document.querySelector('meta[name="csrf-token"]');
            if (csrfMeta && csrfMeta.content) {
                evt.detail.headers["X-CSRFToken"] = csrfMeta.content;
            }
        });
        document.body.addEventListener("htmx:beforeRequest", function () {
            document.body.classList.add("g10-htmx-loading");
        });
        document.body.addEventListener("htmx:afterRequest", function () {
            document.body.classList.remove("g10-htmx-loading");
        });
        document.body.addEventListener("htmx:afterSwap", function (evt) {
            attachInputMasks(evt.detail.target);
        });
        document.body.addEventListener("g10:toast", function (evt) {
            const d = evt.detail || {};
            window.g10Toast(d.message || d.value || "Saved.", d.level || "success");
        });

        // Keep active sidebar link visible
        const activeNav = document.querySelector(".g10-sidebar .nav-link.active");
        if (activeNav && typeof activeNav.scrollIntoView === "function") {
            activeNav.scrollIntoView({ block: "nearest" });
        }

        // Register PWA service worker cleanly
        if ("serviceWorker" in navigator) {
            navigator.serviceWorker.register("/sw.js").catch(function () {});
        }
    });
})();
