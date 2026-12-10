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

  function figure(i, cam, cams, editable) {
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
    return fig;
  }

  window.Program = {
    /* el: container; layout: {mode, slots, rev}; cameras: [{id,name,status,mime,error}] */
    render(el, layout, cameras, editable) {
      const shown = cameras.filter((c) => c.status !== "DISABLED");
      const key = JSON.stringify([layout.mode, layout.slots, shown.map((c) => [c.id, c.name])]);
      if (el._key !== key) {
        el.querySelectorAll("figure.cam").forEach((f) => window.CamPlayer && CamPlayer.release(f));
        el.innerHTML = "";
        el.dataset.mode = layout.mode;
        const byId = Object.fromEntries(shown.map((c) => [c.id, c]));
        layout.slots.forEach((id, i) => el.appendChild(figure(i, byId[id] || null, shown, editable)));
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
    },
  };
})();
