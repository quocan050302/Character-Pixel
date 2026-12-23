/* Character-Pixel Offline Preview & Authoring Studio (vanilla ES2020, zero deps) */
(() => {
  "use strict";

  const state = {
    bundles: [],
    activeBundleId: null,
    payload: null,
    pageImages: new Map(), // pageIndex -> HTMLImageElement
    pageMeta: new Map(),   // pageIndex -> page descriptor
    activeStateName: null,
    frameIndex: 0,
    playing: true,
    speed: 1,
    zoom: 2,
    bg: "checker",
    showGrid: true,
    showPivot: true,
    showCanonical: true,
    accumulatedSec: 0,
    lastRafMs: null,
    rafId: null,
    flashTimer: null,
    eventLog: [],
  };

  const el = {
    bundleSelect: document.getElementById("bundleSelect"),
    statusPill: document.getElementById("statusPill"),
    refreshBtn: document.getElementById("refreshBtn"),
    stateList: document.getElementById("stateList"),
    stateCountBadge: document.getElementById("stateCountBadge"),
    contactSheetsSection: document.getElementById("contactSheetsSection"),
    contactSheetList: document.getElementById("contactSheetList"),
    viewportGrid: document.getElementById("viewportGrid"),
    spriteStage: document.getElementById("spriteStage"),
    spriteCanvas: document.getElementById("spriteCanvas"),
    activeStateTitle: document.getElementById("activeStateTitle"),
    eventFlashBadge: document.getElementById("eventFlashBadge"),
    canonicalCard: document.getElementById("canonicalCard"),
    canonicalImg: document.getElementById("canonicalImg"),
    canonicalEmpty: document.getElementById("canonicalEmpty"),
    canonicalMeta: document.getElementById("canonicalMeta"),
    prevBtn: document.getElementById("prevBtn"),
    playBtn: document.getElementById("playBtn"),
    nextBtn: document.getElementById("nextBtn"),
    frameCounterText: document.getElementById("frameCounterText"),
    frameScrubber: document.getElementById("frameScrubber"),
    scrubberTicks: document.getElementById("scrubberTicks"),
    eventLogList: document.getElementById("eventLogList"),
    clearLogBtn: document.getElementById("clearLogBtn"),
    toggleGridBtn: document.getElementById("toggleGridBtn"),
    togglePivotBtn: document.getElementById("togglePivotBtn"),
    toggleCanonicalBtn: document.getElementById("toggleCanonicalBtn"),
    qcBadge: document.getElementById("qcBadge"),
    qcSourceBadge: document.getElementById("qcSourceBadge"),
    qcList: document.getElementById("qcList"),
    insActor: document.getElementById("insActor"),
    insState: document.getElementById("insState"),
    insFrame: document.getElementById("insFrame"),
    insRect: document.getElementById("insRect"),
    insPage: document.getElementById("insPage"),
    insFps: document.getElementById("insFps"),
    insCell: document.getElementById("insCell"),
    insPivot: document.getElementById("insPivot"),
    insEvents: document.getElementById("insEvents"),
    insSemiAlpha: document.getElementById("insSemiAlpha"),
    ctrlCellW: document.getElementById("ctrlCellW"),
    ctrlCellH: document.getElementById("ctrlCellH"),
    ctrlPivotX: document.getElementById("ctrlPivotX"),
    ctrlPivotY: document.getElementById("ctrlPivotY"),
    ctrlKeyPicker: document.getElementById("ctrlKeyPicker"),
    ctrlKeyHex: document.getElementById("ctrlKeyHex"),
    ctrlScale: document.getElementById("ctrlScale"),
    ctrlAllowAliases: document.getElementById("ctrlAllowAliases"),
    rebuildBtn: document.getElementById("rebuildBtn"),
    validateBtn: document.getElementById("validateBtn"),
    exportGenericBtn: document.getElementById("exportGenericBtn"),
    exportRobloxBtn: document.getElementById("exportRobloxBtn"),
    actionOutput: document.getElementById("actionOutput"),
  };

  function setStatus(text, kind) {
    el.statusPill.textContent = text;
    el.statusPill.className = `pill pill-${kind}`;
  }

  function setOutput(data) {
    el.actionOutput.textContent = typeof data === "string"
      ? data
      : JSON.stringify(data, null, 2);
  }

  function getActiveState() {
    if (!state.payload || !state.activeStateName) return null;
    return state.payload.states[state.activeStateName] || null;
  }

  function eventsAtFrame(st, frameIdx) {
    if (!st || !Array.isArray(st.events)) return [];
    return st.events.filter((ev) => Number(ev.frame) === Number(frameIdx));
  }

  function triggerEventBadge(st, frameIdx) {
    const hits = eventsAtFrame(st, frameIdx);
    if (hits.length === 0) return;

    const label = hits.map((h) => `${h.name}@${h.frame}`).join(" • ");
    el.eventFlashBadge.textContent = `EVENT: ${label.toUpperCase()}`;
    el.eventFlashBadge.classList.add("show");
    if (state.flashTimer) clearTimeout(state.flashTimer);
    state.flashTimer = setTimeout(() => {
      el.eventFlashBadge.classList.remove("show");
    }, 650);

    for (const h of hits) {
      state.eventLog.unshift({
        state: st.name,
        name: h.name,
        frame: h.frame,
        speed: state.speed,
      });
    }
    if (state.eventLog.length > 8) {
      state.eventLog.length = 8;
    }
    renderEventLog();
  }

  function renderEventLog() {
    el.eventLogList.innerHTML = "";
    if (state.eventLog.length === 0) {
      const span = document.createElement("span");
      span.className = "meta-dim";
      span.textContent = "Waiting for frame-crossing event cue…";
      el.eventLogList.appendChild(span);
      return;
    }
    for (const item of state.eventLog) {
      const pill = document.createElement("span");
      pill.className = "event-pill";
      pill.textContent = `${item.state} ${item.name}@${item.frame} (${item.speed}x)`;
      el.eventLogList.appendChild(pill);
    }
  }

  function loadImage(url) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error(`Failed to load ${url}`));
      img.src = url;
    });
  }

  async function fetchJson(url, opts) {
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({ error: `HTTP ${res.status}` }));
    if (!res.ok) {
      const msg = data.error || `HTTP ${res.status}`;
      throw new Error(msg);
    }
    return data;
  }

  async function loadHealth(preferredBundle) {
    setStatus("LOADING", "muted");
    try {
      const data = await fetchJson("/api/health");
      state.bundles = data.bundles || [];
      el.bundleSelect.innerHTML = "";
      for (const b of state.bundles) {
        const opt = document.createElement("option");
        opt.value = b.id;
        opt.textContent = b.label;
        el.bundleSelect.appendChild(opt);
      }
      if (state.bundles.length === 0) {
        setStatus("NO BUNDLES", "warn");
        setOutput("No sprite bundles found under outputs/ or assets/fixtures/.");
        return;
      }
      const nextId = preferredBundle && state.bundles.some((b) => b.id === preferredBundle)
        ? preferredBundle
        : (data.active_bundle || state.bundles[0].id);
      el.bundleSelect.value = nextId;
      await loadBundle(nextId);
    } catch (err) {
      setStatus("ERROR", "err");
      setOutput(`Health check failed: ${err.message}`);
    }
  }

  async function loadBundle(bundleId) {
    state.activeBundleId = bundleId;
    state.pageImages.clear();
    state.pageMeta.clear();
    setStatus("LOADING", "muted");

    try {
      const q = encodeURIComponent(bundleId);
      const payload = await fetchJson(`/api/manifest?bundle=${q}`);
      state.payload = payload;

      // Sync authoring inputs from loaded manifest.
      const manifest = payload.manifest || {};
      const cell = Array.isArray(manifest.cell) ? manifest.cell : [192, 192];
      const pivot = Array.isArray(manifest.pivot) ? manifest.pivot : [96, 184];
      el.ctrlCellW.value = String(cell[0]);
      el.ctrlCellH.value = String(cell[1]);
      el.ctrlPivotX.value = String(pivot[0]);
      el.ctrlPivotY.value = String(pivot[1]);

      // Load all atlas page images.
      const pages = payload.pages || [];
      await Promise.all(
        pages.map(async (p) => {
          state.pageMeta.set(Number(p.index), p);
          if (p.file_url) {
            try {
              const img = await loadImage(p.file_url);
              state.pageImages.set(Number(p.index), img);
            } catch (_) {
              // Handled in QC display.
            }
          }
        })
      );

      renderCanonical(payload.canonical_url, manifest.id || bundleId);
      renderContactSheets(payload.contact_sheets || []);
      renderStateList();
      renderQc(payload.qc);

      const stateNames = Object.keys(payload.states || {});
      const preferred = stateNames.includes("attack")
        ? "attack"
        : (stateNames.includes("idle") ? "idle" : stateNames[0]);
      if (preferred) {
        selectState(preferred, false);
      }

      if (payload.qc && payload.qc.ok) {
        setStatus(payload.qc.warnings.length ? "READY (WARN)" : "READY", payload.qc.warnings.length ? "warn" : "ok");
      } else {
        setStatus("QC ISSUES", "err");
      }
      renderEventLog();
    } catch (err) {
      setStatus("ERROR", "err");
      setOutput(`Failed to load bundle: ${err.message}`);
    }
  }

  function renderCanonical(url, label) {
    if (url) {
      el.canonicalImg.src = url;
      el.canonicalImg.hidden = false;
      el.canonicalEmpty.hidden = true;
      el.canonicalMeta.textContent = label;
    } else {
      el.canonicalImg.removeAttribute("src");
      el.canonicalImg.hidden = true;
      el.canonicalEmpty.hidden = false;
      el.canonicalMeta.textContent = "none";
    }
  }

  function renderContactSheets(sheets) {
    el.contactSheetList.innerHTML = "";
    if (!sheets.length) {
      el.contactSheetsSection.hidden = true;
      return;
    }
    el.contactSheetsSection.hidden = false;
    for (const s of sheets) {
      const a = document.createElement("a");
      a.className = "sheet-link";
      a.href = s.url;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = s.name;
      el.contactSheetList.appendChild(a);
    }
  }

  function renderStateList() {
    const statesObj = (state.payload && state.payload.states) || {};
    const names = Object.keys(statesObj);
    el.stateCountBadge.textContent = String(names.length);
    el.stateList.innerHTML = "";

    for (const name of names) {
      const st = statesObj[name];
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "state-item" + (name === state.activeStateName ? " active" : "");
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", String(name === state.activeStateName));

      const left = document.createElement("span");
      left.className = "state-name";
      left.textContent = name;

      const right = document.createElement("span");
      right.className = "state-meta";
      if (st.events && st.events.length > 0) {
        const dot = document.createElement("span");
        dot.className = "ev-dot";
        dot.title = st.events.map((e) => `${e.name}@${e.frame}`).join(", ");
        right.appendChild(dot);
      }
      const mode = st.loop ? "L" : (st.hold ? "H" : "1");
      const metaText = document.createElement("span");
      metaText.textContent = `${st.frames.length}f·${st.fps}fps·${mode}`;
      right.appendChild(metaText);

      btn.appendChild(left);
      btn.appendChild(right);
      btn.addEventListener("click", () => selectState(name, true));
      el.stateList.appendChild(btn);
    }
  }

  function renderScrubberTicks(st) {
    el.scrubberTicks.innerHTML = "";
    const count = st.frames.length;
    if (count <= 1 || !st.events || !st.events.length) return;
    for (const ev of st.events) {
      const pct = (ev.frame / (count - 1)) * 100;
      const tick = document.createElement("div");
      tick.className = "scrubber-tick";
      tick.style.left = `${pct}%`;
      tick.title = `${ev.name} @ frame ${ev.frame}`;
      el.scrubberTicks.appendChild(tick);
    }
  }

  function selectState(name, resetEventTrigger) {
    state.activeStateName = name;
    state.frameIndex = 0;
    state.accumulatedSec = 0;
    const st = getActiveState();
    if (!st) return;

    el.activeStateTitle.textContent = `${name.toUpperCase()} (${st.frames.length}f @ ${st.fps}fps)`;
    el.frameScrubber.max = String(Math.max(0, st.frames.length - 1));
    el.frameScrubber.value = "0";
    renderScrubberTicks(st);
    renderStateList();
    renderFrame();
    if (resetEventTrigger) {
      triggerEventBadge(st, 0);
    }
  }

  function renderQc(qc) {
    el.qcList.innerHTML = "";
    if (!qc) {
      el.qcBadge.textContent = "N/A";
      el.qcBadge.className = "pill pill-muted";
      el.qcSourceBadge.textContent = "—";
      return;
    }
    const errCount = (qc.errors || []).length;
    const warnCount = (qc.warnings || []).length;
    el.qcSourceBadge.textContent = qc.source || "structural";

    if (errCount > 0) {
      el.qcBadge.textContent = `${errCount} ERR`;
      el.qcBadge.className = "pill pill-err";
    } else if (warnCount > 0) {
      el.qcBadge.textContent = `${warnCount} WARN`;
      el.qcBadge.className = "pill pill-warn";
    } else {
      el.qcBadge.textContent = "PASS";
      el.qcBadge.className = "pill pill-ok";
    }

    if (errCount === 0 && warnCount === 0) {
      const li = document.createElement("li");
      li.className = "qc-ok";
      li.textContent = `All checks passed (${qc.checks.total_frames} frames, ${qc.checks.page_count} page(s)).`;
      el.qcList.appendChild(li);
      return;
    }

    for (const msg of qc.errors || []) {
      const li = document.createElement("li");
      li.className = "qc-err";
      li.textContent = `ERR: ${msg}`;
      el.qcList.appendChild(li);
    }
    for (const msg of qc.warnings || []) {
      const li = document.createElement("li");
      li.className = "qc-warn";
      li.textContent = `WARN: ${msg}`;
      el.qcList.appendChild(li);
    }
  }

  function renderFrame() {
    const st = getActiveState();
    if (!st || !state.payload || !st.frames.length) return;

    const manifest = state.payload.manifest || {};
    const frameTuple = st.frames[state.frameIndex] || st.frames[0];
    const [fx, fy, fw, fh, pageIdx] = frameTuple.map(Number);
    const cell = Array.isArray(manifest.cell) ? manifest.cell : [fw, fh];
    const pivot = Array.isArray(manifest.pivot) ? manifest.pivot : [Math.floor(cell[0] / 2), Math.max(0, cell[1] - 8)];

    const canvas = el.spriteCanvas;
    canvas.width = fw;
    canvas.height = fh;
    canvas.style.width = `${fw * state.zoom}px`;
    canvas.style.height = `${fh * state.zoom}px`;

    const ctx = canvas.getContext("2d");
    ctx.imageSmoothingEnabled = false;
    ctx.clearRect(0, 0, fw, fh);

    const img = state.pageImages.get(pageIdx);
    if (img) {
      ctx.drawImage(img, fx, fy, fw, fh, 0, 0, fw, fh);
    } else {
      ctx.fillStyle = "rgba(255, 93, 115, 0.25)";
      ctx.fillRect(0, 0, fw, fh);
      ctx.fillStyle = "#ff5d73";
      ctx.font = "11px monospace";
      ctx.fillText(`Missing p${pageIdx}`, 8, 20);
    }

    if (state.showGrid) {
      ctx.save();
      ctx.strokeStyle = "rgba(53, 208, 242, 0.22)";
      ctx.lineWidth = 1;
      const step = 32;
      for (let gx = step; gx < fw; gx += step) {
        ctx.beginPath();
        ctx.moveTo(gx + 0.5, 0);
        ctx.lineTo(gx + 0.5, fh);
        ctx.stroke();
      }
      for (let gy = step; gy < fh; gy += step) {
        ctx.beginPath();
        ctx.moveTo(0, gy + 0.5);
        ctx.lineTo(fw, gy + 0.5);
        ctx.stroke();
      }
      ctx.strokeStyle = "rgba(53, 208, 242, 0.45)";
      ctx.strokeRect(0.5, 0.5, fw - 1, fh - 1);
      ctx.restore();
    }

    if (state.showPivot) {
      const px = Math.min(fw - 1, Math.max(0, Number(pivot[0])));
      const py = Math.min(fh - 1, Math.max(0, Number(pivot[1])));
      ctx.save();
      // Foot baseline.
      ctx.strokeStyle = "rgba(230, 184, 76, 0.85)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(0, py + 0.5);
      ctx.lineTo(fw, py + 0.5);
      ctx.stroke();
      // Vertical center axis.
      ctx.strokeStyle = "rgba(230, 184, 76, 0.45)";
      ctx.beginPath();
      ctx.moveTo(px + 0.5, 0);
      ctx.lineTo(px + 0.5, fh);
      ctx.stroke();
      // Anchor diamond.
      ctx.fillStyle = "#e6b84c";
      ctx.beginPath();
      ctx.moveTo(px, py - 3);
      ctx.lineTo(px + 3, py);
      ctx.lineTo(px, py + 3);
      ctx.lineTo(px - 3, py);
      ctx.closePath();
      ctx.fill();
      ctx.restore();
    }

    // Update scrubber & inspector with REAL values from manifest/QC.
    el.frameScrubber.value = String(state.frameIndex);
    el.frameCounterText.textContent = `${state.frameIndex + 1} / ${st.frames.length}`;

    const pageInfo = state.pageMeta.get(pageIdx);
    const qcChecks = (state.payload.qc && state.payload.qc.checks) || {};
    el.insActor.textContent = manifest.id || state.activeBundleId || "—";
    el.insState.textContent = st.name + (st.is_alias ? ` (alias of ${st.alias_of})` : "");
    el.insFrame.textContent = `${state.frameIndex} (of 0..${st.frames.length - 1})`;
    el.insRect.textContent = `[${fx}, ${fy}, ${fw}, ${fh}]`;
    el.insPage.textContent = pageInfo ? `#${pageIdx} (${pageInfo.key})` : `#${pageIdx}`;
    el.insFps.textContent = `${st.fps} FPS (${st.loop ? "loop" : (st.hold ? "hold" : "once")})`;
    el.insCell.textContent = `[${cell[0]}, ${cell[1]}]`;
    el.insPivot.textContent = `[${pivot[0]}, ${pivot[1]}]`;
    el.insEvents.textContent = st.events && st.events.length
      ? st.events.map((e) => `${e.name}@${e.frame}`).join(", ")
      : "none";
    el.insSemiAlpha.textContent = qcChecks.semi_alpha_pixels === null || qcChecks.semi_alpha_pixels === undefined
      ? "n/a"
      : String(qcChecks.semi_alpha_pixels);
  }

  function stepFrame(delta) {
    const st = getActiveState();
    if (!st || !st.frames.length) return;
    const count = st.frames.length;
    const next = (state.frameIndex + delta + count) % count;
    state.frameIndex = next;
    state.accumulatedSec = 0;
    renderFrame();
    triggerEventBadge(st, next);
  }

  function tick(nowMs) {
    if (state.lastRafMs === null) {
      state.lastRafMs = nowMs;
    }
    const dt = Math.min(0.25, Math.max(0, (nowMs - state.lastRafMs) / 1000));
    state.lastRafMs = nowMs;

    const st = getActiveState();
    if (state.playing && st && st.frames.length > 0) {
      const frameDuration = 1 / Math.max(0.1, st.fps * state.speed);
      state.accumulatedSec += dt;
      const steps = Math.floor(state.accumulatedSec / frameDuration);

      if (steps > 0) {
        state.accumulatedSec -= steps * frameDuration;
        const count = st.frames.length;
        // Advance frame-by-frame so high playback speeds (2x / 4x) NEVER skip event cues!
        for (let s = 0; s < steps; s++) {
          let nextIdx;
          if (state.frameIndex + 1 < count) {
            nextIdx = state.frameIndex + 1;
          } else if (st.loop) {
            nextIdx = 0;
          } else if (st.hold) {
            nextIdx = count - 1;
            state.playing = false;
            el.playBtn.textContent = "Play";
            break;
          } else {
            // Non-loop preview restarts cleanly after a full pass so designers can inspect continuously.
            nextIdx = 0;
          }
          state.frameIndex = nextIdx;
          triggerEventBadge(st, nextIdx);
        }
        renderFrame();
      }
    }

    state.rafId = requestAnimationFrame(tick);
  }

  async function postAction(endpoint, body, label) {
    setOutput(`${label}…`);
    try {
      const res = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({ error: `HTTP ${res.status}` }));
      setOutput(data);
      return { ok: res.ok, data };
    } catch (err) {
      setOutput({ ok: false, error: err.message });
      return { ok: false, data: null };
    }
  }

  function wireEvents() {
    el.bundleSelect.addEventListener("change", () => loadBundle(el.bundleSelect.value));
    el.refreshBtn.addEventListener("click", () => loadHealth(state.activeBundleId));

    el.playBtn.addEventListener("click", () => {
      state.playing = !state.playing;
      el.playBtn.textContent = state.playing ? "Pause" : "Play";
      state.lastRafMs = null;
    });
    el.prevBtn.addEventListener("click", () => {
      state.playing = false;
      el.playBtn.textContent = "Play";
      stepFrame(-1);
    });
    el.nextBtn.addEventListener("click", () => {
      state.playing = false;
      el.playBtn.textContent = "Play";
      stepFrame(1);
    });

    el.frameScrubber.addEventListener("input", () => {
      state.playing = false;
      el.playBtn.textContent = "Play";
      const idx = Number(el.frameScrubber.value);
      state.frameIndex = idx;
      renderFrame();
      const st = getActiveState();
      if (st) triggerEventBadge(st, idx);
    });

    document.querySelectorAll("[data-speed]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.speed = Number(btn.dataset.speed);
        document.querySelectorAll("[data-speed]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
      });
    });

    document.querySelectorAll("[data-zoom]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.zoom = Number(btn.dataset.zoom);
        document.querySelectorAll("[data-zoom]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        renderFrame();
      });
    });

    document.querySelectorAll("[data-bg]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.bg = btn.dataset.bg;
        document.querySelectorAll("[data-bg]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        el.spriteStage.className = `canvas-stage bg-${state.bg}`;
      });
    });

    el.toggleGridBtn.addEventListener("click", () => {
      state.showGrid = !state.showGrid;
      el.toggleGridBtn.classList.toggle("active", state.showGrid);
      renderFrame();
    });
    el.togglePivotBtn.addEventListener("click", () => {
      state.showPivot = !state.showPivot;
      el.togglePivotBtn.classList.toggle("active", state.showPivot);
      renderFrame();
    });
    el.toggleCanonicalBtn.addEventListener("click", () => {
      state.showCanonical = !state.showCanonical;
      el.toggleCanonicalBtn.classList.toggle("active", state.showCanonical);
      el.canonicalCard.hidden = !state.showCanonical;
      el.viewportGrid.classList.toggle("single", !state.showCanonical);
    });

    el.clearLogBtn.addEventListener("click", () => {
      state.eventLog = [];
      renderEventLog();
    });

    el.ctrlKeyPicker.addEventListener("input", () => {
      el.ctrlKeyHex.value = el.ctrlKeyPicker.value.toUpperCase();
    });
    el.ctrlKeyHex.addEventListener("input", () => {
      if (/^#[0-9a-fA-F]{6}$/.test(el.ctrlKeyHex.value)) {
        el.ctrlKeyPicker.value = el.ctrlKeyHex.value.toLowerCase();
      }
    });

    el.rebuildBtn.addEventListener("click", async () => {
      const charId = ((state.payload && state.payload.manifest && state.payload.manifest.id) || "gate_warden")
        .replace(/_poc03$/, "");
      const body = {
        character_id: charId,
        cell_w: Number(el.ctrlCellW.value),
        cell_h: Number(el.ctrlCellH.value),
        pivot_x: Number(el.ctrlPivotX.value),
        pivot_y: Number(el.ctrlPivotY.value),
        key_color: el.ctrlKeyHex.value.trim(),
        scale: Number(el.ctrlScale.value),
      };
      const res = await postAction("/api/build", body, "Running offline build");
      if (res.ok) await loadHealth(state.activeBundleId);
    });

    el.validateBtn.addEventListener("click", async () => {
      const res = await postAction(
        "/api/validate",
        { bundle: state.activeBundleId },
        "Validating active bundle"
      );
      if (res.ok && res.data && res.data.qc) {
        renderQc(res.data.qc);
      }
    });

    el.exportGenericBtn.addEventListener("click", () => {
      postAction(
        "/api/export",
        { bundle: state.activeBundleId, target: "generic" },
        "Exporting generic bundle"
      );
    });

    el.exportRobloxBtn.addEventListener("click", () => {
      postAction(
        "/api/export",
        {
          bundle: state.activeBundleId,
          target: "roblox",
          allow_aliases: el.ctrlAllowAliases.checked,
        },
        "Exporting Roblox bundle"
      );
    });
  }

  function init() {
    el.playBtn.textContent = state.playing ? "Pause" : "Play";
    wireEvents();
    loadHealth(null);
    state.rafId = requestAnimationFrame(tick);
  }

  init();
})();
