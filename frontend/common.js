const OnboardUI = (() => {
  const STORAGE_KEY = "onboardbuddy_active_intern_id";
  const TOKEN_KEY = "onboardbuddy_auth_token";
  const USER_KEY = "onboardbuddy_auth_user";
  const COMPANY_KEY = "onboardbuddy_auth_company";

  const ALL_NAV_ITEMS = [
    { key: "chat", label: "AI Chat", href: "/", roles: ["intern"] },
    { key: "checklist", label: "My Checklist", href: "/checklist", roles: ["intern"] },
    { key: "hr", label: "HR Hub", href: "/hr", roles: ["hr_admin"] },
    { key: "interns", label: "Interns", href: "/interns", roles: ["hr_admin"] },
    { key: "tickets", label: "IT Tickets", labelByRole: { intern: "My Tickets" }, href: "/tickets", roles: ["hr_admin", "intern"] },
    { key: "summary", label: "My Summary", href: "/summary", roles: ["intern"] },
    { key: "knowledge", label: "Handbook", href: "/knowledge", roles: ["hr_admin"] },
    { key: "integrations", label: "Integrations", href: "/integrations", roles: ["hr_admin"] },
    { key: "bots", label: "Slack Bot", href: "/bots", roles: ["hr_admin"] },
  ];

  function homeHrefForRole(role) {
    return role === "hr_admin" ? "/hr" : "/";
  }

  const state = {
    interns: [],
    activeInternId: null,
    engine: "local_demo",
    user: null,
    company: null,
    authRequired: false,
    database: "mongodb",
  };

  function escapeHtml(raw) {
    return String(raw ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function formatMessageText(text) {
    let safe = escapeHtml(text);
    safe = safe.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
    safe = safe.replace(/`([^`]+)`/g, "<code>$1</code>");
    safe = safe.replace(/\n/g, "<br>");
    return safe;
  }

  function getToken() {
    return localStorage.getItem(TOKEN_KEY) || "";
  }

  function setSession(token, user, company) {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    if (user) localStorage.setItem(USER_KEY, JSON.stringify(user));
    if (company) localStorage.setItem(COMPANY_KEY, JSON.stringify(company));
    state.user = user || null;
    state.company = company || null;
  }

  function clearSession() {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USER_KEY);
    localStorage.removeItem(COMPANY_KEY);
    localStorage.removeItem(STORAGE_KEY);
    state.user = null;
    state.company = null;
    state.activeInternId = null;
  }

  function logout() {
    clearSession();
    window.location.href = "/login";
  }

  async function api(url, options = {}) {
    const headers = { ...(options.headers || {}) };
    const isFormData = options.body instanceof FormData;
    if (!isFormData && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const token = getToken();
    if (token && !headers.Authorization) {
      headers.Authorization = `Bearer ${token}`;
    }

    const res = await fetch(url, { ...options, headers });
    const data = await res.json().catch(() => ({}));
    if (res.status === 401 && !url.includes("/api/auth/login") && !url.includes("/api/auth/register-company")) {
      clearSession();
      if (window.location.pathname !== "/login") {
        window.location.href = "/login";
      }
      throw new Error(data.detail || "Please sign in to continue.");
    }
    if (!res.ok) {
      throw new Error(data.detail || `Request failed (${res.status})`);
    }
    return data;
  }

  function getStoredInternId() {
    const val = localStorage.getItem(STORAGE_KEY);
    return val ? Number(val) : null;
  }

  function setStoredInternId(id) {
    state.activeInternId = Number(id);
    localStorage.setItem(STORAGE_KEY, String(state.activeInternId));
  }

  function getActiveIntern() {
    return state.interns.find((i) => i.id === state.activeInternId) || null;
  }

  function engineBadgeConfig(engine) {
    const map = {
      gemini: { text: "Gemini AI", cls: "badge badge-green" },
      openai: { text: "OpenAI", cls: "badge badge-blue" },
      local_demo: { text: "Local Demo", cls: "badge badge-amber" },
    };
    return map[engine] || { text: engine, cls: "badge badge-neutral" };
  }

  function roleLabel(role) {
    return { hr_admin: "HR Admin", intern: "Intern" }[role] || role || "Guest";
  }

  function renderHeader(activeKey) {
    const container = document.getElementById("appHeader");
    if (!container) return;

    const role = state.user?.role || "intern";
    const navItems = ALL_NAV_ITEMS.filter((item) => item.roles.includes(role));
    const navHtml = navItems
      .map((item) => {
        const label = (item.labelByRole && item.labelByRole[role]) || item.label;
        return `<a href="${item.href}" class="nav-link ${item.key === activeKey ? "active" : ""}">${escapeHtml(label)}</a>`;
      })
      .join("");

    const showInternPicker = role !== "intern";
    const homeHref = homeHrefForRole(role);

    container.innerHTML = `
      <header class="topbar">
        <a href="${homeHref}" class="brand">
          <div class="brand-logo">OB</div>
          <div>
            <h1>OnboardBuddy AI</h1>
          </div>
        </a>

        <nav class="nav-links" aria-label="Main Navigation">
          ${navHtml}
        </nav>

        <div class="topbar-controls">
          ${
            showInternPicker
              ? `<label class="select-wrap" aria-label="Active Intern">
                   <select id="globalInternSelect"></select>
                 </label>`
              : `<span class="hint">${escapeHtml(state.user?.name || "")}</span>`
          }
          ${
            state.user
              ? `<button type="button" id="logoutBtn" class="btn btn-secondary btn-sm">Sign Out</button>`
              : `<a href="/login" class="btn btn-secondary btn-sm">Sign In</a>`
          }
        </div>
      </header>
    `;

    const selectEl = document.getElementById("globalInternSelect");
    if (selectEl) {
      for (const intern of state.interns) {
        const opt = document.createElement("option");
        opt.value = intern.id;
        opt.textContent = `${intern.name} (${intern.role})`;
        if (intern.id === state.activeInternId) opt.selected = true;
        selectEl.appendChild(opt);
      }
      if (!state.interns.length) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "No interns yet";
        selectEl.appendChild(opt);
      }
    }

    const logoutBtn = document.getElementById("logoutBtn");
    if (logoutBtn) logoutBtn.addEventListener("click", logout);
  }

  function updateEngineBadge(engine) {
    state.engine = engine;
    const badgeEl = document.getElementById("globalEngineBadge");
    if (!badgeEl) return;
    const cfg = engineBadgeConfig(engine);
    badgeEl.textContent = cfg.text;
    badgeEl.className = cfg.cls;
  }

  async function refreshInterns() {
    const res = await api("/api/interns");
    state.interns = res.interns || [];
    const saved = getStoredInternId();
    if (saved && state.interns.some((i) => i.id === saved)) {
      state.activeInternId = saved;
    } else if (state.interns.length > 0) {
      setStoredInternId(state.interns[0].id);
    } else {
      state.activeInternId = null;
    }
    return state.interns;
  }

  async function initLayout(activeKey, onInternChange) {
    const health = await api("/api/health");
    state.engine = health.engine;
    state.authRequired = Boolean(health.auth_required);
    state.database = health.database || "mongodb";

    if (state.authRequired && !getToken()) {
      window.location.href = "/login";
      return;
    }

    if (getToken() || !state.authRequired) {
      const me = await api("/api/auth/me");
      state.user = me.user;
      state.company = me.company;
    }

    if (state.authRequired && state.user) {
      const role = state.user.role || "intern";
      const pageMeta = ALL_NAV_ITEMS.find((item) => item.key === activeKey);
      if (pageMeta && !pageMeta.roles.includes(role)) {
        window.location.href = homeHrefForRole(role);
        return;
      }
    }

    await refreshInterns();
    renderHeader(activeKey);

    const selectEl = document.getElementById("globalInternSelect");
    if (selectEl) {
      selectEl.addEventListener("change", async (e) => {
        if (!e.target.value) return;
        setStoredInternId(e.target.value);
        if (typeof onInternChange === "function") {
          await onInternChange(getActiveIntern(), state.interns);
        }
      });
    }

    if (typeof onInternChange === "function") {
      await onInternChange(getActiveIntern(), state.interns);
    }
  }

  function showConfirmModal(title, message, onConfirm) {
    const backdrop = document.createElement("div");
    backdrop.className = "modal-backdrop";
    backdrop.innerHTML = `
      <div class="modal-card">
        <h3>${escapeHtml(title)}</h3>
        <div class="modal-preview-box">${escapeHtml(message)}</div>
        <div class="form-row" style="justify-content:flex-end;">
          <button type="button" class="btn btn-secondary" data-act="cancel">Cancel</button>
          <button type="button" class="btn btn-primary" data-act="confirm">Confirm &amp; Execute</button>
        </div>
      </div>
    `;
    document.body.appendChild(backdrop);
    const close = () => backdrop.remove();
    backdrop.querySelector('[data-act="cancel"]').addEventListener("click", close);
    backdrop.querySelector('[data-act="confirm"]').addEventListener("click", async () => {
      const btn = backdrop.querySelector('[data-act="confirm"]');
      btn.disabled = true;
      btn.textContent = "Executing...";
      try {
        await onConfirm();
        close();
      } catch (err) {
        btn.disabled = false;
        btn.textContent = "Confirm & Execute";
        alert(err.message || "Action failed.");
      }
    });
  }

  return {
    api,
    escapeHtml,
    formatMessageText,
    initLayout,
    refreshInterns,
    renderHeader,
    setStoredInternId,
    getActiveIntern,
    updateEngineBadge,
    setSession,
    clearSession,
    logout,
    getToken,
    showConfirmModal,
    state,
  };
})();
