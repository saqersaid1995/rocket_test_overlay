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
  // Staying live without jumps: a little behind the newest frame the video plays
  // slightly faster to catch up (no skipped frames). It only jumps when it is far
  // behind (e.g. the tab was in the background), and then to a key frame.
  const TARGET_LAG = 0.3;  // seconds behind the newest frame we aim for
  const JUMP_LAG = 3;      // seconds behind before reconnecting instead of catching up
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
      this.dead = false;
      this.video.addEventListener("pause", () => { if (!this.dead) this.video.play().catch(() => {}); });
    }

    setMime(mime) {
      if (!mime || mime === this.mime) return;
      const restart = this.running;
      this.mime = mime;
      if (restart) this.stop();
      this.start();
    }

    start() {
      if (this.dead || this.running || this.fallback || !this.mime) return;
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
        const lag = end - v.currentTime;
        const last = b.start(b.length - 1);
        if (v.currentTime < last && !this.inRange(v.currentTime)) {
          v.currentTime = last;                                  // stuck in a gap: go to the next piece
        } else if (lag > JUMP_LAG) {
          return this.restart(0);                                // far behind: reconnect at the latest key frame
        } else {
          // catch up smoothly: up to 25 % faster, back to normal speed near the live edge
          const rate = lag > TARGET_LAG * 2 ? 1 + Math.min(0.25, (lag - TARGET_LAG) * 0.25) : 1;
          if (Math.abs(v.playbackRate - rate) > 0.01) v.playbackRate = rate;
        }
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

    inRange(t) {
      const b = this.video.buffered;
      for (let i = 0; i < b.length; i++) if (t >= b.start(i) && t <= b.end(i)) return true;
      return false;
    }

    stop() {
      this.running = false;
      if (this.ctrl) this.ctrl.abort();
      this.sb = null;
      try { if (this.ms && this.ms.readyState === "open") this.ms.endOfStream(); } catch (e) { /* closed */ }
      if (this.video.src) { URL.revokeObjectURL(this.video.src); this.video.removeAttribute("src"); this.video.load(); }
    }

    restart(delay = 1500) {
      if (!this.running) return;
      this.stop();
      clearTimeout(this.retry);
      this.retry = setTimeout(() => this.start(), delay);
    }

    useFallback() {
      this.fallback = true;
      this.video.hidden = true;
      this.img.hidden = false;
      const load = () => { if (!this.dead) this.img.src = this.img.dataset.src + "?t=" + Date.now(); };
      this.img.addEventListener("error", () => setTimeout(load, 3000));
      load();
    }

    release() {
      this.dead = true;
      clearTimeout(this.retry);
      this.stop();
      this.img.removeAttribute("src");
    }
  }

  // One player per <figure class="cam" data-cam="ID"> (a camera can be on screen in a
  // layout slot; when the layout changes the page releases the old figures).
  window.CamPlayer = {
    update(cam) {
      document.querySelectorAll(`figure.cam[data-cam="${cam.id}"]`).forEach((fig) => {
        if (!fig.querySelector("video")) return;
        const p = fig._player || (fig._player = new Player(fig, cam.id));
        if (cam.status === "LIVE") p.setMime(cam.mime);
      });
    },
    release(fig) {
      if (fig && fig._player) { fig._player.release(); fig._player = null; }
    },
  };
})();
