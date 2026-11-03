/* Live camera player.
 *
 * The console gets the camera's own H.264 / H.265 video unchanged (fragmented MP4)
 * and the browser decodes it on the graphics card through Media Source Extensions,
 * at the camera's full resolution and frame rate. The picture is kept at the live
 * edge (no growing delay). If the browser cannot play the camera's codec, the
 * camera falls back to a JPEG picture stream made on the PC.
 */
(function () {
  "use strict";
  const players = {};
  const LIVE_LAG = 0.35;   // seconds behind the newest frame before jumping forward
  const KEEP = 6;          // seconds of video kept in memory behind the playhead

  function concat(chunks) {
    let n = 0;
    for (const c of chunks) n += c.length;
    const out = new Uint8Array(n);
    let o = 0;
    for (const c of chunks) { out.set(c, o); o += c.length; }
    return out;
  }

  class Player {
    constructor(fig, id) {
      this.fig = fig;
      this.id = id;
      this.video = fig.querySelector("video");
      this.img = fig.querySelector("img");
      this.mime = null;
      this.running = false;
      this.fallback = false;
      this.retry = null;
      this.video.addEventListener("pause", () => this.video.play().catch(() => {}));
    }

    setMime(mime) {
      if (!mime || mime === this.mime) return;
      const restart = this.running;
      this.mime = mime;
      if (restart) this.stop();
      this.start();
    }

    start() {
      if (this.running || this.fallback || !this.mime) return;
      if (!window.MediaSource || !MediaSource.isTypeSupported(this.mime)) return this.useFallback();
      this.running = true;
      this.queue = [];
      this.ctrl = new AbortController();
      this.ms = new MediaSource();
      this.video.hidden = false;
      this.img.hidden = true;
      this.video.src = URL.createObjectURL(this.ms);
      this.ms.addEventListener("sourceopen", () => this.open(), { once: true });
    }

    async open() {
      try {
        this.sb = this.ms.addSourceBuffer(this.mime);
        this.sb.mode = "segments";
        this.sb.addEventListener("updateend", () => this.pump());
        this.sb.addEventListener("error", () => this.restart());
        const r = await fetch(`/camera/${this.id}.mp4?t=${Date.now()}`, { signal: this.ctrl.signal, cache: "no-store" });
        if (!r.ok || !r.body) throw new Error("no stream");
        const rd = r.body.getReader();
        for (;;) {
          const { value, done } = await rd.read();
          if (done) break;
          this.queue.push(value);
          this.pump();
        }
      } catch (e) { /* aborted or network: reconnect below */ }
      this.restart();
    }

    pump() {
      const sb = this.sb, v = this.video;
      if (!sb || sb.updating || this.ms.readyState !== "open") return;
      const b = v.buffered;
      if (b.length) {
        const end = b.end(b.length - 1);
        if (end - v.currentTime > LIVE_LAG) v.currentTime = Math.max(b.start(b.length - 1), end - 0.05);
        if (v.currentTime - b.start(0) > KEEP * 2) {
          try { sb.remove(b.start(0), v.currentTime - KEEP); return; } catch (e) { /* retry later */ }
        }
      }
      if (!this.queue.length) return;
      const data = this.queue.length === 1 ? this.queue[0] : concat(this.queue);
      this.queue = [];
      try {
        sb.appendBuffer(data);
      } catch (e) {
        if (e.name === "QuotaExceededError" && b.length) {
          this.queue.unshift(data);
          try { sb.remove(b.start(0), Math.max(b.start(0) + 0.1, v.currentTime - 1)); } catch (e2) { this.restart(); }
        } else {
          this.restart();
        }
      }
      if (v.paused) v.play().catch(() => {});
    }

    stop() {
      this.running = false;
      if (this.ctrl) this.ctrl.abort();
      this.sb = null;
      try { if (this.ms && this.ms.readyState === "open") this.ms.endOfStream(); } catch (e) { /* closed */ }
      if (this.video.src) { URL.revokeObjectURL(this.video.src); this.video.removeAttribute("src"); this.video.load(); }
    }

    restart() {
      if (!this.running) return;
      this.stop();
      clearTimeout(this.retry);
      this.retry = setTimeout(() => this.start(), 1500);
    }

    useFallback() {
      this.fallback = true;
      this.video.hidden = true;
      this.img.hidden = false;
      const load = () => (this.img.src = this.img.dataset.src + "?t=" + Date.now());
      this.img.addEventListener("error", () => setTimeout(load, 3000));
      load();
    }
  }

  window.CamPlayer = {
    update(cam) {
      const fig = document.getElementById("cam-" + cam.id);
      if (!fig || !fig.querySelector("video")) return;
      const p = players[cam.id] || (players[cam.id] = new Player(fig, cam.id));
      if (cam.status === "LIVE") p.setMime(cam.mime);
    },
  };
})();
