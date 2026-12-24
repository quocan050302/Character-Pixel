(() => {
  "use strict";

  const CHECKLIST_LABELS = {
    silhouette_locked: "Silhouette matches reference character",
    weapon_grip_match: "Weapon / shield design and grip locked",
    armor_motifs_match: "Armor motifs and accessories preserved",
    palette_match: "Color palette consistent",
    facing_correct: "Facing direction correct",
    proportions_consistent: "Head/body proportions consistent",
  };

  const state = {
    view: "library",
    profiles: [],
    defaultStates: {},
    projects: [],
    activeProjectId: null,
    activeProject: null,
    canBg: "checker",
    canZoom: 2,
    ncImageObj: null,
    ncImageDataUrl: null,
    ncFileMime: null,
    ncFileName: null,

    // Animation review state
    bundles: [],
    activeBundleId: null,
    data: null,
    pageImages: new Map(),
    activeState: null,
    frameIndex: 0,
    playing: false,
    speed: 1,
    zoom: 2,
    bgMode: "checker",
    showGrid: true,
    showPivot: true,
    showCanonical: true,
    layerMode: "composite",
    roles: {},
    capabilities: null,
    skills: [],
    vfxComponents: [],
    vfxMode: "composite",
    vfxDebugOverlay: true,
    phases: [],
    selectedPhaseId: null,
    rafId: null,
    lastTs: 0,
    accumSec: 0,
    flashTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function setStatus(text, kind) {
    const pill = $("statusPill");
    if (!pill) return;
    pill.textContent = text;
    pill.className = `pill pill-${kind || "muted"}`;
  }

  function statusPillClass(status) {
    const s = String(status || "").toUpperCase();
    if (s === "APPROVED" || s === "TECHNICAL_PASS" || s === "GENERATED") return "ok";
    if (s === "WAITING_FOR_AGENT" || s === "RUNNING") return "cyan";
    if (s === "PROVISIONAL" || s === "REVIEW_PENDING" || s === "PAUSED" || s === "NEEDS_REPAIR" || s === "STALE") return "warn";
    if (s === "BLOCKED" || s === "CANCELLED" || s === "REJECTED") return "err";
    return "muted";
  }

  async function apiGet(url) {
    const res = await fetch(url, { cache: "no-store" });
    const data = await res.json();
    if (!res.ok) {
      const err = new Error(data.error || `HTTP ${res.status}`);
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  async function apiPost(url, payload) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    });
    const data = await res.json();
    if (!res.ok) {
      const err = new Error(data.error || `HTTP ${res.status}`);
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function readFileAsDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ""));
      reader.onerror = () => reject(new Error("Failed to read file."));
      reader.readAsDataURL(file);
    });
  }

  function switchView(viewName) {
    state.view = viewName;
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === viewName);
    });
    document.querySelectorAll(".view").forEach((sec) => {
      sec.classList.toggle("active", sec.id === `view-${viewName}`);
    });
    if (viewName === "library") loadProjects();
    if (viewName === "batch") loadBatch();
    if (viewName === "canonical") renderCanonicalReview();
    if (viewName === "factory") renderFactoryView();
    if (viewName === "export") renderExportView();
    if (viewName === "review") renderFrame();
    if (viewName === "skills") renderSkillsView();
    if (viewName === "vfx") renderVfxView();
    if (viewName === "phases") renderPhasesView();
  }

  // ---- Profiles & New Character ----
  async function loadProfiles() {
    try {
      const res = await apiGet("/api/profiles");
      state.profiles = res.profiles || [];
      state.defaultStates = res.default_states || {};
      const sel = $("ncProfile");
      sel.innerHTML = "";
      state.profiles.forEach((p) => {
        const opt = document.createElement("option");
        opt.value = p.profile_id;
        opt.textContent = `${p.profile_id} (${p.total_frames || "?"}f)`;
        sel.appendChild(opt);
      });
      renderNewCharStates();
    } catch (err) {
      $("ncOutput").textContent = `Profile load error: ${err.message}`;
    }
  }

  function renderNewCharStates() {
    const pid = $("ncProfile").value;
    const prof = state.profiles.find((p) => p.profile_id === pid);
    const statesObj = (prof && prof.states) || state.defaultStates || {};
    const wrap = $("ncStateChecks");
    wrap.innerHTML = "";
    Object.keys(statesObj).forEach((name) => {
      const lbl = document.createElement("label");
      lbl.className = "check-chip";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = true;
      cb.value = name;
      lbl.appendChild(cb);
      lbl.appendChild(document.createTextNode(`${name} (${statesObj[name].frames || statesObj[name].frame_count || 6}f)`));
      wrap.appendChild(lbl);
    });
  }

  function drawCropPreview() {
    const canvas = $("ncPreviewCanvas");
    const ctx = canvas.getContext("2d");
    const img = state.ncImageObj;
    if (!img) {
      canvas.width = 320;
      canvas.height = 240;
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      return;
    }
    const maxW = 420;
    const scale = Math.min(1, maxW / img.width);
    canvas.width = Math.max(1, Math.round(img.width * scale));
    canvas.height = Math.max(1, Math.round(img.height * scale));
    ctx.imageSmoothingEnabled = false;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);

    const cx = parseInt($("ncCropX").value, 10);
    const cy = parseInt($("ncCropY").value, 10);
    const cw = parseInt($("ncCropW").value, 10);
    const ch = parseInt($("ncCropH").value, 10);
    if (!Number.isNaN(cx) || !Number.isNaN(cy) || !Number.isNaN(cw) || !Number.isNaN(ch)) {
      const x = (Number.isNaN(cx) ? 0 : cx) * scale;
      const y = (Number.isNaN(cy) ? 0 : cy) * scale;
      const w = (Number.isNaN(cw) ? img.width : cw) * scale;
      const h = (Number.isNaN(ch) ? img.height : ch) * scale;
      ctx.strokeStyle = "#e6b84c";
      ctx.lineWidth = 2;
      ctx.strokeRect(x, y, w, h);
    }
  }

  // ---- (1) Project Library ----
  async function loadProjects() {
    const params = new URLSearchParams();
    if ($("libSearch").value.trim()) params.set("q", $("libSearch").value.trim());
    if ($("libTierFilter").value) params.set("tier", $("libTierFilter").value);
    if ($("libStatusFilter").value) params.set("status", $("libStatusFilter").value);
    if ($("libProfileFilter").value) params.set("profile", $("libProfileFilter").value);

    try {
      const res = await apiGet(`/api/projects?${params.toString()}`);
      state.projects = res.projects || [];
      $("libCountBadge").textContent = `${state.projects.length} project${state.projects.length === 1 ? "" : "s"}`;
      const grid = $("libGrid");
      grid.innerHTML = "";
      if (!state.projects.length) {
        const empty = document.createElement("div");
        empty.className = "card empty-note";
        empty.textContent = "No projects yet. Click '+ New Character' to upload a reference and create one on disk.";
        grid.appendChild(empty);
        return;
      }
      state.projects.forEach((p) => {
        const card = document.createElement("article");
        card.className = "project-card";
        const thumb = document.createElement("div");
        thumb.className = "project-thumb bg-checker";
        const imgUrl = p.canonical_url || p.cropped_url || p.reference_url;
        if (imgUrl) {
          const img = document.createElement("img");
          img.src = imgUrl;
          img.alt = p.character_id;
          thumb.appendChild(img);
        } else {
          thumb.innerHTML = `<span class="empty-note">No thumbnail</span>`;
        }
        const body = document.createElement("div");
        body.className = "project-body";
        body.innerHTML = `
          <div class="project-title-row">
            <span class="project-title">${escapeHtml(p.display_name)}</span>
            <span class="pill pill-${escapeHtml(statusPillClass(p.status))}">${escapeHtml(p.status)}</span>
          </div>
          <div class="project-meta">
            <span>id: ${escapeHtml(p.character_id)}</span>
            <span>tier: ${escapeHtml(p.tier)}</span>
            <span>profile: ${escapeHtml(p.profile)}</span>
          </div>
          <div class="project-meta">
            <span>states: ${escapeHtml(p.completed_states)}/${escapeHtml(p.total_states)}</span>
            <span>canonical: ${escapeHtml(p.approval_status)}</span>
            <span>v${escapeHtml(p.version)}</span>
          </div>
        `;
        const actions = document.createElement("div");
        actions.className = "project-actions";
        const openBtn = document.createElement("button");
        openBtn.className = "btn btn-cyan btn-xs";
        openBtn.type = "button";
        openBtn.textContent = "Canonical";
        openBtn.onclick = () => selectProject(p.character_id, "canonical");
        const facBtn = document.createElement("button");
        facBtn.className = "btn btn-gold btn-xs";
        facBtn.type = "button";
        facBtn.textContent = "Factory";
        facBtn.onclick = () => selectProject(p.character_id, "factory");
        actions.appendChild(openBtn);
        actions.appendChild(facBtn);
        body.appendChild(actions);
        card.appendChild(thumb);
        card.appendChild(body);
        grid.appendChild(card);
      });
    } catch (err) {
      $("libCountBadge").textContent = "error";
    }
  }

  async function selectProject(characterId, targetView) {
    try {
      const detail = await apiGet(`/api/projects/${encodeURIComponent(characterId)}`);
      state.activeProjectId = characterId;
      state.activeProject = detail;
      const pill = $("activeProjectPill");
      pill.textContent = `PROJECT: ${characterId}`;
      pill.className = `pill pill-${statusPillClass(detail.summary.status)}`;
      if (targetView) switchView(targetView);
      else {
        renderCanonicalReview();
        renderFactoryView();
        renderExportView();
        if (state.view === "skills") renderSkillsView();
        if (state.view === "vfx") renderVfxView();
        if (state.view === "phases") renderPhasesView();
      }
    } catch (err) {
      setStatus(`ERR: ${err.message}`, "err");
    }
  }

  // ---- (3) Canonical Review ----
  function renderCanonicalReview() {
    const p = state.activeProject;
    $("canEmptyBanner").hidden = Boolean(p);
    $("canWorkspace").hidden = !p;
    if (!p) return;

    const approval = p.identity.approval_status || "PROVISIONAL";
    const badge = $("canApprovalBadge");
    badge.textContent = approval;
    badge.className = `pill pill-${statusPillClass(approval)}`;
    $("canRevBadge").textContent = p.identity.canonical_rev || "no rev";

    const refUrl = p.summary.cropped_url || p.summary.reference_url;
    if (refUrl) {
      $("canRefImg").src = refUrl;
      $("canRefImg").hidden = false;
      $("canRefEmpty").hidden = true;
      const ref = p.project.reference || {};
      $("canRefMeta").textContent = `${ref.width || "?"}x${ref.height || "?"} (${ref.format || ""})`;
    } else {
      $("canRefImg").hidden = true;
      $("canRefEmpty").hidden = false;
    }

    const candUrl = p.summary.canonical_url;
    if (candUrl) {
      $("canCandImg").src = candUrl;
      $("canCandImg").hidden = false;
      $("canCandEmpty").hidden = true;
      $("canCandMeta").textContent = `${p.identity.canonical_rev} | ${String(p.identity.canonical_sha256 || "").slice(0, 12)}`;
    } else {
      $("canCandImg").hidden = true;
      $("canCandEmpty").hidden = false;
      $("canCandMeta").textContent = "none";
    }

    applyCanonicalStageVisuals();

    const clWrap = $("canChecklist");
    clWrap.innerHTML = "";
    const currentCl = p.identity.checklist || {};
    Object.keys(CHECKLIST_LABELS).forEach((k) => {
      const lbl = document.createElement("label");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.dataset.checkKey = k;
      cb.checked = Boolean(currentCl[k]);
      lbl.appendChild(cb);
      lbl.appendChild(document.createTextNode(CHECKLIST_LABELS[k]));
      clWrap.appendChild(lbl);
    });

    const anc = p.identity.anchor || {};
    $("ancFootX").value = anc.foot_x ?? "";
    $("ancFootY").value = anc.foot_y ?? "";
    $("ancBodyX").value = anc.body_x ?? "";
    $("ancBodyY").value = anc.body_y ?? "";
    $("ancBodyW").value = anc.body_w ?? "";
    $("ancBodyH").value = anc.body_h ?? "";
    $("canNotes").value = (p.canonical_review && p.canonical_review.notes) || "";

    const revList = $("canRevList");
    revList.innerHTML = "";
    const revs = p.canonical_revisions || [];
    if (!revs.length) {
      const li = document.createElement("li");
      li.className = "qc-warn";
      li.textContent = "No canonical revisions uploaded yet (PROVISIONAL).";
      revList.appendChild(li);
    } else {
      revs.forEach((r) => {
        const li = document.createElement("li");
        li.className = r.approval_status === "APPROVED" ? "qc-ok" : "qc-warn";
        li.textContent = `${r.rev} — ${r.approval_status} — sha256=${String(r.sha256 || "").slice(0, 12)}`;
        revList.appendChild(li);
      });
    }
  }

  function applyCanonicalStageVisuals() {
    const bgCls = state.canBg === "battle" ? "bg-battle" : state.canBg === "light" ? "bg-light" : "bg-checker";
    $("canRefStage").className = `canvas-stage ${bgCls}`;
    $("canCandStage").className = `canvas-stage ${bgCls}`;
    const size = `${state.canZoom * 160}px`;
    $("canRefImg").style.maxHeight = size;
    $("canCandImg").style.maxHeight = size;
  }

  async function submitCanonicalReview(decision, approveFlag) {
    if (!state.activeProjectId) return;
    const checklist = {};
    document.querySelectorAll("#canChecklist input[type=checkbox]").forEach((cb) => {
      checklist[cb.dataset.checkKey] = cb.checked;
    });
    const anchor = {
      foot_x: parseInt($("ancFootX").value || "0", 10),
      foot_y: parseInt($("ancFootY").value || "0", 10),
      body_x: parseInt($("ancBodyX").value || "0", 10),
      body_y: parseInt($("ancBodyY").value || "0", 10),
      body_w: parseInt($("ancBodyW").value || "1", 10),
      body_h: parseInt($("ancBodyH").value || "1", 10),
    };
    try {
      const detail = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/canonical/review`, {
        checklist,
        anchor,
        notes: $("canNotes").value,
        decision,
        approve: Boolean(approveFlag),
      });
      state.activeProject = detail;
      renderCanonicalReview();
      $("canOutput").textContent = `Saved! approval_status=${detail.identity.approval_status} rev=${detail.identity.canonical_rev || "none"}`;
    } catch (err) {
      $("canOutput").textContent = `ERROR: ${err.message}`;
    }
  }

  // ---- (4) Animation Factory ----
  function renderFactoryView() {
    const p = state.activeProject;
    $("facEmptyBanner").hidden = Boolean(p);
    $("facWorkspace").hidden = !p;
    if (!p) return;

    const rows = p.states || [];
    $("facSummaryMeta").textContent = `${p.summary.completed_states}/${p.summary.total_states} generated | ${rows.length} states`;
    const tbody = $("facTableBody");
    tbody.innerHTML = "";
    const retrySel = $("facRetryState");
    const prevSel = retrySel.value;
    retrySel.innerHTML = "";

    rows.forEach((r) => {
      const opt = document.createElement("option");
      opt.value = r.state;
      opt.textContent = r.state;
      retrySel.appendChild(opt);

      const tr = document.createElement("tr");
      const job = (p.jobs || []).slice().reverse().find((j) => j.job_id === r.job_id);
      const genLabel = r.raw_present ? (r.generated_count > 0 ? String(r.generated_count) : "raw") : "0";
      tr.innerHTML = `
        <td><input type="checkbox" class="fac-state-cb" value="${escapeHtml(r.state)}" /></td>
        <td class="mono"><strong>${escapeHtml(r.state)}</strong></td>
        <td class="mono">${escapeHtml(r.grid)}</td>
        <td class="mono">${escapeHtml(r.frame_target)}</td>
        <td class="mono">${escapeHtml(genLabel)}</td>
        <td class="mono">${escapeHtml(r.attempt)}</td>
        <td><span class="pill pill-${escapeHtml(statusPillClass(r.status))}">${escapeHtml(r.status)}</span></td>
        <td class="mono">${escapeHtml(r.error || (r.latest_rev ? r.latest_rev : "—"))}</td>
      `;
      const tdAct = document.createElement("td");
      tdAct.className = "row-actions";

      if (job && job.rendered_prompt) {
        const promptBtn = document.createElement("button");
        promptBtn.className = "btn btn-cyan btn-xs";
        promptBtn.type = "button";
        promptBtn.textContent = "Prompt";
        promptBtn.onclick = () => {
          $("facDispatchBox").textContent = `${job.rendered_prompt}\n\n---\n${JSON.stringify(job, null, 2)}`;
        };
        tdAct.appendChild(promptBtn);
      }

      if (r.job_id) {
        ["pause", "resume", "cancel"].forEach((act) => {
          const btn = document.createElement("button");
          btn.className = "btn btn-secondary btn-xs";
          btn.type = "button";
          btn.textContent = act[0].toUpperCase() + act.slice(1);
          btn.onclick = () => runJobAction(r.job_id, r.state, act);
          tdAct.appendChild(btn);
        });
      }

      const retryBtn = document.createElement("button");
      retryBtn.className = "btn btn-warn btn-xs";
      retryBtn.type = "button";
      retryBtn.textContent = "Retry";
      retryBtn.onclick = () => runJobAction(r.job_id, r.state, "retry");
      tdAct.appendChild(retryBtn);

      tr.appendChild(tdAct);
      tbody.appendChild(tr);
    });
    if (prevSel) retrySel.value = prevSel;
  }

  async function generateJobs(allFlag) {
    if (!state.activeProjectId) return;
    const selected = Array.from(document.querySelectorAll(".fac-state-cb:checked")).map((el) => el.value);
    if (!allFlag && !selected.length) {
      $("facActionOutput").textContent = "Select at least one state checkbox, or click Generate All.";
      return;
    }
    try {
      const res = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/jobs/generate`, {
        all: allFlag,
        states: selected,
      });
      $("facActionOutput").textContent = `${res.status}: Created ${res.created_jobs.length} job request(s).`;
      if (res.created_jobs.length) {
        const first = res.created_jobs[0];
        $("facDispatchBox").textContent = res.created_jobs
          .map((j) => j.rendered_prompt)
          .join("\n\n================================\n\n") + `\n\n--- FIRST JOB JSON ---\n${JSON.stringify(first, null, 2)}`;
      }
      await selectProject(state.activeProjectId);
    } catch (err) {
      $("facActionOutput").textContent = `ERROR: ${err.message}`;
    }
  }

  async function runJobAction(jobId, stateName, action, extra) {
    if (!state.activeProjectId) return;
    try {
      const res = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/jobs/action`, {
        job_id: jobId || undefined,
        state: stateName || undefined,
        action,
        ...(extra || {}),
      });
      $("facActionOutput").textContent = `Job action '${action}' -> ${res.job.job_id} (${res.job.status})`;
      if (res.job && res.job.rendered_prompt && action === "retry") {
        $("facDispatchBox").textContent = `${res.job.rendered_prompt}\n\n---\n${JSON.stringify(res.job, null, 2)}`;
      }
      await selectProject(state.activeProjectId);
    } catch (err) {
      $("facActionOutput").textContent = `ERROR: ${err.message}`;
    }
  }

  // ---- (6) Build / Export ----
  function renderExportView() {
    const p = state.activeProject;
    const list = $("expBuildsList");
    list.innerHTML = "";
    if (!p) {
      list.textContent = "Select a project in Project Library to view its versioned build history. You can still validate/export the active bundle above.";
      return;
    }
    const builds = p.builds || [];
    if (!builds.length) {
      list.textContent = "No project build snapshots recorded yet.";
      return;
    }
    builds.slice().reverse().forEach((b) => {
      const div = document.createElement("div");
      div.className = "build-item";
      const g = b.gates || {};
      div.textContent = `${b.rev} | variant=${b.variant} | target=${b.target} | tech=${g.technical_export_valid} owner=${g.owner_approved} prod=${g.production_ready} | checksums=${Object.keys(b.checksums || {}).length}`;
      list.appendChild(div);
    });
    if (builds.length) {
      const latest = builds[builds.length - 1].gates || {};
      $("gateTech").textContent = String(Boolean(latest.technical_export_valid));
      $("gateOwner").textContent = String(Boolean(latest.owner_approved));
      $("gateContract").textContent = String(Boolean(latest.contract_compatible));
      $("gateProd").textContent = `${Boolean(latest.production_ready)} (fail-closed)`;
    }
  }

  function updateRoleCue() {
    const el = $("ncRoleCue");
    if (!el) return;
    const roleId = $("ncRole").value;
    const r = state.roles[roleId];
    if (!r) {
      el.textContent = `Role '${roleId}' selected.`;
      return;
    }
    const mode = r.anchor_mode || "ground";
    const cues = r.choreography_cues || "";
    const vfx = r.vfx_notes || "";
    const adv = r.key_color_advisory || "";
    el.textContent = `anchor_mode=${mode}${cues ? " | " + cues : ""}${vfx ? " | VFX: " + vfx : ""}${adv ? " | Advisory: " + adv : ""}`;
  }

  function renderCapabilities(caps) {
    if (!caps) return;
    state.capabilities = caps;
    const setCap = (id, key, val) => {
      const el = $(id);
      if (!el) return;
      const b = Boolean(val);
      el.textContent = `${key}: ${b}`;
      el.className = `pill ${key === "DIRECT_AI_EXECUTION_AVAILABLE" ? (b ? "pill-ok" : "pill-warn") : (b ? "pill-ok" : "pill-err")}`;
    };
    setCap("capOffline", "OFFLINE_BUILD_AVAILABLE", caps.OFFLINE_BUILD_AVAILABLE);
    setCap("capAgent", "AGENT_AUTOMATED_AVAILABLE", caps.AGENT_AUTOMATED_AVAILABLE);
    setCap("capDirect", "DIRECT_AI_EXECUTION_AVAILABLE", caps.DIRECT_AI_EXECUTION_AVAILABLE);
    const execEl = $("capExecutor");
    if (execEl) {
      const connected = Boolean(caps.AI_EXECUTOR_CONNECTED);
      const label = connected ? "AI_EXECUTOR_CONNECTED" : (caps.executor_status || "WAITING_FOR_EXECUTOR");
      execEl.textContent = label;
      execEl.className = `pill ${connected ? "pill-ok" : "pill-warn"}`;
    }
  }

  async function loadRoles() {
    try {
      const res = await apiGet("/api/roles");
      state.roles = res.roles || {};
      const sel = $("ncRole");
      const keys = Object.keys(state.roles);
      if (keys.length) {
        const prev = sel.value;
        sel.innerHTML = "";
        keys.forEach((k) => {
          const r = state.roles[k];
          const opt = document.createElement("option");
          opt.value = k;
          opt.textContent = `${k} (${r.anchor_mode || "ground"})`;
          sel.appendChild(opt);
        });
        if (prev && state.roles[prev]) sel.value = prev;
      }
      updateRoleCue();
    } catch {
      updateRoleCue();
    }
  }

  async function loadWorkerStatus() {
    const sumEl = $("workerSummary");
    const outEl = $("workerLeasesOutput");
    if (!sumEl || !outEl) return;
    try {
      const data = await apiGet("/api/worker/status");
      if (data.capabilities) renderCapabilities(data.capabilities);
      const c = data.counts || {};
      sumEl.innerHTML = [
        `proto=${escapeHtml(data.protocol_version || "1.0.0")}`,
        `total=${escapeHtml(c.total_jobs || 0)}`,
        `waiting=${escapeHtml(c.waiting_for_agent || 0)}`,
        `claimed=${escapeHtml(c.claimed || 0)}`,
        `generating=${escapeHtml(c.generating || 0)}`,
        `expired=${escapeHtml(c.expired_leases || 0)}`,
        `unknown=${escapeHtml(c.unknown_provider_result || 0)}`,
        `repair=${escapeHtml(c.repair_needed || 0)}`,
        `blocked=${escapeHtml(c.blocked || 0)}`,
      ].map((t) => `<span class="worker-chip">${t}</span>`).join("");
      const leases = data.leases || [];
      outEl.textContent = leases.length
        ? JSON.stringify(leases, null, 2)
        : "No active or expired worker leases.";
    } catch (err) {
      sumEl.textContent = `Worker status error: ${err.message}`;
    }
  }

  async function runWorkerReconcile(dryRun) {
    try {
      const res = await apiPost("/api/worker/reconcile", { dry_run: Boolean(dryRun) });
      $("workerLeasesOutput").textContent = JSON.stringify(res, null, 2);
      await loadWorkerStatus();
      await loadBatch();
    } catch (err) {
      $("workerLeasesOutput").textContent = `Reconcile error: ${err.message}`;
    }
  }

  // ---- (7) Batch Queue ----
  async function loadBatch() {
    loadWorkerStatus();
    try {
      const data = await apiGet("/api/batch");
      $("statTotal").textContent = String(data.total_projects || 0);
      $("statWaiting").textContent = String(data.waiting_for_agent || 0);
      $("statPaused").textContent = String(data.paused || 0);
      $("statCancelled").textContent = String(data.cancelled || 0);
      const tbody = $("batchTableBody");
      tbody.innerHTML = "";
      if (!data.projects.length) {
        const tr = document.createElement("tr");
        tr.innerHTML = `<td colspan="8" class="empty-note">No projects in queue yet.</td>`;
        tbody.appendChild(tr);
        return;
      }
      data.projects.forEach((p) => {
        const tr = document.createElement("tr");
        const activeStr = p.active_job ? `${p.active_job.state} (a${p.active_job.attempt}, ${p.active_job.status})` : "—";
        const missingStr = (p.missing_states || []).length ? p.missing_states.join(", ") : "none";
        tr.innerHTML = `
          <td class="mono"><strong>${escapeHtml(p.character_id)}</strong></td>
          <td class="mono">${escapeHtml(p.tier)}</td>
          <td class="mono">${escapeHtml(p.profile)}</td>
          <td><span class="pill pill-${escapeHtml(statusPillClass(p.status))}">${escapeHtml(p.status)}</span></td>
          <td class="mono">${escapeHtml(p.completed_states)} / ${escapeHtml(p.total_states)}</td>
          <td class="mono">${escapeHtml(missingStr)}</td>
          <td class="mono">${escapeHtml(activeStr)}</td>
        `;
        const td = document.createElement("td");
        td.className = "row-actions";
        ["pause", "resume", "cancel"].forEach((act) => {
          const btn = document.createElement("button");
          btn.className = "btn btn-secondary btn-xs";
          btn.type = "button";
          btn.textContent = act[0].toUpperCase() + act.slice(1);
          btn.onclick = () => runBatchAction(act, p.character_id);
          td.appendChild(btn);
        });
        tr.appendChild(td);
        tbody.appendChild(tr);
      });
    } catch (err) {
      setStatus(`BATCH ERR: ${err.message}`, "err");
    }
  }

  async function runBatchAction(action, characterId) {
    try {
      await apiPost("/api/batch/action", { action, character_id: characterId || undefined });
      await loadBatch();
      await loadProjects();
      if (state.activeProjectId) await selectProject(state.activeProjectId);
    } catch (err) {
      setStatus(`ERR: ${err.message}`, "err");
    }
  }

  // ---- (5) Animation Review (preserved playback workbench) ----
  function getCellSize() {
    const m = state.data && state.data.manifest;
    if (m && Array.isArray(m.cell) && m.cell.length === 2) return [Number(m.cell[0]), Number(m.cell[1])];
    const poc = m && m.poc_meta && m.poc_meta.cell_size;
    if (Array.isArray(poc) && poc.length === 2) return [Number(poc[0]), Number(poc[1])];
    return [192, 192];
  }

  function getPivot() {
    const m = state.data && state.data.manifest;
    if (m && Array.isArray(m.pivot) && m.pivot.length === 2) return [Number(m.pivot[0]), Number(m.pivot[1])];
    const poc = m && m.poc_meta && m.poc_meta.ground_pivot;
    if (Array.isArray(poc) && poc.length === 2) return [Number(poc[0]), Number(poc[1])];
    const [cw, ch] = getCellSize();
    return [Math.floor(cw / 2), Math.max(0, ch - 8)];
  }

  function getActiveStateObj() {
    if (!state.data || !state.activeState) return null;
    return state.data.states[state.activeState] || null;
  }

  function triggerEventFlash(events, frameIdx) {
    const matched = events.filter((ev) => ev.frame === frameIdx);
    if (!matched.length) return;
    const label = matched.map((ev) => `${ev.name.toUpperCase()}@${frameIdx}`).join(" | ");
    const badge = $("eventFlashBadge");
    badge.textContent = label;
    badge.classList.add("show");
    clearTimeout(state.flashTimer);
    state.flashTimer = setTimeout(() => badge.classList.remove("show"), 650);

    const logList = $("eventLogList");
    const pill = document.createElement("span");
    pill.className = "event-pill";
    pill.textContent = `${state.activeState}: ${label}`;
    logList.prepend(pill);
    while (logList.children.length > 10) logList.removeChild(logList.lastChild);
  }

  function updateInspector() {
    const m = state.data && state.data.manifest;
    const st = getActiveStateObj();
    const [cw, ch] = getCellSize();
    const [px, py] = getPivot();
    $("insActor").textContent = (m && m.id) || "—";
    $("insCell").textContent = `${cw} x ${ch}`;
    $("insPivot").textContent = `[${px}, ${py}]`;
    const qc = state.data && state.data.qc;
    $("insSemiAlpha").textContent =
      qc && qc.checks && qc.checks.semi_alpha_pixels !== null && qc.checks.semi_alpha_pixels !== undefined
        ? String(qc.checks.semi_alpha_pixels)
        : "n/a";
    if (!st) {
      $("insState").textContent = "—";
      $("insFrame").textContent = "—";
      $("insRect").textContent = "—";
      $("insPage").textContent = "—";
      $("insFps").textContent = "—";
      $("insEvents").textContent = "—";
      $("frameCounterText").textContent = "0 / 0";
      return;
    }
    const total = st.frames.length;
    const idx = Math.min(Math.max(0, state.frameIndex), Math.max(0, total - 1));
    const tup = st.frames[idx] || [0, 0, 0, 0, 0];
    $("insState").textContent = st.name + (st.is_alias ? ` (alias→${st.alias_of || "?"})` : "");
    $("insFrame").textContent = `${idx} (of ${total})`;
    $("insRect").textContent = `[${tup[0]}, ${tup[1]}, ${tup[2]}, ${tup[3]}]`;
    $("insPage").textContent = String(tup[4]);
    const mode = st.hold ? "hold" : st.loop ? "loop" : "once";
    $("insFps").textContent = `${st.fps} fps / ${mode}`;
    $("insEvents").textContent = st.events.length ? st.events.map((e) => `${e.name}@${e.frame}`).join(", ") : "none";
    $("frameCounterText").textContent = total ? `${idx + 1} / ${total}` : "0 / 0";
    $("frameScrubber").value = String(idx);
  }

  function renderFrame() {
    const canvas = $("spriteCanvas");
    const ctx = canvas.getContext("2d");
    const [cw, ch] = getCellSize();
    const [px, py] = getPivot();
    const z = state.zoom;
    canvas.width = cw * z;
    canvas.height = ch * z;
    ctx.imageSmoothingEnabled = false;
    ctx.clearRect(0, 0, canvas.width, canvas.height);

    if (state.showGrid) {
      ctx.save();
      ctx.strokeStyle = state.bgMode === "light" ? "rgba(15,23,42,0.12)" : "rgba(53,208,242,0.18)";
      ctx.lineWidth = 1;
      const step = 16 * z;
      ctx.beginPath();
      for (let x = step; x < canvas.width; x += step) {
        ctx.moveTo(x + 0.5, 0);
        ctx.lineTo(x + 0.5, canvas.height);
      }
      for (let y = step; y < canvas.height; y += step) {
        ctx.moveTo(0, y + 0.5);
        ctx.lineTo(canvas.width, y + 0.5);
      }
      ctx.stroke();
      ctx.strokeStyle = "rgba(230,184,76,0.45)";
      ctx.strokeRect(0.5, 0.5, canvas.width - 1, canvas.height - 1);
      ctx.restore();
    }

    const st = getActiveStateObj();
    const layerBadge = $("layerStatusBadge");
    if (layerBadge) {
      const sep = (st && st.vfx_separation_status) || "SINGLE_COMPOSITE";
      layerBadge.textContent = state.layerMode === "composite" ? sep.toLowerCase() : `${state.layerMode} (${sep.toLowerCase()})`;
    }
    if (st && st.frames.length) {
      let framesForMode = st.frames;
      if (state.layerMode !== "composite" && st.layers && Array.isArray(st.layers[state.layerMode]) && st.layers[state.layerMode].length) {
        framesForMode = st.layers[state.layerMode];
      }
      const tup = framesForMode[Math.min(state.frameIndex, framesForMode.length - 1)];
      if (Array.isArray(tup) && tup.length >= 5) {
        const [sx, sy, sw, sh, pageIdx] = tup.map(Number);
        const img = state.pageImages.get(pageIdx);
        if (img && img.complete && img.naturalWidth > 0) {
          const dx = Math.round((cw - sw) / 2) * z;
          const dy = Math.round(py - sh) * z;
          const drawY = sw === cw && sh === ch ? 0 : Math.max(0, dy);
          ctx.drawImage(img, sx, sy, sw, sh, sw === cw && sh === ch ? 0 : dx, drawY, sw * z, sh * z);
        }
      }
    }

    if (state.showPivot) {
      const pxs = px * z;
      const pys = py * z;
      ctx.save();
      ctx.strokeStyle = "#e6b84c";
      ctx.lineWidth = Math.max(1, Math.min(2, z));
      ctx.beginPath();
      ctx.moveTo(pxs - 10 * z * 0.5, pys + 0.5);
      ctx.lineTo(pxs + 10 * z * 0.5, pys + 0.5);
      ctx.moveTo(pxs + 0.5, pys - 10 * z * 0.5);
      ctx.lineTo(pxs + 0.5, pys + 10 * z * 0.5);
      ctx.stroke();
      ctx.fillStyle = "#35d0f2";
      ctx.fillRect(pxs - 2, pys - 2, 4, 4);
      ctx.restore();
    }
    updateInspector();
  }

  function advanceOneFrame() {
    const st = getActiveStateObj();
    if (!st || !st.frames.length) return false;
    const total = st.frames.length;
    if (state.frameIndex + 1 < total) {
      state.frameIndex += 1;
      triggerEventFlash(st.events, state.frameIndex);
      renderFrame();
      return true;
    }
    if (st.loop && !st.hold) {
      state.frameIndex = 0;
      triggerEventFlash(st.events, state.frameIndex);
      renderFrame();
      return true;
    }
    setPlaying(false);
    return false;
  }

  function tick(ts) {
    if (!state.playing) return;
    if (!state.lastTs) state.lastTs = ts;
    const dt = Math.min(0.25, (ts - state.lastTs) / 1000);
    state.lastTs = ts;
    const st = getActiveStateObj();
    const fps = st ? Math.max(1, Number(st.fps || 8)) : 8;
    const frameDur = 1 / (fps * state.speed);
    state.accumSec += dt;
    while (state.accumSec >= frameDur && state.playing) {
      state.accumSec -= frameDur;
      if (!advanceOneFrame()) break;
    }
    if (state.playing) state.rafId = requestAnimationFrame(tick);
  }

  function setPlaying(flag) {
    state.playing = flag;
    $("playBtn").textContent = flag ? "Pause" : "Play";
    if (flag) {
      state.lastTs = 0;
      state.accumSec = 0;
      const st = getActiveStateObj();
      if (st && state.frameIndex >= st.frames.length - 1 && (!st.loop || st.hold)) {
        state.frameIndex = 0;
        renderFrame();
      }
      state.rafId = requestAnimationFrame(tick);
    } else if (state.rafId) {
      cancelAnimationFrame(state.rafId);
      state.rafId = null;
    }
  }

  function selectState(name) {
    if (!state.data || !state.data.states[name]) return;
    setPlaying(false);
    state.activeState = name;
    state.frameIndex = 0;
    const st = state.data.states[name];
    $("activeStateTitle").textContent = `${name} (${st.frames.length}f @ ${st.fps}fps)`;
    const scrubber = $("frameScrubber");
    scrubber.max = String(Math.max(0, st.frames.length - 1));
    scrubber.value = "0";
    const ticks = $("scrubberTicks");
    ticks.innerHTML = "";
    if (st.frames.length > 1) {
      st.events.forEach((ev) => {
        const dot = document.createElement("span");
        dot.className = "scrubber-tick";
        dot.title = `${ev.name} @ frame ${ev.frame}`;
        dot.style.left = `${(ev.frame / (st.frames.length - 1)) * 100}%`;
        ticks.appendChild(dot);
      });
    }
    document.querySelectorAll(".state-item").forEach((el) => {
      el.classList.toggle("active", el.dataset.state === name);
    });
    renderFrame();
    triggerEventFlash(st.events, 0);
  }

  function renderQc(qc) {
    const badge = $("qcBadge");
    const list = $("qcList");
    $("qcSourceBadge").textContent = (qc && qc.source) || "—";
    list.innerHTML = "";
    if (!qc) {
      badge.textContent = "N/A";
      badge.className = "pill pill-muted";
      return;
    }
    badge.textContent = qc.ok ? "PASS" : `FAIL (${qc.errors.length})`;
    badge.className = `pill ${qc.ok ? "pill-ok" : "pill-err"}`;
    if (qc.ok && !qc.warnings.length) {
      const li = document.createElement("li");
      li.className = "qc-ok";
      li.textContent = `All checks passed (${qc.checks.total_frames} frames, ${qc.checks.page_count} page(s)).`;
      list.appendChild(li);
      return;
    }
    qc.errors.forEach((err) => {
      const li = document.createElement("li");
      li.className = "qc-err";
      li.textContent = `ERR: ${err}`;
      list.appendChild(li);
    });
    qc.warnings.forEach((warn) => {
      const li = document.createElement("li");
      li.className = "qc-warn";
      li.textContent = `WARN: ${warn}`;
      list.appendChild(li);
    });
  }

  function renderStateList() {
    const statesObj = (state.data && state.data.states) || {};
    const names = Object.keys(statesObj);
    $("stateCountBadge").textContent = String(names.length);
    const list = $("stateList");
    list.innerHTML = "";
    names.forEach((name) => {
      const st = statesObj[name];
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "state-item";
      btn.dataset.state = name;
      btn.innerHTML = `
        <span class="state-name">${escapeHtml(name)}</span>
        <span class="state-meta">
          ${st.events.length ? '<span class="ev-dot" title="Has events"></span>' : ""}
          <span>${escapeHtml(st.frames.length)}f</span>
          <span>${escapeHtml(st.fps)}</span>
        </span>
      `;
      btn.onclick = () => selectState(name);
      list.appendChild(btn);
    });
  }

  function syncAuthoringInputs() {
    const [cw, ch] = getCellSize();
    const [px, py] = getPivot();
    $("ctrlCellW").value = String(cw);
    $("ctrlCellH").value = String(ch);
    $("ctrlPivotX").value = String(px);
    $("ctrlPivotY").value = String(py);
  }

  function loadPageImages(pages) {
    state.pageImages.clear();
    const promises = [];
    pages.forEach((p) => {
      if (!p.file_url) return;
      const img = new Image();
      const prom = new Promise((resolve) => {
        img.onload = resolve;
        img.onerror = resolve;
      });
      img.src = p.file_url;
      state.pageImages.set(p.index, img);
      promises.push(prom);
    });
    return Promise.all(promises);
  }

  async function loadBundle(bundleId) {
    setStatus("LOADING", "muted");
    setPlaying(false);
    const q = bundleId ? `?bundle=${encodeURIComponent(bundleId)}` : "";
    try {
      const data = await apiGet(`/api/manifest${q}`);
      state.data = data;
      state.activeBundleId = data.bundle.id;
      syncAuthoringInputs();
      renderStateList();
      renderQc(data.qc);

      const sheets = data.contact_sheets || [];
      $("contactSheetsSection").hidden = sheets.length === 0;
      const sList = $("contactSheetList");
      sList.innerHTML = "";
      sheets.forEach((s) => {
        const a = document.createElement("a");
        a.className = "sheet-link";
        a.href = s.url;
        a.target = "_blank";
        a.rel = "noopener";
        a.textContent = s.name;
        sList.appendChild(a);
      });

      if (data.canonical_url) {
        $("canonicalImg").src = data.canonical_url;
        $("canonicalImg").hidden = false;
        $("canonicalEmpty").hidden = true;
        $("canonicalMeta").textContent = data.manifest.id || "";
      } else {
        $("canonicalImg").hidden = true;
        $("canonicalEmpty").hidden = false;
        $("canonicalMeta").textContent = "none";
      }

      await loadPageImages(data.pages || []);
      const names = Object.keys(data.states || {});
      if (names.length) selectState(names.includes("idle") ? "idle" : names[0]);
      setStatus(data.qc && data.qc.ok ? "READY / PASS" : "QC FAIL", data.qc && data.qc.ok ? "ok" : "err");
    } catch (err) {
      setStatus("NO BUNDLE", "warn");
    }
  }

  async function loadHealthAndBundles() {
    try {
      const health = await apiGet("/api/health");
      if (health.capabilities) renderCapabilities(health.capabilities);
      state.bundles = health.bundles || [];
      const sel = $("bundleSelect");
      sel.innerHTML = "";
      state.bundles.forEach((b) => {
        const opt = document.createElement("option");
        opt.value = b.id;
        opt.textContent = b.label;
        sel.appendChild(opt);
      });
      if (state.bundles.length) {
        const pick = state.activeBundleId && state.bundles.some((b) => b.id === state.activeBundleId)
          ? state.activeBundleId
          : health.active_bundle;
        sel.value = pick;
        await loadBundle(pick);
      } else {
        setStatus("NO BUNDLE", "warn");
      }
    } catch (err) {
      setStatus("OFFLINE", "err");
    }
  }

  function showOut(msg, obj) {
    $("actionOutput").textContent = obj ? `${msg}\n${JSON.stringify(obj, null, 2)}` : msg;
  }

  // ---- CP-05: (8) Skills, (9) VFX, (10) Boss Phases ----
  function safeJsonParse(raw, fallback) {
    try { return JSON.parse(raw || ""); } catch { return fallback; }
  }

  async function renderSkillsView() {
    const p = state.activeProject;
    if (!$("skillsEmptyBanner")) return;
    $("skillsEmptyBanner").hidden = Boolean(p);
    $("skillsWorkspace").hidden = !p;
    if (!p) return;
    try {
      const res = await apiGet(`/api/projects/${encodeURIComponent(state.activeProjectId)}/skills`);
      state.skills = res.skills || [];
      $("skillsRevBadge").textContent = `rev: ${res.canonical_rev || "none"}`;
      $("skillsCountBadge").textContent = `${state.skills.length} skill${state.skills.length === 1 ? "" : "s"}`;
      const tbody = $("skillsTableBody");
      tbody.innerHTML = "";
      if (!state.skills.length) {
        const tr = document.createElement("tr");
        tr.innerHTML = `<td colspan="7" class="empty-note">No skills yet. Propose a skill set or add one below.</td>`;
        tbody.appendChild(tr);
        return;
      }
      state.skills.forEach((sk, idx) => {
        const tr = document.createElement("tr");
        const missing = sk.missing_art !== false;
        const timing = sk.timing ? `${sk.timing.windup_frames ?? 0}/${sk.timing.active_frames ?? 0}/${sk.timing.recovery_frames ?? 0} @${sk.timing.fps ?? 12}fps` : "—";
        const markers = Array.isArray(sk.event_markers) ? sk.event_markers.map((m) => `${m.name}@${m.frame}`).join(", ") : "—";
        tr.innerHTML = `
          <td class="mono">${idx + 1}</td>
          <td class="mono"><strong>${escapeHtml(sk.skill_id)}</strong><br /><span class="meta-dim">${escapeHtml(sk.display_name || "")}</span></td>
          <td class="mono">${escapeHtml(sk.category || "melee")}</td>
          <td class="mono">${escapeHtml(sk.canonical_rev_hash || sk.revision || "—")}</td>
          <td><span class="pill pill-${missing ? "warn" : "ok"}">${missing ? "MISSING ART" : "LINKED"}</span></td>
          <td class="mono">${escapeHtml(timing)}<br /><span class="meta-dim">${escapeHtml(markers)}</span></td>
        `;
        const tdAct = document.createElement("td");
        tdAct.className = "row-actions";
        const editBtn = document.createElement("button");
        editBtn.className = "btn btn-cyan btn-xs";
        editBtn.type = "button";
        editBtn.textContent = "Edit";
        editBtn.onclick = () => {
          $("skId").value = sk.skill_id || "";
          $("skName").value = sk.display_name || "";
          $("skCategory").value = sk.category || "melee";
          $("skChoreo").value = sk.choreography || "";
          $("skTiming").value = JSON.stringify(sk.timing || {});
          $("skEvents").value = JSON.stringify(sk.event_markers || []);
          $("skTelegraph").value = JSON.stringify(sk.telegraph || {});
          $("skProjectile").value = JSON.stringify(sk.projectile || {});
        };
        tdAct.appendChild(editBtn);
        if (idx > 0) {
          const upBtn = document.createElement("button");
          upBtn.className = "btn btn-secondary btn-xs";
          upBtn.type = "button";
          upBtn.textContent = "↑";
          upBtn.onclick = async () => {
            const order = state.skills.map((s) => s.skill_id);
            [order[idx - 1], order[idx]] = [order[idx], order[idx - 1]];
            await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/skills`, { action: "reorder", order });
            renderSkillsView();
          };
          tdAct.appendChild(upBtn);
        }
        const rmBtn = document.createElement("button");
        rmBtn.className = "btn btn-err btn-xs";
        rmBtn.type = "button";
        rmBtn.textContent = "Remove";
        rmBtn.onclick = async () => {
          await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/skills`, { action: "remove", skill_id: sk.skill_id });
          renderSkillsView();
        };
        tdAct.appendChild(rmBtn);
        tr.appendChild(tdAct);
        tbody.appendChild(tr);
      });
    } catch (err) {
      $("skillsOutput").textContent = `ERROR: ${err.message}`;
    }
  }

  function drawVfxPreviewCanvas() {
    const canvas = $("vfxPreviewCanvas");
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = "#060418";
    ctx.fillRect(0, 0, w, h);

    ctx.strokeStyle = "rgba(53,208,242,0.12)";
    ctx.lineWidth = 1;
    for (let x = 0; x < w; x += 32) { ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, h); ctx.stroke(); }
    for (let y = 0; y < h; y += 32) { ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke(); }

    const shape = ($("vfxShape") && $("vfxShape").value) || "circle";
    const radius = Math.max(8, Math.min(90, Number(($("vfxRadius") && $("vfxRadius").value) || 48)));
    const ox = 72;
    const oy = h / 2 + 12;
    const tx = 240;
    const ty = h / 2 + 12;

    if (state.vfxDebugOverlay) {
      ctx.save();
      ctx.strokeStyle = "rgba(242,183,73,0.9)";
      ctx.fillStyle = "rgba(242,183,73,0.14)";
      ctx.setLineDash([5, 4]);
      ctx.lineWidth = 1.5;
      if (shape === "circle" || shape === "ring") {
        ctx.beginPath();
        ctx.arc(tx, ty, radius, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
      } else if (shape === "line" || shape === "rect") {
        ctx.fillRect(ox, oy - radius / 3, tx - ox, radius * 2 / 3);
        ctx.strokeRect(ox, oy - radius / 3, tx - ox, radius * 2 / 3);
      } else if (shape === "cone") {
        ctx.beginPath();
        ctx.moveTo(ox, oy);
        ctx.lineTo(tx, oy - radius);
        ctx.lineTo(tx, oy + radius);
        ctx.closePath();
        ctx.fill();
        ctx.stroke();
      }
      ctx.restore();
    }

    if (state.vfxMode === "composite" || state.vfxMode === "body_only") {
      ctx.fillStyle = "#35d0f2";
      ctx.fillRect(ox - 12, oy - 36, 24, 36);
      ctx.fillStyle = "#e6b84c";
      ctx.fillRect(ox - 8, oy - 50, 16, 14);
    }

    if (state.vfxMode === "composite" || state.vfxMode === "vfx_only") {
      ctx.save();
      ctx.strokeStyle = "#e05cff";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(ox + 16, oy - 22);
      ctx.quadraticCurveTo((ox + tx) / 2, oy - 52, tx, ty - 16);
      ctx.stroke();
      ctx.fillStyle = "#e05cff";
      ctx.beginPath();
      ctx.arc(tx, ty - 16, 6, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }

    ctx.fillStyle = "rgba(242,183,73,0.9)";
    ctx.font = "10px monospace";
    ctx.fillText("DEBUG GEOMETRY PREVIEW ONLY (NOT AI ART)", 8, 14);
  }

  async function renderVfxView() {
    const p = state.activeProject;
    if (!$("vfxEmptyBanner")) return;
    $("vfxEmptyBanner").hidden = Boolean(p);
    $("vfxWorkspace").hidden = !p;
    if (!p) return;
    try {
      const res = await apiGet(`/api/projects/${encodeURIComponent(state.activeProjectId)}/vfx`);
      state.vfxComponents = res.components || [];
      $("vfxCountBadge").textContent = `${state.vfxComponents.length} component${state.vfxComponents.length === 1 ? "" : "s"}`;
      const eng = Boolean(res.BODY_VFX_ENGINE_VALIDATED);
      const real = Boolean(res.BODY_VFX_REAL_ART_VALIDATED);
      $("vfxEngineBadge").textContent = `ENGINE: ${eng}`;
      $("vfxEngineBadge").className = `pill ${eng ? "pill-ok" : "pill-muted"}`;
      $("vfxRealArtBadge").textContent = `REAL_ART: ${real}`;
      $("vfxRealArtBadge").className = `pill ${real ? "pill-ok" : "pill-warn"}`;

      const tbody = $("vfxTableBody");
      tbody.innerHTML = "";
      if (!state.vfxComponents.length) {
        const tr = document.createElement("tr");
        tr.innerHTML = `<td colspan="5" class="empty-note">No VFX components registered yet.</td>`;
        tbody.appendChild(tr);
      } else {
        state.vfxComponents.forEach((c) => {
          const tr = document.createElement("tr");
          tr.innerHTML = `
            <td class="mono"><strong>${escapeHtml(c.effect_id)}</strong></td>
            <td class="mono">${escapeHtml(c.kind || "vfx")}</td>
            <td class="mono">${escapeHtml(c.revision || "rev_001")}</td>
            <td class="mono">${escapeHtml(c.fps ?? 12)}fps / ${escapeHtml(c.frame_count ?? 4)}f</td>
          `;
          const td = document.createElement("td");
          const rm = document.createElement("button");
          rm.className = "btn btn-err btn-xs";
          rm.type = "button";
          rm.textContent = "Remove";
          rm.onclick = async () => {
            await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/vfx`, { action: "remove", effect_id: c.effect_id });
            renderVfxView();
          };
          td.appendChild(rm);
          tr.appendChild(td);
          tbody.appendChild(tr);
        });
      }
      drawVfxPreviewCanvas();
    } catch (err) {
      $("vfxOutput").textContent = `ERROR: ${err.message}`;
    }
  }

  async function renderPhasesView() {
    const p = state.activeProject;
    if (!$("phasesEmptyBanner")) return;
    $("phasesEmptyBanner").hidden = Boolean(p);
    $("phasesWorkspace").hidden = !p;
    if (!p) return;
    try {
      const res = await apiGet(`/api/projects/${encodeURIComponent(state.activeProjectId)}/phases`);
      state.phases = res.phases || [];
      $("phasesRevBadge").textContent = `rev: ${res.canonical_rev || "none"}`;
      $("phasesCountBadge").textContent = `${state.phases.length} phase${state.phases.length === 1 ? "" : "s"}`;
      const list = $("phaseList");
      list.innerHTML = "";
      state.phases.forEach((ph) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `state-item${state.selectedPhaseId === ph.phase_id ? " active" : ""}`;
        btn.innerHTML = `<span class="state-name">${escapeHtml(ph.phase_id)}</span><span class="state-meta">${escapeHtml((ph.active_skill_ids || []).length)} skills</span>`;
        btn.onclick = () => {
          state.selectedPhaseId = ph.phase_id;
          $("phDetId").textContent = ph.phase_id || "—";
          $("phDetVer").textContent = ph.version || "—";
          $("phDetRev").textContent = ph.canonical_rev_hash || "—";
          $("phDetSkills").textContent = (ph.active_skill_ids || []).join(", ") || "none";
          $("phDetTrans").textContent = `${ph.transition_animation_ref || "none"} / ${ph.transition_vfx_ref || "none"}`;
          $("phDetApp").textContent = ph.phase_appearance_ref || "none";
          $("phDetNext").textContent = ph.next_phase_id || "none";
          $("phId").value = ph.phase_id || "";
          $("phName").value = ph.display_name || "";
          $("phSkills").value = (ph.active_skill_ids || []).join(", ");
          $("phNext").value = ph.next_phase_id || "";
          $("phTransAnim").value = ph.transition_animation_ref || "";
          $("phTransVfx").value = ph.transition_vfx_ref || "";
          $("phAppRef").value = ph.phase_appearance_ref || "";
          $("phTrigger").value = ph.trigger_hint || "";
          $("phCompareBox").textContent = JSON.stringify({ phase: ph, project_canonical_rev: res.canonical_rev }, null, 2);
          renderPhasesView();
        };
        list.appendChild(btn);
      });
    } catch (err) {
      $("phasesOutput").textContent = `ERROR: ${err.message}`;
    }
  }

  // ---- Wire Events ----
  function initEvents() {
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });
    $("libNewBtn").addEventListener("click", () => switchView("new"));
    $("refreshBtn").addEventListener("click", async () => {
      await loadHealthAndBundles();
      await loadProjects();
      if (state.view === "batch") await loadBatch();
      if (state.activeProjectId) await selectProject(state.activeProjectId);
    });
    $("bundleSelect").addEventListener("change", (e) => loadBundle(e.target.value));

    // Library filters
    ["libSearch", "libTierFilter", "libStatusFilter", "libProfileFilter"].forEach((id) => {
      $(id).addEventListener("input", () => loadProjects());
      $(id).addEventListener("change", () => loadProjects());
    });

    // New Character
    $("ncProfile").addEventListener("change", renderNewCharStates);
    $("ncRole").addEventListener("change", updateRoleCue);
    $("ncKeyPicker").addEventListener("input", (e) => { $("ncKeyHex").value = e.target.value.toUpperCase(); });
    $("ncKeyHex").addEventListener("input", (e) => {
      if (/^#[0-9a-fA-F]{6}$/.test(e.target.value)) $("ncKeyPicker").value = e.target.value;
    });
    ["ncCropX", "ncCropY", "ncCropW", "ncCropH"].forEach((id) => $(id).addEventListener("input", drawCropPreview));
    $("ncFile").addEventListener("change", async (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      state.ncFileMime = file.type || "";
      state.ncFileName = file.name || "";
      try {
        const dataUrl = await readFileAsDataUrl(file);
        state.ncImageDataUrl = dataUrl;
        const img = new Image();
        img.onload = () => {
          state.ncImageObj = img;
          $("ncImgMeta").textContent = `${img.width}x${img.height} (${file.type || file.name})`;
          drawCropPreview();
        };
        img.src = dataUrl;
      } catch (err) {
        $("ncOutput").textContent = `ERROR: ${err.message}`;
      }
    });
    $("newCharForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!state.ncImageDataUrl) {
        $("ncOutput").textContent = "Please choose a reference PNG/JPEG/WebP image.";
        return;
      }
      const states = Array.from(document.querySelectorAll("#ncStateChecks input[type=checkbox]:checked")).map((c) => c.value);
      const crop = {};
      if ($("ncCropX").value !== "") crop.x = parseInt($("ncCropX").value, 10);
      if ($("ncCropY").value !== "") crop.y = parseInt($("ncCropY").value, 10);
      if ($("ncCropW").value !== "") crop.w = parseInt($("ncCropW").value, 10);
      if ($("ncCropH").value !== "") crop.h = parseInt($("ncCropH").value, 10);
      try {
        const detail = await apiPost("/api/projects", {
          character_id: $("ncId").value.trim(),
          display_name: $("ncName").value.trim() || $("ncId").value.trim(),
          tier: $("ncTier").value,
          role: $("ncRole").value,
          profile: $("ncProfile").value,
          facing: $("ncFacing").value,
          key_color: $("ncKeyHex").value.trim(),
          display_scale: parseFloat($("ncScale").value || "1"),
          states,
          crop: Object.keys(crop).length ? crop : undefined,
          reference_image: state.ncImageDataUrl,
          reference_mime: state.ncFileMime,
          reference_filename: state.ncFileName,
        });
        $("ncOutput").textContent = `Created project '${detail.summary.character_id}' on disk! Approval status: ${detail.identity.approval_status}`;
        await loadProjects();
        await selectProject(detail.summary.character_id, "canonical");
      } catch (err) {
        $("ncOutput").textContent = `ERROR: ${err.message}`;
      }
    });

    // Canonical Review
    document.querySelectorAll("[data-can-bg]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.canBg = btn.dataset.canBg;
        document.querySelectorAll("[data-can-bg]").forEach((b) => b.classList.toggle("active", b === btn));
        applyCanonicalStageVisuals();
      });
    });
    document.querySelectorAll("[data-can-zoom]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.canZoom = Number(btn.dataset.canZoom);
        document.querySelectorAll("[data-can-zoom]").forEach((b) => b.classList.toggle("active", b === btn));
        applyCanonicalStageVisuals();
      });
    });
    $("canUploadInput").addEventListener("change", async (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file || !state.activeProjectId) return;
      try {
        const dataUrl = await readFileAsDataUrl(file);
        const detail = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/canonical/upload`, {
          image: dataUrl,
          mime: file.type,
          filename: file.name,
        });
        state.activeProject = detail;
        renderCanonicalReview();
        $("canOutput").textContent = `Uploaded ${detail.identity.canonical_rev} (PROVISIONAL — explicit approval required).`;
      } catch (err) {
        $("canOutput").textContent = `ERROR: ${err.message}`;
      }
      e.target.value = "";
    });
    $("canSaveBtn").addEventListener("click", () => submitCanonicalReview("PROVISIONAL", false));
    $("canApproveBtn").addEventListener("click", () => submitCanonicalReview("APPROVED", true));
    $("canRejectBtn").addEventListener("click", () => submitCanonicalReview("NEEDS_REPAIR", false));

    // Animation Factory
    $("facSelectAll").addEventListener("change", (e) => {
      document.querySelectorAll(".fac-state-cb").forEach((cb) => { cb.checked = e.target.checked; });
    });
    $("facGenSelectedBtn").addEventListener("click", () => generateJobs(false));
    $("facGenAllBtn").addEventListener("click", () => generateJobs(true));
    $("facCopyPromptBtn").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("facDispatchBox").textContent);
        $("facActionOutput").textContent = "Dispatch prompt copied to clipboard.";
      } catch {
        $("facActionOutput").textContent = "Clipboard unavailable — select and copy text from the box.";
      }
    });
    $("facRetryBtn").addEventListener("click", () => {
      const st = $("facRetryState").value;
      const frame = $("facRetryFrame").value;
      const note = $("facRetryNote").value;
      runJobAction(null, st, "retry", { target_frame: frame === "" ? null : Number(frame), repair_note: note });
    });
    $("facRawUploadInput").addEventListener("change", async (e) => {
      const file = e.target.files && e.target.files[0];
      const st = $("facRetryState").value;
      if (!file || !state.activeProjectId || !st) return;
      try {
        const dataUrl = await readFileAsDataUrl(file);
        const res = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/raw/upload`, {
          state: st,
          image: dataUrl,
          mime: file.type,
          filename: file.name,
        });
        $("facActionOutput").textContent = `Imported raw sheet for '${st}': ${res.path} (sha256=${res.sha256.slice(0, 12)})`;
        await selectProject(state.activeProjectId);
      } catch (err) {
        $("facActionOutput").textContent = `ERROR: ${err.message}`;
      }
      e.target.value = "";
    });

    // Build / Export view
    $("expValidateBundleBtn").addEventListener("click", async () => {
      try {
        const res = await apiPost("/api/validate", { bundle: state.activeBundleId });
        $("expOutput").textContent = JSON.stringify(res, null, 2);
        $("gateTech").textContent = String(Boolean(res.qc && res.qc.ok));
      } catch (err) {
        $("expOutput").textContent = `ERROR: ${err.message}`;
      }
    });
    $("expRunProjectBuildBtn").addEventListener("click", async () => {
      if (!state.activeProjectId) {
        $("expOutput").textContent = "Select a project first to record a project build snapshot.";
        return;
      }
      try {
        const res = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/build`, {
          variant: $("expVariant").value,
          target: $("expTarget").value,
        });
        $("expOutput").textContent = JSON.stringify(res, null, 2);
        await selectProject(state.activeProjectId);
      } catch (err) {
        $("expOutput").textContent = `ERROR: ${err.message}`;
      }
    });
    $("expExportBundleBtn").addEventListener("click", async () => {
      try {
        const res = await apiPost("/api/export", {
          bundle: state.activeBundleId,
          target: $("expTarget").value,
          allow_aliases: $("ctrlAllowAliases").checked,
        });
        $("expOutput").textContent = JSON.stringify(res, null, 2);
      } catch (err) {
        $("expOutput").textContent = `ERROR: ${err.message}`;
      }
    });

    // Batch Queue & Worker controls
    $("batchPauseAllBtn").addEventListener("click", () => runBatchAction("pause"));
    $("batchResumeAllBtn").addEventListener("click", () => runBatchAction("resume"));
    $("batchCancelAllBtn").addEventListener("click", () => runBatchAction("cancel"));
    if ($("workerReconcileBtn")) $("workerReconcileBtn").addEventListener("click", () => runWorkerReconcile(false));
    if ($("workerReconcileDryBtn")) $("workerReconcileDryBtn").addEventListener("click", () => runWorkerReconcile(true));

    // Layer mode toggle (body_only / vfx_only / composite)
    document.querySelectorAll("[data-layer]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.layerMode = btn.dataset.layer || "composite";
        document.querySelectorAll("[data-layer]").forEach((b) => b.classList.toggle("active", b === btn));
        renderFrame();
      });
    });

    // Portable Bundle Export / Import
    if ($("expBundleExportBtn")) {
      $("expBundleExportBtn").addEventListener("click", async () => {
        if (!state.activeProjectId) {
          $("expBundleExportOut").textContent = "Select a project first to export its portable bundle.";
          return;
        }
        try {
          const res = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/bundle/export`, {});
          $("expBundleExportOut").textContent = JSON.stringify(res, null, 2);
          if (res.bundle_file && $("expBundlePath")) $("expBundlePath").value = res.bundle_file;
        } catch (err) {
          $("expBundleExportOut").textContent = `ERROR: ${err.message}`;
        }
      });
    }
    if ($("expBundleImportBtn")) {
      $("expBundleImportBtn").addEventListener("click", async () => {
        const fileInput = $("expBundleFile");
        const pathVal = ($("expBundlePath") && $("expBundlePath").value.trim()) || "";
        const overwrite = Boolean($("expBundleOverwrite") && $("expBundleOverwrite").checked);
        try {
          const payload = { overwrite };
          if (fileInput && fileInput.files && fileInput.files[0]) {
            payload.bundle_zip = await readFileAsDataUrl(fileInput.files[0]);
          } else if (pathVal) {
            payload.bundle_path = pathVal;
          } else {
            $("expBundleImportOut").textContent = "Choose a .zip file or enter a relative bundle path.";
            return;
          }
          const res = await apiPost("/api/projects/bundle/import", payload);
          $("expBundleImportOut").textContent = JSON.stringify(res, null, 2);
          await loadProjects();
        } catch (err) {
          $("expBundleImportOut").textContent = `ERROR: ${err.message}`;
        }
      });
    }

    // ---- CP-05 event wiring ----

    if ($("skillsRefreshBtn")) $("skillsRefreshBtn").addEventListener("click", renderSkillsView);
    if ($("skProposeBtn")) {
      $("skProposeBtn").addEventListener("click", async () => {
        if (!state.activeProjectId) return;
        try {
          const res = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/skills/propose`, {
            tier: $("skPropTier").value,
            role: $("skPropRole").value.trim(),
            element: $("skPropElement").value.trim(),
            weapon: $("skPropWeapon").value.trim(),
          });
          $("skillsOutput").textContent = JSON.stringify(res, null, 2);
          renderSkillsView();
        } catch (err) { $("skillsOutput").textContent = `ERROR: ${err.message}`; }
      });
    }
    ["add", "update"].forEach((act) => {
      const btn = $(act === "add" ? "skAddBtn" : "skUpdateBtn");
      if (!btn) return;
      btn.addEventListener("click", async () => {
        if (!state.activeProjectId) return;
        try {
          const res = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/skills`, {
            action: act,
            skill: {
              skill_id: $("skId").value.trim(),
              display_name: $("skName").value.trim(),
              category: $("skCategory").value,
              choreography: $("skChoreo").value.trim(),
              timing: safeJsonParse($("skTiming").value, {}),
              event_markers: safeJsonParse($("skEvents").value, []),
              telegraph: safeJsonParse($("skTelegraph").value, {}),
              projectile: safeJsonParse($("skProjectile").value, {}),
            },
          });
          $("skillsOutput").textContent = JSON.stringify(res, null, 2);
          renderSkillsView();
        } catch (err) { $("skillsOutput").textContent = `ERROR: ${err.message}`; }
      });
    });

    if ($("skNormalizeBtn")) {
      $("skNormalizeBtn").addEventListener("click", async () => {
        if (!state.activeProjectId) return;
        const skillId = $("skId") ? $("skId").value.trim() : "";
        if (!skillId) {
          $("skillsOutput").classList.add("output-error");
          $("skillsOutput").textContent = "ERROR: Enter a Skill ID to normalize its dedicated body sheet.";
          return;
        }
        const payload = { skill_id: skillId };
        const src = $("skNormSource") ? $("skNormSource").value.trim() : "";
        const grid = $("skNormGrid") ? $("skNormGrid").value.trim() : "";
        const kc = $("skNormKeyColor") ? $("skNormKeyColor").value.trim() : "";
        if (src) payload.source_path = src;
        if (grid) payload.grid = grid;
        if (kc) payload.key_color = kc;
        try {
          const res = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/skills/normalize`, payload);
          $("skillsOutput").classList.remove("output-error");
          $("skillsOutput").textContent = JSON.stringify(res, null, 2);
          renderSkillsView();
        } catch (err) {
          $("skillsOutput").classList.add("output-error");
          $("skillsOutput").textContent = err.data
            ? `ERROR (${err.status}):\n${JSON.stringify(err.data, null, 2)}`
            : `ERROR: ${err.message}`;
        }
      });
    }

    if ($("vfxAddBtn")) {
      $("vfxAddBtn").addEventListener("click", async () => {
        if (!state.activeProjectId) return;
        try {
          const res = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/vfx`, {
            action: "add",
            component: {
              effect_id: $("vfxId").value.trim(),
              kind: $("vfxKind").value,
              telegraph_shape: $("vfxShape").value,
              telegraph_radius: Number($("vfxRadius").value || 48),
              projectile_speed: Number($("vfxSpeed").value || 240),
              fps: Number($("vfxFps").value || 12),
            },
          });
          $("vfxOutput").classList.remove("output-error");
          $("vfxOutput").textContent = JSON.stringify(res, null, 2);
          renderVfxView();
        } catch (err) {
          $("vfxOutput").classList.add("output-error");
          $("vfxOutput").textContent = err.data ? `ERROR (${err.status}):\n${JSON.stringify(err.data, null, 2)}` : `ERROR: ${err.message}`;
        }
      });
    }
    if ($("vfxNormalizeBtn")) {
      $("vfxNormalizeBtn").addEventListener("click", async () => {
        if (!state.activeProjectId) return;
        const effectId = $("vfxId") ? $("vfxId").value.trim() : "";
        try {
          const payload = effectId ? { effect_id: effectId } : {};
          const res = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/vfx/normalize`, payload);
          $("vfxOutput").classList.remove("output-error");
          $("vfxOutput").textContent = JSON.stringify(res, null, 2);
          renderVfxView();
        } catch (err) {
          $("vfxOutput").classList.add("output-error");
          $("vfxOutput").textContent = err.data ? `ERROR (${err.status}):\n${JSON.stringify(err.data, null, 2)}` : `ERROR: ${err.message}`;
        }
      });
    }
    document.querySelectorAll("[data-vfx-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.vfxMode = btn.dataset.vfxMode || "composite";
        document.querySelectorAll("[data-vfx-mode]").forEach((b) => b.classList.toggle("active", b === btn));
        drawVfxPreviewCanvas();
      });
    });
    if ($("vfxDebugToggle")) {
      $("vfxDebugToggle").addEventListener("click", (e) => {
        state.vfxDebugOverlay = !state.vfxDebugOverlay;
        e.currentTarget.classList.toggle("active", state.vfxDebugOverlay);
        drawVfxPreviewCanvas();
      });
    }
    if ($("vfxShape")) $("vfxShape").addEventListener("change", drawVfxPreviewCanvas);
    if ($("vfxRadius")) $("vfxRadius").addEventListener("input", drawVfxPreviewCanvas);

    if ($("phasesRefreshBtn")) $("phasesRefreshBtn").addEventListener("click", renderPhasesView);
    ["add", "update"].forEach((act) => {
      const btn = $(act === "add" ? "phAddBtn" : "phUpdateBtn");
      if (!btn) return;
      btn.addEventListener("click", async () => {
        if (!state.activeProjectId) return;
        try {
          const skillsList = $("phSkills").value.split(",").map((s) => s.trim()).filter(Boolean);
          const res = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/phases`, {
            action: act,
            phase: {
              phase_id: $("phId").value.trim(),
              display_name: $("phName").value.trim(),
              active_skill_ids: skillsList,
              next_phase_id: $("phNext").value.trim(),
              transition_animation_ref: $("phTransAnim").value.trim(),
              transition_vfx_ref: $("phTransVfx").value.trim(),
              phase_appearance_ref: $("phAppRef").value.trim(),
              trigger_hint: $("phTrigger").value.trim(),
            },
          });
          $("phasesOutput").textContent = JSON.stringify(res, null, 2);
          renderPhasesView();
        } catch (err) { $("phasesOutput").textContent = `ERROR: ${err.message}`; }
      });
    });
    if ($("phNormalizeBtn")) {
      $("phNormalizeBtn").addEventListener("click", async () => {
        if (!state.activeProjectId) return;
        const phaseId = $("phId") ? $("phId").value.trim() : "";
        try {
          const payload = phaseId ? { phase_id: phaseId } : {};
          const res = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/phases/normalize`, payload);
          $("phasesOutput").classList.remove("output-error");
          $("phasesOutput").textContent = JSON.stringify(res, null, 2);
          renderPhasesView();
        } catch (err) {
          $("phasesOutput").classList.add("output-error");
          $("phasesOutput").textContent = err.data ? `ERROR (${err.status}):\n${JSON.stringify(err.data, null, 2)}` : `ERROR: ${err.message}`;
        }
      });
    }
    if ($("phPlayTransBtn")) {
      $("phPlayTransBtn").addEventListener("click", () => {
        const anim = $("phTransAnim").value.trim() || "awaken";
        $("phasesOutput").textContent = `Previewing transition animation '${anim}' (switch to Animation Review to scrub frames).`;
      });
    }
    if ($("expUnifiedExportBtn")) {
      $("expUnifiedExportBtn").addEventListener("click", async () => {
        if (!state.activeProjectId) {
          $("expOutput").textContent = "Select a project first to export a unified package.";
          return;
        }
        const mode = $("expMode") ? $("expMode").value : "preview";
        try {
          const res = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/export/unified`, {
            allow_overwrite: true,
            mode,
          });
          $("expOutput").classList.remove("output-error");
          $("expOutput").textContent = JSON.stringify(res, null, 2);
        } catch (err) {
          $("expOutput").classList.add("output-error");
          $("expOutput").textContent = err.data
            ? `ERROR (${err.status}):\n${JSON.stringify(err.data, null, 2)}`
            : `ERROR: ${err.message}`;
        }
      });
    }
    if ($("expRuntimeExportBtn")) {
      $("expRuntimeExportBtn").addEventListener("click", async () => {
        if (!state.activeProjectId) {
          $("expOutput").textContent = "Select a project first to export a minimal runtime package.";
          return;
        }
        const mode = $("expMode") ? $("expMode").value : "preview";
        try {
          const res = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/export/runtime`, {
            allow_overwrite: true,
            mode,
          });
          $("expOutput").classList.remove("output-error");
          $("expOutput").textContent = JSON.stringify(res, null, 2);
        } catch (err) {
          $("expOutput").classList.add("output-error");
          $("expOutput").textContent = err.data
            ? `ERROR (${err.status}):\n${JSON.stringify(err.data, null, 2)}`
            : `ERROR: ${err.message}`;
        }
      });
    }
    function formatIndexCoverage(entry) {
      if (!entry || typeof entry !== "object") return "n/a";
      const exp = Array.isArray(entry.expected) ? entry.expected.length : 0;
      const vis = Array.isArray(entry.visited) ? entry.visited.length : 0;
      const miss = Array.isArray(entry.missing) ? entry.missing : [];
      const unexp = Array.isArray(entry.unexpected) ? entry.unexpected : [];
      const parts = [`${vis}/${exp}`];
      if (miss.length) parts.push(`missing=[${miss.join(",")}]`);
      if (unexp.length) parts.push(`unexpected=[${unexp.join(",")}]`);
      return parts.join(" ");
    }

    function renderRuntimeCoverage(data, isError) {
      const badge = $("covStatusBadge");
      const setText = (id, val) => {
        const el = $(id);
        if (el) el.textContent = val;
      };
      if (!data || typeof data !== "object") {
        if (badge) {
          badge.className = "pill pill-err";
          badge.textContent = "FAIL";
        }
        setText("covTimebase", "—");
        setText("covSkills", "— / —");
        setText("covPhaseVariants", "— / —");
        setText("covLayers", "— / —");
        setText("covSourceFrame", "—");
        setText("covTimelineSamples", "— / —");
        setText("covLogicalVsGif", "—");
        setText("covComposites", "—");
        setText("covEvents", "—");
        setText("covMissing", "—");
        setText("covBlockers", isError ? "REQUEST_FAILED" : "—");
        setText("covPerSkillDetails", isError ? "Runtime playback verification failed before returning coverage details." : "No coverage data.");
        return;
      }
      const sExp = Number(data.skills_expected ?? 0);
      const sRen = Number(data.skills_rendered ?? 0);
      const pExp = Number(data.phase_variants_expected ?? 0);
      const pRen = Number(data.phase_variants_rendered ?? 0);
      const lExp = Number(data.layers_expected ?? 0);
      const lRen = Number(data.layers_rendered ?? 0);
      const tExp = Number(data.timeline_samples_expected ?? 0);
      const tRen = Number(data.timeline_samples_rendered ?? 0);
      const comps = Number(data.composites_checked ?? 0);
      const evts = Number(data.events_checked ?? 0);
      const missing = Array.isArray(data.missing_or_skipped) ? data.missing_or_skipped : [];
      const blockers = Array.isArray(data.blocker_codes) ? data.blocker_codes : [];
      const sfc = data.source_frame_coverage && typeof data.source_frame_coverage === "object" ? data.source_frame_coverage : null;
      const bodyMiss = Number(sfc ? sfc.body_missing_total ?? 0 : 0);
      const vfxMiss = Number(sfc ? sfc.vfx_missing_total ?? 0 : 0);
      const sfcFailed = Boolean(sfc && (sfc.ok === false || bodyMiss > 0 || vfxMiss > 0));

      const zeroCompsFail = sExp > 0 && comps === 0;
      const incompleteFail = sExp > 0 && (sRen < sExp || pRen < pExp || tRen < tExp);
      const failed = Boolean(isError) || data.ok === false || data.production_ok === false || zeroCompsFail || incompleteFail || sfcFailed;

      setText("covTimebase", String(data.timebase_unit || "rational_ms"));
      setText("covSkills", `${sRen} / ${sExp}`);
      setText("covPhaseVariants", `${pRen} / ${pExp}`);
      setText("covLayers", `${lRen} / ${lExp}`);
      if (sfc) {
        setText(
          "covSourceFrame",
          `body ${sfc.body_variants_full ?? 0}/${sfc.body_variants_total ?? 0} (miss=${bodyMiss}) | vfx ${sfc.vfx_instances_full ?? 0}/${sfc.vfx_instances_total ?? 0} (miss=${vfxMiss})`
        );
      } else {
        setText("covSourceFrame", "not reported");
      }
      setText("covTimelineSamples", `${tRen} / ${tExp}`);
      const logSamples = data.logical_samples_total ?? tRen;
      const gifFrames = data.encoded_gif_frames_total;
      setText(
        "covLogicalVsGif",
        gifFrames !== null && gifFrames !== undefined
          ? `${logSamples} logical (exact) vs ${gifFrames} GIF frames (10ms preview)`
          : `${logSamples} logical (exact); GIF frames n/a (verify-runtime only)`
      );
      if (data.preview_timing_note) {
        setText("covPreviewNote", String(data.preview_timing_note));
      }
      setText("covComposites", zeroCompsFail ? `${comps} (EMPTY!)` : String(comps));
      setText("covEvents", String(evts));
      setText("covMissing", missing.length ? missing.join(", ") : "none");
      setText("covBlockers", blockers.length ? blockers.join(", ") : "none");

      const perSkill = Array.isArray(data.per_skill_results) ? data.per_skill_results : [];
      if (!perSkill.length) {
        setText("covPerSkillDetails", sExp === 0 ? "0 skills declared (core-only package)." : "No per-skill breakdown reported.");
      } else {
        const lines = perSkill.map((sr) => {
          const id = `${sr.skill_id || "?"} [${sr.phase_id || "base"}]`;
          const sc = sr.source_frame_coverage && typeof sr.source_frame_coverage === "object" ? sr.source_frame_coverage : null;
          const bodyCov = sc ? formatIndexCoverage(sc.body) : "n/a";
          const vfxList = sc && Array.isArray(sc.vfx_instances) ? sc.vfx_instances : [];
          const vfxCov = vfxList.length
            ? vfxList.map((v) => `${v.instance_id || v.effect_id || "fx"}=${formatIndexCoverage(v)}`).join(", ")
            : "none";
          const bt = sr.body_transform && typeof sr.body_transform === "object" ? sr.body_transform : null;
          const btStr = bt
            ? `scale=${bt.uniform_scale ?? "?"} pivot=${JSON.stringify(bt.logical_pivot ?? null)} foot_y=${bt.foot_baseline_y ?? "?"} facing=${bt.facing ?? "?"} status=${bt.calibration_status ?? "?"}`
            : "n/a";
          const et = sr.executable_timing && typeof sr.executable_timing === "object" ? sr.executable_timing : null;
          const dit = sr.design_intent_timing && typeof sr.design_intent_timing === "object" ? sr.design_intent_timing : null;
          const etStr = et
            ? `${et.body_frame_count ?? "?"}f @ ${et.body_fps ?? "?"}fps (${et.composite_duration_ms ?? et.body_duration_ms ?? "?"}ms, auth)`
            : "n/a";
          const ditStr = dit
            ? `${dit.frame_count ?? dit.body_frame_count ?? "?"}f / ${dit.duration_ms ?? dit.composite_duration_ms ?? "?"}ms (non-auth)`
            : "none";
          const anchors = Array.isArray(sr.resolved_anchors) ? sr.resolved_anchors : [];
          const ancStr = anchors.length
            ? anchors
                .map(
                  (a) =>
                    `${a.instance_id || a.effect_id || "fx"}:${a.resolved_anchor || a.requested_anchor}(${a.coordinate_space || "?"})@${JSON.stringify(a.anchor_xy_logical ?? null)}[${a.layer_order || "?"}]`
                )
                .join("; ")
            : "none";
          return [
            `• ${id}`,
            `  coverage: body=${bodyCov} | vfx=[${vfxCov}]`,
            `  transform: ${btStr}`,
            `  timing: executable=${etStr} | design_intent=${ditStr}`,
            `  anchors: ${ancStr}`,
          ].join("\n");
        });
        setText("covPerSkillDetails", lines.join("\n"));
      }

      if (badge) {
        badge.className = failed ? "pill pill-err" : "pill pill-ok";
        badge.textContent = failed ? (zeroCompsFail ? "FAIL (EMPTY 0)" : sfcFailed ? "FAIL (FRAME GAP)" : "FAIL (BLOCKED)") : "PASS";
      }
    }

    if ($("expVerifyRuntimeBtn")) {
      $("expVerifyRuntimeBtn").addEventListener("click", async () => {
        if (!state.activeProjectId) {
          $("expOutput").textContent = "Select a project first to verify its runtime package playback.";
          return;
        }
        try {
          const res = await apiPost(`/api/projects/${encodeURIComponent(state.activeProjectId)}/export/verify-runtime`, {});
          const sExp = Number(res.skills_expected ?? 0);
          const comps = Number(res.composites_checked ?? 0);
          const emptyOrIncomplete = sExp > 0 && (comps === 0 || Number(res.skills_rendered ?? 0) < sExp);
          $("expOutput").classList.toggle("output-error", emptyOrIncomplete || res.production_ok === false);
          $("expOutput").textContent = JSON.stringify(res, null, 2);
          renderRuntimeCoverage(res, emptyOrIncomplete || res.production_ok === false);
        } catch (err) {
          $("expOutput").classList.add("output-error");
          $("expOutput").textContent = err.data
            ? `ERROR (${err.status}):\n${JSON.stringify(err.data, null, 2)}`
            : `ERROR: ${err.message}`;
          renderRuntimeCoverage(err.data || null, true);
        }
      });
    }
    // ---- End CP-05 ----

    // Animation Review controls
    document.querySelectorAll("[data-bg]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.bgMode = btn.dataset.bg;
        document.querySelectorAll("[data-bg]").forEach((b) => b.classList.toggle("active", b === btn));
        $("spriteStage").className = `canvas-stage bg-${state.bgMode}`;
        renderFrame();
      });
    });
    document.querySelectorAll("[data-zoom]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.zoom = Number(btn.dataset.zoom);
        document.querySelectorAll("[data-zoom]").forEach((b) => b.classList.toggle("active", b === btn));
        renderFrame();
      });
    });
    document.querySelectorAll("[data-speed]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.speed = Number(btn.dataset.speed);
        document.querySelectorAll("[data-speed]").forEach((b) => b.classList.toggle("active", b === btn));
      });
    });
    $("toggleGridBtn").addEventListener("click", (e) => {
      state.showGrid = !state.showGrid;
      e.currentTarget.classList.toggle("active", state.showGrid);
      renderFrame();
    });
    $("togglePivotBtn").addEventListener("click", (e) => {
      state.showPivot = !state.showPivot;
      e.currentTarget.classList.toggle("active", state.showPivot);
      renderFrame();
    });
    $("toggleCanonicalBtn").addEventListener("click", (e) => {
      state.showCanonical = !state.showCanonical;
      e.currentTarget.classList.toggle("active", state.showCanonical);
      $("canonicalCard").hidden = !state.showCanonical;
      $("viewportGrid").classList.toggle("single", !state.showCanonical);
    });
    $("playBtn").addEventListener("click", () => setPlaying(!state.playing));
    $("prevBtn").addEventListener("click", () => {
      setPlaying(false);
      const st = getActiveStateObj();
      if (!st || !st.frames.length) return;
      state.frameIndex = (state.frameIndex - 1 + st.frames.length) % st.frames.length;
      renderFrame();
      triggerEventFlash(st.events, state.frameIndex);
    });
    $("nextBtn").addEventListener("click", () => {
      setPlaying(false);
      const st = getActiveStateObj();
      if (!st || !st.frames.length) return;
      state.frameIndex = (state.frameIndex + 1) % st.frames.length;
      renderFrame();
      triggerEventFlash(st.events, state.frameIndex);
    });
    $("frameScrubber").addEventListener("input", (e) => {
      setPlaying(false);
      state.frameIndex = Number(e.target.value);
      const st = getActiveStateObj();
      renderFrame();
      if (st) triggerEventFlash(st.events, state.frameIndex);
    });
    $("clearLogBtn").addEventListener("click", () => { $("eventLogList").innerHTML = ""; });
    $("ctrlKeyPicker").addEventListener("input", (e) => { $("ctrlKeyHex").value = e.target.value.toUpperCase(); });
    $("ctrlKeyHex").addEventListener("input", (e) => {
      if (/^#[0-9a-fA-F]{6}$/.test(e.target.value)) $("ctrlKeyPicker").value = e.target.value;
    });
    $("validateBtn").addEventListener("click", async () => {
      try {
        const res = await apiPost("/api/validate", { bundle: state.activeBundleId });
        renderQc(res.qc);
        showOut("Validation complete:", res.qc);
      } catch (err) {
        showOut(`Validate error: ${err.message}`);
      }
    });
    $("rebuildBtn").addEventListener("click", async () => {
      try {
        const res = await apiPost("/api/build", {
          character_id: (state.data && state.data.manifest && state.data.manifest.id) || "gate_warden",
          cell_w: Number($("ctrlCellW").value),
          cell_h: Number($("ctrlCellH").value),
          pivot_x: Number($("ctrlPivotX").value),
          pivot_y: Number($("ctrlPivotY").value),
          key_color: $("ctrlKeyHex").value.trim(),
          scale: Number($("ctrlScale").value),
        });
        showOut("Rebuild complete:", res);
        await loadHealthAndBundles();
      } catch (err) {
        showOut(`Rebuild error: ${err.message}`);
      }
    });
    ["generic", "roblox"].forEach((target) => {
      const btn = target === "generic" ? $("exportGenericBtn") : $("exportRobloxBtn");
      btn.addEventListener("click", async () => {
        try {
          const res = await apiPost("/api/export", {
            bundle: state.activeBundleId,
            target,
            allow_aliases: $("ctrlAllowAliases").checked,
          });
          showOut(`Export (${target}) complete:`, res);
        } catch (err) {
          showOut(`Export (${target}) error: ${err.message}`);
        }
      });
    });
  }

  initEvents();
  loadRoles();
  loadProfiles();
  loadProjects();
  loadHealthAndBundles();
})();
