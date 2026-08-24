(function () {
  "use strict";

  const SIZE = 2048;
  const LAND_COLOR = "#c4b896";
  const MIN_SCALE = 0.12;
  const MAX_SCALE = 8;
  const UNDO_MAX = 10;

  const parts = location.pathname.split("/").filter(Boolean);
  const slug = decodeURIComponent(parts[2] || "");
  if (parts[0] !== "editor" || parts[1] !== "maps" || !slug) {
    location.href = "/editor/maps";
    return;
  }

  const viewport = document.getElementById("viewport");
  const world = document.getElementById("world");
  const land = document.getElementById("land");
  const citiesEl = document.getElementById("cities");
  const brushCursor = document.getElementById("brush-cursor");
  const cityBar = document.getElementById("city-bar");
  const statusEl = document.getElementById("status");
  const titleEl = document.getElementById("map-title");
  const brushInput = document.getElementById("brush");
  const ctx = land.getContext("2d");

  let tool = "pan";
  let brushSize = Number(brushInput.value) || 40;
  let camX = SIZE / 2;
  let camY = SIZE / 2;
  let scale = 0.4;
  let cities = [];
  let selectedId = null;
  let dirty = false;
  let spacePan = false;
  let undoStack = [];

  let drawing = false;
  let panning = false;
  let lastX = 0;
  let lastY = 0;
  let panStart = null;
  let draggingCity = null;

  function esc(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  function setStatus(text, kind) {
    statusEl.textContent = text || "";
    statusEl.className = "status-msg" + (kind ? " " + kind : "");
  }

  function markDirty() {
    dirty = true;
    setStatus("Не сохранено");
  }

  function activeTool() {
    return spacePan || panning ? "pan" : tool;
  }

  function viewportSize() {
    return { w: viewport.clientWidth, h: viewport.clientHeight };
  }

  function screenToWorld(clientX, clientY) {
    const rect = viewport.getBoundingClientRect();
    const { w, h } = viewportSize();
    return {
      x: (clientX - rect.left - w / 2) / scale + camX,
      y: (clientY - rect.top - h / 2) / scale + camY,
    };
  }

  function worldToScreen(x, y) {
    const { w, h } = viewportSize();
    return {
      x: (x - camX) * scale + w / 2,
      y: (y - camY) * scale + h / 2,
    };
  }

  function applyCamera() {
    const { w, h } = viewportSize();
    const tx = w / 2 - camX * scale;
    const ty = h / 2 - camY * scale;
    world.style.transform = `translate(${tx}px, ${ty}px) scale(${scale})`;
    renderCities();
    updateBrushCursorSize();
  }

  function fitView() {
    const { w, h } = viewportSize();
    scale = Math.min(w, h) / SIZE * 0.92;
    camX = SIZE / 2;
    camY = SIZE / 2;
    applyCamera();
  }

  function updateToolClass() {
    viewport.classList.remove("tool-pan", "tool-land", "tool-sea", "tool-city", "panning");
    const t = activeTool();
    viewport.classList.add("tool-" + t);
    if (panning) viewport.classList.add("panning");
  }

  function setTool(next) {
    tool = next;
    document.querySelectorAll("#tools [data-tool]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tool === tool);
    });
    if (tool !== "city") {
      selectedId = null;
      renderCities();
    }
    updateToolClass();
  }

  function snapshotLand() {
    try {
      undoStack.push(land.toDataURL("image/png"));
      if (undoStack.length > UNDO_MAX) undoStack.shift();
    } catch (e) {
      console.error("undo snapshot failed", e);
    }
  }

  function restoreLand(dataUrl) {
    return new Promise((resolve) => {
      ctx.clearRect(0, 0, SIZE, SIZE);
      if (!dataUrl) { resolve(); return; }
      const img = new Image();
      img.onload = () => {
        ctx.drawImage(img, 0, 0);
        resolve();
      };
      img.onerror = () => resolve();
      img.src = dataUrl;
    });
  }

  async function undo() {
    if (!undoStack.length) return;
    const prev = undoStack.pop();
    await restoreLand(prev);
    markDirty();
  }

  function paintAt(x, y, fromX, fromY) {
    ctx.save();
    if (tool === "sea") {
      ctx.globalCompositeOperation = "destination-out";
      ctx.strokeStyle = "#000";
      ctx.fillStyle = "#000";
    } else {
      ctx.globalCompositeOperation = "source-over";
      ctx.strokeStyle = LAND_COLOR;
      ctx.fillStyle = LAND_COLOR;
    }
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.lineWidth = brushSize;
    if (fromX != null) {
      ctx.beginPath();
      ctx.moveTo(fromX, fromY);
      ctx.lineTo(x, y);
      ctx.stroke();
    } else {
      ctx.beginPath();
      ctx.arc(x, y, brushSize / 2, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  function cityById(id) {
    return cities.find((c) => c.id === id) || null;
  }

  function renderCities() {
    citiesEl.innerHTML = cities.map((c) => {
      const p = worldToScreen(c.x, c.y);
      const sel = c.id === selectedId ? " selected" : "";
      return `<div class="city${sel}" data-id="${esc(c.id)}" style="left:${p.x}px;top:${p.y}px">
        <span class="pin"></span>
        <span class="label">${esc(c.name || "Город")}</span>
      </div>`;
    }).join("");
    cityBar.classList.toggle("visible", !!selectedId && tool === "city");
  }

  function placeCity(x, y) {
    const name = prompt("Название города", "");
    if (name == null) return;
    const trimmed = name.trim();
    if (!trimmed) return;
    const id = "c" + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    cities.push({
      id,
      x: Math.max(0, Math.min(SIZE, x)),
      y: Math.max(0, Math.min(SIZE, y)),
      name: trimmed,
    });
    selectedId = id;
    renderCities();
    markDirty();
  }

  function cityFromEvent(e) {
    const el = e.target.closest(".city");
    if (!el) return null;
    return cityById(el.dataset.id);
  }

  function updateBrushCursorSize() {
    const d = brushSize * scale;
    brushCursor.style.width = d + "px";
    brushCursor.style.height = d + "px";
  }

  function moveBrushCursor(clientX, clientY) {
    const rect = viewport.getBoundingClientRect();
    brushCursor.style.left = (clientX - rect.left) + "px";
    brushCursor.style.top = (clientY - rect.top) + "px";
  }

  viewport.addEventListener("wheel", (e) => {
    e.preventDefault();
    const worldBefore = screenToWorld(e.clientX, e.clientY);
    const factor = e.deltaY < 0 ? 1.12 : 1 / 1.12;
    scale = Math.max(MIN_SCALE, Math.min(MAX_SCALE, scale * factor));
    const worldAfter = screenToWorld(e.clientX, e.clientY);
    camX += worldBefore.x - worldAfter.x;
    camY += worldBefore.y - worldAfter.y;
    applyCamera();
  }, { passive: false });

  viewport.addEventListener("pointerdown", (e) => {
    if (e.button === 1 || e.button === 2) return;
    viewport.setPointerCapture(e.pointerId);
    const worldPt = screenToWorld(e.clientX, e.clientY);
    const t = activeTool();

    if (t === "city") {
      const hit = cityFromEvent(e);
      if (hit) {
        selectedId = hit.id;
        draggingCity = { id: hit.id, dx: worldPt.x - hit.x, dy: worldPt.y - hit.y };
        renderCities();
        return;
      }
      selectedId = null;
      renderCities();
      placeCity(worldPt.x, worldPt.y);
      return;
    }

    if (t === "pan") {
      panning = true;
      panStart = { x: e.clientX, y: e.clientY, camX, camY };
      updateToolClass();
      return;
    }

    if (t === "land" || t === "sea") {
      snapshotLand();
      drawing = true;
      lastX = worldPt.x;
      lastY = worldPt.y;
      paintAt(worldPt.x, worldPt.y, null, null);
      markDirty();
    }
  });

  viewport.addEventListener("pointermove", (e) => {
    moveBrushCursor(e.clientX, e.clientY);
    const worldPt = screenToWorld(e.clientX, e.clientY);

    if (draggingCity) {
      const city = cityById(draggingCity.id);
      if (city) {
        city.x = Math.max(0, Math.min(SIZE, worldPt.x - draggingCity.dx));
        city.y = Math.max(0, Math.min(SIZE, worldPt.y - draggingCity.dy));
        renderCities();
        markDirty();
      }
      return;
    }

    if (panning && panStart) {
      camX = panStart.camX - (e.clientX - panStart.x) / scale;
      camY = panStart.camY - (e.clientY - panStart.y) / scale;
      applyCamera();
      return;
    }

    if (drawing) {
      paintAt(worldPt.x, worldPt.y, lastX, lastY);
      lastX = worldPt.x;
      lastY = worldPt.y;
    }
  });

  function endPointer() {
    if (drawing || draggingCity) markDirty();
    drawing = false;
    panning = false;
    panStart = null;
    draggingCity = null;
    updateToolClass();
  }

  viewport.addEventListener("pointerup", endPointer);
  viewport.addEventListener("pointercancel", endPointer);
  viewport.addEventListener("contextmenu", (e) => e.preventDefault());

  document.querySelectorAll("#tools [data-tool]").forEach((btn) => {
    btn.addEventListener("click", () => setTool(btn.dataset.tool));
  });

  brushInput.addEventListener("input", () => {
    brushSize = Number(brushInput.value) || 40;
    updateBrushCursorSize();
  });

  document.getElementById("btn-undo").addEventListener("click", () => undo());
  document.getElementById("btn-save").addEventListener("click", () => save());
  document.getElementById("btn-city-rename").addEventListener("click", () => {
    const city = cityById(selectedId);
    if (!city) return;
    const next = prompt("Название города", city.name);
    if (next == null) return;
    const name = next.trim();
    if (!name) return;
    city.name = name;
    renderCities();
    markDirty();
  });
  document.getElementById("btn-city-del").addEventListener("click", () => {
    if (!selectedId) return;
    cities = cities.filter((c) => c.id !== selectedId);
    selectedId = null;
    renderCities();
    markDirty();
  });

  window.addEventListener("keydown", (e) => {
    if (e.code === "Space" && !e.repeat) {
      e.preventDefault();
      spacePan = true;
      updateToolClass();
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
      e.preventDefault();
      undo();
    }
    if (e.key === "Delete" || e.key === "Backspace") {
      if (selectedId && tool === "city" && document.activeElement === document.body) {
        e.preventDefault();
        cities = cities.filter((c) => c.id !== selectedId);
        selectedId = null;
        renderCities();
        markDirty();
      }
    }
    if (!e.ctrlKey && !e.metaKey && !e.altKey) {
      if (e.key === "1") setTool("pan");
      if (e.key === "2") setTool("land");
      if (e.key === "3") setTool("sea");
      if (e.key === "4") setTool("city");
    }
  });

  window.addEventListener("keyup", (e) => {
    if (e.code === "Space") {
      spacePan = false;
      updateToolClass();
    }
  });

  window.addEventListener("resize", applyCamera);

  window.addEventListener("beforeunload", (e) => {
    if (!dirty) return;
    e.preventDefault();
    e.returnValue = "";
  });

  async function load() {
    const metaRes = await fetch("/api/maps/" + encodeURIComponent(slug), {
      cache: "no-store",
      credentials: "same-origin",
    });
    if (metaRes.status === 401) { location.href = "/login"; return; }
    if (metaRes.status === 404) { location.href = "/editor/maps"; return; }
    if (!metaRes.ok) throw new Error("Не удалось открыть карту");
    const meta = await metaRes.json();
    titleEl.textContent = meta.name || slug;
    document.title = (meta.name || slug) + " — Создание Карт";

    const docRes = await fetch("/api/maps/" + encodeURIComponent(slug) + "/doc", {
      cache: "no-store",
      credentials: "same-origin",
    });
    if (!docRes.ok) throw new Error("Не удалось загрузить карту");
    const doc = await docRes.json();
    cities = Array.isArray(doc.cities) ? doc.cities.map((c) => ({
      id: String(c.id || ("c" + Math.random().toString(36).slice(2, 8))),
      x: Number(c.x) || 0,
      y: Number(c.y) || 0,
      name: String(c.name || "Город"),
    })) : [];
    await restoreLand(doc.landPng || "");
    undoStack = [];
    if (doc.view && Number(doc.view.scale) > 0) {
      camX = Number(doc.view.x) || SIZE / 2;
      camY = Number(doc.view.y) || SIZE / 2;
      scale = Math.max(MIN_SCALE, Math.min(MAX_SCALE, Number(doc.view.scale)));
      applyCamera();
    } else {
      fitView();
    }
    dirty = false;
    setStatus("Загружено", "ok");
  }

  async function save() {
    const btn = document.getElementById("btn-save");
    btn.disabled = true;
    setStatus("Сохранение…");
    try {
      const body = {
        v: 1,
        size: SIZE,
        landPng: land.toDataURL("image/png"),
        cities: cities.map((c) => ({ id: c.id, x: c.x, y: c.y, name: c.name })),
        view: { x: camX, y: camY, scale },
      };
      const res = await fetch("/api/maps/" + encodeURIComponent(slug) + "/doc", {
        method: "PUT",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (res.status === 401) { location.href = "/login"; return; }
      if (!res.ok) throw new Error(data.error || "HTTP " + res.status);
      dirty = false;
      setStatus("Сохранено", "ok");
    } catch (e) {
      console.error(e);
      setStatus(e.message || "Не удалось сохранить", "error");
    } finally {
      btn.disabled = false;
    }
  }

  (async function boot() {
    const user = await window.DNDAuth.me();
    const acct = document.getElementById("account");
    if (user) window.DNDAuth.mountAccountBar(user, acct);
    else { location.href = "/login"; return; }
    land.width = SIZE;
    land.height = SIZE;
    setTool("pan");
    try {
      await load();
    } catch (e) {
      console.error(e);
      setStatus(e.message || "Ошибка загрузки", "error");
      fitView();
    }
  })();
})();
