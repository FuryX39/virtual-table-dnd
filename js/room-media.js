/* Synced YouTube media for a room (Watch2Gether-style). */
(function (global) {
  "use strict";

  const DRIFT_SEC = 1.5;
  const QUALITY_OPTS = [
    { value: "default", label: "Авто" },
    { value: "small", label: "240p" },
    { value: "medium", label: "360p" },
    { value: "large", label: "480p" },
    { value: "hd720", label: "720p" },
    { value: "hd1080", label: "1080p" },
  ];

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function loadYoutubeApi() {
    if (global.YT && global.YT.Player) return Promise.resolve(global.YT);
    if (global.__ytApiPromise) return global.__ytApiPromise;
    global.__ytApiPromise = new Promise((resolve) => {
      const prev = global.onYouTubeIframeAPIReady;
      global.onYouTubeIframeAPIReady = function () {
        if (typeof prev === "function") {
          try { prev(); } catch (_) { /* */ }
        }
        resolve(global.YT);
      };
      if (!document.getElementById("youtube-iframe-api")) {
        const tag = document.createElement("script");
        tag.id = "youtube-iframe-api";
        tag.src = "https://www.youtube.com/iframe_api";
        document.head.appendChild(tag);
      }
      if (global.YT && global.YT.Player) resolve(global.YT);
    });
    return global.__ytApiPromise;
  }

  function expectedPosition(media, now) {
    if (!media) return 0;
    const base = Number(media.position) || 0;
    if (media.status !== "playing") return base;
    const updated = Number(media.updatedAt) || 0;
    if (!updated) return base;
    return Math.max(0, base + ((now || Date.now()) / 1000 - updated));
  }

  function createRoomMedia(opts) {
    const slug = opts.slug;
    const els = opts.els || {};
    const storageKey = "scarlax-media-local:" + slug;

    let media = {
      controlMode: "master",
      playlist: [],
      currentId: null,
      status: "stopped",
      position: 0,
      updatedAt: 0,
      revision: 0,
    };
    let role = "player";
    let player = null;
    let playerReady = false;
    let applying = false;
    let unlocked = false;
    let lastAppliedVideoId = null;
    let lastRevision = -1;
    let syncTimer = null;
    let seekBarDragging = false;

    const local = loadLocal();

    function loadLocal() {
      try {
        const raw = JSON.parse(localStorage.getItem(storageKey) || "{}");
        return {
          volume: clamp(Number(raw.volume), 0, 100, 70),
          muted: !!raw.muted,
          quality: String(raw.quality || "default"),
        };
      } catch (_) {
        return { volume: 70, muted: false, quality: "default" };
      }
    }

    function saveLocal() {
      try {
        localStorage.setItem(storageKey, JSON.stringify(local));
      } catch (_) { /* */ }
    }

    function clamp(n, lo, hi, fallback) {
      if (!Number.isFinite(n)) return fallback;
      return Math.max(lo, Math.min(hi, n));
    }

    function canControl() {
      if (role === "master") return true;
      return media.controlMode === "everyone";
    }

    function currentTrack() {
      const id = media.currentId;
      return (media.playlist || []).find((t) => t.id === id) || null;
    }

    async function postAction(action, extra) {
      const body = Object.assign({ action: action }, extra || {});
      const res = await fetch("/api/rooms/" + encodeURIComponent(slug) + "/media", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
      if (data.media) applyRemoteState(data.media, { fromSelf: true, action: action });
      return data;
    }

    function setRole(r) {
      role = r === "master" ? "master" : "player";
      renderAll();
    }

    function applyRemoteState(next, meta) {
      if (!next || typeof next !== "object") return;
      const prev = media;
      media = next;
      const rev = Number(next.revision) || 0;
      const fromSelf = !!(meta && meta.fromSelf);
      const action = meta && meta.action;
      const trackChanged = (prev && prev.currentId) !== next.currentId;
      const statusChanged = (prev && prev.status) !== next.status;
      lastRevision = rev;
      renderAll();
      if (fromSelf) {
        // Own playlist edits / seeks: don't tear down playback.
        if (action === "seek") {
          // Local seek already applied in scrub handler.
          updateScrubUI();
          return;
        }
        if (action === "add" || action === "move" || action === "setControlMode") {
          if (!trackChanged && !statusChanged) {
            updateScrubUI();
            return;
          }
        }
        if (action === "remove" && !trackChanged && !statusChanged) {
          updateScrubUI();
          return;
        }
      }
      syncPlayer();
    }

    function hideGates() {
      if (els.gate) els.gate.hidden = true;
      if (els.gateModal) els.gateModal.hidden = true;
    }

    function activePlayerHost() {
      if (els.modal && !els.modal.hidden && els.hostModal) return els.hostModal;
      if (els.wrap && els.wrap.classList.contains("media-open") && els.hostCompact) {
        return els.hostCompact;
      }
      return null;
    }

    function layoutPlayerDock() {
      const mount = els.ytMount;
      if (!mount) return;
      const host = activePlayerHost();
      if (!host) {
        mount.classList.remove("is-docked");
        mount.style.left = "-9999px";
        mount.style.top = "0";
        mount.style.width = "1px";
        mount.style.height = "1px";
        return;
      }
      const rect = host.getBoundingClientRect();
      if (rect.width < 2 || rect.height < 2) {
        mount.classList.remove("is-docked");
        return;
      }
      mount.classList.add("is-docked");
      mount.style.left = Math.round(rect.left) + "px";
      mount.style.top = Math.round(rect.top) + "px";
      mount.style.width = Math.round(rect.width) + "px";
      mount.style.height = Math.round(rect.height) + "px";
    }

    function ensurePlayer() {
      return loadYoutubeApi().then((YT) => {
        if (player) return player;
        const mount = els.ytMount;
        let target = els.ytEl || document.getElementById("media-yt");
        if (mount && (!target || !mount.contains(target))) {
          target = document.createElement("div");
          target.id = "media-yt";
          const scrub = mount.querySelector(".media-scrub");
          if (scrub) mount.insertBefore(target, scrub);
          else mount.appendChild(target);
          els.ytEl = target;
        }
        if (!target) return null;
        player = new YT.Player(target, {
          width: "100%",
          height: "100%",
          playerVars: {
            autoplay: 0,
            controls: 0,
            disablekb: 1,
            fs: 0,
            modestbranding: 1,
            rel: 0,
            playsinline: 1,
            origin: location.origin,
          },
          events: {
            onReady: () => {
              playerReady = true;
              applyLocalAudio();
              applyLocalQuality();
              layoutPlayerDock();
              syncPlayer();
            },
            onStateChange: (ev) => {
              if (applying || !canControl() || !unlocked) return;
              if (ev.data === YT.PlayerState.ENDED) {
                postAction("next").catch(() => { /* */ });
              }
            },
            onError: () => { /* keep UI */ },
          },
        });
        return player;
      });
    }

    function applyLocalAudio() {
      if (!player || !playerReady) return;
      try {
        player.setVolume(local.volume);
        if (local.muted) player.mute();
        else player.unMute();
      } catch (_) { /* */ }
    }

    function applyLocalQuality() {
      if (!player || !playerReady) return;
      try {
        if (typeof player.setPlaybackQuality === "function") {
          player.setPlaybackQuality(local.quality || "default");
        }
      } catch (_) { /* */ }
    }

    function syncPlayer(opts) {
      const forcePlay = !!(opts && opts.forcePlay);
      ensurePlayer().then(() => {
        if (!player || !playerReady) return;
        layoutPlayerDock();
        const track = currentTrack();
        const videoId = track ? track.videoId : null;
        applying = true;
        try {
          if (!videoId || media.status === "stopped") {
            try { player.stopVideo(); } catch (_) { /* */ }
            lastAppliedVideoId = null;
            return;
          }
          const want = expectedPosition(media);
          const wantPlay = media.status === "playing" && (unlocked || forcePlay);
          const needLoad = videoId !== lastAppliedVideoId;
          if (needLoad) {
            lastAppliedVideoId = videoId;
            if (wantPlay) {
              player.loadVideoById({ videoId: videoId, startSeconds: want });
              try { player.playVideo(); } catch (_) { /* */ }
            } else {
              player.cueVideoById({ videoId: videoId, startSeconds: want });
            }
            applyLocalQuality();
          } else {
            let cur = 0;
            try { cur = player.getCurrentTime() || 0; } catch (_) { cur = 0; }
            if (Math.abs(cur - want) > DRIFT_SEC) {
              try { player.seekTo(want, true); } catch (_) { /* */ }
            }
            if (wantPlay) {
              try { player.playVideo(); } catch (_) { /* */ }
            } else if (media.status !== "playing") {
              try { player.pauseVideo(); } catch (_) { /* */ }
            }
          }
          applyLocalAudio();
        } finally {
          setTimeout(() => { applying = false; }, 250);
        }
      });
    }

    function unlockAudio() {
      unlocked = true;
      hideGates();
      syncPlayer({ forcePlay: true });
    }

    function thumbUrl(videoId) {
      return "https://i.ytimg.com/vi/" + encodeURIComponent(videoId) + "/mqdefault.jpg";
    }

    function trackLabel(t) {
      const title = String((t && t.title) || "").trim();
      const vid = String((t && t.videoId) || "").trim();
      if (title && title !== vid) return title;
      return title || vid || "Без названия";
    }

    function renderPlaylist(container, { manage } = {}) {
      if (!container) return;
      const list = media.playlist || [];
      if (!list.length) {
        container.innerHTML = `<div class="media-pl-empty">Плейлист пуст</div>`;
        return;
      }
      const ctrl = canControl();
      container.innerHTML = list.map((t, i) => {
        const on = t.id === media.currentId;
        const delBtn = manage && ctrl
          ? `<button type="button" class="media-pl-del" data-media-remove="${esc(t.id)}" title="Удалить" aria-label="Удалить">✕</button>`
          : "";
        const cls = `media-pl-item${manage && ctrl ? " manage" : ""}${on ? " on" : ""}`;
        const drag = manage && ctrl ? ` draggable="true"` : "";
        return `<div class="${cls}"${drag} data-media-id="${esc(t.id)}" data-media-select="${esc(t.id)}" role="button" tabindex="0">
          <span class="media-pl-idx">${i + 1}</span>
          <img class="media-pl-thumb" src="${esc(thumbUrl(t.videoId))}" alt="" loading="lazy" decoding="async" draggable="false">
          <span class="media-pl-body">
            <span class="media-pl-title">${esc(trackLabel(t))}</span>
            <span class="media-pl-meta">${esc(t.addedBy || "")}</span>
          </span>
          ${delBtn}
        </div>`;
      }).join("");
    }

    let scrubPreviewPos = 0;

    function playerDuration() {
      if (player && playerReady) {
        try {
          const d = player.getDuration();
          if (Number.isFinite(d) && d > 0) return d;
        } catch (_) { /* */ }
      }
      return 0;
    }

    function displayPos() {
      if (seekBarDragging) return scrubPreviewPos;
      if (player && playerReady && media.status !== "stopped") {
        try {
          const t = player.getCurrentTime();
          if (Number.isFinite(t)) return Math.max(0, t);
        } catch (_) { /* */ }
      }
      return expectedPosition(media);
    }

    function updateScrubUI() {
      const dur = playerDuration();
      const pos = displayPos();
      const pct = dur > 0 ? Math.max(0, Math.min(100, (pos / dur) * 100)) : 0;
      const ctrl = canControl() && !!currentTrack();
      const docked = !!(els.ytMount && els.ytMount.classList.contains("is-docked"));
      if (els.scrub) els.scrub.hidden = !docked;
      if (els.scrub) els.scrub.classList.toggle("is-locked", !ctrl);
      if (els.scrubFill) els.scrubFill.style.width = pct + "%";
      if (els.scrubThumb) els.scrubThumb.style.left = pct + "%";
      if (els.time) els.time.textContent = formatTime(pos);
      if (els.dur) els.dur.textContent = formatTime(dur);
      if (els.scrubHit) {
        els.scrubHit.setAttribute("aria-valuemin", "0");
        els.scrubHit.setAttribute("aria-valuemax", String(Math.floor(dur || 0)));
        els.scrubHit.setAttribute("aria-valuenow", String(Math.floor(pos || 0)));
        els.scrubHit.tabIndex = ctrl ? 0 : -1;
      }
    }

    function renderControls() {
      const ctrl = canControl();
      const playing = media.status === "playing";
      [
        els.btnPrev, els.btnNext, els.btnStop, els.btnPlay,
        els.btnPrevM, els.btnNextM, els.btnStopM, els.btnPlayM,
      ].forEach((el) => {
        if (!el) return;
        el.disabled = !ctrl;
      });
      const playLabel = playing ? "⏸" : "▶";
      if (els.btnPlay) els.btnPlay.textContent = playLabel;
      if (els.btnPlayM) els.btnPlayM.textContent = playLabel;

      if (els.modeWrap) els.modeWrap.hidden = role !== "master";
      if (els.modeWrapM) els.modeWrapM.hidden = role !== "master";
      if (els.modeCheck) els.modeCheck.checked = media.controlMode === "everyone";
      if (els.modeCheckM) els.modeCheckM.checked = media.controlMode === "everyone";

      if (els.vol) els.vol.value = String(local.volume);
      if (els.volM) els.volM.value = String(local.volume);
      if (els.mute) els.mute.checked = local.muted;
      if (els.muteM) els.muteM.checked = local.muted;
      if (els.quality) els.quality.value = local.quality || "default";
      if (els.qualityM) els.qualityM.value = local.quality || "default";

      if (els.gate) els.gate.hidden = unlocked;
      if (els.gateModal) els.gateModal.hidden = unlocked;

      const track = currentTrack();
      const title = track ? trackLabel(track) : "Нет трека";
      if (els.nowTitle) els.nowTitle.textContent = title;
      if (els.nowTitleM) els.nowTitleM.textContent = title;

      updateScrubUI();

      const addDisabled = !ctrl;
      if (els.addForm) {
        const input = els.addForm.querySelector("input");
        const btn = els.addForm.querySelector("button[type='submit']");
        if (input) input.disabled = addDisabled;
        if (btn) btn.disabled = addDisabled;
      }
    }

    function formatTime(sec) {
      sec = Math.max(0, Math.floor(sec || 0));
      const m = Math.floor(sec / 60);
      const s = sec % 60;
      return m + ":" + String(s).padStart(2, "0");
    }

    function renderAll() {
      renderPlaylist(els.playlist, { manage: false });
      renderPlaylist(els.playlistModal, { manage: true });
      renderControls();
    }

    function localPos() {
      if (player && playerReady) {
        try {
          const t = player.getCurrentTime();
          if (Number.isFinite(t)) return t;
        } catch (_) { /* */ }
      }
      return expectedPosition(media);
    }

    function bind() {
      function onSelect(e) {
        if (e.target.closest("[data-media-remove]")) return;
        const row = e.target.closest("[data-media-select]");
        if (!row || row.classList.contains("dragging")) return;
        if (!canControl()) return;
        e.preventDefault();
        postAction("select", { id: row.dataset.mediaSelect, play: true }).catch(alertErr);
      }
      function onRemove(e) {
        const btn = e.target.closest("[data-media-remove]");
        if (!btn) return;
        e.preventDefault();
        e.stopPropagation();
        postAction("remove", { id: btn.dataset.mediaRemove }).catch(alertErr);
      }

      function wirePlaylistDnD(container) {
        if (!container) return;
        let dragId = null;
        container.addEventListener("dragstart", (e) => {
          const row = e.target.closest(".media-pl-item.manage");
          if (!row || !canControl()) return;
          if (e.target.closest("[data-media-remove]")) {
            e.preventDefault();
            return;
          }
          dragId = row.dataset.mediaId;
          row.classList.add("dragging");
          try {
            e.dataTransfer.effectAllowed = "move";
            e.dataTransfer.setData("text/plain", dragId);
          } catch (_) { /* */ }
        });
        container.addEventListener("dragend", () => {
          dragId = null;
          container.querySelectorAll(".media-pl-item").forEach((el) => {
            el.classList.remove("dragging", "drag-over");
          });
        });
        container.addEventListener("dragover", (e) => {
          if (!dragId || !canControl()) return;
          e.preventDefault();
          const row = e.target.closest(".media-pl-item.manage");
          container.querySelectorAll(".media-pl-item.drag-over").forEach((el) => {
            if (el !== row) el.classList.remove("drag-over");
          });
          if (row && row.dataset.mediaId !== dragId) row.classList.add("drag-over");
        });
        container.addEventListener("drop", (e) => {
          e.preventDefault();
          const fromId = dragId || (e.dataTransfer && e.dataTransfer.getData("text/plain"));
          const row = e.target.closest(".media-pl-item.manage");
          container.querySelectorAll(".media-pl-item").forEach((el) => {
            el.classList.remove("dragging", "drag-over");
          });
          if (!fromId || !row || !canControl()) return;
          const toId = row.dataset.mediaId;
          if (!toId || toId === fromId) return;
          const list = media.playlist || [];
          const from = list.findIndex((t) => t.id === fromId);
          const to = list.findIndex((t) => t.id === toId);
          if (from < 0 || to < 0) return;
          postAction("move", { id: fromId, toIndex: to }).catch(alertErr);
          dragId = null;
        });
      }

      [els.playlist, els.playlistModal].forEach((c) => {
        if (!c) return;
        c.addEventListener("click", (e) => {
          onRemove(e);
          onSelect(e);
        });
        c.addEventListener("keydown", (e) => {
          if (e.key !== "Enter" && e.key !== " ") return;
          const row = e.target.closest("[data-media-select]");
          if (!row) return;
          e.preventDefault();
          onSelect({ target: row, preventDefault() {} });
        });
      });
      wirePlaylistDnD(els.playlistModal);

      function wireTransport(play, stop, prev, next) {
        if (play) play.addEventListener("click", () => {
          if (media.status === "playing") {
            postAction("pause", { position: localPos() }).catch(alertErr);
          } else {
            postAction("play", { position: localPos() }).catch(alertErr);
          }
        });
        if (stop) stop.addEventListener("click", () => postAction("stop").catch(alertErr));
        if (prev) prev.addEventListener("click", () => postAction("prev").catch(alertErr));
        if (next) next.addEventListener("click", () => postAction("next").catch(alertErr));
      }
      wireTransport(els.btnPlay, els.btnStop, els.btnPrev, els.btnNext);
      wireTransport(els.btnPlayM, els.btnStopM, els.btnPrevM, els.btnNextM);

      function posFromEvent(hit, clientX) {
        const rect = hit.getBoundingClientRect();
        const dur = playerDuration() || Math.max(expectedPosition(media) + 1, 1);
        const ratio = rect.width > 0 ? (clientX - rect.left) / rect.width : 0;
        return clamp(ratio, 0, 1, 0) * dur;
      }

      function applyLocalSeek(pos, { resume } = {}) {
        scrubPreviewPos = pos;
        updateScrubUI();
        if (!player || !playerReady) return;
        applying = true;
        try {
          player.seekTo(pos, true);
          if (resume && media.status === "playing" && unlocked) {
            player.playVideo();
          }
        } catch (_) { /* */ }
        setTimeout(() => { applying = false; }, 200);
      }

      function wireScrub(root, hit) {
        if (!hit) return;
        let pointerId = null;
        const onMove = (e) => {
          if (pointerId == null || e.pointerId !== pointerId) return;
          const pos = posFromEvent(hit, e.clientX);
          applyLocalSeek(pos, { resume: false });
        };
        const onUp = (e) => {
          if (pointerId == null || e.pointerId !== pointerId) return;
          pointerId = null;
          seekBarDragging = false;
          if (root) root.classList.remove("is-dragging");
          try { hit.releasePointerCapture(e.pointerId); } catch (_) { /* */ }
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", onUp);
          window.removeEventListener("pointercancel", onUp);
          const pos = posFromEvent(hit, e.clientX);
          const wasPlaying = media.status === "playing";
          applyLocalSeek(pos, { resume: wasPlaying });
          if (!canControl() || !currentTrack()) return;
          postAction("seek", { position: pos }).catch(alertErr);
        };
        hit.addEventListener("pointerdown", (e) => {
          if (e.button != null && e.button !== 0) return;
          if (!canControl() || !currentTrack()) return;
          e.preventDefault();
          e.stopPropagation();
          pointerId = e.pointerId;
          seekBarDragging = true;
          if (root) root.classList.add("is-dragging");
          try { hit.setPointerCapture(e.pointerId); } catch (_) { /* */ }
          window.addEventListener("pointermove", onMove);
          window.addEventListener("pointerup", onUp);
          window.addEventListener("pointercancel", onUp);
          const pos = posFromEvent(hit, e.clientX);
          applyLocalSeek(pos, { resume: false });
        });
      }
      wireScrub(els.scrub, els.scrubHit);

      function wireVol(vol, mute) {
        if (vol) {
          vol.addEventListener("input", () => {
            local.volume = clamp(Number(vol.value), 0, 100, 70);
            saveLocal();
            applyLocalAudio();
            if (els.vol && els.vol !== vol) els.vol.value = String(local.volume);
            if (els.volM && els.volM !== vol) els.volM.value = String(local.volume);
          });
        }
        if (mute) {
          mute.addEventListener("change", () => {
            local.muted = !!mute.checked;
            saveLocal();
            applyLocalAudio();
            if (els.mute && els.mute !== mute) els.mute.checked = local.muted;
            if (els.muteM && els.muteM !== mute) els.muteM.checked = local.muted;
          });
        }
      }
      wireVol(els.vol, els.mute);
      wireVol(els.volM, els.muteM);

      function wireQuality(sel) {
        if (!sel) return;
        sel.addEventListener("change", () => {
          local.quality = sel.value || "default";
          saveLocal();
          applyLocalQuality();
          if (els.quality && els.quality !== sel) els.quality.value = local.quality;
          if (els.qualityM && els.qualityM !== sel) els.qualityM.value = local.quality;
        });
      }
      wireQuality(els.quality);
      wireQuality(els.qualityM);

      function wireMode(check) {
        if (!check) return;
        check.addEventListener("change", () => {
          const mode = check.checked ? "everyone" : "master";
          postAction("setControlMode", { controlMode: mode }).catch((err) => {
            check.checked = media.controlMode === "everyone";
            alertErr(err);
          });
        });
      }
      wireMode(els.modeCheck);
      wireMode(els.modeCheckM);

      if (els.addForm) {
        els.addForm.addEventListener("submit", (e) => {
          e.preventDefault();
          const input = els.addForm.querySelector("input");
          const url = input ? input.value.trim() : "";
          if (!url) return;
          postAction("add", { url: url })
            .then(() => { if (input) input.value = ""; })
            .catch(alertErr);
        });
      }

      [els.gate, els.gateModal].forEach((g) => {
        if (g) g.addEventListener("click", unlockAudio);
      });

      if (els.btnExpand) {
        els.btnExpand.addEventListener("click", () => setModal(true));
      }
      if (els.btnCollapse) {
        els.btnCollapse.addEventListener("click", () => setModal(false));
      }
      if (els.modalBackdrop) {
        els.modalBackdrop.addEventListener("click", (e) => {
          if (e.target === els.modalBackdrop) setModal(false);
        });
      }
    }

    function alertErr(err) {
      alert((err && err.message) || String(err));
    }

    function setPopOpen(open) {
      if (els.wrap) els.wrap.classList.toggle("media-open", !!open);
      if (els.btnToggle) {
        els.btnToggle.setAttribute("aria-expanded", open ? "true" : "false");
        els.btnToggle.classList.toggle("active", !!open);
      }
      if (open) ensurePlayer();
      requestAnimationFrame(() => {
        layoutPlayerDock();
        renderAll();
      });
    }

    function setModal(open) {
      if (!els.modal) return;
      els.modal.hidden = !open;
      document.body.classList.toggle("media-modal-open", !!open);
      if (open) ensurePlayer();
      // Two frames: modal layout settles, then dock over the visible host.
      requestAnimationFrame(() => {
        layoutPlayerDock();
        requestAnimationFrame(() => {
          layoutPlayerDock();
          renderAll();
        });
      });
    }

    function isModalOpen() {
      return !!(els.modal && !els.modal.hidden);
    }

    function fillQualitySelects() {
      [els.quality, els.qualityM].forEach((sel) => {
        if (!sel || sel.options.length) return;
        sel.innerHTML = QUALITY_OPTS.map(
          (o) => `<option value="${o.value}">${o.label}</option>`
        ).join("");
        sel.value = local.quality || "default";
      });
    }

    fillQualitySelects();
    bind();
    ensurePlayer();
    layoutPlayerDock();
    renderAll();
    window.addEventListener("resize", layoutPlayerDock);
    window.addEventListener("scroll", layoutPlayerDock, true);
    syncTimer = setInterval(() => {
      layoutPlayerDock();
      updateScrubUI();
      if (media.status === "playing" && unlocked && !seekBarDragging) syncPlayer();
    }, 500);

    return {
      setRole,
      applyRemoteState,
      setPopOpen,
      setModal,
      isModalOpen,
      canControl: () => canControl(),
      getState: () => media,
      destroy() {
        if (syncTimer) clearInterval(syncTimer);
        window.removeEventListener("resize", layoutPlayerDock);
        window.removeEventListener("scroll", layoutPlayerDock, true);
      },
    };
  }

  global.createRoomMedia = createRoomMedia;
  global.mediaExpectedPosition = expectedPosition;
})(window);
