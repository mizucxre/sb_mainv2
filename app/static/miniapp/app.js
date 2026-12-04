/* SEABLUU — мини-апп в Telegram. Alpine-компонент miniApp() на <body>. */
(function () {
  const CFG = window.SB_APP || { statuses: [], bot: "" };
  const STATUSES = CFG.statuses;
  const LAST = STATUSES.length - 1;
  const tg = window.Telegram && window.Telegram.WebApp;
  const FLAGS = { KR: "🇰🇷", CN: "🇨🇳", JP: "🇯🇵", KZ: "🇰🇿" };
  const SIGN = { KZT: "₸", RUB: "₽" };

  const PHRASES = {
    orders: ["тут всё, что едет к тебе 💙", "жми 🔔 — напишу, когда статус сменится", "ищу твои разборы по всему океану"],
    boxes: ["коробки плывут в Казахстан!", "оплати свою часть — и коробка в пути", "чек можно прислать прямо отсюда"],
    address: ["куда везти посылку?", "проверь индекс — почта его любит", "адрес видят только админы"],
    admin: ["админка без пароля ✨", "привет, капитан!"],
    poke: ["хи-хи, щекотно!", "буп 🫧", "я медузка SEABLUU", "не тыкай, я на работе 😤", "буль-буль"],
  };
  const SCENES = { orders: "search", boxes: "box", address: "heart", admin: "phone" };

  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const pick = (arr) => arr[Math.floor(Math.random() * arr.length)];
  const haptic = (kind, type) => {
    try {
      if (kind === "tap") tg.HapticFeedback.impactOccurred(type || "light");
      else tg.HapticFeedback.notificationOccurred(type || "success");
    } catch (e) { /* не в Telegram */ }
  };

  window.miniApp = () => ({
    bot: CFG.bot,
    state: "loading", error: "", me: null,
    tab: "orders", box: null, showDone: false,
    scene: "hello", say: "привет! ныряю за твоими разборами…", boop: false,
    q: "", found: null, finding: false, findError: "",
    file: null, filePreview: null, uploading: false,
    addr: {}, editAddr: false, saving: false, addrError: "",
    entering: false,
    toastText: "", toastOn: false, toastErr: false,

    // ---------- старт ----------
    init() {
      if (tg) {
        tg.ready();
        tg.expand();
        try { tg.setHeaderColor("#eaf8ff"); tg.setBackgroundColor("#eaf8ff"); } catch (e) { /* старый клиент */ }
        tg.BackButton.onClick(() => this.back());
      }
      if (!tg || !tg.initData) { this.state = "outside"; this.scene = "hello"; this.say = "привет! я живу в Telegram-боте"; return; }
      this.load();
    },

    async load() {
      this.state = "loading";
      this.scene = "search";
      try {
        this.me = await this.api("/app/api/me");
        this.state = "ready";
        const name = (this.me.user.first_name || "").split(" ")[0];
        this.scene = "hello";
        this.say = name ? `привет, ${name}!` : "привет!";
        this.route();
      } catch (e) {
        this.error = e.message;
        this.state = "error";
        this.scene = "hello";
        this.say = "ой… сеть штормит";
      }
    },

    route() {
      const params = new URLSearchParams(location.search);
      const go = params.get("go") || (tg && tg.initDataUnsafe && tg.initDataUnsafe.start_param) || "";
      if (go === "admin" && this.me.is_admin) this.go("admin");
      else if (go === "boxes" || go === "address") this.go(go);
      else if (/^box-\d+$/.test(go)) { this.go("boxes"); this.openBox(+go.slice(4)); }
      else if (this.unpaidBoxes) { this.say += " коробка ждёт оплату 📦"; }
    },

    async api(url, opts = {}) {
      const init = { method: opts.method || "GET", headers: { "X-Telegram-Init-Data": tg ? tg.initData : "" } };
      if (opts.form) init.body = opts.form;
      else if (opts.body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(opts.body); }
      let res;
      try { res = await fetch(url, init); } catch (e) { throw new Error("Нет связи с сервером — проверь интернет"); }
      const data = await res.json().catch(() => null);
      if (!res.ok) {
        const err = new Error((data && typeof data.detail === "string" && data.detail) || "Ошибка " + res.status);
        err.status = res.status;
        throw err;
      }
      return data;
    },

    // ---------- навигация ----------
    go(tab) {
      if (this.tab !== tab) haptic("tap");
      this.tab = tab;
      this.box = null;
      this.clearFile();
      this.scene = SCENES[tab] || "hello";
      this.say = pick(PHRASES[tab] || PHRASES.orders);
      if (tab === "address") this.resetAddr();
      this.syncBack();
      window.scrollTo({ top: 0, behavior: "smooth" });
    },
    back() {
      if (this.box) { this.box = null; this.clearFile(); this.scene = "box"; this.syncBack(); }
    },
    syncBack() {
      if (!tg) return;
      if (this.box) tg.BackButton.show(); else tg.BackButton.hide();
    },
    poke() {
      haptic("tap", "soft");
      this.boop = false;
      requestAnimationFrame(() => { this.boop = true; });
      setTimeout(() => { this.boop = false; }, 550);
      this.say = pick(PHRASES.poke);
    },

    // ---------- разборы ----------
    get activeOrders() { return (this.me ? this.me.orders : []).filter((o) => o.status !== STATUSES[LAST]); },
    get doneOrders() { return (this.me ? this.me.orders : []).filter((o) => o.status === STATUSES[LAST]); },
    get unpaidBoxes() { return this.me ? this.me.boxes.filter((b) => b.unpaid).length : 0; },

    orderCard(o) {
      const idx = STATUSES.indexOf(o.status);
      const done = idx === LAST;
      const bar = STATUSES.map((_, i) => `<i class="${done ? "done" : i <= idx ? "on" : ""}"></i>`).join("");
      let chip = "";
      if (o.paid === true) chip = '<span class="chip ok">оплачено ✓</span>';
      else if (o.paid === false) chip = '<span class="chip wait">не оплачено</span>';
      const step = idx >= 0 ? `<small class="step">шаг ${idx + 1} из ${LAST + 1}</small>` : "";
      return `<div class="order-head"><span class="flag">${FLAGS[(o.country || "").toUpperCase()] || "🌊"}</span>`
        + `<b class="oid">${esc(o.order_id)}</b>${o.qty > 1 ? `<span class="chip">×${esc(o.qty)}</span>` : ""}${chip}</div>`
        + `<div class="order-status">${esc(o.status || "статус уточняется")}</div>`
        + `<div class="track-bar" aria-hidden="true">${bar}</div>${step}`;
    },

    async findOrder() {
      const q = this.q.trim();
      this.findError = "";
      if (!q) return;
      this.finding = true;
      this.scene = "search";
      try {
        this.found = await this.api("/app/api/order?q=" + encodeURIComponent(q));
        this.say = "нашла! 🎉";
        haptic("note");
      } catch (e) {
        this.found = null;
        this.findError = e.message;
        this.say = "хм, такого номера не вижу";
        haptic("note", "error");
      }
      this.finding = false;
    },

    async toggleSub(o) {
      const on = !o.subscribed;
      try {
        await this.api("/app/api/subscribe", { method: "POST", body: { order_id: o.order_id, on } });
        o.subscribed = on;
        const same = this.me.orders.find((x) => x.order_id === o.order_id);
        if (same) same.subscribed = on;
        else if (on) this.me.orders.unshift({ ...o, mine: false });
        haptic("note");
        this.toast(on ? "Напишу в бот, когда статус сменится 🔔" : "Больше не пишу про этот разбор");
      } catch (e) { this.toast(e.message, true); }
    },

    // ---------- коробки ----------
    async openBox(id) {
      haptic("tap");
      try {
        this.box = await this.api("/app/api/box/" + id);
        this.scene = "box";
        this.say = this.box.can_pay ? "оплати и пришли чек 🧾" : "тут всё в порядке!";
        this.syncBack();
        window.scrollTo({ top: 0, behavior: "smooth" });
      } catch (e) { this.toast(e.message, true); }
    },

    pickFile(ev) {
      const f = ev.target.files && ev.target.files[0];
      ev.target.value = "";
      if (!f) return;
      if (f.size > 20 * 1024 * 1024) { this.toast("Файл больше 20 МБ — пришли скриншот", true); return; }
      this.file = f;
      this.filePreview = f.type.startsWith("image/") ? URL.createObjectURL(f) : null;
      this.say = "вижу чек! жми «отправить»";
    },
    clearFile() {
      if (this.filePreview) URL.revokeObjectURL(this.filePreview);
      this.file = null;
      this.filePreview = null;
    },

    async sendProof() {
      if (!this.file || this.uploading) return;
      this.uploading = true;
      this.scene = "box";
      this.say = "несу чек админу…";
      const form = new FormData();
      form.append("file", this.file, this.file.name || "check");
      try {
        this.box = await this.api(`/app/api/box/${this.box.id}/proof`, { method: "POST", form });
        this.clearFile();
        this.scene = "party";
        this.say = "ура! чек у админа 🎉";
        haptic("note");
        this.confetti();
        const b = this.me.boxes.find((x) => x.id === this.box.id);
        if (b) { b.claimed += b.unpaid; b.unpaid = 0; }
      } catch (e) {
        this.say = "не получилось 😢";
        haptic("note", "error");
        this.toast(e.message, true);
        if (e.status === 503) this.box.upload_ready = false;
      }
      this.uploading = false;
    },

    // ---------- адрес ----------
    resetAddr() {
      const a = (this.me && this.me.address) || {};
      this.addr = { full_name: a.full_name || "", phone: a.phone || "", city: a.city || "", address: a.address || "", postcode: a.postcode || "" };
      this.addrError = "";
      this.editAddr = false;
    },
    startEdit() { this.resetAddr(); this.editAddr = true; },
    async saveAddr() {
      this.addrError = "";
      const a = this.addr;
      if (!a.full_name.trim() || !a.phone.trim() || !a.city.trim() || !a.address.trim() || !a.postcode.trim()) {
        this.addrError = "Заполни все поля — без них посылку не отправить";
        return;
      }
      this.saving = true;
      try {
        const res = await this.api("/app/api/address", { method: "POST", body: a });
        this.me.address = res.address;
        this.editAddr = false;
        this.scene = "heart";
        this.say = "адрес сохранила 💌";
        haptic("note");
      } catch (e) {
        this.addrError = e.message;
        haptic("note", "error");
      }
      this.saving = false;
    },
    async deleteAddr() {
      const ok = await this.ask("Удалить адрес доставки?");
      if (!ok) return;
      try {
        await this.api("/app/api/address", { method: "DELETE" });
        this.me.address = null;
        this.resetAddr();
        this.toast("Адрес удалён");
      } catch (e) { this.toast(e.message, true); }
    },

    // ---------- админка ----------
    async adminLogin() {
      this.entering = true;
      try {
        const res = await this.api("/app/api/admin-login", { method: "POST" });
        haptic("note");
        location.href = res.url;
      } catch (e) {
        this.toast(e.message, true);
        this.entering = false;
      }
    },

    // ---------- мелочи ----------
    money(totals) {
      const parts = Object.entries(totals || {}).filter(([, v]) => v).map(([c, v]) => `${Number(v).toLocaleString("ru-RU")} ${SIGN[c] || c}`);
      return parts.join(" + ") || "0 ₸";
    },
    plural(n, one, few, many) {
      const a = Math.abs(n) % 100, b = a % 10;
      return a > 10 && a < 20 ? many : b === 1 ? one : b > 1 && b < 5 ? few : many;
    },
    ago(iso) {
      if (!iso) return "";
      const days = Math.floor((Date.now() - new Date(iso).getTime()) / 864e5);
      if (days <= 0) return "сегодня";
      if (days === 1) return "вчера";
      if (days < 30) return `${days} ${this.plural(days, "день", "дня", "дней")} назад`;
      return new Date(iso).toLocaleDateString("ru-RU", { day: "numeric", month: "long" });
    },
    fmtPhone(p) {
      const d = String(p || "").replace(/\D/g, "");
      return d.length === 11 ? `${d[0]} ${d.slice(1, 4)} ${d.slice(4, 7)} ${d.slice(7, 9)} ${d.slice(9)}` : p;
    },
    openLink(url) {
      if (tg && /^https:\/\/t\.me\//.test(url)) tg.openTelegramLink(url);
      else if (tg) tg.openLink(url);
      else window.open(url, "_blank", "noopener");
    },
    async copy(text) {
      try { await navigator.clipboard.writeText(text); this.toast("Скопировано"); haptic("note"); }
      catch (e) { this.toast("Не получилось скопировать — выдели текст пальцем", true); }
    },
    ask(message) {
      if (tg && tg.showConfirm) return new Promise((resolve) => tg.showConfirm(message, resolve));
      return Promise.resolve(window.confirm(message));
    },
    toast(text, isError) {
      this.toastText = text;
      this.toastErr = !!isError;
      this.toastOn = true;
      clearTimeout(this._toastTimer);
      this._toastTimer = setTimeout(() => { this.toastOn = false; }, 3200);
    },
    confetti() {
      const box = this.$refs.confetti;
      const colors = ["#f49ab8", "#f6cf52", "#7ccbf2", "#5cc9a7", "#2f6fe4"];
      for (let i = 0; i < 60; i++) {
        const el = document.createElement("i");
        el.style.left = Math.random() * 100 + "vw";
        el.style.background = colors[i % colors.length];
        el.style.setProperty("--t", 1.6 + Math.random() * 1.6 + "s");
        el.style.setProperty("--dx", (Math.random() * 120 - 60) + "px");
        el.style.setProperty("--r", Math.random() * 720 + "deg");
        el.style.animationDelay = Math.random() * 0.4 + "s";
        box.appendChild(el);
        setTimeout(() => el.remove(), 4000);
      }
    },
  });
})();
