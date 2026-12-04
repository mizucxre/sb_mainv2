/* SEABLUU Admin — общие помощники для страниц.
 * Подключается в base.html ДО Alpine. Глобальные функции:
 *   api(url, {method, body})   — fetch с JSON, ошибками и редиректом на логин
 *   toast(text, type)          — уведомление (type: success | error | info)
 *   confirmAction({...})       — Promise<boolean>, красивое подтверждение
 *   can(perm)                  — есть ли право у текущего админа
 *   fmtDate / fmtDateTime / timeAgo / plural / debounce
 *   statusInfo(status)         — {index, tone, progress, short, emoji}
 */
(function () {
  const SB = (window.SB = window.SB || {});
  SB.statuses = SB.statuses || [];

  // ---------- API ----------
  class ApiError extends Error {
    constructor(message, status, data) { super(message); this.status = status; this.data = data; }
  }
  window.ApiError = ApiError;

  window.api = async function api(url, opts = {}) {
    const init = { method: opts.method || "GET", headers: { Accept: "application/json" }, credentials: "same-origin" };
    if (opts.body instanceof FormData) {
      init.body = opts.body;
    } else if (opts.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.body);
    }
    let res;
    try {
      res = await fetch(url, init);
    } catch (e) {
      throw new ApiError("Нет соединения с сервером", 0, null);
    }
    if (res.status === 401) {
      window.location.href = "/admin/login?next=" + encodeURIComponent(location.pathname + location.search);
      throw new ApiError("Сессия истекла", 401, null);
    }
    if (opts.raw) {
      if (!res.ok) throw new ApiError("Ошибка " + res.status, res.status, null);
      return res;
    }
    let data = null;
    const ct = res.headers.get("content-type") || "";
    if (ct.includes("application/json")) data = await res.json().catch(() => null);
    if (!res.ok) {
      let msg = (data && (data.detail || data.message)) || "Ошибка " + res.status;
      if (Array.isArray(msg)) msg = "Некорректные данные";
      throw new ApiError(msg, res.status, data);
    }
    return data;
  };

  /** Скачать файл (xlsx и т.п.) через api с понятной ошибкой. */
  window.download = async function download(url, fallbackName) {
    const res = await api(url, { raw: true });
    const blob = await res.blob();
    const cd = res.headers.get("content-disposition") || "";
    const m = cd.match(/filename="?([^";]+)"?/);
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = m ? m[1] : fallbackName || "export.xlsx";
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 500);
  };

  // ---------- Тосты и подтверждения (Alpine stores) ----------
  document.addEventListener("alpine:init", () => {
    Alpine.store("toasts", {
      items: [],
      push(text, type = "success") {
        const id = Math.random().toString(36).slice(2);
        this.items.push({ id, text, type });
        setTimeout(() => this.remove(id), type === "error" ? 6000 : 3500);
      },
      remove(id) { this.items = this.items.filter((t) => t.id !== id); },
    });

    Alpine.store("confirm", {
      open: false, title: "", message: "", confirmText: "Подтвердить", danger: false, _resolve: null,
      ask(o) {
        Object.assign(this, { title: o.title || "Вы уверены?", message: o.message || "",
          confirmText: o.confirmText || "Подтвердить", danger: !!o.danger, open: true });
        return new Promise((resolve) => (this._resolve = resolve));
      },
      close(result) { this.open = false; if (this._resolve) this._resolve(result); this._resolve = null; },
    });

    Alpine.store("theme", {
      dark: document.documentElement.dataset.theme === "dark",
      toggle() {
        this.dark = !this.dark;
        document.documentElement.dataset.theme = this.dark ? "dark" : "light";
        try { localStorage.setItem("sb-theme", this.dark ? "dark" : "light"); } catch (e) {}
      },
    });
  });

  window.toast = (text, type = "success") => {
    if (window.Alpine && Alpine.store("toasts")) Alpine.store("toasts").push(text, type);
    else console.log(type, text);
  };
  window.toastError = (e) => toast(e && e.message ? e.message : String(e), "error");
  window.confirmAction = (opts) => Alpine.store("confirm").ask(opts || {});

  // ---------- Права ----------
  window.can = (perm) => {
    const u = SB.user || {};
    return !!u.is_super || (u.permissions || []).includes(perm);
  };

  // ---------- Форматирование ----------
  const pad = (n) => String(n).padStart(2, "0");
  window.fmtDate = (iso) => {
    if (!iso) return "—";
    const d = new Date(iso);
    return isNaN(d) ? "—" : `${pad(d.getDate())}.${pad(d.getMonth() + 1)}.${d.getFullYear()}`;
  };
  window.fmtDateTime = (iso) => {
    if (!iso) return "—";
    const d = new Date(iso);
    return isNaN(d) ? "—" : `${pad(d.getDate())}.${pad(d.getMonth() + 1)}.${String(d.getFullYear()).slice(2)} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  };
  window.plural = (n, one, few, many) => {
    const a = Math.abs(n) % 100, b = a % 10;
    if (a > 10 && a < 20) return many;
    if (b > 1 && b < 5) return few;
    if (b === 1) return one;
    return many;
  };
  window.timeAgo = (iso) => {
    if (!iso) return "—";
    const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
    if (s < 60) return "только что";
    const m = Math.round(s / 60);
    if (m < 60) return `${m} ${plural(m, "минуту", "минуты", "минут")} назад`;
    const h = Math.round(m / 60);
    if (h < 24) return `${h} ${plural(h, "час", "часа", "часов")} назад`;
    const d = Math.round(h / 24);
    if (d < 30) return `${d} ${plural(d, "день", "дня", "дней")} назад`;
    return fmtDate(iso);
  };
  window.debounce = (fn, ms = 300) => {
    let t;
    return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
  };
  window.initials = (name) => (name || "?").replace(/^@/, "").slice(0, 2).toUpperCase();

  // ---------- Статусы заказов ----------
  const EMOJI_RE = /^[\p{Extended_Pictographic}️‍\s]+/u;
  window.statusInfo = (status) => {
    const list = SB.statuses;
    const index = list.indexOf(status);
    const last = Math.max(list.length - 1, 1);
    let tone = "neutral";
    if (index === last) tone = "success";
    else if (index >= 0 && index <= 2) tone = "info";
    else if (index >= 3 && index <= 5) tone = "sea";
    else if (index > 5) tone = "warn";
    const m = (status || "").match(EMOJI_RE);
    return {
      index, tone, step: index + 1, total: list.length,
      progress: index < 0 ? 0 : Math.round((index / last) * 100),
      emoji: m ? m[0].trim() : "",
      short: (status || "—").replace(EMOJI_RE, "").trim() || status || "—",
    };
  };
  window.statusBadge = (status) => "badge badge-" + statusInfo(status).tone;

  // ---------- Карточка «Вход через Telegram» (templates/_tg_access.html) ----------
  window.tgAccessCard = (base) => ({
    st: { linked: false, telegram_username: null, tg_access: true },
    loaded: false, busy: false, link: null,
    async load() {
      try {
        this.st = await api(base);
        this.loaded = true;
        if (this.st.linked) this.link = null;
      } catch (e) { toastError(e); }
    },
    async makeLink() {
      this.busy = true;
      try { this.link = await api(base + "/link", { method: "POST" }); } catch (e) { toastError(e); }
      this.busy = false;
    },
    async copy() {
      try { await navigator.clipboard.writeText(this.link.url); toast("Ссылка скопирована"); }
      catch (e) { toast("Не получилось скопировать — выделите ссылку вручную", "error"); }
    },
    async unlink() {
      const ok = await confirmAction({ title: "Отвязать Telegram?", message: "Вход в админку из бота перестанет работать, пока Telegram не привяжут снова.", confirmText: "Отвязать", danger: true });
      if (!ok) return;
      this.busy = true;
      try { await api(base, { method: "DELETE" }); toast("Telegram отвязан"); await this.load(); } catch (e) { toastError(e); }
      this.busy = false;
    },
    async toggle() {
      this.busy = true;
      try {
        this.st = await api(base, { method: "PUT", body: { tg_access: !this.st.tg_access } });
        toast(this.st.tg_access ? "Вход через Telegram включён" : "Вход через Telegram выключен");
      } catch (e) { toastError(e); }
      this.busy = false;
    },
  });

  // Страна → флаг
  window.countryFlag = (c) => ({ KR: "🇰🇷", CN: "🇨🇳", JP: "🇯🇵", KZ: "🇰🇿", US: "🇺🇸", RU: "🇷🇺" }[(c || "").toUpperCase()] || "🌐");
  window.countryName = (c) => ({ KR: "Корея", CN: "Китай", JP: "Япония", KZ: "Казахстан", US: "США", RU: "Россия" }[(c || "").toUpperCase()] || c || "—");
})();
