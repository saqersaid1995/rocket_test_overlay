/* LCS STELLAR audience screen: cameras in the operator's layout, countdown and
   rocket status. View only; works on any browser on the network. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const escH = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const mmss = (sec) => { sec = Math.max(0, sec | 0); return String(Math.floor(sec / 60)).padStart(2, "0") + ":" + String(sec % 60).padStart(2, "0"); };
  let s = null, fails = 0, countdownEnd = null, clockOffset = 0, lastLaunch = null;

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
    Program.render($("program"), s.layout, s.cameras, false);
    if (s.state === "COUNTDOWN" && s.t_minus !== null) countdownEnd = performance.now() + s.t_minus * 1000;
    else countdownEnd = null;
    let newest = null;
    s.pads.forEach((p) => p.launches.forEach((t) => { if (!newest || t > newest.t) newest = { name: p.name, t }; }));
    lastLaunch = newest;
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
      li.querySelector(".ps-s").textContent = { READY: s.state === "SAFE" ? "Standby" : "Go", "NO PIN": "Standby", COUNTDOWN: "Countdown", FIRING: "Liftoff", LAUNCHED: "Launched" }[p.status] || p.status;
    });
  }

  function frame() {
    $("clock").textContent = new Date().toLocaleTimeString([], { hour12: false });
    if (s) {
      const pad = s.pad !== null && s.pads[s.pad] ? s.pads[s.pad].name : "";
      if (countdownEnd !== null) {
        const left = (countdownEnd - performance.now()) / 1000;
        $("countdown").textContent = left > 0 ? "T−" + mmss(Math.ceil(left)) : "T+00:00";
        $("t-label").textContent = `${pad} · T-minus`;
      } else if (s.state === "FIRING") {
        $("countdown").textContent = "LIFTOFF";
        $("t-label").textContent = pad;
      } else if (lastLaunch) {
        $("countdown").textContent = "T+" + mmss(Date.now() / 1000 + clockOffset - lastLaunch.t);
        $("t-label").textContent = `${lastLaunch.name} · Mission time`;
      } else {
        $("countdown").textContent = "T−" + mmss(s.countdown_s);
        $("t-label").textContent = s.state === "SAFE" ? "Standing by" : "Launch sequence armed";
      }
    }
    requestAnimationFrame(frame);
  }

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
