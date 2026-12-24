/*
 * The admin panel (admin.html): sign in with the admin password (ADMIN_TOKEN), then
 *   Dashboard            frequent questions, when people ask (hour, weekday, day), answer times, ratings
 *   Unanswered questions remove unwanted ones, or answer them: the answer is chunked and indexed like a website page
 *   Your answers         edit or delete them
 *   Visitors             download the Excel file of names and mobile numbers
 * The password is kept for this browser tab only (sessionStorage). Everything is built with DOM
 * methods, never innerHTML, so questions typed by visitors cannot inject markup.
 */
(function () {
  "use strict";

  const base = ((window.ARIVAZHAI_CONFIG && window.ARIVAZHAI_CONFIG.apiBaseUrl) || "").replace(/\/+$/, "");
  const KEY = "arivazhai-admin";
  const $ = (selector, root) => (root || document).querySelector(selector);
  const $$ = (selector, root) => [...(root || document).querySelectorAll(selector)];
  const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  let token = "";
  try {
    token = window.sessionStorage.getItem(KEY) || "";
  } catch (e) {
    /* storage blocked: sign in each time */
  }

  // the same icon shapes as the chat (Material Design, Apache 2.0), in the colour of the text
  const ICONS = {
    thumbUp: "M1 21h4V9H1v12zm22-11a2 2 0 0 0-2-2h-6.31l.95-4.57.03-.32c0-.41-.17-.79-.44-1.06L14.17 1 7.59 7.59C7.22 7.95 7 8.45 7 9v10a2 2 0 0 0 2 2h9c.83 0 1.54-.5 1.84-1.22l3.02-7.05c.09-.23.14-.47.14-.73v-2z",
    thumbDown: "M15 3H6c-.83 0-1.54.5-1.84 1.22l-3.02 7.05c-.09.23-.14.47-.14.73v2a2 2 0 0 0 2 2h6.31l-.95 4.57-.03.32c0 .41.17.79.44 1.06L9.83 23l6.59-6.59c.36-.36.58-.86.58-1.41V5a2 2 0 0 0-2-2zm4 0v12h4V3h-4z",
    check: "M9 16.17 4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z",
    file: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zm-1 7V3.5L18.5 9zM8 13h8v2H8zm0 4h5v2H8z",
    checkCircle: "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm-2 15-5-5 1.41-1.41L10 14.17l7.59-7.59L19 8l-9 9z",
  };

  function icon(name, size) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", String(size || 16));
    svg.setAttribute("height", String(size || 16));
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    svg.setAttribute("class", "inline-block shrink-0");
    const path = document.createElementNS(ns, "path");
    path.setAttribute("fill", "currentColor");
    path.setAttribute("d", ICONS[name]);
    svg.append(path);
    return svg;
  }

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([key, value]) => {
      if (value == null || value === false) return;
      if (key === "text") node.textContent = value;
      else if (key === "class") node.className = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? "" : value);
    });
    [].concat(children || []).forEach((child) => child != null && node.append(child));
    return node;
  }

  async function call(path, options) {
    const response = await fetch(base + path, {
      ...(options || {}),
      headers: { "Content-Type": "application/json", Authorization: "Bearer " + token, ...((options && options.headers) || {}) },
    });
    if (response.status === 401) {
      signOut("Please sign in again.");
      throw new Error("signed out");
    }
    if (!response.ok) {
      let detail = "";
      try {
        detail = (await response.json()).detail;
      } catch (e) {
        /* not JSON */
      }
      throw new Error(typeof detail === "string" && detail ? detail : "The server said " + response.status + ".");
    }
    return response;
  }
  const getJson = async (path) => (await call(path)).json();

  function toast(text, ms) {
    const box = $(".admin-toast");
    box.textContent = text;
    box.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => (box.hidden = true), ms || 4000);
  }

  const when = (iso) => {
    if (!iso) return "";
    const date = new Date(iso);
    return isNaN(date) ? iso : date.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
  };

  // ------------------------------------------------------------------ signing in
  function signedIn(value) {
    document.body.classList.toggle("is-admin", value);
  }

  function signOut(message) {
    token = "";
    try {
      window.sessionStorage.removeItem(KEY);
    } catch (e) {
      /* fine */
    }
    signedIn(false);
    $(".admin-login__status").textContent = message || "";
    $("#admin-password").focus();
  }

  $(".admin-login").addEventListener("submit", async (event) => {
    event.preventDefault();
    const status = $(".admin-login__status");
    const button = $(".admin-login button");
    token = $("#admin-password").value.trim();
    if (!token) {
      status.textContent = "Please enter the admin password.";
      return;
    }
    button.disabled = true;
    status.textContent = "";
    try {
      const response = await fetch(base + "/api/admin/check", { headers: { Authorization: "Bearer " + token } });
      if (response.status === 503) throw new Error("The admin panel is switched off: set ADMIN_TOKEN in the server's .env and restart it.");
      if (response.status === 429) throw new Error("Too many attempts. Please wait a minute.");
      if (!response.ok) throw new Error("Wrong password.");
      try {
        window.sessionStorage.setItem(KEY, token);
      } catch (e) {
        /* this tab only */
      }
      $("#admin-password").value = "";
      signedIn(true);
      loadAll();
    } catch (err) {
      token = "";
      status.textContent = err.message === "Failed to fetch" ? "Cannot reach the server." : err.message;
    } finally {
      button.disabled = false;
    }
  });
  $(".admin-signout").addEventListener("click", () => signOut(""));

  // ------------------------------------------------------------------ tabs
  function showTab(tab) {
    $$(".admin-tab").forEach((t) => {
      const on = t === tab;
      t.setAttribute("aria-selected", String(on));
      t.tabIndex = on ? 0 : -1;
      $("#" + t.getAttribute("aria-controls")).hidden = !on;
    });
  }
  $$(".admin-tab").forEach((tab, index, tabs) => {
    tab.addEventListener("click", () => {
      showTab(tab);
      tab.scrollIntoView({ block: "nearest", inline: "nearest" }); // the row scrolls sideways on phones
    });
    tab.addEventListener("keydown", (event) => {
      const step = /^Arrow(Right|Down)$/.test(event.key) ? 1 : /^Arrow(Left|Up)$/.test(event.key) ? -1 : 0;
      if (!step) return;
      event.preventDefault(); // the menu is a column on wide screens: Up and Down move in it, not the page
      const next = tabs[(index + step + tabs.length) % tabs.length];
      next.focus();
      showTab(next);
    });
  });

  // ------------------------------------------------------------------ dashboard
  function tile(label, value, note) {
    return el("div", { class: "admin-card flex flex-col gap-1.5 max-phone:!p-4" }, [
      el("span", { class: "text-[0.8125rem] font-medium text-muted", text: label }),
      el("span", { class: "text-[1.75rem] leading-tight font-semibold tracking-[-0.02em] text-ink", text: value == null ? "–" : String(value) }),
      note ? el("span", { class: "inline-flex flex-wrap items-center gap-1 text-[0.8125rem] leading-snug text-muted" }, typeof note === "string" ? [note] : note) : null,
    ]);
  }

  /** A single-series column chart: one hue, thin columns from one baseline, hover/focus tooltip, a table view. */
  function columnChart(figure, title, labels, values, describe) {
    figure.textContent = "";
    const max = Math.max(1, ...values);
    const total = values.reduce((a, b) => a + b, 0);
    const tip = $(".admin-tip");
    const plot = el("div", { class: "admin-plot", role: "img", "aria-label": title + ": " + total + " questions in all" });
    values.forEach((value, i) => {
      const label = describe(labels[i], value);
      const column = el("button", { type: "button", class: "admin-col", "aria-label": label, "data-value": String(value) }, [
        el("span", { class: "admin-bar", style: "height:" + (value ? Math.max(2, (100 * value) / max) : 0) + "%" }),
      ]);
      const show = () => {
        const box = column.getBoundingClientRect();
        tip.textContent = label;
        tip.hidden = false;
        tip.style.left = Math.min(window.innerWidth - tip.offsetWidth - 8, Math.max(8, box.left + box.width / 2 - tip.offsetWidth / 2)) + "px";
        tip.style.top = Math.max(8, box.top - tip.offsetHeight - 8) + "px";
      };
      const hide = () => (tip.hidden = true);
      column.addEventListener("mouseenter", show);
      column.addEventListener("focus", show);
      column.addEventListener("mouseleave", hide);
      column.addEventListener("blur", hide);
      plot.append(column);
    });
    const step = Math.ceil(labels.length / 8); // axis labels that never collide; every second one on phones
    const axis = el("div", { class: "admin-axis", "aria-hidden": "true" },
      labels.map((l, i) => el("span", { class: labels.length > 7 && (i / step) % 2 ? "max-phone:invisible" : null, text: i % step === 0 ? String(l) : "" })));
    const table = el("details", { class: "mt-4 text-[0.8125rem]" }, [
      el("summary", { class: "w-fit cursor-pointer font-medium text-navy hover:underline", text: "Show as a table" }),
      el("table", { class: "admin-table mt-2" }, [
        el("thead", null, el("tr", null, [el("th", { text: "When" }), el("th", { text: "Questions" })])),
        el("tbody", null, labels.map((l, i) => el("tr", null, [el("td", { text: String(l) }), el("td", { text: String(values[i]) })]))),
      ]),
    ]);
    figure.append(
      el("figcaption", { class: "admin-h2", text: title }),
      el("p", { class: "m-0 mb-4 text-[0.8125rem] text-muted", text: total ? "Peak: " + describe(labels[values.indexOf(Math.max(...values))], max) : "No questions in this period yet." }),
      el("div", { class: "admin-chart" }, [
        el("div", { class: "admin-scale", "aria-hidden": "true" }, [el("span", { text: String(max) }), el("span", { text: "0" })]),
        el("div", { class: "min-w-0 flex-1" }, [plot, axis]),
      ]),
      table,
    );
  }

  const hourLabel = (h) => (h % 12 === 0 ? 12 : h % 12) + (h < 12 ? " AM" : " PM");

  function questionsTable(rows, columns) {
    if (!rows.length) return el("p", { class: "admin-lead", text: "Nothing yet." });
    return el("table", { class: "admin-table w-full" }, [
      el("thead", null, el("tr", null, columns.map((c) => el("th", { text: c[0], class: c[2] || "" })))),
      el("tbody", null, rows.map((row) => el("tr", null, columns.map((c) => el("td", { text: c[1](row), class: c[2] || "" }))))),
    ]);
  }

  let board = null; // the figures on screen: sorting needs no new request

  /** The dashboard's question list: the most asked, or the newest. */
  function renderTop() {
    const newest = $(".admin-top-sort").value === "newest";
    $("#top-title").textContent = newest ? "Newest questions" : "Most frequent questions";
    $(".admin-top").replaceChildren(questionsTable(newest ? board.newest_questions : board.top_questions, [
      ["Question", (r) => r.question],
      ["Asked", (r) => String(r.count), "text-right tabular-nums"],
      ["Last asked", (r) => when(r.last_asked), "whitespace-nowrap max-phone:whitespace-normal"],
    ]));
  }

  async function loadDashboard() {
    const days = $(".admin-days").value;
    const data = await getJson("/api/admin/dashboard?days=" + days);
    board = data;
    const t = data.totals;
    $(".admin-tiles").replaceChildren(
      tile("Questions", t.questions, "last " + data.days + " days"),
      tile("Today", t.today),
      tile("Last 7 days", t.last_7_days),
      tile("Answered", t.answered_share == null ? null : t.answered_share + "%", "from the website or your answers"),
      tile("Waiting for an answer", t.unanswered_open, "questions the website does not cover"),
      tile("Visitors", t.users, "signed in with name and number"),
      tile("Answer time", t.avg_seconds == null ? null : t.avg_seconds + " s", t.median_seconds == null ? "" : "median " + t.median_seconds + " s"),
      tile("Helpful / not helpful", t.helpful + " / " + t.not_helpful, [icon("thumbUp", 14), "/", icon("thumbDown", 14), "under the answers"]),
    );
    columnChart($('[data-chart="by_hour"]'), "When people ask: hour of the day (" + data.timezone + ")",
      data.by_hour.map((_, h) => hourLabel(h)), data.by_hour, (l, v) => l + ": " + v + " question" + (v === 1 ? "" : "s"));
    columnChart($('[data-chart="by_weekday"]'), "Day of the week", WEEKDAYS, data.by_weekday,
      (l, v) => l + ": " + v + " question" + (v === 1 ? "" : "s"));
    columnChart($('[data-chart="daily"]'), "Questions per day",
      data.daily.map((d) => new Date(d.date + "T00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" })),
      data.daily.map((d) => d.count), (l, v) => l + ": " + v + " question" + (v === 1 ? "" : "s"));
    renderTop();
    $(".admin-down").replaceChildren(questionsTable(data.not_helpful, [
      ["Question", (r) => r.question],
      ["What was wrong", (r) => r.comment || "–"],
      ["When", (r) => when(r.at), "whitespace-nowrap max-phone:whitespace-normal"],
    ]));
    $('[data-count="unanswered"]').textContent = t.unanswered_open ? String(t.unanswered_open) : "";
    $(".admin-users-count").textContent = t.users + " visitor" + (t.users === 1 ? "" : "s") + " so far.";
    renderUnanswered();
  }

  // ------------------------------------------------------------------ unanswered questions and answers
  function renderUnanswered() {
    const rows = $(".admin-unanswered-sort").value === "newest" ? board.unanswered_newest : board.unanswered;
    const list = $(".admin-unanswered");
    list.replaceChildren();
    if (!rows.length) {
      list.append(el("p", { class: "admin-card admin-lead flex items-center gap-2" }, [icon("checkCircle", 20), "No unanswered questions: every question so far has an answer."]));
      return;
    }
    rows.forEach((row) => {
      list.append(el("div", { class: "admin-card flex flex-wrap items-center gap-3 !px-5 !py-4" + (row.answered ? " opacity-70" : "") }, [
        el("div", { class: "min-w-0 flex-1 max-phone:w-full max-phone:flex-none" }, [
          el("p", { class: "m-0 font-medium text-ink", dir: "auto", text: row.question }),
          el("p", { class: "m-0 mt-0.5 text-[0.8125rem] text-muted", text: "Asked " + row.count + " time" + (row.count === 1 ? "" : "s") + " · last " + when(row.last_asked) }),
        ]),
        row.answered
          ? el("span", { class: "inline-flex items-center gap-1 rounded-md bg-[#e6f4ea] px-2.5 py-1 text-[0.8125rem] font-semibold text-[#1e5e2f]" }, [icon("check"), "Answered"])
          : el("button", { type: "button", class: "admin-btn admin-btn--main",
                           text: "Answer", onclick: () => openEditor({ question: row.question, resolves: [row.question] }) }),
        el("button", { type: "button", class: "admin-btn admin-btn--danger", "aria-label": "Remove: " + row.question,
                       text: "Remove", onclick: () => removeUnanswered(row) }),
      ]));
    });
  }

  async function removeUnanswered(row) {
    if (!window.confirm("Remove this question from the list?\n\n" + row.question +
                        (row.answered ? "\n\nYour answer to it stays." : ""))) return;
    try {
      await call("/api/admin/unanswered/remove", { method: "POST", body: JSON.stringify({ question: row.question }) });
      toast("Question removed.");
    } catch (err) {
      if (err.message === "signed out") return;
      toast(err.message);
    }
    loadAll();
  }

  async function loadAnswers() {
    const answers = await getJson("/api/admin/answers");
    const list = $(".admin-answers");
    list.replaceChildren();
    if (!answers.length) {
      list.append(el("p", { class: "admin-card admin-lead", text: "No answers yet. Answer a question from the Unanswered questions tab, or add one here." }));
      return;
    }
    answers.forEach((entry) => {
      list.append(el("article", { class: "admin-card flex flex-col gap-2" }, [
        el("h2", { class: "admin-h2 !m-0", dir: "auto", text: entry.question }),
        el("p", { class: "m-0 max-w-[75ch] text-[0.9375rem] whitespace-pre-line", dir: "auto", text: entry.answer }),
        el("div", { class: "flex flex-wrap items-center gap-2 text-[0.8125rem] text-muted" }, [
          el("span", { text: "Updated " + when(entry.updated_at) }),
          el("button", { type: "button", class: "admin-btn ml-auto",
                         text: "Edit", onclick: () => openEditor(entry) }),
          el("button", { type: "button", class: "admin-btn admin-btn--danger",
                         text: "Delete", onclick: () => removeAnswer(entry) }),
        ]),
      ]));
    });
  }

  let editing = null;
  function openEditor(entry) {
    editing = entry || {};
    const dialog = $(".admin-editor");
    $("#editor-title").textContent = editing.id ? "Edit the answer" : "Answer a question";
    $("#editor-question").value = editing.question || "";
    $("#editor-answer").value = editing.answer || "";
    $(".admin-editor__status").textContent = "";
    if (dialog.showModal) dialog.showModal();
    else dialog.setAttribute("open", "");
    (editing.question ? $("#editor-answer") : $("#editor-question")).focus();
  }
  const closeEditor = () => ($(".admin-editor").close ? $(".admin-editor").close() : $(".admin-editor").removeAttribute("open"));
  $(".admin-editor__cancel").addEventListener("click", closeEditor);
  $(".admin-new").addEventListener("click", () => openEditor(null));

  /** After saving: Arivazhai chunks and indexes the answer in the background; say when it is live. */
  async function followIndexing(jobId) {
    if (!jobId || jobId === "queued") {
      toast("Saved. Arivazhai will learn it as soon as the current update finishes.", 6000);
      return;
    }
    toast("Saved. Arivazhai is learning it (splitting into passages and indexing)…", 60000);
    for (let i = 0; i < 120; i++) {
      await new Promise((r) => setTimeout(r, 1500));
      let job;
      try {
        job = await getJson("/api/admin/jobs/" + encodeURIComponent(jobId));
      } catch (e) {
        return;
      }
      if (job.state === "finished") {
        toast("Ready: Arivazhai now uses it.", 5000);
        return;
      }
      if (job.state === "failed") {
        toast("Saved, but indexing failed: " + (job.error || "see the server log") + ".", 10000);
        return;
      }
    }
  }

  $(".admin-editor form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const question = $("#editor-question").value.trim();
    const answer = $("#editor-answer").value.trim();
    const status = $(".admin-editor__status");
    if (question.length < 3 || !answer) {
      status.textContent = "Please write both the question and the answer.";
      return;
    }
    const button = $('.admin-editor button[type="submit"]');
    button.disabled = true;
    try {
      const body = JSON.stringify({ question: question, answer: answer, resolves: editing.resolves || [] });
      const response = await call(editing.id ? "/api/admin/answers/" + encodeURIComponent(editing.id) : "/api/admin/answers",
                                  { method: editing.id ? "PUT" : "POST", body: body });
      const saved = await response.json();
      closeEditor();
      loadAll();
      followIndexing(saved.indexing);
    } catch (err) {
      if (err.message !== "signed out") status.textContent = err.message;
    } finally {
      button.disabled = false;
    }
  });

  async function removeAnswer(entry) {
    if (!window.confirm("Delete this answer? Arivazhai will stop giving it.\n\n" + entry.question)) return;
    try {
      const saved = await (await call("/api/admin/answers/" + encodeURIComponent(entry.id), { method: "DELETE" })).json();
      loadAll();
      followIndexing(saved.indexing);
    } catch (err) {
      if (err.message !== "signed out") toast(err.message);
    }
  }

  // ------------------------------------------------------------------ uploaded files
  const sizeText = (bytes) => (bytes >= 1048576 ? (bytes / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(bytes / 1024)) + " KB");

  async function loadFiles() {
    const files = await getJson("/api/admin/files");
    const list = $(".admin-files");
    list.replaceChildren();
    if (!files.length) {
      list.append(el("p", { class: "admin-card admin-lead", text: "No files yet." }));
      return;
    }
    files.forEach((entry) => {
      list.append(el("article", { class: "admin-card flex flex-wrap items-center gap-3 !px-5 !py-4" }, [
        el("span", { class: "grid size-10 shrink-0 place-items-center rounded-lg bg-[#eef0fb] text-navy" }, [icon("file", 22)]),
        el("div", { class: "min-w-0 flex-1 basis-[190px]" }, [
          el("p", { class: "m-0 font-medium break-words text-ink", text: entry.name }),
          el("p", { class: "m-0 mt-0.5 text-[0.8125rem] text-muted",
                    text: entry.type.toUpperCase() + " · " + sizeText(entry.size) + " · " + (entry.words || 0) + " words · added " + when(entry.uploaded_at) }),
        ]),
        el("a", { class: "admin-btn no-underline",
                  href: base + "/api/files/" + encodeURIComponent(entry.id), target: "_blank", rel: "noopener noreferrer", text: "Open" }),
        el("button", { type: "button", class: "admin-btn admin-btn--danger",
                       text: "Delete", onclick: () => removeFile(entry) }),
      ]));
    });
  }

  /** One file at a time, so each says how it went (a scanned PDF, a duplicate, too large…). */
  async function upload(files) {
    const status = $(".admin-upload__status");
    let lastJob = null;
    for (const file of files) {
      status.className = "admin-upload__status m-0 text-[0.875rem] text-muted";
      status.textContent = "Uploading " + file.name + "…";
      try {
        const response = await call("/api/admin/files?name=" + encodeURIComponent(file.name), {
          method: "POST", body: file, headers: { "Content-Type": "application/octet-stream" },
        });
        lastJob = (await response.json()).indexing;
        status.textContent = "Added " + file.name + ".";
      } catch (err) {
        if (err.message === "signed out") return;
        status.className = "admin-upload__status m-0 text-[0.875rem] text-danger-text";
        status.textContent = file.name + ": " + err.message;
        if (files.length === 1) return;
      }
    }
    loadFiles();
    if (lastJob) followIndexing(lastJob);
  }

  const fileInput = $(".admin-file-input");
  fileInput.addEventListener("change", () => {
    const chosen = [...fileInput.files];
    fileInput.value = ""; // the same file can be chosen again after fixing it
    if (chosen.length) upload(chosen);
  });
  const drop = $(".admin-drop");
  ["dragenter", "dragover"].forEach((type) => drop.addEventListener(type, (event) => {
    event.preventDefault();
    drop.classList.add("is-over");
  }));
  ["dragleave", "drop"].forEach((type) => drop.addEventListener(type, () => drop.classList.remove("is-over")));
  drop.addEventListener("drop", (event) => {
    event.preventDefault();
    const dropped = [...(event.dataTransfer ? event.dataTransfer.files : [])];
    if (dropped.length) upload(dropped);
  });

  async function removeFile(entry) {
    if (!window.confirm("Delete this file? Arivazhai will stop using it.\n\n" + entry.name)) return;
    try {
      const saved = await (await call("/api/admin/files/" + encodeURIComponent(entry.id), { method: "DELETE" })).json();
      loadFiles();
      followIndexing(saved.indexing);
    } catch (err) {
      if (err.message !== "signed out") toast(err.message);
    }
  }

  // ------------------------------------------------------------------ reset the dashboard
  $(".admin-reset").addEventListener("click", async () => {
    const sure = window.confirm(
      "Reset the dashboard?\n\nThe question counts, the unanswered questions and the ratings start again from zero. " +
      "The old records are kept in an archive folder on the server. Your answers, files and the visitors list stay.");
    if (!sure) return;
    try {
      await call("/api/admin/reset-dashboard", { method: "POST" });
      toast("The dashboard starts from zero.", 5000);
      loadAll();
    } catch (err) {
      if (err.message !== "signed out") toast(err.message);
    }
  });

  // ------------------------------------------------------------------ visitors
  $(".admin-download").addEventListener("click", async () => {
    const status = $(".admin-download__status");
    status.textContent = "Preparing the file…";
    try {
      const blob = await (await call("/api/admin/users.xlsx")).blob();
      const url = URL.createObjectURL(blob);
      const link = el("a", { href: url, download: "arivazhai-users-" + new Date().toISOString().slice(0, 10) + ".xlsx" });
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
      status.textContent = "Downloaded.";
    } catch (err) {
      if (err.message !== "signed out") status.textContent = err.message;
    }
  });

  // ------------------------------------------------------------------ start
  async function loadAll() {
    try {
      await Promise.all([loadDashboard(), loadAnswers(), loadFiles()]);
    } catch (err) {
      if (err.message !== "signed out") toast("Could not load: " + err.message, 8000);
    }
  }
  $(".admin-days").addEventListener("change", loadAll);
  $(".admin-top-sort").addEventListener("change", () => board && renderTop());
  $(".admin-unanswered-sort").addEventListener("change", () => board && renderUnanswered());
  $(".admin-refresh").addEventListener("click", loadAll);

  showTab($(".admin-tab"));
  if (token) {
    signedIn(true);
    loadAll();
  }
})();
