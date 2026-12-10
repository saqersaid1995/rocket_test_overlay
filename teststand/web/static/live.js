/* LCS STELLAR audience screen: cameras in the operator's layout, countdown and
   rocket status. View only; works on any browser on the network. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const escH = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const mmss = (sec) => { sec = Math.max(0, sec | 0); return String(Math.floor(sec / 60)).padStart(2, "0") + ":" + String(sec % 60).padStart(2, "0"); };
  // T- text: mm:ss, or h:mm:ss / days for a planned launch far away
  const tminusText = (sec) => {
    sec = Math.max(0, Math.ceil(sec));
    const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60), x = sec % 60;
    const p2 = (n) => String(n).padStart(2, "0");
    return "T−" + (d ? `${d}d ${p2(h)}:${p2(m)}:${p2(x)}` : h ? `${h}:${p2(m)}:${p2(x)}` : `${p2(m)}:${p2(x)}`);
  };
  const plannedLabel = (t) => new Date(t * 1000).toLocaleString([], { hour12: false, weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  let s = null, fails = 0, countdownEnd = null, clockOffset = 0, launchCount = 0, flashUntil = 0;
  const tplus = (d) => "T+" + (Math.round(d * 10) / 10).toString().replace(/\.0$/, "") + " s";

  async function poll() {
    try {
      const r = await fetch("/api/live", { cache: "no-store" });
      s = await r.json();
      fails = 0;
      $("offline").hidden = true;
      render();
    } catch (e) {
      if (++fails > 8) $("offline").hidden = false;
    }
    setTimeout(poll, 250);
  }

  function render() {
    clockOffset = s.server_time - Date.now() / 1000;
    document.body.dataset.state = s.state;
    if ($("title").textContent !== s.title) { $("title").textContent = s.title; document.title = s.title; }
    Program.render($("program"), s.layout, s.cameras, false, liveSound(s));
    renderReel(s.screen);
    if (s.state === "COUNTDOWN" && s.t_minus !== null) countdownEnd = performance.now() + s.t_minus * 1000;
    else countdownEnd = null;
    const launched = s.pads.filter((p) => p.launches.length).length;
    if (launched > launchCount) flashUntil = performance.now() + 1500;
    launchCount = launched;
    const ol = $("padstrip");
    const key = s.pads.map((p) => p.name).join("|");
    if (ol.dataset.key !== key) {
      ol.dataset.key = key;
      ol.style.setProperty("--pads", s.pads.length);
      ol.innerHTML = s.pads.map((p) => `<li><span class="ps-n">${String(p.index + 1).padStart(2, "0")}</span><b>${escH(p.name)}</b><span class="ps-s"></span></li>`).join("");
    }
    s.pads.forEach((p, i) => {
      const li = ol.children[i];
      li.dataset.status = p.status;
      li.querySelector(".ps-s").textContent = p.status === "LAUNCHED" ? "Launched" : p.status === "NO PIN" ? "Standby"
        : p.status === "NEXT" ? `Next · ${tplus(p.delay_s)}` : s.state === "SAFE" ? "Standby" : tplus(p.delay_s);
    });
  }

  function frame() {
    if (s) {
      const now = Date.now() / 1000 + clockOffset;
      const lower = document.querySelector(".live-lower");
      document.body.classList.toggle("flash", performance.now() < flashUntil);
      const rem = s.planned_t ? s.planned_t - now : null;
      // top: time left to the planned launch (current time when none is set)
      $("clock").textContent = rem !== null ? tminusText(Math.max(rem, s.countdown_s)) : new Date().toLocaleTimeString([], { hour12: false });
      const armed = s.state === "ARMED" || s.state === "COUNTDOWN";
      const reached = rem !== null && rem <= s.countdown_s && !launchCount && s.state !== "LAUNCHING";
      let hold = false;
      if (countdownEnd !== null) {
        $("countdown").textContent = tminusText((countdownEnd - performance.now()) / 1000);
        $("t-label").textContent = "T-minus";
      } else if (armed || reached) {
        hold = reached;
        $("countdown").textContent = tminusText(s.countdown_s);
        $("t-label").textContent = hold ? "Hold" : "Launch sequence armed";
      }
      // the big timer shows only after ARM or once the planned time is reached
      lower.classList.toggle("gone", !(countdownEnd !== null || armed || reached));
      lower.classList.toggle("hold", hold && countdownEnd === null);
    } else {
      $("clock").textContent = new Date().toLocaleTimeString([], { hour12: false });
    }
    requestAnimationFrame(frame);
  }

  // video clips chosen on the console, in a loop, until the operator goes LIVE
  const reel = $("reel");
  let reelList = [], reelKey = "", reelIdx = 0;
  const tryPlay = () => reel.play().catch(() => { reel.muted = true; reel.play().catch(() => {}); });
  function playIdx() {
    if (!reelList.length) return;
    reelIdx %= reelList.length;
    reel.loop = reelList.length === 1;
    reel.src = "/media/" + encodeURIComponent(reelList[reelIdx]);
    tryPlay();
  }
  function renderReel(sc) {
    const on = !!(sc && sc.source === "clips" && sc.playlist.length);
    document.body.classList.toggle("clips", on);
    if (!on) {
      if (reelKey) { reel.pause(); reel.removeAttribute("src"); reel.load(); reelKey = ""; }
      return;
    }
    const key = sc.playlist.join("\n");
    if (key !== reelKey) { reelKey = key; reelList = sc.playlist.slice(); reelIdx = 0; playIdx(); }
    else if (reel.paused && !reel.ended && reel.readyState > 2) tryPlay();
  }
  reel.addEventListener("ended", () => { reelIdx++; playIdx(); });
  reel.addEventListener("error", () => { if (reelKey) setTimeout(() => { reelIdx++; playIdx(); }, 1000); });
  // browsers start a video muted until someone clicks the page once
  const clicked = () => !navigator.userActivation || navigator.userActivation.hasBeenActive;
  function liveSound(s) {
    const clips = !!(s.screen && s.screen.source === "clips" && s.screen.playlist.length);
    const hint = $("sound-hint");
    if (hint) hint.hidden = clicked();
    return { choice: s.screen && s.screen.audio, allowed: clicked() && !clips };
  }
  document.addEventListener("click", () => {
    reel.muted = false;
    if (s) Program.render($("program"), s.layout, s.cameras, false, liveSound(s));
  });

  // full screen + hide the pointer when idle
  const full = () => (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen()).catch(() => {});
  $("btn-full").addEventListener("click", full);
  document.addEventListener("keydown", (e) => { if (e.key === "f" || e.key === "F") full(); });
  let idle = null;
  const wake = () => { document.body.classList.remove("idle"); clearTimeout(idle); idle = setTimeout(() => document.body.classList.add("idle"), 3000); };
  document.addEventListener("pointermove", wake);
  wake();

  poll(); requestAnimationFrame(frame);
})();
