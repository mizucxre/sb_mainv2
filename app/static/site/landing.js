/* SEABLUU лендинг: маскот, который ныряет вместе со скроллом. */
(function () {
  "use strict";
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];

  const zones = $$("section.zone[data-scene]");
  const topBar = $("#top-bar");
  const mascot = $("#mascot");
  const bubble = $("#mascotBubble");
  const depthNav = $("#depth");
  const depthMeter = $("#depthMeter");
  const depthPill = $("#depthPill");
  const MAX_DEPTH = 200;

  const PHRASES = {
    hello: ["привет! ныряем?", "листай вниз ↓"],
    search: ["ищу то, что ты хочешь…", "о, вот это хочется"],
    box: ["несу коробку!", "тяжёленькая…"],
    juggle: ["считаю учёты", "1000, 1200, 2000!"],
    phone: ["дзынь! статус обновился", "бот всё расскажет"],
    coin: ["можно по частям", "предоплата от 40%"],
    heart: ["коробки правда доезжают", "спасибо, что вы с нами"],
    party: ["ура, доплыли! пиши нам", "мы на связи в Telegram"],
  };
  const BOOP = ["буль!", "щекотно!", "ещё разок?", "хи-хи", "я медузка-осьминожка", "🫧🫧🫧"];

  /* ---------- появление блоков ---------- */
  const revealIO = new IntersectionObserver((entries) => {
    entries.forEach((e) => { if (e.isIntersecting) { e.target.classList.add("in"); revealIO.unobserve(e.target); } });
  }, { rootMargin: "0px 0px -8% 0px" });
  $$(".reveal").forEach((el) => (reduce ? el.classList.add("in") : revealIO.observe(el)));

  /* ---------- шкала глубины ---------- */
  const zoneDepth = (i) => Math.round((i / Math.max(zones.length - 1, 1)) * MAX_DEPTH);
  const dots = zones.map((z, i) => {
    const a = document.createElement("a");
    a.href = "#" + z.id;
    a.style.top = (i / (zones.length - 1)) * 100 + "%";
    a.setAttribute("aria-label", `${z.dataset.label} — ${zoneDepth(i)} м`);
    a.innerHTML = `<span>${zoneDepth(i)} м · ${z.dataset.label}</span>`;
    depthNav && depthNav.appendChild(a);
    return a;
  });

  /* ---------- сцены маскота ---------- */
  let scene = "hello", sceneIndex = 0, talkTimer = 0, peekTimer = 0, partyDone = false;

  function say(text, ms = 2600) {
    if (!bubble) return;
    bubble.textContent = text;
    mascot.classList.add("talk", "is-out");
    clearTimeout(talkTimer);
    clearTimeout(peekTimer);
    talkTimer = setTimeout(() => mascot.classList.remove("talk"), ms);
    peekTimer = setTimeout(() => mascot.classList.remove("is-out"), ms + 400);
  }

  function setScene(name, idx) {
    if (name === scene) return;
    scene = name;
    sceneIndex = idx;
    mascot.dataset.scene = name;
    const list = PHRASES[name] || [""];
    say(list[Math.floor(Math.random() * list.length)]);
    dots.forEach((d, i) => d.classList.toggle("on", i === idx));
    if (name === "party" && !partyDone) { partyDone = true; confetti(); }
  }

  const sceneIO = new IntersectionObserver((entries) => {
    entries.forEach((e) => {
      if (e.isIntersecting) {
        const i = zones.indexOf(e.target);
        setScene(e.target.dataset.scene, i);
        topBar.classList.toggle("is-deep", e.target.hasAttribute("data-deep"));
        document.querySelector('meta[name="theme-color"]').content = e.target.hasAttribute("data-deep") ? "#0c265d" : "#eaf8ff";
      }
    });
  }, { rootMargin: "-48% 0px -48% 0px" });
  zones.forEach((z) => sceneIO.observe(z));
  dots[0] && dots[0].classList.add("on");

  /* ---------- «буп» ---------- */
  function boop() {
    mascot.classList.remove("boop");
    void mascot.offsetWidth; // перезапуск анимации
    mascot.classList.add("boop");
    say(BOOP[Math.floor(Math.random() * BOOP.length)], 1600);
    setTimeout(() => mascot.classList.remove("boop"), 520);
    if (navigator.vibrate) navigator.vibrate(12);
  }
  mascot.addEventListener("click", boop);
  mascot.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); boop(); } });

  /* ---------- движение ---------- */
  let y = 120, vy = 0, lastScroll = window.scrollY, velocity = 0, t0 = performance.now();

  function layout() {
    const vw = window.innerWidth, vh = window.innerHeight;
    const desktop = vw >= 1024;
    const w = mascot.offsetWidth;
    const h = w * 1.1;
    const gutter = Math.max(0, (vw - 1200) / 2);
    return {
      desktop,
      x: desktop ? vw - gutter - 96 - w : vw - w,
      minY: desktop ? 96 : 84,
      maxY: vh - h - (desktop ? 40 : 70),
    };
  }
  let L = layout();
  window.addEventListener("resize", () => { L = layout(); });

  function progress() {
    const max = document.documentElement.scrollHeight - window.innerHeight;
    return max > 0 ? Math.min(1, Math.max(0, window.scrollY / max)) : 0;
  }

  function frame(now) {
    const p = progress();
    const sy = window.scrollY;
    const dv = sy - lastScroll;
    lastScroll = sy;
    velocity += (dv - velocity) * 0.2;

    // плавно тянемся к целевой глубине (пружина)
    const target = L.minY + p * (L.maxY - L.minY);
    vy += (target - y) * 0.06;
    vy *= 0.78;
    y += vy;

    const t = (now - t0) / 1000;
    const bob = reduce ? 0 : Math.sin(t * 1.8) * 6;
    const sway = reduce ? 0 : Math.sin(t * 0.9) * (L.desktop ? 10 : 2);
    const tilt = Math.max(-14, Math.min(14, velocity * 0.5)) + (reduce ? 0 : Math.sin(t * 1.3) * 2);
    const stretch = 1 + Math.min(Math.abs(velocity) * 0.004, 0.12);

    mascot.style.transform =
      `translate3d(${L.x + sway}px, ${y + bob}px, 0) rotate(${tilt}deg) scale(${1 / stretch}, ${stretch})`;

    // глубина
    const meters = Math.round(p * MAX_DEPTH);
    if (depthMeter) depthMeter.textContent = `−${meters} м`;
    if (depthPill) depthPill.textContent = `−${meters} м · ${zones[sceneIndex].dataset.label}`;

    topBar.classList.toggle("is-solid", sy > 20);
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);

  // на телефоне: когда долго не скроллят, маскот выглядывает
  let idleTimer = 0;
  window.addEventListener("scroll", () => {
    clearTimeout(idleTimer);
    idleTimer = setTimeout(() => { if (!mascot.classList.contains("is-out") && window.innerWidth < 1024) say((PHRASES[scene] || [""])[1] || "", 2000); }, 6000);
  }, { passive: true });

  setTimeout(() => say(PHRASES.hello[0], 3000), 900);

  /* ---------- демо бота: статусы бегут, пока экран виден ---------- */
  const statuses = window.SB_STATUSES || [];
  const statusEl = $("#demoStatus");
  const bars = $$("#demoBar i");
  const botMsg = statusEl && statusEl.closest(".msg");
  let step = 0, demoTimer = 0;
  function renderStep() {
    if (!statusEl) return;
    statusEl.style.opacity = 0;
    setTimeout(() => { statusEl.textContent = statuses[step]; statusEl.style.opacity = 1; }, 150);
    const last = statuses.length - 1;
    bars.forEach((b, i) => { b.className = i <= step ? (step === last ? "done" : "on") : ""; });
    if (botMsg) { botMsg.classList.remove("ping"); void botMsg.offsetWidth; botMsg.classList.add("ping"); }
  }
  const phoneIO = new IntersectionObserver(([e]) => {
    clearInterval(demoTimer);
    if (e.isIntersecting && statuses.length && !reduce) {
      demoTimer = setInterval(() => { step = (step + 1) % statuses.length; renderStep(); }, 1700);
    }
  }, { threshold: 0.4 });
  const phone = $(".phone");
  if (phone) { phoneIO.observe(phone); renderStep(); }

  /* ---------- просмотр фото ---------- */
  const lb = $("#lightbox"), lbImg = $("#lbImg"), lbCap = $("#lbCap");
  function openPhoto(el) {
    const img = el.tagName === "IMG" ? el : el.querySelector("img");
    const cap = el.querySelector && el.querySelector("figcaption");
    lbImg.src = img.currentSrc || img.src;
    lbImg.alt = img.alt;
    lbCap.textContent = cap ? cap.textContent : img.alt;
    lb.hidden = false;
    document.body.style.overflow = "hidden";
    $(".lb-close", lb).focus();
  }
  function closePhoto() { lb.hidden = true; document.body.style.overflow = ""; }
  $$("[data-zoom]").forEach((el) => {
    el.setAttribute("tabindex", "0");
    el.setAttribute("role", "button");
    el.addEventListener("click", () => openPhoto(el));
    el.addEventListener("keydown", (e) => { if (e.key === "Enter") openPhoto(el); });
  });
  if (lb) {
    lb.addEventListener("click", (e) => { if (e.target === lb || e.target.classList.contains("lb-close")) closePhoto(); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !lb.hidden) closePhoto(); });
  }

  /* ---------- конфетти в конце страницы ---------- */
  function confetti() {
    if (reduce) return;
    const box = document.createElement("div");
    box.className = "confetti";
    const colors = ["#f49ab8", "#f6cf52", "#7ccbf2", "#5cc9a7", "#ffffff"];
    for (let i = 0; i < 70; i++) {
      const c = document.createElement("i");
      c.style.left = Math.random() * 100 + "%";
      c.style.background = colors[i % colors.length];
      c.style.setProperty("--t", 1.8 + Math.random() * 1.8 + "s");
      c.style.setProperty("--dx", (Math.random() - 0.5) * 240 + "px");
      c.style.setProperty("--r", Math.random() * 720 - 360 + "deg");
      c.style.animationDelay = Math.random() * 0.5 + "s";
      if (i % 3 === 0) c.style.borderRadius = "50%";
      box.appendChild(c);
    }
    document.body.appendChild(box);
    setTimeout(() => box.remove(), 4500);
  }
})();
