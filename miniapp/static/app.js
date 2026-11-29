/* Vladik shop — Telegram Mini App.
 * The client never decides prices, user identity or payment status: every value shown
 * comes from the backend, which authenticates each request with signed Telegram initData. */
(function () {
  "use strict";

  const tg = window.Telegram && window.Telegram.WebApp;
  const API = "/api/miniapp";
  const state = { boot: null, tab: "home", cart: null, orders: null, poll: null, busy: false,
    section: "stars", acc: { country: "", q: "", page: 0, data: null, loading: false } };

  /* ---------- tiny DOM helper (textContent only — no HTML injection) ---------- */
  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "style") node.style.cssText = v; // CSSOM: allowed by the strict CSP
      else if (k === "value") node.value = v;
      else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
      else if (k === "html") throw new Error("html not allowed");
      else node.setAttribute(k, v === true ? "" : v);
    }
    for (const c of children.flat()) {
      if (c === null || c === undefined || c === false) continue;
      node.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return node;
  }
  const $ = (id) => document.getElementById(id);
  const svgNS = "http://www.w3.org/2000/svg";
  function icon(path, cls) {
    const s = document.createElementNS(svgNS, "svg");
    s.setAttribute("viewBox", "0 0 24 24");
    if (cls) s.setAttribute("class", cls);
    const p = document.createElementNS(svgNS, "path");
    p.setAttribute("d", path);
    s.append(p);
    return s;
  }
  const STAR = "m12 2.8 2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 16.8l-5.4 2.9 1-6.1-4.4-4.3 6.1-.9z";

  function haptic(kind) {
    try {
      if (!tg || !tg.HapticFeedback) return;
      if (kind === "ok" || kind === "error") tg.HapticFeedback.notificationOccurred(kind === "ok" ? "success" : "error");
      else tg.HapticFeedback.impactOccurred("light");
    } catch (_) { /* older clients */ }
  }
  function toast(text) {
    const t = $("toast");
    t.textContent = text;
    t.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { t.hidden = true; }, 3200);
  }
  function uuid() {
    if (crypto.randomUUID) return crypto.randomUUID();
    const b = crypto.getRandomValues(new Uint8Array(16));
    return Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
  }
  function fmtDate(iso) {
    const d = new Date(iso);
    return d.toLocaleDateString("ru-RU", { day: "2-digit", month: "short" }) + ", " +
      d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
  }

  /* ---------- API ---------- */
  async function api(path, opts) {
    const res = await fetch(API + path, {
      method: (opts && opts.method) || "GET",
      headers: { "Authorization": "tma " + ((tg && tg.initData) || ""), "Content-Type": "application/json" },
      body: opts && opts.body ? JSON.stringify(opts.body) : undefined,
    });
    let data = null;
    try { data = await res.json(); } catch (_) { /* empty */ }
    if (!res.ok) {
      const err = new Error((data && data.error) || "Ошибка сервера");
      err.status = res.status;
      if (res.status === 403 && data && data.banned) { err.banned = true; showBanned(data); }
      throw err;
    }
    return data;
  }

  /* ---------- Navigation ---------- */
  function setTab(tab) {
    state.tab = tab;
    stopPolling();
    document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    if (tg && tg.BackButton) { if (tab === "home") tg.BackButton.hide(); else tg.BackButton.show(); }
    render();
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
  function view(...nodes) {
    const v = $("view");
    v.replaceChildren(...nodes.flat().filter((n) => n !== null && n !== undefined && n !== false));
    v.style.animation = "none"; void v.offsetWidth; v.style.animation = "";
  }

  /* ---------- Screens ---------- */
  function packPrice(p) {
    return el("div", { class: "price" }, p.total_fmt,
      p.discount !== "0" && p.discount !== "0.00" ? el("span", { class: "old" }, p.amount_fmt) : null);
  }

  function homeScreen() {
    const b = state.boot;
    const name = (b.user.first_name || b.user.username || "гость");
    const cheapest = b.packs[0];
    const popular = b.packs.filter((p) => p.popular);
    return [
      el("section", { class: "greeting" },
        el("div", { class: "eyebrow" }, "Добро пожаловать"),
        el("h1", {}, "Добрый день, ", el("em", {}, name))),
      el("section", { class: "hero" },
        (() => { const s = icon(STAR, "star-mark"); s.setAttribute("fill", "currentColor"); return s; })(),
        el("div", { class: "eyebrow" }, "Коллекция"),
        el("h2", {}, "Telegram Stars"),
        el("p", {}, "Звёзды для любого аккаунта. Зачисление через официальный Fragment."),
        cheapest ? el("div", { class: "from" }, "от " + cheapest.total_fmt) : null,
        el("button", { class: "btn btn-gold", onclick: () => { haptic(); setTab("catalog"); } }, "Перейти в каталог")),
      accountsEnabled() ? el("button", { class: "card offer category-tile", onclick: () => { haptic(); state.section = "accounts"; setTab("catalog"); } },
        el("span", { class: "medal" }, icon("M8 2.5h8a1.5 1.5 0 0 1 1.5 1.5v16a1.5 1.5 0 0 1-1.5 1.5H8A1.5 1.5 0 0 1 6.5 20V4A1.5 1.5 0 0 1 8 2.5zM10.5 18.5h3")),
        el("span", { class: "info" }, el("div", { class: "title" }, "Telegram аккаунты"),
          el("div", { class: "sub" }, "Каталог с описаниями и характеристиками")),
        el("span", { class: "price" }, "›")) : null,
      el("div", { class: "section-head" },
        el("h3", {}, "Популярные предложения"),
        el("button", { class: "link", onclick: () => setTab("catalog") }, "Все")),
      el("div", { class: "popular" }, popular.map((p, i) =>
        el("button", { class: "card offer", style: `animation-delay:${i * 70}ms`, onclick: () => openCart(p) },
          el("span", { class: "medal" }, icon(STAR)),
          el("span", { class: "info" },
            el("div", { class: "title" }, p.stars.toLocaleString("ru-RU") + " Stars"),
            el("div", { class: "sub" }, "Мгновенное оформление")),
          el("span", { class: "price" }, p.total_fmt)))),
      b.promo ? el("p", { class: "hint" }, `Активен промокод ${b.promo.code}: −${b.promo.percent}% уже учтено в ценах.`) : null,
      el("p", { class: "footer-note" }, "Vladik shop · Est. 2026"),
    ];
  }

  const accountsEnabled = () => !!(state.boot && state.boot.accounts && state.boot.accounts.enabled);

  function sectionTabs() {
    if (!accountsEnabled()) return null;
    const mk = (key, label) => el("button", { class: state.section === key ? "on" : "", "data-section": key,
      onclick: () => { haptic(); state.section = key; render(); } }, label);
    return el("div", { class: "seg catalog-seg" }, mk("stars", "⭐ Telegram Stars"), mk("accounts", "📱 Telegram аккаунты"));
  }

  function catalogScreen() {
    if (state.section === "accounts" && accountsEnabled()) return accountsScreen();
    const b = state.boot;
    const cards = b.packs.map((p, i) => {
      const wide = i === b.packs.length - 1 && b.packs.length % 2 === 1;
      const selected = state.cart && state.cart.pack.stars === p.stars;
      return el("article", { class: `card pack${wide ? " wide" : ""}${selected ? " selected" : ""}`,
        style: `animation-delay:${i * 60}ms` },
        p.popular ? el("span", { class: "ribbon" }, "Популярно") : null,
        el("div", { class: "info" },
          el("div", { class: "stars" }, el("span", { class: "qty" }, p.stars.toLocaleString("ru-RU")),
            el("span", { class: "unit" }, "Stars")),
          packPrice(p)),
        wide ? null : el("div", { class: "spacer" }),
        el("button", { class: "btn btn-gold", "data-stars": p.stars, onclick: () => openCart(p) }, "Купить"));
    });
    return [
      el("section", { class: "greeting" },
        el("div", { class: "eyebrow" }, "Каталог"),
        el("h1", {}, "Telegram Stars"),
        el("p", { class: "muted" }, "Цены в тенге. Зачисление на указанный username через Fragment.")),
      sectionTabs(),
      el("div", { class: "grid two" }, cards),
      b.payments.available ? null : el("p", { class: "error" }, b.payments.reason),
    ];
  }

  /* ---------- «📱 Telegram аккаунты» (descriptions only; hand-over is manual) ---------- */
  async function loadAccounts() {
    const a = state.acc;
    if (a.loading) return;
    a.loading = true;
    const qs = new URLSearchParams({ page: String(a.page) });
    if (a.country) qs.set("country", a.country);
    if (a.q) qs.set("q", a.q);
    try { a.data = await api("/accounts?" + qs.toString()); }
    catch (e) { if (e.banned) return; a.data = { items: [], total: 0, page: 0, per_page: 10, countries: [] }; toast(e.message); }
    finally { a.loading = false; }
    if (state.tab === "catalog" && state.section === "accounts") render();
  }

  function accountsScreen() {
    const a = state.acc;
    const head = el("section", { class: "greeting" },
      el("div", { class: "eyebrow" }, "Каталог"),
      el("h1", {}, "Telegram аккаунты"),
      el("p", { class: "muted" }, "Описание и характеристики. После оплаты менеджер свяжется с вами для передачи заказа."));
    if (!a.data) { loadAccounts(); return [head, sectionTabs(), el("div", { class: "skeleton" })]; }
    const d = a.data;
    const search = el("form", { class: "search", onsubmit: (e) => {
      e.preventDefault(); a.q = e.target.elements.q.value.trim().slice(0, 64); a.page = 0; a.data = null; render(); } },
      el("input", { class: "input", name: "q", id: "acc-search", placeholder: "Поиск: страна, регион, характеристика", value: a.q,
        autocomplete: "off", enterkeyhint: "search" }));
    const chips = el("div", { class: "chips" },
      el("button", { class: a.country ? "chip" : "chip on", onclick: () => { a.country = ""; a.page = 0; a.data = null; render(); } }, "Все"),
      d.countries.map((c) => el("button", { class: a.country === c.country ? "chip on" : "chip",
        onclick: () => { a.country = c.country; a.page = 0; a.data = null; render(); } }, `${c.country} · ${c.count}`)));
    const list = d.items.length ? el("div", { class: "list" }, d.items.map((p, i) =>
      el("button", { class: "card account", "data-product": p.id, style: `animation-delay:${i * 50}ms`, onclick: () => openAccount(p.id) },
        el("div", { class: "acc-top" },
          el("span", { class: "title" }, p.title),
          el("span", { class: "price" }, p.price_fmt)),
        el("div", { class: "meta" }, [p.country, p.region].filter(Boolean).join(" · ")),
        p.characteristics ? el("div", { class: "chars" }, p.characteristics) : null)))
      : el("div", { class: "card empty" }, el("h3", {}, "Ничего не найдено"), el("p", {}, "Попробуйте другой фильтр."));
    const pages = Math.max(1, Math.ceil(d.total / d.per_page));
    const nav = pages > 1 ? el("div", { class: "pager" },
      el("button", { class: "btn btn-ghost", disabled: a.page === 0, onclick: () => { a.page--; a.data = null; render(); } }, "‹"),
      el("span", { class: "muted" }, `${a.page + 1} / ${pages}`),
      el("button", { class: "btn btn-ghost", disabled: a.page + 1 >= pages, onclick: () => { a.page++; a.data = null; render(); } }, "›")) : null;
    return [head, sectionTabs(), search, chips, list, nav,
      state.boot.payments.available ? null : el("p", { class: "error" }, state.boot.payments.reason)];
  }

  async function openAccount(id) {
    haptic();
    let p;
    try { p = await api(`/accounts/${id}`); } catch (e) { if (!e.banned) { toast(e.message); state.acc.data = null; render(); } return; }
    if (!state.cart || state.cart.productId !== p.id) state.cart = { productId: p.id, requestId: uuid() };
    const row = (k, v) => v ? el("div", { class: "row" }, el("span", { class: "k" }, k), el("span", { class: "v" }, v)) : null;
    openSheet(
      el("div", { class: "eyebrow" }, "Telegram аккаунт"),
      el("h2", {}, p.title),
      el("div", { class: "card kv", style: "margin-top:16px" },
        row("Страна", p.country), row("Регион", p.region), row("Категория", p.category),
        row("Характеристики", p.characteristics), row("ID товара", p.sku),
        p.discount !== "0" && p.discount !== "0.00" ? row("Без скидки", p.price_fmt) : null,
        el("div", { class: "row total" }, el("span", { class: "k" }, "Итого"), el("span", { class: "v" }, p.total_fmt))),
      p.description ? el("p", { class: "hint" }, p.description) : null,
      el("p", { class: "hint" }, "После подтверждения аккаунт резервируется за вами на время оплаты. " +
        "После оплаты менеджер свяжется с вами в Telegram для передачи заказа."),
      el("div", { class: "btn-row" },
        el("button", { class: "btn btn-gold", id: "confirm-account", disabled: !state.boot.payments.available,
          onclick: (e) => guarded(e.currentTarget, async () => {
            try {
              const order = await api("/orders", { method: "POST", body: { product_id: p.id, request_id: state.cart.requestId } });
              state.orders = null; state.acc.data = null;
              const paid = await api(`/orders/${order.id}/pay`, { method: "POST" });
              state.cart = null; haptic("ok"); renderOrder(paid);
            } catch (err) { if (err.banned) return; haptic("error"); toast(err.message); }
          }) }, "Подтвердить заказ"),
        el("button", { class: "btn btn-text", onclick: closeSheet }, "Отмена")));
  }

  function ordersScreen() {
    const head = el("section", { class: "greeting" }, el("div", { class: "eyebrow" }, "История"), el("h1", {}, "Заказы"));
    if (!state.orders) { loadOrders(); return [head, el("div", { class: "skeleton" })]; }
    if (!state.orders.items.length) {
      return [head, el("div", { class: "card empty" }, el("h3", {}, "Заказов пока нет"),
        el("p", {}, "Начните с коллекции Telegram Stars."),
        el("button", { class: "btn btn-ghost", onclick: () => setTab("catalog") }, "В каталог"))];
    }
    return [head, el("div", { class: "list" }, state.orders.items.map((o, i) =>
      el("button", { class: "card order", style: `animation-delay:${i * 40}ms`, onclick: () => openOrder(o.id) },
        el("div", { class: "title" }, o.title),
        el("div", { class: "sum" }, o.total_fmt),
        el("div", { class: "meta" }, `№ ${o.id} · ${fmtDate(o.created_at)}`),
        el("span", { class: `status ${o.status}` }, o.status_label))))];
  }

  function profileScreen() {
    const u = state.boot.user;
    const initial = (u.first_name || u.username || "V").trim().charAt(0).toUpperCase();
    const orders = state.orders ? state.orders.items : null;
    if (!orders) loadOrders();
    return [
      el("section", { class: "profile-head" },
        el("div", { class: "avatar" }, initial),
        el("div", {}, el("h2", {}, u.first_name || "Клиент"),
          el("div", { class: "muted" }, u.username ? "@" + u.username : "без username"))),
      el("div", { class: "card kv" },
        el("div", { class: "row" }, el("span", { class: "k" }, "Telegram ID"), el("span", { class: "v", id: "tg-id" }, String(u.telegram_id))),
        el("div", { class: "row" }, el("span", { class: "k" }, "Заказов"), el("span", { class: "v" }, orders ? String(state.orders.total) : "…")),
        el("div", { class: "row" }, el("span", { class: "k" }, "Выполнено"),
          el("span", { class: "v" }, orders ? String(orders.filter((o) => o.status === "completed").length) : "…"))),
      el("div", { class: "section-head" }, el("h3", {}, "Последние заказы"),
        el("button", { class: "link", onclick: () => setTab("orders") }, "Все")),
      orders && orders.length ? el("div", { class: "list" }, orders.slice(0, 3).map((o) =>
        el("button", { class: "card order", onclick: () => openOrder(o.id) },
          el("div", { class: "title" }, o.title), el("div", { class: "sum" }, o.total_fmt),
          el("div", { class: "meta" }, `№ ${o.id}`), el("span", { class: `status ${o.status}` }, o.status_label))))
        : el("p", { class: "muted" }, orders ? "Пока пусто." : ""),
      el("div", { class: "btn-row" },
        el("button", { class: "btn btn-ghost", onclick: backToBot }, "Вернуться в бота"),
        state.boot.support ? el("button", { class: "btn btn-text", onclick: () => openLink("https://t.me/" + state.boot.support.replace(/^@/, "")) }, "Поддержка") : null),
    ];
  }

  function render() {
    if (!state.boot || document.getElementById("banned")) return;
    const screens = { home: homeScreen, catalog: catalogScreen, orders: ordersScreen, profile: profileScreen };
    view(...screens[state.tab]());
  }

  async function loadOrders() {
    if (loadOrders.pending) return;
    loadOrders.pending = true;
    try { state.orders = await api("/orders"); } catch (e) { toast(e.message); state.orders = { total: 0, items: [] }; }
    loadOrders.pending = false;
    if (state.tab === "orders" || state.tab === "profile") render();
  }

  /* ---------- Sheet (cart / checkout / order status) ---------- */
  function openSheet(...nodes) {
    $("sheet").replaceChildren(el("div", { class: "grip" }), ...nodes.flat().filter((n) => n !== null && n !== undefined && n !== false));
    $("sheet").hidden = false;
    $("sheet-backdrop").hidden = false;
    if (tg && tg.BackButton) tg.BackButton.show();
  }
  function closeSheet() {
    stopPolling();
    $("sheet").hidden = true;
    $("sheet-backdrop").hidden = true;
    if (tg && tg.MainButton) tg.MainButton.hide();
    if (tg && tg.BackButton && state.tab === "home") tg.BackButton.hide();
  }
  const sheetOpen = () => !$("sheet").hidden;

  function openCart(pack) {
    haptic();
    const self = state.boot.user.username;
    // One cart = one request id: repeated taps on "Оформить" reuse it, so the backend returns the same order.
    if (!state.cart || state.cart.pack.stars !== pack.stars) {
      state.cart = { pack, requestId: uuid(), recipient: self || "", toSelf: !!self };
    }
    renderCart();
  }

  function renderCart(error) {
    const c = state.cart;
    const p = c.pack;
    const input = el("input", { class: "input", id: "recipient", placeholder: "@username", autocomplete: "off",
      autocapitalize: "off", spellcheck: "false", value: c.toSelf ? "" : c.recipient,
      oninput: (e) => { c.recipient = e.target.value; } });
    const segSelf = el("button", { class: c.toSelf ? "on" : "", disabled: !state.boot.user.username,
      onclick: () => { c.toSelf = true; c.recipient = state.boot.user.username; renderCart(); } }, "Себе");
    const segOther = el("button", { class: c.toSelf ? "" : "on",
      onclick: () => { c.toSelf = false; c.recipient = ""; renderCart(); } }, "Другому");
    openSheet(
      el("div", { class: "eyebrow" }, "Корзина"),
      el("h2", {}, p.stars.toLocaleString("ru-RU") + " Telegram Stars"),
      el("div", { class: "progress" }, el("span", { class: "on" }), el("span"), el("span")),
      el("div", { class: "field" }, el("label", {}, "Получатель"),
        el("div", { class: "seg" }, segSelf, segOther),
        c.toSelf ? el("p", { class: "hint" }, "Звёзды придут на @" + state.boot.user.username) : input),
      el("div", { class: "card kv", style: "margin-top:18px" },
        el("div", { class: "row" }, el("span", { class: "k" }, "Пакет"), el("span", { class: "v" }, p.stars + " Stars")),
        p.discount !== "0" && p.discount !== "0.00" ?
          el("div", { class: "row" }, el("span", { class: "k" }, "Без скидки"), el("span", { class: "v" }, p.amount_fmt)) : null,
        el("div", { class: "row total" }, el("span", { class: "k" }, "Итого"), el("span", { class: "v" }, p.total_fmt))),
      el("p", { class: "hint" }, "Итоговая сумма рассчитывается сервером при оформлении."),
      error ? el("p", { class: "error" }, error) : null,
      el("div", { class: "btn-row" },
        el("button", { class: "btn btn-gold", id: "confirm-order", disabled: !state.boot.payments.available,
          onclick: confirmOrder }, "Подтвердить заказ"),
        el("button", { class: "btn btn-text", onclick: closeSheet }, "Отмена")),
      state.boot.payments.available ? null : el("p", { class: "error" }, state.boot.payments.reason),
    );
  }

  async function guarded(btn, fn) {
    if (state.busy) return;
    state.busy = true;
    if (btn) btn.disabled = true;
    try { await fn(); } finally { state.busy = false; if (btn && btn.isConnected) btn.disabled = false; }
  }

  function confirmOrder(e) {
    const c = state.cart;
    const recipient = (c.toSelf ? state.boot.user.username : c.recipient || "").trim().replace(/^@/, "");
    if (!/^[A-Za-z][A-Za-z0-9_]{3,31}$/.test(recipient)) { haptic("error"); renderCart("Укажите корректный username получателя."); return; }
    return guarded(e.currentTarget, async () => {
      try {
        const order = await api("/orders", { method: "POST", body: { stars: c.pack.stars, recipient, request_id: c.requestId } });
        state.orders = null;
        const paid = await api(`/orders/${order.id}/pay`, { method: "POST" });
        state.cart = null;
        haptic("ok");
        renderOrder(paid);
      } catch (err) { if (err.banned) return; haptic("error"); renderCart(err.message); }
    });
  }

  async function openOrder(id) {
    haptic();
    try { renderOrder(await api(`/orders/${id}`)); } catch (e) { toast(e.message); }
  }

  const STEPS = { pending: 1, checking: 1, paid: 2, completed: 3 };
  function renderOrder(o) {
    stopPolling();
    const pay = o.payment;
    const pending = o.status === "pending";
    const step = STEPS[o.status] || 0;
    const body = [
      el("div", { class: "eyebrow" }, `Заказ № ${o.id}`),
      el("h2", {}, o.title),
      el("div", { class: "progress" }, [1, 2, 3].map((n) => el("span", { class: n <= step ? "on" : "" }))),
      el("div", { class: "card kv", style: "margin-top:14px" },
        el("div", { class: "row" }, el("span", { class: "k" }, "Статус"),
          el("span", { class: "v" }, pending ? el("span", { class: "pulse" }) : null, o.status_label)),
        o.recipient ? el("div", { class: "row" }, el("span", { class: "k" }, "Получатель"), el("span", { class: "v" }, "@" + o.recipient)) : null,
        o.product ? el("div", { class: "row" }, el("span", { class: "k" }, "Товар"), el("span", { class: "v" }, `${o.product.sku} · ${o.product.country}`)) : null,
        el("div", { class: "row" }, el("span", { class: "k" }, "Цена"), el("span", { class: "v" }, o.total_fmt)),
        pay && pay.pay_amount ? el("div", { class: "row" }, el("span", { class: "k" }, "К оплате"),
          el("span", { class: "v" }, `${pay.pay_amount} ${pay.pay_asset}`)) : null,
        pay && pay.rate ? el("div", { class: "row" }, el("span", { class: "k" }, "Курс xRocket"),
          el("span", { class: "v" }, `1 ${pay.pay_asset} = ${pay.rate} ₸`)) : null,
        el("div", { class: "row total" }, el("span", { class: "k" }, "Итого"), el("span", { class: "v" }, o.total_fmt))),
    ];
    const actions = [];
    if (pending && pay && pay.pay_url) {
      body.push(el("p", { class: "hint" }, (state.boot.payments.testnet ? "Тестовая оплата (xRocket Testnet). " : "") +
        "Оплатите счёт в @xRocket — статус обновится автоматически."));
      actions.push(el("button", { class: "btn btn-gold", id: "pay-btn", onclick: () => openLink(pay.pay_url) }, "Оплатить в xRocket"));
      actions.push(el("button", { class: "btn btn-ghost", onclick: (e) => refreshOrder(o.id, e.currentTarget, true) }, "Проверить оплату"));
    } else if (pending) {
      actions.push(el("button", { class: "btn btn-gold", onclick: (e) => guarded(e.currentTarget, async () => {
        try { renderOrder(await api(`/orders/${o.id}/pay`, { method: "POST" })); } catch (err) { toast(err.message); }
      }) }, "Перейти к оплате"));
    }
    if (o.status === "paid") body.push(el("p", { class: "hint" }, o.type === "account"
      ? `Оплата подтверждена. Номер заказа: ${o.id}. Менеджер свяжется с вами в Telegram для передачи заказа.`
      : "Оплата подтверждена. Звёзды отправляются через Fragment — мы уведомим вас в боте."));
    if (o.status === "completed") body.push(el("p", { class: "hint" }, "Заказ выполнен. Спасибо, что выбрали Vladik shop."));
    if (pending) actions.push(el("button", { class: "btn btn-text", onclick: (e) => guarded(e.currentTarget, async () => {
      try { renderOrder(await api(`/orders/${o.id}/cancel`, { method: "POST" })); state.orders = null; toast("Заказ отменён"); }
      catch (err) { toast(err.message); }
    }) }, "Отменить заказ"));
    actions.push(el("button", { class: "btn btn-text", onclick: () => { closeSheet(); state.orders = null; if (state.tab !== "home") render(); } }, "Закрыть"));
    openSheet(...body, el("div", { class: "btn-row" }, actions));
    if (pending && pay && pay.pay_url) startPolling(o.id);
  }

  async function refreshOrder(id, btn, manual) {
    const run = async () => {
      try {
        const o = await api(`/orders/${id}/refresh`, { method: "POST" });
        if (o.status !== "pending") { haptic("ok"); state.orders = null; renderOrder(o); }
        else if (manual) toast("Оплата пока не поступила");
      } catch (e) { if (manual) toast(e.message); }
    };
    return btn ? guarded(btn, run) : run();
  }
  function startPolling(id) {
    let n = 0;
    state.poll = setInterval(() => {
      if (!sheetOpen() || ++n > 60) return stopPolling();
      if (!state.busy) refreshOrder(id, null, false);
    }, 5000);
  }
  function stopPolling() { if (state.poll) clearInterval(state.poll); state.poll = null; }

  function openLink(url) {
    if (tg && /^https:\/\/t\.me\//.test(url) && tg.openTelegramLink) tg.openTelegramLink(url);
    else if (tg && tg.openLink) tg.openLink(url);
    else window.open(url, "_blank", "noopener");
  }
  function backToBot() { if (tg) tg.close(); }

  /* ---------- Access restricted (ban decided by the server only) ---------- */
  function showBanned(info) {
    stopPolling();
    state.boot = null;
    $("sheet").hidden = true;
    $("sheet-backdrop").hidden = true;
    $("tabbar").hidden = true;
    $("net-badge").hidden = true;
    if (tg && tg.BackButton) tg.BackButton.hide();
    let until = null;
    if (info.until) {
      const d = new Date(info.until);
      until = "до " + d.toLocaleDateString("ru-RU", { day: "numeric", month: "long", year: "numeric" }) + ", " +
        d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
    }
    const lock = document.createElementNS(svgNS, "svg");
    lock.setAttribute("viewBox", "0 0 24 24");
    lock.setAttribute("class", "ban-icon");
    const p = document.createElementNS(svgNS, "path");
    p.setAttribute("d", "M7 10V7a5 5 0 0 1 10 0v3M5.5 10h13v11h-13zM12 14v3");
    lock.append(p);
    view(el("section", { class: "banned", id: "banned" },
      lock,
      el("div", { class: "eyebrow" }, "Vladik shop"),
      el("h1", {}, "Доступ ограничен"),
      el("p", { class: "muted" }, info.permanent ? "Администрация ограничила ваш доступ к магазину."
        : "Ваш доступ к магазину временно приостановлен администрацией."),
      el("div", { class: "card kv" },
        info.reason ? el("div", { class: "row" }, el("span", { class: "k" }, "Причина"), el("span", { class: "v", id: "ban-reason" }, info.reason)) : null,
        el("div", { class: "row" }, el("span", { class: "k" }, "Срок"),
          el("span", { class: "v", id: "ban-until" }, info.permanent ? "Бессрочно" : (until || "—")))),
      el("p", { class: "hint" }, "Ваши заказы и платежи сохранены. Если вы считаете это ошибкой, напишите в поддержку."),
      el("div", { class: "btn-row" }, el("button", { class: "btn btn-ghost", onclick: backToBot }, "Вернуться в бота"))));
  }

  /* ---------- Boot ---------- */
  async function boot() {
    if (tg) {
      tg.ready();
      tg.expand();
      try { tg.setHeaderColor("#0a0b0a"); tg.setBackgroundColor("#0a0b0a"); tg.setBottomBarColor && tg.setBottomBarColor("#0a0b0a"); } catch (_) {}
      tg.BackButton.onClick(() => { if (sheetOpen()) closeSheet(); else setTab("home"); });
    }
    document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => { haptic(); setTab(b.dataset.tab); }));
    $("sheet-backdrop").addEventListener("click", closeSheet);
    view(el("div", { class: "skeleton" }), el("div", { class: "skeleton", style: "margin-top:12px" }));
    if (!tg || !tg.initData) {
      view(el("div", { class: "card empty" }, el("h3", {}, "Откройте магазин в Telegram"),
        el("p", {}, "Vladik shop работает как Mini App внутри Telegram-бота.")));
      return;
    }
    try {
      state.boot = await api("/bootstrap");
    } catch (e) {
      if (e.banned) return;
      view(el("div", { class: "card empty" }, el("h3", {}, "Не удалось загрузить магазин"), el("p", {}, e.message),
        el("button", { class: "btn btn-ghost", onclick: boot }, "Повторить")));
      return;
    }
    $("net-badge").hidden = !(state.boot.payments.testnet && state.boot.payments.available);
    setTab("home");
  }
  boot();
})();
