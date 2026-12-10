/* LCS STELLAR launch console — no external libraries, works offline. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const CFG = window.TS || { hold_s: 1.5, countdown_s: 10 };
  const S = window.STELLAR.status;   // shared helpers from shell.js
  let lastEventId = 0, state = null, failCount = 0;
  let countdownEnd = null;           // performance.now() ms at T-0
  let tZero = null;                  // server time of T-0 of the current / last sequence
  let launchCount = 0, flashUntil = 0;
  let clockOffset = 0;               // server_time - Date.now()/1000
  let editSlots = false, lastResult = null, firstRender = true;

  const escH = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  // T- text: mm:ss, or h:mm:ss / days for a planned launch far away
  const tminusText = (sec) => {
    sec = Math.max(0, Math.ceil(sec));
    const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60), x = sec % 60;
    const p2 = (n) => String(n).padStart(2, "0");
    return "T−" + (d ? `${d}d ${p2(h)}:${p2(m)}:${p2(x)}` : h ? `${h}:${p2(m)}:${p2(x)}` : `${p2(m)}:${p2(x)}`);
  };
  const plannedLabel = (t) => new Date(t * 1000).toLocaleString([], { hour12: false, weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const mmss = (sec) => { sec = Math.max(0, sec | 0); return String(Math.floor(sec / 60)).padStart(2, "0") + ":" + String(sec % 60).padStart(2, "0"); };

  async function api(path, body) {
    const opt = body === undefined ? { method: "POST" } :
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
    try {
      const r = await fetch(path, opt);
      const j = await r.json();
      if (!j.ok) toast(j.error || "Refused");
      return j;
    } catch (e) { toast("Server not reachable"); return { ok: false }; }
  }
  function toast(msg) {
    const t = document.createElement("div");
    t.className = "toast"; t.textContent = msg;
    document.body.appendChild(t);
    setTimeout(() => t.remove(), 3500);
  }

  // ---------------- polling ----------------
  async function poll() {
    try {
      const r = await fetch(`/api/state?events_after=${lastEventId}`, { cache: "no-store" });
      state = await r.json();
      failCount = 0;
      $("offline").hidden = true;
      render(state);
    } catch (e) {
      if (++failCount > 3) { $("offline").hidden = false; document.body.dataset.state = "OFFLINE"; }
    }
    setTimeout(poll, 100);
  }

  function render(s) {
    const t = s.telemetry, ign = s.ignition, rec = s.recorder;
    clockOffset = s.server_time - Date.now() / 1000;

    S.pill($("pill-ign"), ign.physical ? "Launch" : "Launch (sim)", ign.state, S.ignClass(ign.state));
    S.pill($("pill-rec"), "Rec", rec.active ? `${rec.elapsed_s}s` : "Off", rec.active ? "rec" : "");
    S.announce(ign.state, ign);
    document.body.dataset.state = ign.state;

    // ---- program picture ----
    Program.render($("program"), s.layout, s.cameras, editSlots, soundOpts(s));
    document.querySelectorAll(".seg.lay").forEach((b) => b.classList.toggle("on", b.dataset.mode === s.layout.mode));
    const shown = s.cameras.filter((c) => c.status !== "DISABLED");
    const live = shown.filter((c) => c.status === "LIVE").length;
    $("no-cams").hidden = shown.length > 0;
    $("cams-note").textContent = shown.length ? `${live} of ${shown.length} live` : "";
    $("rec-flag").hidden = !rec.active;
    if (rec.active) $("rec-time").textContent = mmss(rec.elapsed_s);
    renderAudience(s.audience_urls || []);
    renderScreen(s.screen);
    $("link-detail").textContent = t.port_error ? t.port_error
      : t.link === "OFFLINE" ? `Waiting for the ESP32 (this PC listens on port ${t.port}).` : "";

    // ---- launch control ----
    $("ign-state").textContent = ign.state;
    $("ign-mode").textContent = S.mode(ign);
    $("ign-mode").className = "mode-tag " + (ign.physical ? "live" : "sim");
    $("kv-cd").textContent = `${ign.countdown_s} s`;
    $("kv-hold").textContent = `${Number(CFG.hold_s).toFixed(1)} s`;
    $("kv-pulse").textContent = `${ign.pulse_ms} ms`;
    const hw = ign.hardware;
    let hwText = "";
    if (!ign.physical) hwText = "Simulation: no relay switches.";
    else if (!hw.module) hwText = "The ESP32 relays are not answering.";
    else if (hw.pins === null) hwText = "The ESP32 firmware has one relay only. Upload the new firmware (Firmware page).";
    $("ign-hw").textContent = hwText;
    $("ign-hw").className = "ign-hw" + (ign.physical && hwText ? " bad" : "");
    $("btn-arm").textContent = ign.state === "SAFE" ? "ARM" : "DISARM";
    $("btn-arm").disabled = !(ign.state === "SAFE" || ign.state === "ARMED");
    $("pins-state").textContent = !ign.physical ? "" : hw.pins === null ? "" : ign.pins_synced ? "Pins on ESP32 ✓" : "Pins not sent";
    $("pins-state").className = ign.physical && hw.pins !== null && !ign.pins_synced ? "warnt" : "";

    if (ign.state === "COUNTDOWN" && ign.t_minus !== null) countdownEnd = performance.now() + ign.t_minus * 1000;
    else countdownEnd = null;
    tZero = ign.t_zero;
    const launched = ign.pads.filter((p) => p.launches.length).length;
    if (launched > launchCount) flashUntil = performance.now() + 1500;
    launchCount = launched;

    renderPads(ign);
    renderStrip($("padstrip"), ign.pads, ign);

    let note = "", noteCls = "muted";
    if (ign.state === "ARMED" && ign.arm_remaining_s !== null) { note = `Disarms by itself in ${ign.arm_remaining_s} s if nothing happens.`; noteCls = "warn"; }
    else if (ign.state === "SAFE" && ign.physical && t.link !== "LIVE") { note = "ARM needs the ESP32 connected."; noteCls = "warn"; }
    else if (ign.state === "SAFE" && ign.last_abort_reason) {
      const who = ign.last_abort_reason === "operator ABORT" ? "by the operator" : ign.last_abort_reason;
      const at = ign.last_abort_t ? " at " + new Date(ign.last_abort_t * 1000).toLocaleTimeString([], { hour12: false }) : "";
      note = `Last abort: ${who}${at}.`;
    }
    $("ign-note").textContent = note;
    $("ign-note").className = "small ign-note " + noteCls;
    if (performance.now() < flashUntil) S.flash("LIFTOFF", "fire"); else S.clearFx();

    // ---- recorder ----
    const busy = ign.state === "COUNTDOWN" || ign.state === "LAUNCHING";
    $("btn-rec").textContent = rec.active ? "Stop" : "Start";
    document.body.classList.toggle("recording", rec.active);
    $("btn-rec").disabled = rec.active && busy;
    $("rec-session").textContent = rec.active ? rec.session : "";
    $("rec-detail").textContent = rec.active
      ? `Recording ${mmss(rec.elapsed_s)}` + (rec.auto_stop_pending ? ". Stops by itself shortly." : ".")
      : "Starts by itself at countdown.";
    renderResult(rec.last);

    renderSystems(s);
    if (!armModal.hidden) renderArmFacts(s);
    renderEvents(s.events);
    firstRender = false;
  }

  // ---------------- rockets (rail) ----------------
  const STATUS_WORD = { READY: "Ready", "NO PIN": "No pin · not in the sequence", SCHEDULED: "Waiting", NEXT: "Next", LAUNCHED: "Launched" };
  const tplus = (d) => "T+" + (Math.round(d * 10) / 10).toString().replace(/\.0$/, "") + " s";
  function renderPads(ign) {
    const ol = $("pads");
    const key = ign.pads.map((p) => p.name).join("|");
    if (ol.dataset.key !== key) {
      ol.dataset.key = key;
      ol.innerHTML = ign.pads.map((p) =>
        `<li class="pad" data-pad="${p.index}">` +
        `<span class="pad-n">${String(p.index + 1).padStart(2, "0")}</span>` +
        `<div class="pad-id"><b>${escH(p.name)}</b><span class="pad-sub"></span></div>` +
        `<span class="pad-t"></span></li>`).join("");
      $("relaytest").innerHTML = ign.pads.map((p) => `<button class="small" data-test="${p.index}">Click ${escH(p.name)}</button>`).join("");
    }
    ign.pads.forEach((p) => {
      const li = ol.children[p.index];
      li.dataset.status = p.status;
      const pin = !ign.physical ? "Simulation" : p.pin >= 0 ? `GPIO ${p.pin}` : "No pin";
      li.querySelector(".pad-sub").textContent = p.status === "NO PIN" ? STATUS_WORD["NO PIN"] : `${pin} · ${STATUS_WORD[p.status] || p.status}`;
      li.querySelector(".pad-t").textContent = p.ready ? tplus(p.delay_s) : "–";
    });
    const btn = $("btn-launch");
    btn.disabled = ign.state !== "ARMED" || !ign.sequence.length;
    btn.title = ign.state !== "ARMED" ? "ARM first" : "Press and hold (or hold Enter): countdown, then every rocket at its time";
    document.querySelectorAll("#relaytest button").forEach((b) => {
      const p = ign.pads[+b.dataset.test];
      b.disabled = ign.state !== "SAFE" || !p || !p.ready;
    });
    $("btn-sync").disabled = ign.state !== "SAFE" || !ign.physical;
  }

  // stage lower-third: one entry per rocket
  function renderStrip(ol, pads, ign) {
    const key = pads.map((p) => p.name).join("|");
    if (ol.dataset.key !== key) {
      ol.dataset.key = key;
      ol.innerHTML = pads.map((p) => `<li data-pad="${p.index}"><span class="ps-n">${String(p.index + 1).padStart(2, "0")}</span><b>${escH(p.name)}</b><span class="ps-s"></span></li>`).join("");
    }
    pads.forEach((p) => {
      const li = ol.children[p.index];
      li.dataset.status = p.status;
      li.querySelector(".ps-s").textContent = p.status === "LAUNCHED" ? "Launched" : p.status === "NO PIN" ? "Standby"
        : p.status === "NEXT" ? `Next · ${tplus(p.delay_s)}` : tplus(p.delay_s);
    });
  }

  // ---------------- audience link ----------------
  let audKey = "";
  function renderAudience(urls) {
    const key = urls.join(" ");
    if (key === audKey) return;
    audKey = key;
    const el = $("audience");
    if (!urls.length) { el.innerHTML = `<span class="muted">Audience screen: <a href="/live" target="_blank" rel="noopener">open on this PC</a> (no network found for other screens)</span>`; return; }
    el.innerHTML = `<span class="muted">Audience screen</span> ` +
      urls.map((u) => `<a href="${escH(u)}" target="_blank" rel="noopener" class="aud-url">${escH(u.replace("http://", ""))}</a>`).join(" ") +
      ` <button class="textbtn" id="aud-copy" title="Copy the address">Copy</button>`;
    $("aud-copy").addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(urls[0]); toast("Address copied: " + urls[0]); } catch (e) { toast(urls[0]); }
    });
  }

  // ---------------- last session ----------------
  function renderResult(L) {
    const box = $("result");
    if (!L) { box.hidden = true; return; }
    box.hidden = false;
    if (lastResult === L.session) return;
    const isNew = !firstRender;
    lastResult = L.session;
    const n = (L.launches || []).length;
    $("r-tag").textContent = n ? `${n} launch${n > 1 ? "es" : ""}` : "No launch";
    $("r-tag").className = "result-tag " + (n ? "fired" : "idle");
    $("r-session").textContent = new Date(L.stopped || L.started).toLocaleString([], { hour12: false, dateStyle: "medium", timeStyle: "short" });
    $("r-launches").innerHTML = (L.launches || []).map((x) =>
      `<li><b>${escH(x.rocket)}</b><span>${new Date(x.time).toLocaleTimeString([], { hour12: false })}</span></li>`).join("") +
      `<li class="muted">${(L.cameras || []).length} camera video${(L.cameras || []).length === 1 ? "" : "s"} · ${escH(L.session)}</li>`;
    if (isNew) { box.classList.remove("fresh"); void box.offsetWidth; box.classList.add("fresh"); }
  }
  $("r-open").addEventListener("click", () => api("/api/session/open"));

  // ---------------- events ----------------
  function renderEvents(list) {
    if (!list.length) return;
    const ol = $("events");
    for (const e of list) {
      lastEventId = Math.max(lastEventId, e.id);
      const li = document.createElement("li");
      li.className = e.level;
      const time = new Date(e.t * 1000).toLocaleTimeString([], { hour12: false });
      li.innerHTML = `<span class="t">${time}</span><span class="s">${escH(e.source)}</span><span class="m"></span>`;
      li.lastChild.textContent = String(e.message).replace(/\S*[\\/](\d{8}_\d{6})\b/g, "$1");
      ol.prepend(li);
    }
    while (ol.children.length > 300) ol.lastChild.remove();
  }

  // ---------------- systems bar ----------------
  const SHORT = { ESP32: "ESP", Relays: "RLY", Simulation: "SIM" };
  function chip(el, text, cls, title, short) {
    const sh = short || SHORT[text] || text.slice(0, 5);
    el.innerHTML = `<span class="f"></span><span class="s"></span>`;
    el.firstChild.textContent = text; el.lastChild.textContent = sh;
    el.className = "chip " + cls; el.title = title || text;
  }
  function renderSystems(s) {
    const t = s.telemetry, ign = s.ignition, hw = ign.hardware;
    if (t.port_error) chip($("chip-net"), "ESP32", "bad", t.port_error);
    else if (t.link === "LIVE") chip($("chip-net"), "ESP32", "ok", `Connected from ${t.remote}`);
    else if (t.link === "STALE") chip($("chip-net"), "ESP32", "warn", "Connected, not answering");
    else chip($("chip-net"), "ESP32", ign.physical ? "bad" : "", "ESP32 not connected. Run the system check.");
    if (!ign.physical) chip($("chip-ign"), "Simulation", "warn", "Launch control is in simulation: no relay switches");
    else if (!hw.module) chip($("chip-ign"), "Relays", "bad", "The ESP32 relays are not answering");
    else if (hw.pins === null || !ign.pins_synced) chip($("chip-ign"), "Relays", "warn", hw.pins === null ? "Old firmware: one relay only" : "Pins on the ESP32 differ from Settings");
    else chip($("chip-ign"), "Relays", "ok", `ESP32 relays: ${hw.state}`);
    const box = $("chip-cams");
    const cams = s.cameras.filter((c) => c.status !== "DISABLED");
    if (box.childElementCount !== cams.length) {
      box.innerHTML = "";
      for (const c of cams) { const e = document.createElement("button"); e.id = "chip-cam-" + c.id; box.appendChild(e); }
    }
    for (const c of cams) chip($("chip-cam-" + c.id), c.name, c.status === "LIVE" ? "ok" : "bad", c.error || c.status, "CAM");
    const h = s.hardware, he = $("chip-hw");
    he.hidden = !h || !h.report;
    if (h && h.report) {
      if (h.no_code) chip(he, `${h.no_code} new device${h.no_code > 1 ? "s" : ""}`, "warn", `${h.no_code} connected with no code`, `HW ${h.no_code}`);
      else if (h.missing) chip(he, `${h.missing} missing`, "bad", `${h.missing} used in code but not answering`, `HW ${h.missing}`);
      else chip(he, "Hardware", "ok", "Everything connected is used by the code", "HW");
    }
  }
  document.querySelector(".systems").addEventListener("click", (e) => { const c = e.target.closest("button.chip"); if (c) openCheck(); });

  // ---------------- layout controls ----------------
  document.querySelectorAll(".seg.lay").forEach((b) => b.addEventListener("click", () => api("/api/layout", { mode: b.dataset.mode })));
  $("btn-slots").addEventListener("click", () => {
    editSlots = !editSlots;
    $("btn-slots").classList.toggle("on", editSlots);
    $("btn-slots").setAttribute("aria-pressed", editSlots);
    $("program")._key = null;            // rebuild with / without the pickers
    if (state) Program.render($("program"), state.layout, state.cameras, editSlots, soundOpts(state));
  });
  // camera sound: the chosen camera plays on this console and on the audience screens
  const clicked = () => !navigator.userActivation || navigator.userActivation.hasBeenActive;
  function soundOpts(s) {
    return { choice: s.screen && s.screen.audio, allowed: clicked(), buttons: true };
  }
  $("program").addEventListener("click", (e) => {
    const b = e.target.closest(".slot-sound");
    if (!b || !state) return;
    api("/api/screen", { audio: b.classList.contains("on") ? "off" : b.dataset.cam });
  });
  document.addEventListener("pointerdown", () => {
    setTimeout(() => { if (state) Program.applySound($("program"), state.layout, state.cameras, state.screen && state.screen.audio, clicked()); }, 0);
  });
  $("program").addEventListener("change", (e) => {
    const sel = e.target.closest("select.slot-pick");
    if (!sel || !state) return;
    const slots = [...state.layout.slots];
    const want = sel.value || null, i = +sel.dataset.slot;
    const j = slots.indexOf(want);
    if (want && j >= 0 && j !== i) slots[j] = slots[i];   // camera already shown elsewhere: swap
    slots[i] = want;
    api("/api/layout", { slots });
  });

  // ---------------- modals ----------------
  let modalReturn = null;
  function openModal(m, focusSel) {
    modalReturn = document.activeElement;
    m.hidden = false;
    const f = (focusSel && m.querySelector(focusSel)) || m.querySelector("button, input, a");
    if (f) f.focus();
  }
  function closeModal(m) { m.hidden = true; if (modalReturn && modalReturn.focus) modalReturn.focus(); }
  const openModalEl = () => document.querySelector(".modal:not([hidden])");
  document.addEventListener("keydown", (e) => {
    const m = openModalEl();
    if (!m || e.key !== "Tab") return;
    const items = [...m.querySelectorAll("button:not([disabled]), input, a[href]")];
    if (!items.length) return;
    const first = items[0], last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  });

  // ---------------- system check ----------------
  const checkModal = $("check-modal");
  async function openCheck() {
    if (checkModal.hidden) openModal(checkModal, "#check-close");
    $("check-list").innerHTML = '<li class="muted">Checking network, ESP32, firewall, cameras… (a few seconds)</li>';
    $("check-summary").textContent = ""; $("check-fw").hidden = true;
    let j;
    try { j = await (await fetch("/api/check", { cache: "no-store" })).json(); }
    catch (e) { $("check-list").innerHTML = '<li class="muted">Server not reachable.</li>'; return; }
    $("check-summary").textContent = "· " + j.summary;
    $("check-list").innerHTML = j.checks.map((c) =>
      `<li class="${c.status}"><span class="st">${c.status}</span><div><b>${escH(c.name)}</b>` +
      `<div class="d">${escH(c.detail)}</div>${c.fix ? `<div class="fix">${escH(c.fix)}</div>` : ""}</div></li>`).join("");
    $("check-fw").hidden = !j.checks.some((c) => c.id === "firewall" && (c.status === "FAIL" || c.status === "WARN"));
  }
  $("btn-check").addEventListener("click", openCheck);
  $("check-again").addEventListener("click", openCheck);
  $("check-close").addEventListener("click", () => closeModal(checkModal));
  $("check-fw").addEventListener("click", async () => {
    $("check-fw").disabled = true;
    $("check-summary").textContent = "· Accept the Windows prompt…";
    const j = await api("/api/check/fix-firewall");
    $("check-fw").disabled = false;
    if (j.ok) toast(j.message);
    openCheck();
  });

  // ---------------- bench ----------------
  $("relaytest").addEventListener("click", async (e) => {
    const b = e.target.closest("button[data-test]");
    if (!b) return;
    const j = await api("/api/launch/test", { pad: +b.dataset.test });
    if (j.ok) $("relay-note").textContent = `${b.textContent.replace("Click ", "")} relay clicked.`;
  });
  $("btn-sync").addEventListener("click", async () => { const j = await api("/api/launch/sync-pins"); if (j.ok) toast("Pins sent to the ESP32"); });
  // ---------------- clock + countdown (60 fps) ----------------
  function frame() {
    const ign = state && state.ignition;
    const now = Date.now() / 1000 + clockOffset;
    const rem = ign && state.planned_t ? state.planned_t - now : null;
    // top: time left to the planned launch (current time when none is set)
    $("clock").textContent = rem !== null ? tminusText(Math.max(rem, ign.countdown_s)) : new Date().toLocaleTimeString([], { hour12: false });
    const lower = document.querySelector(".stage .lower");
    let show = false;
    if (countdownEnd !== null) {
      show = true;
      const left = (countdownEnd - performance.now()) / 1000;
      $("countdown").textContent = left > 0 ? "T−" + mmss(Math.ceil(left)) : "T+00:00";
      $("tminus").textContent = left > 0 ? "T−" + left.toFixed(1) : "T+0";
      $("t-label").textContent = "Launch sequence · Countdown";
    } else if (ign && tZero !== null && ign.state === "LAUNCHING") {
      show = true;
      const t = Math.max(0, now - tZero);
      $("countdown").textContent = "T+" + mmss(t);
      $("tminus").textContent = "T+" + t.toFixed(1);
      const next = ign.pad !== null ? ign.pads[ign.pad] : null;
      $("t-label").textContent = performance.now() < flashUntil ? "Liftoff"
        : next ? `Next · ${next.name} at ${tplus(next.delay_s)}` : "Mission time";
    } else if (ign) {
      $("tminus").textContent = "";
      const reached = rem !== null && rem <= ign.countdown_s && !launchCount;
      if (ign.state === "ARMED" || reached) {
        show = true;
        $("countdown").textContent = "T−" + mmss(ign.countdown_s);
        $("t-label").textContent = reached ? (ign.state === "ARMED" ? "Hold · press LAUNCH" : "Hold · ARM, then LAUNCH")
          : "Armed · hold LAUNCH to start";
      }
    }
    // the big timer shows only after ARM or once the planned time is reached
    if (lower) lower.classList.toggle("gone", !show);
    requestAnimationFrame(frame);
  }

  // ---------------- audience screen: videos or live ----------------
  let scrKey = "";
  const mb = (n) => n >= 1e9 ? (n / 1e9).toFixed(1) + " GB" : Math.max(1, Math.round(n / 1e6)) + " MB";
  function renderScreen(sc) {
    if (!sc) return;
    $("scr-clips").classList.toggle("on", sc.source === "clips");
    $("scr-live").classList.toggle("on", sc.source === "live");
    $("scr-now").textContent = sc.source === "live" ? "On air: live" : sc.playlist.length ? `On air: ${sc.playlist.length} video${sc.playlist.length > 1 ? "s" : ""} · loop` : "No video ticked";
    $("scr-now").className = sc.source === "live" ? "livet" : "";
    const key = JSON.stringify(sc.files);
    if (key === scrKey) return;
    scrKey = key;
    $("clips").innerHTML = sc.files.length ? sc.files.map((f, i) =>
      `<li data-name="${escH(f.name)}"><label><input type="checkbox" data-c="on"${f.on ? " checked" : ""}><span class="cn">${escH(f.name)}</span></label>` +
      `<span class="cs">${mb(f.size)}</span>` +
      `<button class="textbtn" data-c="up" title="Move up"${i ? "" : " disabled"}>↑</button>` +
      `<button class="textbtn" data-c="down" title="Move down"${i < sc.files.length - 1 ? "" : " disabled"}>↓</button>` +
      `<button class="textbtn" data-c="del" title="Remove from this PC">✕</button></li>`).join("")
      : `<li class="empty">No videos yet. Add MP4 videos from this PC.</li>`;
  }
  const clipNames = () => [...$("clips").querySelectorAll("li[data-name]")].map((li) => li.dataset.name);
  $("scr-clips").addEventListener("click", () => api("/api/screen", { source: "clips" }));
  $("scr-live").addEventListener("click", () => api("/api/screen", { source: "live" }));
  $("clips").addEventListener("change", (e) => {
    if (e.target.dataset.c !== "on") return;
    api("/api/screen", { playlist: [...$("clips").querySelectorAll("li[data-name]")].filter((li) => li.querySelector("input").checked).map((li) => li.dataset.name) });
  });
  $("clips").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    const name = b.closest("li").dataset.name, names = clipNames(), i = names.indexOf(name);
    if (b.dataset.c === "del") {
      if (confirmDel !== name) { confirmDel = name; b.textContent = "Remove?"; setTimeout(() => { confirmDel = null; scrKey = ""; }, 3000); return; }
      confirmDel = null; api("/api/media/remove", { name });
    } else {
      const j = b.dataset.c === "up" ? i - 1 : i + 1;
      [names[i], names[j]] = [names[j], names[i]];
      api("/api/screen", { order: names });
    }
  });
  let confirmDel = null;
  $("clip-file").addEventListener("change", () => {
    const files = [...$("clip-file").files];
    if (!files.length) return;
    const fd = new FormData();
    files.forEach((f) => fd.append("file", f));
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/media/upload");
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) $("clip-note").textContent = `Copying… ${Math.round(e.loaded / e.total * 100)}%`; };
    xhr.onload = () => {
      let j = {}; try { j = JSON.parse(xhr.responseText); } catch (e) { /* */ }
      $("clip-note").textContent = j.ok ? "" : (j.error || "Could not add the video");
      $("clip-file").value = "";
    };
    xhr.onerror = () => { $("clip-note").textContent = "Server not reachable"; };
    xhr.send(fd);
  });

  // ---------------- ARM ----------------
  const armModal = $("arm-modal"), checks = armModal.querySelectorAll(".chk");
  function renderArmFacts(s) {
    const t = s.telemetry, ign = s.ignition;
    const cams = s.cameras.filter((c) => c.status !== "DISABLED");
    const live = cams.filter((c) => c.status === "LIVE").length;
    const ready = ign.pads.filter((p) => p.ready);
    const facts = [
      [!ign.physical || t.link === "LIVE", ign.physical ? (t.link === "LIVE" ? "ESP32 connected" : "ESP32 not connected") : "Simulation: no relay will switch"],
      [ready.length > 0, ready.length ? "Sequence: " + ign.sequence.map((i) => `${ign.pads[i].name} ${tplus(ign.pads[i].delay_s)}`).join(", ") : "No rocket has a fire pin"],
      [!ign.physical || ign.pins_synced, ign.physical ? (ign.pins_synced ? "Pins on the ESP32 match Settings" : "Pins on the ESP32 differ from Settings") : "Pins: simulation"],
      [live === cams.length && cams.length > 0, cams.length ? `Cameras live: ${live} of ${cams.length}` : "No camera turned on"],
      [true, s.recorder.active ? "Recording is running" : "Recording starts by itself at countdown"],
    ];
    $("arm-facts").innerHTML = facts.map(([ok, txt]) => `<li class="${ok ? "ok" : "warn"}">${escH(txt)}</li>`).join("");
    $("arm-mode").textContent = S.mode(ign);
    $("arm-mode").className = "mode-tag " + (ign.physical ? "live" : "sim");
    $("arm-confirm").textContent = ign.physical ? "ARM live relays" : "ARM simulation";
  }
  $("btn-arm").addEventListener("click", () => {
    if (state && state.ignition.state === "ARMED") { api("/api/launch/disarm"); return; }
    checks.forEach((c) => (c.checked = false));
    $("arm-confirm").disabled = true;
    if (state) renderArmFacts(state);
    openModal(armModal, ".chk");
  });
  checks.forEach((c) => c.addEventListener("change", () => { $("arm-confirm").disabled = ![...checks].every((x) => x.checked); }));
  $("arm-cancel").addEventListener("click", () => closeModal(armModal));
  $("arm-confirm").addEventListener("click", async () => { closeModal(armModal); await api("/api/launch/arm"); });

  // ---------------- hold to launch (one button for the whole sequence) ----------------
  const launchBtn = $("btn-launch"), holdFill = $("hold-fill");
  let holdStart = null, holdRaf = 0;
  function holdTick() {
    if (holdStart === null) return;
    const held = (performance.now() - holdStart) / 1000;
    holdFill.style.width = Math.min(100, (held / CFG.hold_s) * 100) + "%";
    if (held >= CFG.hold_s) { holdCancel(); api("/api/launch/start", { held_s: held }); return; }
    holdRaf = requestAnimationFrame(holdTick);
  }
  function holdCancel() { holdStart = null; cancelAnimationFrame(holdRaf); holdFill.style.width = "0"; }
  launchBtn.addEventListener("pointerdown", (e) => {
    if (launchBtn.disabled) return;
    launchBtn.setPointerCapture(e.pointerId);
    holdStart = performance.now(); holdTick();
  });
  ["pointerup", "pointercancel", "lostpointercapture"].forEach((ev) => launchBtn.addEventListener(ev, holdCancel));
  launchBtn.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.repeat || launchBtn.disabled) return;
    e.preventDefault(); holdStart = performance.now(); holdTick();
  });
  launchBtn.addEventListener("keyup", (e) => { if (e.key === "Enter") holdCancel(); });
  launchBtn.addEventListener("blur", holdCancel);

  const doAbort = () => { holdCancel(); api("/api/launch/abort"); };
  $("btn-abort").addEventListener("click", doAbort);
  // Esc always aborts (and closes an open window). Space aborts unless a control is selected.
  const CONTROLS = ["BUTTON", "INPUT", "TEXTAREA", "SELECT", "A", "SUMMARY"];
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      const m = openModalEl();
      if (m) closeModal(m);
      if (!m || (state && state.ignition.state !== "SAFE")) doAbort();
    } else if (e.code === "Space" && !CONTROLS.includes(document.activeElement && document.activeElement.tagName)) {
      e.preventDefault(); doAbort();
    }
  });

  // ---------------- other controls ----------------
  $("btn-rec").addEventListener("click", () => api(state && state.recorder.active ? "/api/record/stop" : "/api/record/start"));
  $("note-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const v = $("note").value.trim();
    if (v) api("/api/note", { text: v });
    $("note").value = "";
  });

  // ---------------- updates + power ----------------
  const updModal = $("update-modal"), updBody = $("upd-body"), updApply = $("upd-apply");
  $("upd-close").addEventListener("click", () => closeModal(updModal));
  $("btn-update").addEventListener("click", async () => {
    openModal(updModal, "#upd-close"); updApply.hidden = true;
    updBody.textContent = "Checking GitHub for a new version…";
    let j;
    try { j = await (await fetch("/api/update/check", { method: "POST" })).json(); }
    catch (e) { updBody.textContent = "Server not reachable."; return; }
    if (!j.ok) { updBody.textContent = j.error; return; }
    const cur = `Installed: v${escH(j.version)} (${escH(j.commit || "?")}, branch ${escH(j.branch)})`;
    if (!j.update_available) { updBody.innerHTML = `<b>You have the latest version.</b><span class="muted">${cur}</span>`; return; }
    updBody.innerHTML = `<b>${j.behind} update(s) available` + (j.remote_version ? ` — v${escH(j.remote_version)}` : "") +
      `</b><span class="muted">${cur}</span><ul>` +
      j.changes.map((c) => `<li>${escH(c.date)} · ${escH(c.title)}</li>`).join("") + "</ul>" +
      `<span class="muted">The console restarts after the update (about 10 seconds). Launch control must be SAFE.</span>`;
    updApply.hidden = false;
  });
  updApply.addEventListener("click", async () => {
    updApply.hidden = true;
    updBody.textContent = "Downloading and installing the update…";
    const j = await api("/api/update/apply");
    if (!j.ok) { updBody.textContent = j.error || "Update failed"; return; }
    updBody.textContent = `Updated ${j.from} → ${j.to}. Restarting…`;
    const t0 = Date.now();
    await new Promise((r) => setTimeout(r, 2500));
    const wait = async () => {
      try { const r = await fetch("/health", { cache: "no-store" }); if (r.ok) { location.reload(); return; } } catch (e) { /* restarting */ }
      if (Date.now() - t0 > 60000) { updBody.textContent = "Restart is taking long. Close and open LCS STELLAR again."; return; }
      setTimeout(wait, 1000);
    };
    wait();
  });
  $("btn-power").addEventListener("click", async () => {
    if (!window.confirm("Close LCS STELLAR? Cameras and the audience screen will stop.")) return;
    const j = await api("/api/system/shutdown");
    if (j.ok) document.body.innerHTML = '<div class="closed">LCS STELLAR is closed. You can close this window.</div>';
  });

  poll(); requestAnimationFrame(frame);
})();
