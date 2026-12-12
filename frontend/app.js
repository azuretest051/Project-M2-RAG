/* HDFC MF Facts — Stitch-aligned chat UI wired to the Phase 2/3 API. */
(function () {
  "use strict";

  var EXAMPLES = [
    "What is the expense ratio of HDFC Large Cap Fund – Direct Growth?",
    "What is the minimum SIP amount for HDFC Mid Cap Fund – Direct Growth?",
    "What is the exit load for HDFC Small Cap Fund – Direct Growth?"
  ];

  // Mirrors backend/pii_patterns.py (defense in depth — server still enforces).
  var PII_PATTERNS = {
    PAN: /\b[A-Z]{5}[0-9]{4}[A-Z]\b/i,
    Aadhaar: /\b\d{4}\s?\d{4}\s?\d{4}\b/,
    "account number": /(?<!\d)\d{9,18}(?!\d)/,
    OTP: /\b(?:otp|one[-\s]?time(?:\s+password)?|verification\s+code)\b[^.\n]{0,20}\b\d{4,8}\b|\b\d{4,8}\b[^.\n]{0,20}\b(?:otp|one[-\s]?time(?:\s+password)?|verification\s+code)\b/i,
    email: /\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b/i,
    phone: /(?<!\d)(?:\+?91[-\s]?)?[6-9]\d{9}(?!\d)|(?<!\d)(?:\+?91[-\s]?)?[6-9]\d{2}[-\s]?\d{3}[-\s]?\d{4}(?!\d)/
  };

  var STORAGE_KEY = "mf-faq-active-thread";
  var URL_RE = /https?:\/\/[^\s)>\]]+/g;
  var FOOTER_RE = /\n?\s*Last updated from sources:\s*(\S+)\s*$/i;
  var SOURCE_RE = /\s*Source:\s*(https?:\/\/[^\s)>\]]+)/i;

  var ICONS = {
    chat: '<svg class="t-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M5 5h14a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H9l-4 3v-3H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2Z" stroke="currentColor" stroke-width="1.6"/></svg>',
    doc: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M7 3h7l5 5v13a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1Z" stroke="currentColor" stroke-width="1.6"/><path d="M14 3v5h5M9 13h6M9 17h4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>',
    external: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M14 5h5v5M19 5 10 14M11 5H6a1 1 0 0 0-1 1v12a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    arrow: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    gavel: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="m14 4 6 6M9 9l6 6M3 21l7-7M13 5l2-2 4 4-2 2" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    shield: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 2 4 5v6c0 5 3.4 9.4 8 11 4.6-1.6 8-6 8-11V5l-8-3Z" stroke="currentColor" stroke-width="1.6"/><path d="m9 12 2 2 4-4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>'
  };

  var state = {
    threads: [],
    activeId: null,
    messages: [],
    busy: false,
    ready: true,
    loadToken: 0
  };

  var $ = function (id) { return document.getElementById(id); };
  var els = {
    sidebar: $("sidebar"), scrim: $("scrim"), menuBtn: $("menu-btn"),
    newThread: $("new-thread"), threadList: $("thread-list"), title: $("thread-title"),
    health: $("health-banner"), messages: $("messages"), form: $("chat-form"),
    input: $("chat-input"), send: $("send-btn"), pii: $("pii-warning")
  };

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function detectPII(text) {
    return Object.keys(PII_PATTERNS).filter(function (k) { return PII_PATTERNS[k].test(text); });
  }

  function api(path, options) {
    options = options || {};
    var init = { method: options.method || "GET", headers: {} };
    if (options.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.body);
    }
    return fetch(path, init).then(function (res) {
      return res.text().then(function (raw) {
        var data = null;
        try { data = raw ? JSON.parse(raw) : null; } catch (e) { /* non-JSON */ }
        if (!res.ok) {
          var detail = data && data.detail;
          throw new Error(typeof detail === "string" ? detail : "Request failed (" + res.status + ")");
        }
        return data;
      });
    }, function () {
      throw new Error("Can’t reach the server. Is the API running?");
    });
  }

  function relTime(iso) {
    var then = Date.parse(iso);
    if (isNaN(then)) return "";
    var mins = Math.round((Date.now() - then) / 60000);
    if (mins < 1) return "just now";
    if (mins < 60) return mins + "m ago";
    var hrs = Math.round(mins / 60);
    if (hrs < 24) return hrs + "h ago";
    var days = Math.round(hrs / 24);
    if (days === 1) return "Yesterday";
    if (days < 7) return days + "d ago";
    return new Date(then).toLocaleDateString();
  }

  function appendLinkified(parent, text) {
    var last = 0, m;
    URL_RE.lastIndex = 0;
    while ((m = URL_RE.exec(text)) !== null) {
      var url = m[0].replace(/[.,;:!?]+$/, "");
      if (m.index > last) parent.appendChild(document.createTextNode(text.slice(last, m.index)));
      parent.appendChild(link(url, url));
      last = m.index + url.length;
      URL_RE.lastIndex = last;
    }
    if (last < text.length) parent.appendChild(document.createTextNode(text.slice(last)));
  }

  function link(url, label) {
    var a = el("a", null, label);
    a.href = url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  }

  function prettyUrl(url) {
    try {
      var u = new URL(url);
      return u.hostname.replace(/^www\./, "") + (u.pathname !== "/" ? u.pathname : "");
    } catch (e) { return url; }
  }

  function setBusy(busy) {
    state.busy = busy;
    var disabled = busy || !state.ready;
    els.input.disabled = disabled;
    els.send.disabled = disabled;
    renderChipState();
  }

  function renderChipState() {
    Array.prototype.forEach.call(els.messages.querySelectorAll(".chip, .example"), function (c) {
      c.disabled = state.busy || !state.ready;
    });
  }

  function renderThreads() {
    els.threadList.textContent = "";
    if (!state.threads.length) {
      els.threadList.appendChild(el("div", "thread-empty", "No chats yet. Ask a question to start one."));
      return;
    }
    state.threads.forEach(function (t) {
      var btn = el("button", "thread-item" + (t.id === state.activeId ? " active" : ""));
      btn.type = "button";
      btn.insertAdjacentHTML("beforeend", ICONS.chat);
      var meta = el("div", "t-meta");
      meta.appendChild(el("span", "t-title", t.title || "New chat"));
      meta.appendChild(el("span", "t-time", relTime(t.updated_at)));
      btn.appendChild(meta);
      if (t.id === state.activeId) btn.setAttribute("aria-current", "true");
      btn.addEventListener("click", function () { switchThread(t.id); closeSidebar(); });
      els.threadList.appendChild(btn);
    });
  }

  function renderTitle() {
    var t = state.threads.filter(function (x) { return x.id === state.activeId; })[0];
    els.title.textContent = t ? t.title : "New chat";
  }

  function renderWelcome() {
    var box = el("div", "welcome");
    box.appendChild(el("h2", null, "Ask a fact about HDFC schemes"));
    box.appendChild(el("p", null,
      "Answers expense ratio, exit load, min SIP, lock-in, riskometer, benchmark, and statement downloads — with one official citation each."));
    var list = el("div", "examples");
    EXAMPLES.forEach(function (q) {
      var b = el("button", "example");
      b.type = "button";
      b.disabled = state.busy || !state.ready;
      b.appendChild(el("span", "example-q", q));
      var ask = el("span", "example-ask");
      ask.appendChild(document.createTextNode("Ask"));
      ask.insertAdjacentHTML("beforeend", ICONS.arrow);
      b.appendChild(ask);
      b.addEventListener("click", function () { send(q); });
      list.appendChild(b);
    });
    box.appendChild(list);
    return box;
  }

  function badgeFor(intent, isError) {
    var map = {
      ADVISORY: { label: "Out-of-scope / No investment advice", icon: ICONS.gavel, cls: "" },
      OUT_OF_SCOPE: { label: "Out-of-scope / No investment advice", icon: ICONS.gavel, cls: "" },
      PII: { label: "PII Protected", icon: ICONS.shield, cls: "tertiary" },
      PERFORMANCE: { label: "Factsheet", icon: ICONS.doc, cls: "tertiary" },
      CLARIFY: { label: "Quick question", icon: ICONS.chat, cls: "tertiary" }
    };
    var info = isError ? { label: "Error", icon: ICONS.gavel, cls: "" } : map[intent];
    if (!info) return null;
    var badge = el("div", "badge");
    var iconWrap = el("span", "badge-dot" + (info.cls ? " " + info.cls : ""));
    iconWrap.insertAdjacentHTML("beforeend", info.icon);
    badge.appendChild(iconWrap);
    badge.appendChild(document.createTextNode(info.label));
    return badge;
  }

  function assistantBubble(m, isLast) {
    var intent = m.intent || "";
    var isRefusal = intent === "ADVISORY" || intent === "OUT_OF_SCOPE" || intent === "PII";
    var isClarify = intent === "CLARIFY";
    var bubble = el("div",
      "bubble" +
      (isRefusal ? " refusal" : "") +
      (isClarify ? " clarify" : "") +
      (m._error ? " error" : "")
    );

    var badge = badgeFor(intent, !!m._error);
    if (badge) bubble.appendChild(badge);

    var content = m.content || "";
    var dateText = m.source_date || null;
    var footer = FOOTER_RE.exec(content);
    if (footer) { dateText = dateText || footer[1]; content = content.replace(FOOTER_RE, ""); }

    var citation = m.citation_url || null;
    var sourceMatch = SOURCE_RE.exec(content);
    if (sourceMatch) {
      citation = citation || sourceMatch[1];
      content = content.replace(SOURCE_RE, "");
    }
    content = content.trim();

    var body = el("div", "body");
    appendLinkified(body, content);
    bubble.appendChild(body);

    // Clarification: chips only — no citation/footer (Phase 3 Path E/F).
    if (isClarify && isLast && m.clarify_options && m.clarify_options.length) {
      var chips = el("div", "chips");
      m.clarify_options.forEach(function (opt) {
        var chip = el("button", "chip", opt.label);
        chip.type = "button";
        chip.disabled = state.busy || !state.ready;
        chip.addEventListener("click", function () { send(opt.query); });
        chips.appendChild(chip);
      });
      bubble.appendChild(chips);
    } else if (!isClarify && (citation || dateText)) {
      var citeRow = el("div", "cite-row");
      if (citation && content.indexOf(citation) === -1) {
        var a = el("a", "cite");
        a.href = citation;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.insertAdjacentHTML("beforeend", ICONS.doc);
        a.appendChild(document.createTextNode("Source: " + prettyUrl(citation)));
        a.insertAdjacentHTML("beforeend", ICONS.external);
        citeRow.appendChild(a);
      } else if (citation) {
        citeRow.appendChild(el("span", "footer-date", ""));
      }
      if (dateText) citeRow.appendChild(el("span", "footer-date", "Last updated from sources: " + dateText));
      bubble.appendChild(citeRow);
    }

    if (m._retry) {
      var retry = el("button", "btn retry", "Retry");
      retry.type = "button";
      retry.addEventListener("click", function () { removeLocalErrors(); send(m._retry); });
      bubble.appendChild(retry);
    }
    return bubble;
  }

  function renderMessages(opts) {
    opts = opts || {};
    els.messages.textContent = "";
    if (!state.messages.length && !opts.typing) {
      els.messages.appendChild(renderWelcome());
      return;
    }
    var stream = el("div", "stream");
    var lastIdx = state.messages.length - 1;
    state.messages.forEach(function (m, i) {
      var row = el("div", "msg " + (m.role === "user" ? "user" : "assistant"));
      if (m.role === "user") {
        var b = el("div", "bubble");
        b.textContent = m.content;
        row.appendChild(b);
      } else {
        row.appendChild(assistantBubble(m, i === lastIdx && !opts.typing));
      }
      stream.appendChild(row);
    });
    if (opts.typing) {
      var t = el("div", "msg assistant");
      var tb = el("div", "bubble");
      var dots = el("div", "typing");
      dots.setAttribute("aria-label", "Assistant is typing");
      dots.appendChild(el("span")); dots.appendChild(el("span")); dots.appendChild(el("span"));
      tb.appendChild(dots);
      t.appendChild(tb);
      stream.appendChild(t);
    }
    els.messages.appendChild(stream);
    els.messages.scrollTop = els.messages.scrollHeight;
  }

  function removeLocalErrors() {
    state.messages = state.messages.filter(function (m) { return !m._error; });
  }

  function showHealth(message, isError) {
    if (!message) { els.health.hidden = true; return; }
    els.health.hidden = false;
    els.health.className = "banner " + (isError ? "banner-error" : "banner-warn");
    els.health.textContent = message;
  }

  function refreshThreads() {
    return api("/api/threads").then(function (data) {
      state.threads = (data && data.threads) || [];
      renderThreads();
      renderTitle();
    }).catch(function () { /* keep prior list; health banner covers outages */ });
  }

  function switchThread(id) {
    if (id === state.activeId && state.messages.length) return;
    state.activeId = id;
    state.messages = [];
    hidePII();
    var token = ++state.loadToken;
    if (id) localStorage.setItem(STORAGE_KEY, id); else localStorage.removeItem(STORAGE_KEY);
    renderThreads(); renderTitle(); renderMessages();
    if (!id) return;
    api("/api/threads/" + encodeURIComponent(id) + "/messages").then(function (data) {
      if (token !== state.loadToken || id !== state.activeId) return;
      state.messages = (data && data.messages) || [];
      renderMessages();
    }).catch(function (err) {
      if (token !== state.loadToken) return;
      state.messages = [{ role: "assistant", content: err.message, _error: true }];
      renderMessages();
    });
  }

  function newChat() {
    state.loadToken++;
    state.activeId = null;
    state.messages = [];
    localStorage.removeItem(STORAGE_KEY);
    hidePII();
    renderThreads(); renderTitle(); renderMessages();
    els.input.focus();
    closeSidebar();
  }

  function ensureThread() {
    if (state.activeId) return Promise.resolve(state.activeId);
    return api("/api/threads", { method: "POST", body: {} }).then(function (t) {
      state.activeId = t.id;
      localStorage.setItem(STORAGE_KEY, t.id);
      return t.id;
    });
  }

  function send(text) {
    text = (text || "").trim();
    if (!text || state.busy || !state.ready) return;

    var hits = detectPII(text);
    if (hits.length) {
      showPII(hits);
      return;
    }
    hidePII();

    setBusy(true);
    ensureThread().then(function (threadId) {
      state.messages.push({ role: "user", content: text });
      renderMessages({ typing: true });
      return api("/api/threads/" + encodeURIComponent(threadId) + "/messages", {
        method: "POST", body: { message: text }
      }).then(function (reply) {
        if (state.activeId !== threadId) return;
        state.messages.push(reply);
        renderMessages();
      }).catch(function (err) {
        if (state.activeId !== threadId) return;
        state.messages.push({ role: "assistant", content: err.message, _error: true, _retry: text });
        renderMessages();
      });
    }).catch(function (err) {
      state.messages.push({ role: "assistant", content: err.message, _error: true, _retry: text });
      renderMessages();
    }).then(function () {
      setBusy(false);
      els.input.value = "";
      autosize();
      els.input.focus();
      return refreshThreads();
    });
  }

  function showPII(categories) {
    els.pii.hidden = false;
    els.pii.textContent =
      "Looks like your message contains personal details (" + categories.join(", ") +
      "). Please remove them — I only need a scheme name and a factual topic.";
  }
  function hidePII() { els.pii.hidden = true; }

  function checkHealth() {
    return api("/api/health").then(function (h) {
      state.ready = !!(h && h.index_ready);
      if (!state.ready) {
        showHealth("The answer index isn’t ready yet. Build it with “python -m ingestion.run --from-processed” and refresh.", false);
      } else {
        showHealth(null);
      }
    }).catch(function (err) {
      state.ready = false;
      showHealth(err.message, true);
    }).then(function () { setBusy(state.busy); });
  }

  function autosize() {
    els.input.style.height = "auto";
    els.input.style.height = Math.min(els.input.scrollHeight, 140) + "px";
    els.input.style.overflowY = els.input.scrollHeight > 140 ? "auto" : "hidden";
  }
  function openSidebar() {
    els.sidebar.classList.add("open"); els.scrim.hidden = false;
    els.menuBtn.setAttribute("aria-expanded", "true");
  }
  function closeSidebar() {
    els.sidebar.classList.remove("open"); els.scrim.hidden = true;
    els.menuBtn.setAttribute("aria-expanded", "false");
  }

  els.form.addEventListener("submit", function (e) {
    e.preventDefault();
    send(els.input.value);
  });
  els.input.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      send(els.input.value);
    }
  });
  els.input.addEventListener("input", function () {
    autosize();
    var hits = detectPII(els.input.value);
    if (hits.length) showPII(hits); else hidePII();
  });
  els.newThread.addEventListener("click", newChat);
  els.menuBtn.addEventListener("click", openSidebar);
  els.scrim.addEventListener("click", closeSidebar);

  renderMessages();
  checkHealth().then(refreshThreads).then(function () {
    var saved = localStorage.getItem(STORAGE_KEY);
    if (saved && state.threads.some(function (t) { return t.id === saved; })) switchThread(saved);
    else renderThreads();
  });
})();
