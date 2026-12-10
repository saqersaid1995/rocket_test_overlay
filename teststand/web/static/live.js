/* LCS STELLAR audience screen: cameras in the operator's layout, countdown and
   rocket status. View only; works on any browser on the network. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const escH = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const mmss = (sec) => { sec = Math.max(0, sec | 0); return String(Math.floor(sec / 60)).padStart(2, "0") + ":" + String(sec % 60).padStart(2, "0"); };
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
    Program.render($("program"), s.layout, s.cameras, false);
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
    $("clock").textContent = new Date().toLocaleTimeString([], { hour12: false });
    if (s) {
      const now = Date.now() / 1000 + clockOffset;
      document.body.classList.toggle("flash", performance.now() < flashUntil);
      if (countdownEnd !== null) {
        const left = (countdownEnd - performance.now()) / 1000;
        $("countdown").textContent = left > 0 ? "T−" + mmss(Math.ceil(left)) : "T+00:00";
        $("t-label").textContent = "T-minus";
      } else if (s.t_zero && (s.state === "LAUNCHING" || launchCount)) {
        $("countdown").textContent = "T+" + mmss(Math.max(0, now - s.t_zero));
        const next = s.pad !== null ? s.pads[s.pad] : null;
        $("t-label").textContent = performance.now() < flashUntil ? "Liftoff"
          : next ? `Next · ${next.name}` : "Mission time";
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
