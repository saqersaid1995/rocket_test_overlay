/* Program layout: draws the camera slots for the console stage and the audience
   screen from the server's layout (mode + camera per slot). Both pages call
   Program.render() on every status update; it only rebuilds when the layout or
   the camera list changed, so live video is never interrupted needlessly. */
(function () {
  "use strict";
  const AREAS = "abcd";

  function esc(s) {
    return String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  }

  function figure(i, cam, cams, editable, buttons) {
    const fig = document.createElement("figure");
    fig.className = "cam slot";
    fig.style.gridArea = AREAS[i];
    fig.dataset.slot = i;
    if (!cam) {
      fig.classList.add("off", "empty-slot");
      fig.innerHTML = `<div class="cam-off"><b>No camera</b>${editable ? "<span>Choose a camera for this slot</span>" : ""}</div>`;
    } else {
      fig.dataset.cam = cam.id;
      fig.innerHTML =
        `<video muted autoplay playsinline disablepictureinpicture aria-label="${esc(cam.name)} live picture"></video>` +
        `<img alt="${esc(cam.name)} live picture" data-src="/camera/${esc(cam.id)}.mjpg" hidden>` +
        `<figcaption><span class="cam-status">–</span><b>${esc(cam.name)}</b></figcaption>` +
        `<div class="cam-off"><b>${esc(cam.name)}: no picture</b><span class="cam-err"></span></div>`;
    }
    if (editable) {
      const sel = document.createElement("select");
      sel.className = "slot-pick";
      sel.setAttribute("aria-label", `Camera in slot ${i + 1}`);
      sel.innerHTML = `<option value="">— No camera —</option>` +
        cams.map((c) => `<option value="${esc(c.id)}"${cam && c.id === cam.id ? " selected" : ""}>${esc(c.name)}</option>`).join("");
      sel.dataset.slot = i;
      fig.appendChild(sel);
    }
    if (cam && buttons) {
      {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "slot-sound";
        b.dataset.cam = cam.id;
        b.innerHTML = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M4 9h4l5-4v14l-5-4H4z" fill="currentColor"/><path class="w" d="M16 8.5a5 5 0 0 1 0 7M18.5 6a8.5 8.5 0 0 1 0 12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><path class="x" d="M16.5 9.5l5 5m0-5l-5 5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>';
        fig.appendChild(b);
      }
    }
    return fig;
  }

  /* Sound: one camera at a time. `choice` is a camera id, "off", or empty for the
     camera in the main slot. Browsers only allow sound once someone has clicked
     the page, so until then the video stays muted (it never stops). */
  function applySound(el, layout, cameras, choice, allowed) {
    const target = choice === "off" ? null : (choice || layout.slots.find((id) => id) || null);
    const audio = Object.fromEntries(cameras.map((c) => [c.id, /mp4a/.test(c.mime || "")]));
    let done = false;
    el.querySelectorAll("figure.cam").forEach((fig) => {
      const id = fig.dataset.cam, v = fig.querySelector("video");
      const mine = !!id && id === target && !done;
      if (mine) done = true;
      fig.classList.toggle("sound-on", mine && audio[id]);
      const b = fig.querySelector(".slot-sound");
      if (b) {
        b.classList.toggle("on", mine);
        b.classList.toggle("none", !audio[id]);
        b.title = !audio[id] ? "This camera sends no sound" : mine ? "Sound on (click to turn off)" : "Play this camera's sound";
      }
      if (v) {
        const mute = !(mine && allowed);
        if (v.muted !== mute) v.muted = mute;
      }
    });
  }

  window.Program = {
    applySound,
    /* el: container; layout: {mode, slots, rev}; cameras: [{id,name,status,mime,error}];
       sound: {choice, allowed} */
    render(el, layout, cameras, editable, sound) {
      const shown = cameras.filter((c) => c.status !== "DISABLED");
      const key = JSON.stringify([layout.mode, layout.slots, shown.map((c) => [c.id, c.name])]);
      if (el._key !== key) {
        el.querySelectorAll("figure.cam").forEach((f) => window.CamPlayer && CamPlayer.release(f));
        el.innerHTML = "";
        el.dataset.mode = layout.mode;
        const byId = Object.fromEntries(shown.map((c) => [c.id, c]));
        layout.slots.forEach((id, i) => el.appendChild(figure(i, byId[id] || null, shown, editable, !!(sound && sound.buttons))));
        el._key = key;
      }
      for (const c of cameras) {
        el.querySelectorAll(`figure.cam[data-cam="${c.id}"]`).forEach((fig) => {
          fig.classList.toggle("off", c.status !== "LIVE");
          const st = fig.querySelector(".cam-status");
          if (st) {
            st.textContent = c.recording ? "Rec" : c.status === "LIVE" ? "Live" : c.status;
            st.className = "cam-status " + (c.recording ? "rec" : c.status === "LIVE" ? "ok" : "bad");
          }
          const err = fig.querySelector(".cam-err");
          if (err) err.textContent = c.status === "LIVE" ? "" : (c.error || c.status || "");
        });
        if (window.CamPlayer) CamPlayer.update(c);
      }
      if (sound) applySound(el, layout, cameras, sound.choice, sound.allowed);
    },
  };
})();
