"use strict";
// BlockMinion — local UI. Vanilla JS, no dependencies. The token lives only in memory.
const token = (location.hash || "").slice(1);
let selected = null, pollTimer = null, activeTab = "chat", lastProject = null;
const openLogs = new Set();  // run ids whose worker log the user keeps open across refreshes

const qs = (id) => document.getElementById(id);
// Only bind UI-owned leaf labels. Changing language never redraws a form, a dialog
// or a conversation, so pending operations and typed text stay where they are.
const languageKey = "blockminion.language";
const labelsByNode = new WeakMap();
const copy = (en, es) => document.documentElement.lang === "es" ? es : en;
function applyLabel(node, field, pair) {
  const value = copy(...pair);
  if (field === "textContent") {
    if (node.textContent !== value) node.textContent = value;
  } else node.setAttribute(field, value);
}
function localize(node, en, es, field = "textContent") {
  if (!labelsByNode.has(node)) {
    labelsByNode.set(node, new Map());
    node.dataset.localized = "";
  }
  labelsByNode.get(node).set(field, [en, es]);
  applyLabel(node, field, [en, es]);
  return node;
}
function setLanguage(value) {
  const language = value === "es" ? "es" : "en";
  document.documentElement.lang = language;
  for (const select of document.querySelectorAll(".language-select")) select.value = language;
  for (const node of document.querySelectorAll("[data-localized]")) {
    labelsByNode.get(node)?.forEach((pair, field) => applyLabel(node, field, pair));
  }
  Activity.render();
}
for (const node of document.querySelectorAll("[data-es]")) localize(node, node.textContent, node.dataset.es);
for (const attr of ["title", "placeholder", "aria-label"]) {
  const key = attr === "aria-label" ? "data-es-aria" : "data-es-" + attr;
  for (const node of document.querySelectorAll(`[${key}]`)) localize(node, node.getAttribute(attr), node.getAttribute(key), attr);
}
let savedLanguage;
try { savedLanguage = localStorage.getItem(languageKey); } catch { /* Storage may be blocked. */ }
setLanguage(savedLanguage);
for (const select of document.querySelectorAll(".language-select")) select.onchange = () => {
  const value = select.value;
  if (!["en", "es"].includes(value)) return setLanguage(document.documentElement.lang);
  setLanguage(value);
  try { localStorage.setItem(languageKey, value); } catch { /* Keep the choice for this page. */ }
};
const el = (tag, text, cls) => { const n = document.createElement(tag); if (text != null) n.textContent = text; if (cls) n.className = cls; return n; };
const btn = (label, onClick, cls) => { const b = el("button", label, cls); b.onclick = async (e) => { e.preventDefault(); b.disabled = true; try { await onClick(); } catch (err) { toast(err.message, "bad"); } finally { b.disabled = false; } }; return b; };
const localText = (tag, en, es, cls) => localize(el(tag, null, cls), en, es);
const localButton = (en, es, onClick, cls) => localize(btn("", onClick, cls), en, es);
const fmtMoney = (v) => v == null ? "" : "$" + Number(v).toFixed(2);
const fmtDur = (s) => s == null ? "" : (s >= 60 ? Math.floor(s / 60) + "m " + Math.round(s % 60) + "s" : Math.round(s) + "s");
const ago = (t) => { const d = Date.now() / 1000 - t; return d < 60 ? "just now" : d < 3600 ? Math.floor(d / 60) + " min ago" : d < 86400 ? Math.floor(d / 3600) + " h ago" : Math.floor(d / 86400) + " d ago"; };
const canAnswer = (task) => ["WAITING_USER", "BLOCKED"].includes(task.state) && ["coder", "designer", "debugger", "researcher"].includes(task.role);
function answerForm(p, task) {   // a worker stopped to ask: the answer goes into its task and the task is ready to run again
  const form = el("div", null, "answer-form"), input = el("textarea"), note = el("small", "", "muted");
  input.rows = 2; input.maxLength = 2000; input.placeholder = "Your answer, in your own words"; input.setAttribute("aria-label", "Your answer to the worker");
  const send = btn("Send answer", async () => {
    const text = input.value.trim();
    if (!text) { note.textContent = "Write your answer first"; note.className = "bad"; return; }
    try { await api(`/api/task/${encodeURIComponent(task.id)}/answer`, { text }); toast("Answer sent: the task is ready to run again", "ok"); await openProject(p.id); }
    catch (e) { note.textContent = e.message; note.className = "bad"; }
  }, "mini primary");
  input.oninput = () => { note.textContent = ""; };
  form.append(input, send, note); return form;
}
const isToolCommand = (text) => /^\s*(?:\$\s*)?(?:craftctl|python3?\s+-m\s+(?:mod_orchestra(?:\.cli)?|blockminion))(?:\s|$)/i.test(text);   // a CLI line: the tool offers those as buttons, the user is never handed one
function codeLine(text) { const w = el("div", null, "codeline"); const c = el("code", text); const b = el("button", "copy", "mini secondary"); b.onclick = async (e) => { e.preventDefault(); try { await navigator.clipboard.writeText(text); b.textContent = "copied"; setTimeout(() => (b.textContent = "copy"), 1500); } catch { toast("Clipboard blocked; select and copy manually", "bad"); } }; w.append(c, b); return w; }
const fileUrl = (pid, rel) => `/api/project/${encodeURIComponent(pid)}/file?path=${encodeURIComponent(rel)}&token=${encodeURIComponent(token)}&v=${Date.now()}`;

async function api(path, payload, download = false) {
  // Pin even advanced worker actions to this window's provider. Dialogs pass the
  // specific provider shown at the start of the review, before any await.
  const provider = payload?.provider ?? runtimeId;
  if (payload && path.endsWith("/dispatch")) payload = {...payload, provider};
  if (payload !== undefined && ((path.endsWith("/dispatch") && !canDispatch(payload.task, provider) && !reviewedDesign(path, payload))
    || (executionBlocked(provider) && (path.endsWith("/orchestrate") || payload.autopilot ||
      (path.endsWith("/chat-launch") && (dispatchBlocked(provider) || !payload.plan_revision || !payload.provider)))))) {
    throw new Error(copy(...providerBlockMessage(provider)));
  }
  const options = { headers: { Authorization: "Bearer " + token } };
  if (payload !== undefined && lastProject?.update?.key &&
      (path.startsWith("/api/project/" + lastProject.id + "/") || decodeURIComponent(path).startsWith("/api/task/" + lastProject.id + ":"))) {
    options.headers["X-BlockMinion-Workspace"] = lastProject.update.key;
  }
  if (payload !== undefined) { options.method = "POST"; options.headers["Content-Type"] = "application/json"; options.body = JSON.stringify(payload); }
  const r = await fetch(path, options);
  if (download && r.ok) return r;
  const body = await r.json().catch(() => ({ error: "Bad response" }));
  if (!r.ok) throw Object.assign(new Error(body.error || r.statusText), {rejected:r.status >= 400 && r.status < 500});
  return body;
}
function jobNotice(job, started) {
  toast(job?.queued ? copy(...queueLabel(job)) + " · " + copy(...queueHint(job)) : started, "ok");
}
const RUNTIME_LABELS = { "claude-code": "Claude Code", "gemini-cli": "Gemini CLI", "antigravity-cli": "Antigravity CLI" };
let runtimeId = "claude-code";
const runtimeName = (provider = runtimeId) => Object.hasOwn(RUNTIME_LABELS, provider) ? RUNTIME_LABELS[provider] : provider;
// Compatibility with a server that predates capability reports. Once a report
// is present, a missing provider cannot inherit the old direct execution path.
const legacyDirect = {execution:"direct", coding:"direct", design:"direct", attachments:true};
const legacyDesign = {execution:"reviewed", coding:"none", design:"reviewed", actions:["make_3d","animate","modify_model"]};
const legacyCapabilities = {
  "claude-code": legacyDirect, fake: {...legacyDirect, attachments:false},
  "gemini-cli": legacyDesign,
  "antigravity-cli": {...legacyDesign, coding:"reviewed", actions:[...legacyDesign.actions,"feature","change"]}
};
let blockedRuntimes = {}, runtimeCapabilities = legacyCapabilities;
const capabilitiesFor = (provider = runtimeId) => Object.hasOwn(runtimeCapabilities, provider) ? runtimeCapabilities[provider] || {} : {};
const dispatchBlocked = (provider = runtimeId) => !!blockedRuntimes[provider] ||
  !["direct", "reviewed"].includes(capabilitiesFor(provider).execution);
const executionBlocked = (provider = runtimeId) => dispatchBlocked(provider) || capabilitiesFor(provider).execution !== "direct";
const changedDesigner = (task, provider = runtimeId) => !!task?.design_provider && task.design_provider !== provider;
function designerNotice(task) {
  const name = runtimeName(task.design_provider);
  return localText("span", "Return to " + name + " in Settings or request a new design.",
    "Vuelve a " + name + " en Opciones o solicita un diseño nuevo.", "muted");
}
const canDispatch = (task, provider = runtimeId) => !dispatchBlocked(provider) && !changedDesigner(lastProject?.tasks.find(t => t.id === task), provider) && (!executionBlocked(provider) || /^[^:]+:(?:SPEC|CHAT:\d+|PLAN|ASK:\d+)$/.test(task));
const providerBlockMessage = (provider = runtimeId) => dispatchBlocked(provider) ? [
  `${runtimeName(provider)} cannot run with the required restrictions. Choose another provider in Settings.`,
  `${runtimeName(provider)} no admite los permisos restringidos necesarios. Elige otro proveedor en Opciones.`
] : capabilitiesFor(provider).coding === "reviewed" ? [
  `${runtimeName(provider)} can plan and design supported 3D assets. Launch coding plans in Chat. Keep code and 3D design in separate plans. For research or automatic build repairs, choose another provider.`,
  `${runtimeName(provider)} puede planificar y diseñar recursos 3D compatibles. Inicia los planes de código en el chat. Separa el código y el diseño 3D en planes distintos. Para investigar o reparar errores de compilación automáticamente, elige otro proveedor.`
] : [
  `${runtimeName(provider)} can plan and send text for supported 3D designs. BlockMinion runs the 3D tools locally. Code changes need another provider in Settings.`,
  `${runtimeName(provider)} puede planificar y enviar texto para diseños 3D compatibles. BlockMinion usa las herramientas 3D en tu equipo. Para cambiar código, elige otro proveedor en Opciones.`
];
function useRuntime(settings) {
  runtimeId = settings.provider || runtimeId;
  blockedRuntimes = settings.dispatch_blocked || {};
  runtimeCapabilities = settings.capabilities === undefined ? legacyCapabilities : settings.capabilities || {};
}
// Text-only providers never receive direct tool access. A design may be run only
// through the explicit review below and for a task the controller can install.
const designRetry = task => ["FAILED", "BLOCKED", "WAITING_USER"].includes(task.state);
function mediatedDesign(p, task, provider = runtimeId) {
  if (!p || changedDesigner(task, provider) || capabilitiesFor(provider).design !== "reviewed" || dispatchBlocked(provider)
    || task?.role !== "designer" || task.design_mediated !== true || !task.id.startsWith(p.id + ":")
    || typeof task.design_revision !== "string" || !task.design_revision.trim()) return false;
  return /^(?:MODEL:[a-z][a-z0-9_]{1,49}|(?:ITEM3D|BLOCK3D|ARMOR3D|PROJ3D|ANIMATE:(?:mob|block|item|projectile)):[a-z][a-z0-9_]{1,49}(?::(?:[2-9]|[1-9]\d+))?)$/.test(task.id.slice(p.id.length + 1));
}
function reviewedDesign(path, payload) {
  if (!lastProject || path !== `/api/project/${lastProject.id}/dispatch` || !Object.hasOwn(payload, "designer_model") || payload.design_rounds !== 4) return false;
  const task = lastProject.tasks.find(t => t.id === payload.task);
  return task?.state === "READY" && mediatedDesign(lastProject, task, payload.provider) && task.design_revision === payload.design_revision;
}
const actionableDesigns = p => p.tasks.filter(t => mediatedDesign(p, t) && (t.state === "READY" || designRetry(t)));
const designPending = new Set();
function designButton(p, task, cls = "primary") {
  const label = designRetry(task) ? ["Retry 3D design", "Reintentar diseño 3D"] : ["Review 3D design", "Revisar diseño 3D"];
  const button = localButton(...label, () => reviewDesign(p, task), cls);
  button.dataset.designTask = task.id;
  button.disabled = p.dispatching || p.release?.recovery || designPending.has(p.id);
  return button;
}
function designReviewTarget(p, task) {
  if (task.design_provider && task.id.startsWith(p.id + ":MODEL:")) {
    const mob = task.id.split(":")[2];
    const brief = p.gallery?.find(m => m.mob === mob)?.feedback?.[0];
    if (brief?.scope === "skin" && brief.task === task.id && brief.skin_revision &&
        brief.design_provider === task.design_provider) {
      return [copy("Texture only · ", "Solo textura · ") + mob, p.name, brief.text].filter(Boolean).join("\n");
    }
  }
  return task.title || task.id;
}
async function reviewDesign(p, task, saved = false) {
  if (!onProject(p) || designPending.has(p.id)) return;
  const provider = runtimeId, retry = designRetry(task);
  // Requeue changes the task version. The design itself must still match the
  // text, feedback and model that were on screen when this review began.
  const {id, version, state, design_revision} = task;
  const stillCurrent = (requeued = false) => {
    if (!onProject(p) || lastProject.dispatching || lastProject.release?.recovery) return false;
    const current = lastProject.tasks.find(t => t.id === id);
    return mediatedDesign(lastProject, current, provider) && current.design_revision === design_revision
      && (requeued ? current.state === "READY" : current.state === state && current.version === version);
  };
  const changed = copy("The provider or design changed. Review the task again.", "El proveedor o el diseño cambió. Vuelve a revisar la tarea.");
  designPending.add(p.id);
  let submitted = false;
  try {
    const settings = await api("/api/settings");
    const reviewed = settings.capabilities === undefined ? settings.planning_only?.includes(provider) : settings.capabilities?.[provider]?.design === "reviewed";
    if (settings.provider !== provider || settings.dispatch_blocked?.[provider] || !reviewed
      || !Object.hasOwn(settings, "designer_model") || !stillCurrent()) throw new Error(changed);
    if (settings.design_available !== true || settings.available?.[provider] === false) {
      const issues = [];
      if (settings.design_available !== true) issues.push(copy(
        "BlockMinion needs Node.js and the bundled Blockbench MCP. Check Node.js in Settings & environment.",
        "BlockMinion necesita Node.js y el MCP de Blockbench incluido. Comprueba Node.js en Opciones y entorno."));
      if (settings.available?.[provider] === false) issues.push(copy(
        `${runtimeName(provider)} was not detected. Check the provider in Settings & environment.`,
        `No se detectó ${runtimeName(provider)}. Comprueba el proveedor en Opciones y entorno.`));
      if (await confirmBox(issues.join("\n"), {title: copy("3D design unavailable", "Diseño 3D no disponible"),
        ok: copy("Open settings", "Abrir opciones"), cancel: copy("Close", "Cerrar")}) && onProject(p)) qs("nav-env").click();
      return;
    }
    const model = settings.designer_model;
    const who = runtimeName(provider) + " · " + (model || copy("Provider default model", "Modelo predeterminado del proveedor"));
    const target = designReviewTarget(p, task);
    const message = [
      saved ? copy("Request saved. ", "Solicitud guardada. ") + target : target, who,
      copy("Up to 4 calls may be billed. The cost is unknown. Each retry needs a new approval.",
        "Se pueden cobrar hasta 4 llamadas. El coste es desconocido. Cada reintento requiere otro permiso."),
      copy("The provider receives text describing geometry and visual samples. Recolors may include color samples by area. Reference files stay local. BlockMinion uses the bundled Blockbench MCP locally to create and validate the model. The provider cannot access files, the shell or MCP tools directly.",
        "El proveedor recibe la geometría y muestras visuales como texto. Para recolorear puede recibir muestras de color por zona. Los archivos de referencia se quedan en tu equipo. BlockMinion usa el MCP de Blockbench incluido para crear y validar el modelo en tu equipo. El proveedor no accede a archivos, comandos ni herramientas MCP directamente.")
    ];
    if (!await confirmBox(message.join("\n"), {
      title: retry ? copy("Retry 3D design?", "¿Reintentar diseño 3D?") : copy("Start 3D design?", "¿Iniciar diseño 3D?"),
      ok: copy("Start design", "Iniciar diseño"), cancel: copy("Not now", "Ahora no"),
    })) return;
    if (!stillCurrent()) throw new Error(changed);
    submitted = true;
    if (retry) {
      await api(`/api/task/${encodeURIComponent(id)}/requeue`, { reason: "retry reviewed 3D design", design_revision });
      await refreshProject(p.id, true);
      if (!stillCurrent(true)) throw new Error(changed);
    }
    await api(`/api/project/${p.id}/dispatch`, {task: id, provider, designer_model: model, design_rounds: 4, design_revision});
  } finally {
    designPending.delete(p.id);
    if (submitted) await refreshProject(p.id, true);
  }
  if (onProject(p)) toast(copy("Design requested. Follow progress in Activity.", "Diseño solicitado. Consulta el progreso en Actividad."), "ok");
}
// Keep a request on the same designer task when the user declines the paid step.
// Some creators append a numeric suffix for later designs of the same object.
function pendingDesign(p, key) {
  const base = p.id + ":" + key;
  const matches = p.tasks.filter(t => t.role === "designer" && !["DONE", "CANCELLED"].includes(t.state)
    && (t.id === base || (t.id.startsWith(base + ":") && /^\d+$/.test(t.id.slice(base.length + 1)))));
  return matches.find(t => t.state !== "FAILED") || matches.at(-1);
}
const canReplaceAnimation = (p, task) => task?.state === "FAILED" && task.id.startsWith(p.id + ":ANIMATE:") && mediatedDesign(p, task);
async function openDesignRequest(p, id, saved = false) {
  if (!onProject(p)) return;
  const fresh = await api("/api/project/" + encodeURIComponent(p.id));
  if (!onProject(p)) return;
  await renderProject(fresh);
  if (!onProject(p)) return;
  const task = actionableDesigns(fresh).find(t => t.id === id);
  if (task && !fresh.dispatching && !fresh.release?.recovery) return reviewDesign(fresh, task, saved);
  const status = saved ? copy("Request saved.", "Solicitud guardada.") : copy("Request already saved.", "Solicitud ya guardada.");
  toast(status + copy(" Review the pending steps in More → Tasks. Some steps need a different provider.",
    " Revisa los pasos pendientes en Más → Tareas. Algunos requieren otro proveedor."));
}
async function saveDesign(p, key, route, body, replace = null) {
  if (!onProject(p) || designPending.has(p.id)) return;
  designPending.add(p.id);
  let id, existing;
  try {
    // Check again after the notes dialog, in case another view saved the design.
    const fresh = await api("/api/project/" + encodeURIComponent(p.id));
    if (!onProject(p)) return;
    existing = pendingDesign(fresh, key);
    if (replace) {
      if (route !== "animate" || !canReplaceAnimation(fresh, existing) || existing.id !== replace.id
        || existing.design_revision !== replace.design_revision) {
        throw new Error(copy("The animation request changed. Review it again.", "La solicitud de animación cambió. Vuelve a revisarla."));
      }
      body = {...body, replace_task: replace.id, design_revision: replace.design_revision};
      existing = null;
    }
    if (existing) id = existing.id;
    else {
      const out = await api(`/api/project/${p.id}/${route}`, body);
      id = out.task;
    }
  } finally { designPending.delete(p.id); }
  await openDesignRequest(p, id, !existing);
}
async function requestMediatedModel(p, label, type, route, field, id) {
  const key = type + ":" + id;
  const existing = pendingDesign(p, key);
  if (existing) return openDesignRequest(p, existing.id);
  const notes = await formBox({
    title: copy(`3D model · ${label}`, `Modelo 3D · ${label}`),
    message: copy("Save the request locally. You’ll review the provider and possible charges before the designer starts. Any required code changes need a separate step.",
      "Guarda la solicitud en tu equipo. Revisarás el proveedor y los posibles costes antes de iniciar el diseño. Los cambios de código requieren otro paso."),
    fields: [{name: "notes", label: copy("Describe the shape, colours or changes (optional)", "Describe la forma, los colores o los cambios (opcional)"), multiline: true}],
    ok: copy("Save request", "Guardar solicitud"), cancel: copy("Cancel", "Cancelar"),
  });
  if (notes) await saveDesign(p, key, route, {[field]: id, notes: notes.notes.trim()});
}
let toastTimer = null;
function toast(msg, kind) { const t = qs("toast"); t.textContent = msg; t.className = "toast " + (kind || ""); clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.add("hidden"), kind === "bad" ? 9000 : 5000); }

// ---------- navigation ----------
let navigation = 0;
function toggleProjects(open) {
  qs("nav-toggle").setAttribute("aria-expanded", String(open));
  qs("project-panel").classList.toggle("expanded", open);
}
qs("nav-toggle").onclick = () => toggleProjects(qs("nav-toggle").getAttribute("aria-expanded") !== "true");
qs("project-panel").onkeydown = (e) => {
  if (e.key === "Escape" && qs("project-panel").classList.contains("expanded")) {
    toggleProjects(false); qs("nav-toggle").focus();
  }
};
function show(view) {
  navigation++;
  toggleProjects(false);
  for (const v of document.querySelectorAll(".view")) v.classList.add("hidden");
  qs("view-" + view).classList.remove("hidden");
  MapView.paintSky(view === "project" ? selected : null);
}
qs("nav-new").onclick = () => { show("new"); selected = null; renderProjectList(); qs("new-name").focus(); };
// Settings overlays the current workspace logically. Keep its DOM and tabs intact.
let settingsOrigin = null;
const modelDrafts = new Map();
const inSettings = () => !qs("view-env").classList.contains("hidden");
async function openSettings() {
  if (inSettings()) return qs("env-back").focus();
  const project = isProjectView() && selected === lastProject?.id ? lastProject : null;
  const snap = Guard.snapshot();
  const fromView = qs(project ? "view-project" : "view-new");
  settingsOrigin = { id: project?.id, provider: runtimeId, snap,
    focus: fromView.contains(document.activeElement) ? document.activeElement : null };
  localize(qs("env-back").lastElementChild, project ? "Back to " + project.name : "Back to home",
    project ? "Volver a " + project.name : "Volver al inicio");
  show("env");
  window.scrollTo(0, 0);
  qs("env-back").focus({preventScroll: true});
  try { await renderEnv(); } catch (e) { if (inSettings()) toast(copy("Environment: ", "Entorno: ") + e.message, "bad"); }
}
qs("nav-env").onclick = qs("project-settings").onclick = openSettings;
qs("env-back").onclick = async () => {
  if (!settingsOrigin || !inSettings()) return;
  settingsOrigin.remember?.();
  const {id, provider, snap, focus} = settingsOrigin;
  settingsOrigin = null;
  const project = id && selected === id && lastProject?.id === id;
  show(project ? "project" : "new");
  const ticket = navigation;
  if (project) {
    if (provider !== runtimeId) await renderProject(lastProject);
    else if (activeTab === "chat") await renderChat(lastProject).catch(e => toast(e.message, "bad"));
    if (ticket !== navigation) return;
  }
  const fallback = project ? qs("project-settings") : qs("new-name");
  (focus?.isConnected && !focus.closest(".hidden") ? focus : fallback).focus({preventScroll: true});
  Guard.restore({...snap, focus: null});
  if (project) refreshProject(id);
};
function showMoreTabs(open) {
  qs("tabs").classList.toggle("expanded", open);
  qs("advanced-tabs").classList.toggle("hidden", !open);
  qs("tabs-more").setAttribute("aria-expanded", String(open));
  localize(qs("tabs-more"), open ? "Less" : "More", open ? "Menos" : "Más");
}
qs("tabs-more").onclick = () => showMoreTabs(!qs("tabs").classList.contains("expanded"));
qs("tabs").onkeydown = (event) => {
  if (event.key === "Escape" && qs("tabs").classList.contains("expanded")) {
    showMoreTabs(false); qs("tabs-more").focus();
  }
};
for (const t of document.querySelectorAll(".subtab")) t.onclick = () => { for (const x of document.querySelectorAll(".subtab")) x.classList.toggle("active", x === t); for (const p of document.querySelectorAll(".subpane")) p.classList.toggle("hidden", p.id !== "sub-" + t.dataset.sub); };
for (const t of document.querySelectorAll(".tab")) t.onclick = () => {
  activeTab = t.dataset.tab;
  showMoreTabs(!!t.closest("#advanced-tabs"));
  for (const x of document.querySelectorAll(".tab")) {
    x.classList.toggle("active", x === t); x.setAttribute("aria-pressed", String(x === t));
  }
  for (const p of document.querySelectorAll(".tabpane")) p.classList.toggle("hidden", p.id !== "tab-" + activeTab);
};
qs("lightbox-close").onclick = () => qs("lightbox").classList.add("hidden");
for (const b of document.querySelectorAll("[data-modal]")) b.onclick = () => { if (!selected) return toast("Open a project first", "bad"); qs(b.dataset.modal).classList.remove("hidden"); const first = qs(b.dataset.modal).querySelector("input,select,textarea"); if (first) first.focus(); };
for (const x of document.querySelectorAll(".modal-close")) x.onclick = () => x.closest(".lightbox").classList.add("hidden");
for (const m of document.querySelectorAll(".lightbox")) m.addEventListener("click", (e) => { if (e.target === m && m.id !== "picker") m.classList.add("hidden"); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") for (const m of document.querySelectorAll(".lightbox:not(.hidden)")) if (m.id !== "picker") m.classList.add("hidden"); });
const closeModal = (id) => qs(id).classList.add("hidden");
let deleteTarget = null;   // the project the Delete dialog is about: the one whose menu was used, open or not
function askDelete(project) {
  deleteTarget = { id: project.id, name: project.name, root: project.root || "" };
  qs("del-confirm").value = ""; qs("del-name").textContent = deleteTarget.name; qs("del-id").textContent = deleteTarget.id; qs("del-path").textContent = deleteTarget.root;
  qs("modal-delete").classList.remove("hidden"); qs("del-confirm").focus();
}
qs("del-go").onclick = async () => {
  if (!deleteTarget) return;
  if (qs("del-confirm").value.trim().toUpperCase() !== "DELETE") return toast(copy("Type DELETE to confirm", "Escribe DELETE para confirmar"), "bad");
  try {
    const gone = deleteTarget.id, wasOpen = gone === selected;
    const out = await api(`/api/project/${gone}/delete`, { confirm: gone, workspace: qs("del-workspace").checked });
    chatState.drafts.delete(gone);
    gearDrafts.delete(gone);
    observationDrafts.delete(gone);
    workspaceKeys.delete(gone);
    uncertainTurns.delete(gone);
    chatIssues.delete(gone);
    if (chatState.pid === gone) { chatState.pid = null; qs("chat-text").value = ""; }
    closeModal("modal-delete"); toast(copy(`Deleted ${gone}${out.workspace_removed ? " and its workspace" : ""}.`, `Se eliminó ${gone}${out.workspace_removed ? " y su carpeta de trabajo" : ""}.`), "ok"); deleteTarget = null;
    if (!wasOpen) return void await renderProjectList();   // another project was deleted: the open one stays open
    selected = null; lastProject = null; await renderProjectList();
    const projects = await api("/api/projects").catch(() => []);
    if (projects.length) await openProject(projects[0].id); else show("new");
  } catch (err) { toast(err.message, "bad"); }
};
qs("lightbox").onclick = (e) => { if (e.target.id === "lightbox") qs("lightbox").classList.add("hidden"); };
function openLightbox(src, caption) { qs("lightbox-img").src = src; qs("lightbox-cap").textContent = caption || ""; qs("lightbox").classList.remove("hidden"); }

// ---------- projects list ----------
const STAGE_CLASS = { verified: "ok", client: "info", server: "info", build: "warn", model: "purple", source: "warn", spec: "warn", idea: "" };
// The "more options" menu of a project in the sidebar (the three dots to the right of its status light).
const PROJECT_ACTIONS = [
  { key: "backup", label: "Make a backup", es: "Crear una copia", run: (p) => makeBackup(p, "") },
  { key: "backups", label: "Backups…", es: "Copias de seguridad…", run: (p) => openBackups(p) },
  { key: "delete", label: "Delete project…", es: "Eliminar proyecto…", danger: true, run: (p) => askDelete(p) },
];
// Backups: a point the project can be brought back to (its files and its record).
let backupsOf = null;
const bytes = (n) => n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round((n || 0) / 1024)) + " KB";
async function makeBackup(p, note) {
  try { const b = await api(`/api/project/${p.id}/backup`, { note }); toast(copy(`Backup made of ${p.name} (${b.files} files)`, `Copia de ${p.name} creada (${b.files} archivos)`), "ok"); return b; }
  catch (e) { toast(e.message, "bad"); return null; }
}
async function openBackups(p) {
  backupsOf = { id: p.id, name: p.name }; qs("bk-name").textContent = p.name; qs("bk-note").value = "";
  qs("modal-backups").classList.remove("hidden"); await drawBackups();
}
async function drawBackups() {
  const list = qs("bk-list"), p = backupsOf; list.replaceChildren();
  let items = []; try { items = await api(`/api/project/${p.id}/backups`); } catch (e) { list.append(el("div", e.message, "bad")); return; }
  if (!items.length) { list.append(localText("div", "No backups yet.", "Aún no hay copias de seguridad.", "muted")); return; }
  for (const b of items) {
    const row = el("div", null, "bk-row"); row.dataset.backup = b.id;
    const when = new Date((b.created_at || 0) * 1000).toLocaleString();
    const text = el("div", null, "bk-text");
    const info = `${bytes(b.zip_bytes)} · ${(b.status || "").toLowerCase().replace(/_/g, " ")}`;
    text.append(b.note ? el("div", b.note, "bk-note") : localText("div", b.automatic ? "Automatic backup" : "Backup", b.automatic ? "Copia automática" : "Copia", "bk-note"),
      localText("div", `${when} · ${b.files} files · ${info}${b.automatic ? " · made automatically" : ""}`, `${when} · ${b.files} archivos · ${info}${b.automatic ? " · creada automáticamente" : ""}`, "muted bk-meta"));
    const acts = el("div", null, "bk-acts");
    const ask = (question, label, run) => {   // asked in place, no popup: the row turns into the question
      acts.replaceChildren(localText("span", ...question, "bk-ask"), localButton(...label, run, "mini danger"), localButton("Cancel", "Cancelar", () => drawBackups(), "mini secondary"));
    };
    acts.append(
      localButton("Restore", "Restaurar", () => ask(["Replace the project with this backup? A backup of now is made first.", "¿Reemplazar el proyecto por esta copia? Antes se guardará una copia del estado actual."], ["Yes, restore", "Sí, restaurar"], async () => {
        try { const out = await api(`/api/project/${p.id}/restore`, { backup: b.id }); toast(copy(`${p.name} is back to this backup. To undo, restore the automatic backup made just now.`, `Se restauró ${p.name}. Para deshacerlo, restaura la copia automática recién creada.`), "ok");
          await drawBackups(); await renderProjectList(); if (selected === p.id) await openProject(p.id); return out; }
        catch (e) { toast(e.message, "bad"); await drawBackups(); }
      }), "mini"),
      localButton("Delete", "Eliminar", () => ask(["Delete this backup?", "¿Eliminar esta copia?"], ["Yes, delete", "Sí, eliminar"], async () => {
        try { await api(`/api/project/${p.id}/delete-backup`, { backup: b.id }); } catch (e) { toast(e.message, "bad"); }
        await drawBackups();
      }), "mini secondary"));
    row.append(text, acts); list.append(row);
  }
}
qs("bk-make").onclick = async () => { if (!backupsOf) return; if (await makeBackup(backupsOf, qs("bk-note").value.trim())) { qs("bk-note").value = ""; await drawBackups(); } };
function closeProjectMenus(except) {
  for (const w of document.querySelectorAll(".proj-wrap.menu-open")) if (w !== except) { w.classList.remove("menu-open"); w.querySelector(".proj-more").setAttribute("aria-expanded", "false"); w.querySelector(".proj-menu").hidden = true; }
}
function projectMenu(p) {
  const frag = document.createDocumentFragment();
  if (p.update_active) return frag; // No backup, restore or deletion across versions.
  const more = el("button", "\u22EE", "proj-more"); more.type = "button";
  localize(more, "More options", "Más opciones", "title");
  localize(more, `More options for ${p.name}`, `Más opciones de ${p.name}`, "aria-label");
  more.setAttribute("aria-haspopup", "menu"); more.setAttribute("aria-expanded", "false");
  const menu = el("div", null, "proj-menu"); menu.setAttribute("role", "menu"); menu.hidden = true;
  for (const a of PROJECT_ACTIONS) {
    const item = localText("button", a.label, a.es, "proj-menu-item" + (a.danger ? " is-risky" : "")); item.type = "button"; item.setAttribute("role", "menuitem"); item.dataset.action = a.key;
    item.onclick = (e) => { e.stopPropagation(); closeProjectMenus(); a.run(p); };
    menu.append(item);
  }
  more.onclick = (e) => {
    e.stopPropagation(); const wrap = more.parentElement, open = !wrap.classList.contains("menu-open");
    closeProjectMenus(wrap); wrap.classList.toggle("menu-open", open); more.setAttribute("aria-expanded", String(open)); menu.hidden = !open;
    if (open) menu.querySelector("button")?.focus();
  };
  menu.onkeydown = (e) => {
    const items = [...menu.querySelectorAll("button")], i = items.indexOf(document.activeElement);
    if (e.key === "Escape") { e.stopPropagation(); closeProjectMenus(); more.focus(); }
    else if (e.key === "ArrowDown") { e.preventDefault(); items[(i + 1) % items.length].focus(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
  };
  frag.append(more, menu); return frag;
}
document.addEventListener("click", () => closeProjectMenus());
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeProjectMenus(); });
const isIdea = (p) => ["IDEA", "PLAN_READY"].includes(p.status);
const versionLabel = (p) => p.version ? `v${p.version}` : "";
function projectStatus(p) {
  if (p.job?.queued) return queueLabel(p.job);
  if (isIdea(p)) return p.spec_state === "APPROVED" ? ["Approved", "Aprobado"] : ["Draft", "Borrador"];
  if (p.release?.test?.reason === "BUSY" || p.dispatching) return ["Working", "En curso"];
  if (p.status === "BUILD_FAILED") return ["Build failed", "Error de compilación"];
  if (p.release?.build?.rebuild && !p.release.package?.enabled) return ["Needs rebuild", "Requiere recompilación"];
  if (p.status === "SOURCE_GENERATED_UNVERIFIED") return ["Generated · Needs build", "Generado · Falta compilar"];
  if (["STALE", "MISSING", "NO_BUILD"].includes(p.release?.test?.reason)) return ["Needs rebuild", "Requiere recompilación"];
  // The sidebar only has the last recorded project status. The selected project
  // also has a fresh release check that can invalidate that earlier build.
  if (p.release && !p.release.test?.enabled) return ["Check build", "Revisar compilación"];
  return p.status === "GAME_VERIFIED" ? ["Game verified", "Verificado en el juego"] :
    ["Built · Not yet tested in game", "Compilado · Sin probar en el juego"];
}
let listRequest = 0, listedProjects = null;
async function renderProjectList() {
  const list = qs("project-list"), request = ++listRequest;
  let projects; try { projects = await api("/api/projects"); } catch (e) { toast(e.message, "bad"); return []; }
  if (request !== listRequest) return projects;
  const signature = JSON.stringify([selected, projects, lastProject?.release?.test, lastProject?.dispatching, lastProject?.job?.position]);
  if (listedProjects === signature) return projects;
  listedProjects = signature;
  list.replaceChildren();
  if (!projects.length) list.append(localText("div", "No projects yet", "Aún no hay proyectos", "muted"));
  const counts = new Map();
  for (const p of projects) counts.set(p.name, (counts.get(p.name) || 0) + 1);
  for (const p of projects) {
    const b = el("button", null, "proj" + (p.id === selected ? " active" : ""));
    b.dataset.pid = p.id;
    const work = el("div", null, "pwork"); work.hidden = true;
    const state = p.update_active ? ["Update draft", "Borrador de actualización"] :
      projectStatus(p.id === selected && p.id === lastProject?.id ? lastProject : p);
    const stage = state.map(s => [versionLabel(p), s].filter(Boolean).join(" · "));
    const left = el("div"); left.append(el("div", p.name, "pname"), localText("div", ...stage, "pstage"), work);
    if (counts.get(p.name) > 1) left.append(el("div", p.id, "project-id"));
    const dot = el("span", null, "dot"); dot.style.background = p.status === "GAME_VERIFIED" ? "var(--ok)" : p.status.startsWith("BUILD_PASSED") ? "var(--info)" : p.status === "BUILD_FAILED" ? "var(--bad)" : "var(--dim)";
    b.title = counts.get(p.name) > 1 ? `${p.name} · ${p.id}` : p.name;
    if (p.id === selected) b.setAttribute("aria-current", "page");
    b.append(left, dot); b.onclick = () => openProject(p.id, true);
    const wrap = el("div", null, "proj-wrap"); wrap.append(b, projectMenu(p)); list.append(wrap);
  }
  Activity.render();   // the markers of what is running or just finished
  return projects;
}

// ---------- new project ----------
let profileRequest = 0;
qs("new-advanced").ontoggle = async () => {
  const request = ++profileRequest;
  if (!qs("new-advanced").open) return;
  const minecraft = qs("new-minecraft"), loader = qs("new-loader");
  for (const field of [minecraft, loader]) localize(field, "Loading…", "Cargando…");
  try {
    const profile = await api("/api/profile");
    if (request !== profileRequest) return;
    if (![profile.minecraft, profile.loader, profile.loader_version].every(s => typeof s === "string" && s.trim())) {
      throw new Error("Incomplete profile");
    }
    const name = profile.loader === "fabric" ? "Fabric" : profile.loader;
    const version = `${name} ${profile.loader_version}`;
    localize(minecraft, profile.minecraft, profile.minecraft);
    localize(loader, version, version);
  } catch {
    if (request !== profileRequest) return;
    for (const field of [minecraft, loader]) localize(field, "Unavailable", "No disponible");
  }
};
const newName = qs("new-name"), newId = qs("new-id"), newPackage = qs("new-package");
const scopeOptions = {
  minimal: ["Minimal", "Mínimo", "Clarify only what’s essential.", "Aclara solo lo imprescindible."],
  medium: ["Medium", "Medio", "Allow one optional improvement per proposal.", "Permite una mejora opcional por propuesta."],
  custom: ["Custom", "A medida", "Explore ideas together, one question at a time.", "Explora alternativas de una en una."],
};
function scopeHint(select) {
  const [, , en, es] = scopeOptions[select.value];
  localize(qs(select.id + "-hint"), en, es);
}
for (const select of [qs("new-scope"), qs("chat-scope")]) {
  for (const [key, [en, es]] of Object.entries(scopeOptions)) {
    const option = localText("option", en, es);
    option.value = key; option.defaultSelected = key === "medium";
    select.append(option);
  }
  scopeHint(select);
}
qs("new-scope").onchange = e => scopeHint(e.target);
const idConflict = "Project ID changed. Preview it again before creating the project.";
const invalidName = "Enter a mod name on one line (1–80 characters).";
let previewTimer, preview;
function clearProjectError() {
  localize(qs("new-error"), "", "");
  for (const field of [newName, newPackage, qs("new-idea")]) field.removeAttribute("aria-invalid");
}
function projectError(message) {
  if (message === invalidName) newName.setAttribute("aria-invalid", "true");
  const messages = {
    [invalidName]: "Escribe un nombre de 1 a 80 caracteres en una sola línea.",
    "Java package must be a dotted lowercase identifier, e.g. com.example.crystalmod": "Usa un paquete Java en minúsculas separado por puntos, como com.example.crystalmod.",
    "The Java package contains a reserved name.": "El paquete Java contiene un nombre reservado.",
  };
  localize(qs("new-error"), message, messages[message] || message);
}
function resetPreview() {
  clearTimeout(previewTimer);
  preview = null;
  newId.value = "";
  qs("new-id-status").textContent = "";
  for (const field of [newId, newPackage]) localize(field, "Automatic", "Automático", "placeholder");
}
// Only the server chooses an ID. A submit during the debounce flushes it, and
// a submit during the request awaits the same preview. Old responses have no effect.
function previewId(name) {
  if (preview?.name === name) return preview.request;
  clearTimeout(previewTimer);
  localize(newId, "Checking…", "Comprobando…", "placeholder");
  const current = preview = { name };
  current.request = api("/api/projects/preview", { name }).then(result => {
    if (preview !== current || newName.value.trim() !== name) return;
    newId.value = result.id;
    qs("new-id-status").textContent = result.id;
    localize(newPackage, result.package, result.package, "placeholder");
    return result.id;
  }).catch(err => {
    if (preview !== current) return;
    resetPreview();
    projectError(err.message);
  });
  return current.request;
}
newName.oninput = () => {
  clearProjectError(); resetPreview();
  const name = newName.value.trim();
  if (name) previewTimer = setTimeout(() => previewId(name), 250);
};
newPackage.oninput = qs("new-idea").oninput = () => {
  if (!newName.hasAttribute("aria-invalid")) clearProjectError();
};
qs("new-idea").onkeydown = (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.isComposing) { e.preventDefault(); qs("new-form").requestSubmit(); }
};
qs("new-form").onsubmit = async (e) => {
  e.preventDefault();
  const send = qs("new-send"), text = qs("new-idea"), error = qs("new-error");
  if (send.disabled) return;
  clearProjectError();
  const name = newName.value.trim(), idea = text.value.trim(), override = newPackage.value.trim();
  if (!name) { localize(error, "Enter a mod name.", "Escribe el nombre del mod."); newName.setAttribute("aria-invalid", "true"); newName.focus(); return; }
  if (!idea) { localize(error, "Describe your idea first.", "Escribe tu idea primero."); text.setAttribute("aria-invalid", "true"); text.focus(); return; }
  const start = navigation;
  const scope = qs("new-scope");
  send.disabled = scope.disabled = true; newName.readOnly = newPackage.readOnly = text.readOnly = true;
  localize(send.querySelector("span"), "Saving…", "Guardando…");
  try {
    const id = await previewId(name);
    if (navigation !== start) return;
    if (!id) { newName.focus(); return; }
    const p = await api("/api/projects", { name, idea, preview_id: id, ...(override && { package: override }),
      ...(scope.value !== "medium" && {creative_scope: scope.value}) });
    qs("new-form").reset(); scopeHint(scope); qs("new-advanced").open = false; resetPreview();
    if (navigation === start) await openProject(p.id);
    else await renderProjectList();
  } catch (err) {
    if (err.message === idConflict) {
      resetPreview();
      const replacement = await previewId(name);
      if (replacement) localize(error,
        `That ID is no longer available. Check the new ID (${replacement}) and select Start chat again.`,
        `Ese ID ya no está disponible. Revisa el nuevo ID (${replacement}) y vuelve a pulsar Empezar chat.`);
    } else projectError(err.message);
    if (navigation !== start) { toast(error.textContent, "bad"); return; }
    if (/Java package/.test(err.message)) {
      qs("new-advanced").open = true;
      newPackage.setAttribute("aria-invalid", "true"); newPackage.focus();
    } else if (err.message === idConflict) newId.focus();
    else text.focus();
  } finally {
    send.disabled = scope.disabled = false; newName.readOnly = newPackage.readOnly = text.readOnly = false;
    localize(send.querySelector("span"), "Start chat", "Empezar chat");
  }
};

// ---------- environment ----------
async function renderEnv() {
  const ticket = navigation;
  const grid = qs("env-grid"); grid.replaceChildren();
  qs("runtime-card").classList.add("hidden");
  qs("quota-card").classList.add("hidden");
  qs("minions-card").classList.add("hidden");
  await renderRuntime(ticket);
  if (ticket !== navigation) return;
  const d = await api("/api/doctor");
  if (ticket !== navigation) return;
  const item = (title, kv) => { const c = el("div", null, "env-item"); c.append(el("h4", title)); const k = el("div", null, "kv"); for (const [a, b] of kv) { k.append(el("span", a, "k"), el("span", String(b ?? "—"))); } c.append(k); return c; };
  grid.append(item("Java", [["executable", d.java?.executable], ["version", d.java?.version], ["compatible", d.java?.compatible ? "yes" : "no — " + (d.java?.note || "")]]));
  grid.append(item("Gradle wrapper (shipped)", [["gradle", d.wrapper?.gradle], ["integrity", d.wrapper?.ok ? "verified" : "MISMATCH"]]));
  grid.append(item("Profile", [["id", d.profile?.id], ["minecraft", d.profile?.minecraft], ["loom", d.profile?.loom], ["fabric api", d.profile?.fabric_api], ["status", d.profile?.status]]));
  grid.append(item("State DB", [["schema", (d.schema?.version ?? "?") + " / " + (d.schema?.current ?? "?")], ["path", d.schema?.path]]));
  grid.append(item("Staging", [["pending", (d.stagings?.pending || []).length]]));
  grid.append(item("Node.js (designer worker)", [["executable", d.node?.executable || "NOT FOUND"], ["version", d.node?.version], ["note", d.node?.note]]));
  grid.append(item("Blockbench (optional)", [["executable", d.blockbench?.executable || "not found — .bbmodel files open with the system association if any"], ["note", d.blockbench?.note]]));
  grid.append(item("Claude Code (agent runtime)", [["executable", d.claude_code?.executable || "NOT FOUND — install Claude Code or set CRAFTCTL_CLAUDE_BIN"], ["note", d.claude_code?.note]]));
  grid.append(item("Gemini CLI (agent runtime)", [["executable", d.gemini_cli?.executable || "not found — install Gemini CLI or set CRAFTCTL_GEMINI_BIN"], ["note", d.gemini_cli?.note]]));
  grid.append(item("Antigravity CLI (agent runtime)", [["executable", d.antigravity_cli?.executable || "not found — install agy from antigravity.google or set CRAFTCTL_AGY_BIN"], ["version", d.antigravity_cli?.version], ["note", d.antigravity_cli?.note]]));
  grid.append(item("Git", [["executable", d.git?.executable || "—"], ["version", d.git?.version]]));
}

let savingLimit = null;
function renderLimit(saved) {
  if (![1, 2, 3].includes(saved)) return;
  qs("minions-card").classList.remove("hidden");
  const limit = qs("env-minions"), note = qs("minion-note");
  limit.value = saved;
  limit.disabled = false;
  localize(note, "", "");
  limit.onchange = async () => {
    limit.disabled = true;
    localize(note, "Saving…", "Guardando…");
    try {
      savingLimit = api("/api/settings", {minion_limit: Number(limit.value)});
      const result = await savingLimit;
      if (![1, 2, 3].includes(result.minion_limit)) throw new Error();
      saved = result.minion_limit;
      localize(note, "Saved for all projects. Active tasks will finish.", "Guardado para todos los proyectos. Las tareas en curso terminarán.");
    } catch {
      localize(note, "Could not save. Check the setting again.", "No se pudo guardar. Revisa el ajuste de nuevo.");
    } finally {
      savingLimit = null;
      limit.value = saved;
      limit.disabled = false;
    }
  };
}
async function renderRuntime(ticket) {
  const sel = qs("env-provider"), note = qs("env-provider-note");
  if (savingLimit) await savingLimit.catch(() => {});
  let s = await api("/api/settings");
  if (ticket !== navigation) return;
  qs("runtime-card").classList.remove("hidden");
  renderLimit(s.minion_limit);
  useRuntime(s);
  const labels = { "claude-code": "Claude Code", "gemini-cli": "Gemini CLI", "antigravity-cli": "Antigravity CLI (agy)" };
  sel.replaceChildren();
  for (const name of s.choices) {
    const title = labels[name] || name;
    const o = s.available[name] ? el("option", title) : localText("option", title + " — not detected", title + " — sin detectar");
    o.value = name; sel.append(o);
  }
  sel.value = s.provider;
  const describe = () => {
    if (executionBlocked()) localize(note, ...providerBlockMessage());
    else if (s.saved) localize(note, "saved on this machine", "Guardado en este equipo");
    else if (s.env) localize(note, "from CRAFTCTL_PROVIDER in this terminal (choose one here to save it)", "Definido por CRAFTCTL_PROVIDER. Elige un proveedor aquí para guardarlo.");
    else localize(note, "Default provider. Choose one to save it.", "Proveedor predeterminado. Elige uno para guardarlo.");
  };
  describe();
  const modelRow = qs("env-model-row"), modelInput = qs("env-model"), modelSave = qs("env-model-save");
  const showDraftStatus = drafts => qs("env-unsaved").classList.toggle("hidden",
    drafts.model === undefined && !Object.keys(drafts.roles || {}).length);
  const syncModel = () => {
    modelRow.classList.remove("hidden");
    const drafts = modelDrafts.get(s.provider) || {};
    showDraftStatus(drafts);
    modelInput.value = drafts.model ?? s.model ?? "";
    if (s.model_env) localize(modelInput, `Override ${s.model_env} (optional)`, `Cambiar ${s.model_env} (opcional)`, "placeholder");
    else localize(modelInput, "Default model (optional)", "Modelo predeterminado (opcional)", "placeholder");
    const rows = qs("env-role-rows"); rows.replaceChildren();
    for (const role of s.roles || []) {
      const input = el("input"); input.type = "text"; input.maxLength = 80; input.spellcheck = false; input.dataset.role = role; input.value = (s.role_models || {})[role] || "";
      if (drafts.roles?.[role] !== undefined) input.value = drafts.roles[role];
      localize(input, "same as above", "igual que arriba", "placeholder");
      const row = el("label", null, "role-model"); row.append(el("span", role), input); rows.append(row);
    }
    const set = Object.keys(s.role_models || {}).length;
    localize(qs("env-roles-note"), set ? `${set} role${set === 1 ? "" : "s"} on a model of ${set === 1 ? "its" : "their"} own` : "every role uses the model above",
      set ? `${set} ${set === 1 ? "función" : "funciones"} con modelo propio` : "Todas las funciones usan el modelo de arriba");
  };
  syncModel();
  Quota.load();
  // Draft overrides live only in this page and never cross provider boundaries.
  const remember = () => {
    const roles = {};
    for (const input of qs("env-role-rows").querySelectorAll("input")) {
      if (input.value !== (s.role_models?.[input.dataset.role] || "")) roles[input.dataset.role] = input.value;
    }
    modelDrafts.set(s.provider, {model: modelInput.value === (s.model || "") ? undefined : modelInput.value, roles});
    showDraftStatus(modelDrafts.get(s.provider));
  };
  settingsOrigin.remember = remember;
  modelInput.oninput = qs("env-role-rows").oninput = remember;
  const saving = busy => {
    for (const input of document.querySelectorAll("#runtime-card input, #runtime-card button, #env-provider, #env-back")) input.disabled = busy;
  };
  sel.onchange = async () => {
    remember();
    saving(true);
    try {
      s = { ...s, ...(await api("/api/settings", { provider: sel.value })) };
      useRuntime(s);
      toast(copy("Agent runtime: ", "Proveedor: ") + (labels[s.provider] || s.provider), "ok");
      describe();
      syncModel();
      s = await api("/api/settings");
      useRuntime(s);
      sel.value = s.provider;
      describe();
      syncModel();
      Quota.load();
    }
    catch (e) { toast(e.message, "bad"); sel.value = s.provider; syncModel(); }
    finally { saving(false); }
  };
  qs("env-roles-save").onclick = async () => {
    remember();
    saving(true);
    const role_models = {}; for (const input of qs("env-role-rows").querySelectorAll("input")) role_models[input.dataset.role] = input.value.trim();
    try { s = { ...s, ...(await api("/api/settings", { role_models, expected_provider: s.provider })) }; delete modelDrafts.get(s.provider).roles; toast(copy("Role models saved", "Modelos por función guardados"), "ok"); syncModel(); Quota.load(); }
    catch (e) { toast(e.message, "bad"); }
    finally { saving(false); }
  };
  modelSave.onclick = async () => {
    remember();
    saving(true);
    try { s = { ...s, ...(await api("/api/settings", { model: modelInput.value, expected_provider: s.provider })) }; delete modelDrafts.get(s.provider).model; toast(s.model ? copy("Model saved: ", "Modelo guardado: ") + s.model : copy("Model cleared (the CLI picks its own)", "Modelo borrado. El proveedor elegirá uno."), "ok"); syncModel(); Quota.load(); }
    catch (e) { toast(e.message, "bad"); }
    finally { saving(false); }
  };
}

// ---------- project ----------
let lastFp = null, deferredRefresh = null, lastRefreshAt = 0;
const isProjectView = () => !qs("view-project").classList.contains("hidden");
// what the page shows depends on this payload; the job's elapsed time moves on its own, so it is left out
const fingerprint = (p) => JSON.stringify({ ...p, job: p.job ? { job: p.job.job, running: p.job.running, error: p.job.error,
  id: p.job.id, queued: p.job.queued, reason_code: p.job.reason_code, position: p.job.position,
  paired: p.job.paired, pair_reserved: p.job.pair_reserved,
  run_revision: p.job.run_revision, stop_requested: p.job.stop_requested } : null });

// The user opens a project: navigate to it and draw everything.
async function openProject(id, fromPanel = false) {
  const request = ++navigation;
  let p; try { p = await api("/api/project/" + encodeURIComponent(id)); }
  catch (e) { if (request === navigation) { toast(e.message, "bad"); await renderProjectList(); } return; }
  if (request !== navigation) return;
  const switching = fromPanel || selected !== id || !isProjectView();
  selected = id; show("project");
  if (switching) {
    showMoreTabs(false);
    if (activeTab !== "chat") document.querySelector('.tab[data-tab="chat"]').click();
    window.scrollTo(0, 0); qs("p-name").textContent = p.name; qs("p-name").focus({ preventScroll: true });
  }
  await renderProject(p);
  if (selected !== id || !isProjectView()) return;
  Activity.seen(id);
}
// A second window can change a project's working copy even while this tab
// is viewing another project. Remember the last generation of each draft.
const workspaceKeys = new Map();
const sameWorkspace = p => workspaceKeys.get(p.id) === p.update?.key;
function syncWorkspace(p) {
  if (sameWorkspace(p)) return;
  const id = p.id;
  gearDrafts.delete(id);
  if (workspaceKeys.has(id)) {
    // Only text and task selections from the saved version may carry forward
    // when an update starts. Never carry them out of a discarded draft.
    chatState.drafts.delete(id);
    if (chatState.pid === id) chatState.pid = null;
  }
  if (p.update?.key) workspaceKeys.set(id, p.update.key);
  else workspaceKeys.delete(id);
  observationDrafts.delete(id);
  const form = qs("evidence-form");
  if (form.dataset.pid === id) delete form.dataset.pid;
  uncertainTurns.delete(id);
  chatIssues.delete(id);
  delete chatState.seen[id];
  if (visibleChat?.pid === id) visibleChat = null;
  if (mentionCards.pid === id) Object.assign(mentionCards, {pid:null, at:0, list:[], folders:[]});
}
// Draw a project's payload without moving the user: the scroll, the open sections and the focus survive the rebuild.
async function renderProject(p) {
  const id = p.id, snap = Guard.snapshot(); Guard.hold(snap);
  // renderChat follows the latest message if the reader was already at the end.
  snap.inner = snap.inner.filter(([key]) => key !== "chat-messages");
  try {
    syncWorkspace(p);
    lastProject = p; lastFp = fingerprint(p);
    qs("release-error").textContent = "";
    qs("view-project").classList.toggle("idea-stage", isIdea(p));
    qs("p-id").textContent = [versionLabel(p), "Minecraft 1.21.1 · Fabric"].filter(Boolean).join(" · ");
    qs("p-name").textContent = p.name;
    const st = localize(qs("p-status"), ...projectStatus(p));
    st.className = "pill " + (p.status === "GAME_VERIFIED" ? "ok" : p.status === "BUILD_FAILED" ? "bad" : p.status.startsWith("BUILD_PASSED") ? "info" : "warn");
    const { runs, cost_usd } = p.guidance;
    const cost = cost_usd == null ? ["Cost unknown", "Coste desconocido"] : [fmtMoney(cost_usd) + " spent", fmtMoney(cost_usd) + " gastados"];
    localize(qs("p-cost"), runs ? `${runs} agent run${runs === 1 ? "" : "s"} · ${cost[0]}` : "No agent runs yet",
      runs ? `${runs} ${runs === 1 ? "ejecución" : "ejecuciones"} de agentes · ${cost[1]}` : "Todavía no se ha ejecutado ningún agente.");
    renderProgress(p);
    const pending = [renderProjectList()];
    for (const [name, fn] of [["stepper", renderStepper], ["now", renderNow], ["chat", renderChat], ["spec", renderSpec], ["map", renderMap], ["mobs", renderGallery], ["items", renderFeatures], ["made", renderMade], ["worldgen", renderWorldgen], ["runs", renderRuns], ["events", renderEvents], ["verification", renderVerify], ["tasks", renderTasks]]) {
      try { const r = fn(name === "stepper" ? p.guidance : p); if (r && r.catch) pending.push(r.catch(e => toast(`${name}: ${e.message}`, "bad"))); } catch (e) { toast(`${name} failed to render: ${e.message} (try a hard reload: Ctrl+F5)`, "bad"); }
    }
    await Promise.allSettled(pending);
  } finally { if (selected === id && isProjectView()) Guard.restore(snap); else document.body.style.minHeight = ""; }
}
// The poll's way of updating: never navigates, skips unchanged data, and waits while the user is typing or has a dialog open.
async function refreshProject(id, afterIdeaChange = false) {
  if (selected !== id || !isProjectView()) return;
  const previous = lastProject;
  let p; try { p = await api("/api/project/" + encodeURIComponent(id)); }
  catch (e) { if (afterIdeaChange) toast(e.message, "bad"); return; }
  if (selected !== id || !isProjectView() || (!afterIdeaChange && (previous !== lastProject || fingerprint(p) === lastFp))) return;
  // The shared chat editor is not replaced during a redraw.
  if (!afterIdeaChange && document.activeElement !== qs("chat-text") && Guard.busy()) { clearTimeout(deferredRefresh); deferredRefresh = setTimeout(() => refreshProject(id), 2500); return; }
  await renderProject(p);
}
// Where a banner link goes: the project, the tab, the sub-tab and the mob or card.
async function goTo(pid, target = {}) {
  if (selected !== pid || !isProjectView()) await openProject(pid);
  if (target.tab) { const t = document.querySelector(`.tab[data-tab="${target.tab}"]`); if (t) t.click(); }
  if (target.sub) { const t = document.querySelector(`.subtab[data-sub="${target.sub}"]`); if (t) t.click(); }
  const focus = target.focus || "";
  if (focus.startsWith("mob:")) {
    const n = document.querySelector(`[data-focus="${focus}"]`);
    if (n) { n.scrollIntoView({ block: "center", behavior: "smooth" }); n.classList.add("flash"); setTimeout(() => n.classList.remove("flash"), 1800); }
  } else if (focus && target.tab === "map" && mapState.data && mapState.data.cards.some(c => c.id === focus)) {
    openCard(lastProject, focus);
  }
}

function renderStepper(g) {
  const box = qs("stepper"); box.replaceChildren();
  const idx = g.stages.indexOf(g.stage);
  const stages = {idea: "idea", spec: "plan", source: "código", model: "modelo", build: "compilar", server: "servidor", client: "cliente", verified: "verificado"};
  g.stages.forEach((s, i) => { const d = el("div", null, "step " + (i < idx ? "done" : i === idx ? "current" : "")); d.append(el("div", (i < idx ? "✓ " : "") + (i + 1), "sn"), localText("div", s, stages[s] || s, "st")); box.append(d); });
}

if (qs("theme-text")) qs("theme-text").addEventListener("input", (e) => { if (e.isTrusted) e.target.dataset.dirty = "1"; });
// Release controls represent a server-reviewed revision. Never infer readiness from a task,
// an old JAR, a completed plan, or the evidence that the creator entered by hand.
const releaseReasons = {
  NO_SOURCE: ["Generate the mod and build it first.", "Primero genera el mod y compílalo."],
  NO_BUILD: ["Build this version first.", "Primero compila esta versión."],
  FAILED: ["The build failed. Review the error before rebuilding.", "La compilación falló. Revisa el error antes de repetirla."],
  BUSY: ["Wait for the current operation to finish.", "Espera a que termine la operación en curso."],
  STALE: ["The project changed. Rebuild this version.", "El proyecto cambió. Vuelve a compilar esta versión."],
  MISSING: ["The JAR is missing. Rebuild this version.", "Falta el JAR. Vuelve a compilar esta versión."],
  UNVERIFIED: ["No verified build for this version. Check Activity.", "No hay una compilación verificada para esta versión. Revisa Actividad."],
  UNSAFE: ["The safety check failed. Review the project and its paths.", "Falló la comprobación de seguridad. Revisa el proyecto y sus rutas."],
  NONE: ["", ""],
};
const releasePending = new Set();
const buildKind = "execute_gradle_build";
const assetsKind = "prepare_minecraft_assets";
const prepareLabel = ["Prepare game files", "Preparar archivos del juego"];
const clientHints = {
  GAME_FILES_MISSING: ["Prepare Minecraft’s game files before testing this mod.",
    "Prepara los archivos de Minecraft antes de probar este mod."],
  DOWNLOAD_ASSETS: ["Minecraft couldn’t get its game files. Prepare them once, then choose Test.",
    "Minecraft no pudo obtener los archivos del juego. Prepáralos una vez y luego elige Probar."],
  DOWNLOAD_RUNTIME: ["Fabric needs launch libraries. Choose Prepare game files, then Test.",
    "Faltan bibliotecas para iniciar Fabric. Elige Preparar archivos del juego y luego Probar."],
  RUNTIME_FAILED: ["Fabric’s launch libraries couldn’t be verified. Check your connection and choose Prepare game files again.",
    "No se pudieron verificar las bibliotecas de Fabric. Revisa la conexión y vuelve a elegir Preparar archivos del juego."],
  ASSETS_FAILED: ["Game files weren’t prepared. Check your connection and free disk space, then try again.",
    "No se prepararon los archivos. Revisa la conexión y el espacio en disco antes de reintentar."],
  ASSETS_TIMEOUT: ["Preparation timed out. Check your connection and try again with a new permission.",
    "Se agotó el tiempo de preparación. Revisa la conexión e inténtalo con un permiso nuevo."],
  CLIENT_FAILED: ["Minecraft failed to run. Choose Test to retry with a new permission.",
    "Minecraft no pudo ejecutarse. Elige Probar para reintentar con un permiso nuevo."],
  CLIENT_TIMEOUT: ["The game session timed out. Check that Minecraft closed before testing again.",
    "Se agotó el tiempo de la sesión. Comprueba que Minecraft se cerró antes de volver a probar."],
  CLIENT_EARLY_EXIT: ["Minecraft stopped before startup finished. Choose Test to try again.",
    "Minecraft se cerró antes de terminar de iniciarse. Elige Probar para reintentar."],
};
const gameJob = job => job === "run-client" || job === "prepare-assets";
function gameHint(reason, preparing) {
  return Object.hasOwn(clientHints, reason) ? clientHints[reason] : clientHints[preparing ? "ASSETS_FAILED" : "CLIENT_FAILED"];
}
const buildBlocks = {
  PENDING: ["Finish pending changes before building.", "Termina los cambios pendientes antes de compilar."],
  STALE: ["Some project files differ from the reviewed version.", "Algunos archivos difieren de la versión revisada."],
  NO_JAVA: ["Gradle needs JDK 25. Check Settings before building.", "Gradle necesita JDK 25. Revisa Opciones antes de compilar."],
  MISSING: ["Check the project version and build files.", "Revisa la versión y los archivos de compilación."],
};
const buildIssueLabels = {
  CHANGED: ["Changed file", "Archivo modificado"],
  MISSING: ["Missing file", "Falta el archivo"],
  INVALID_JSON: ["Invalid JSON", "JSON no válido"],
  UNEXPECTED: ["Unexpected file", "Archivo inesperado"],
  GRADLE: ["Unverified Gradle input", "Archivo de Gradle sin verificar"],
  UNSAFE_PATH: ["Unsafe path or link", "Ruta o enlace no seguro"],
  UNREADABLE: ["Cannot read file", "No se puede leer el archivo"],
  UNSAFE: ["Safety check failed", "Falló la comprobación de seguridad"],
  MORE: ["More issues may appear after rechecking.", "Pueden aparecer más problemas al volver a comprobar."],
};
function buildChangeDetails(p) {
  const build = p.release.build, issues = Array.isArray(build.issues) ? build.issues.filter(i => i?.kind) : [];
  const unsafe = build.reason === "UNSAFE" || issues.some(i => ["GRADLE", "UNSAFE_PATH", "UNSAFE"].includes(i.kind));
  const lines = [[p.name, versionLabel(p)].filter(Boolean).join(" · "), unsafe ? copy(
    "Building is blocked. Do not follow links or run unverified scripts. Ask someone you trust to check the project and its tools.",
    "La compilación está bloqueada. Evita abrir enlaces o ejecutar scripts sin verificar. Pide a alguien de confianza que revise el proyecto y las herramientas."
  ) : copy(
    "Building is paused. Keep a separate copy of your edits. Compare these files with a trusted backup and resolve the differences.",
    "La compilación está en pausa. Guarda una copia aparte de tus cambios. Compara estos archivos con una copia de seguridad de confianza y resuelve las diferencias."
  )];
  for (const {kind, path} of issues) {
    const label = Object.hasOwn(buildIssueLabels, kind) ? buildIssueLabels[kind] : buildIssueLabels.UNSAFE;
    const relative = typeof path === "string" && !/[:\\\x00-\x1f\u202a-\u202e\u2066-\u2069]/.test(path) &&
      path.split("/").every(part => part && part !== "." && part !== "..");
    lines.push(copy(...label) + (relative ? " · " + path : ""));
  }
  if (!issues.length) lines.push(copy("No file details available.", "No hay detalles de los archivos."));
  lines.push(copy("After resolving the issues, check again. This only reads the project and grants no permissions.",
    "Cuando resuelvas los problemas, vuelve a comprobar. Esta acción solo lee el proyecto y no concede permisos."));
  return lines.join("\n");
}
const chatPlans = new WeakMap();
const onProject = p => selected === p.id && isProjectView();
const releaseIdentity = p => ({ version: p.release.version, revision: p.release.revision });
function releaseReason(p, action) {
  const r = p.release, gate = r?.[action];
  if (p.dispatching || p.job?.running || r?.operation || r?.recovery) return "BUSY";
  if (!gate) return "UNVERIFIED";
  if (!gate.enabled || gate.reason !== "NONE") return gate.reason !== "NONE" && releaseReasons[gate.reason] ? gate.reason : "UNVERIFIED";
  if (!r.version || !r.revision || !r.artifact_sha256 || isIdea(p)) return "UNVERIFIED";
  return p.version && p.version !== r.version ? "STALE" : "NONE";
}
function currentApproval(p, kind) {
  const valid = (p.approvals || []).filter(a => a.kind === kind && a.id && a.current === true &&
    (!a.project_id || a.project_id === p.id) && !approvalExpired(a));
  return valid.find(a => a.state === "GRANTED") || valid.find(a => a.state === "PENDING" && canReview(a));
}
function primaryAction(p) {
  const release = p.release, build = release?.build, test = releaseReason(p, "test");
  if (p.job?.queued) return {label: queueLabel(p.job), art: "planning", hint: queueHint(p.job)};
  const label = [`Test ${p.name}`, `Probar ${p.name}`];
  const operation = !release?.recovery && (release?.operation || (p.job?.running && p.job.job));
  if (operation === "build") return {running: "build", label: ["Building…", "Compilando…"], art: "building",
    hint: ["Building this version locally.", "Compilando esta versión en tu equipo."]};
  const client = release?.client;
  if (operation === "downloadAssets" || operation === "prepare-assets") return {
    running: "game", art: "planning", label: ["Preparing Minecraft…", "Preparando Minecraft…"],
    hint: ["Getting game files for this project. You’ll choose when to open Minecraft.",
      "Obteniendo los archivos del proyecto. Tú decides cuándo abrir Minecraft."]};
  if (operation === "runClient" || operation === "run-client") {
    if (client?.phase === "running") return {running: "game", label: ["Game running", "Juego en curso"],
      hint: ["Close Minecraft to return to testing.", "Cierra Minecraft para volver a las pruebas."]};
    return {running: "game", art: "planning", label: ["Starting Minecraft…", "Iniciando Minecraft…"],
      hint: ["Waiting for the game to finish starting.", "Esperando a que se inicie el juego."]};
  }
  if (isIdea(p)) return {label, art: "planning", hint: releaseReasons.NO_SOURCE};
  if (test === "BUSY") return {label, art: release?.recovery ? "repair" : "planning", hint: releaseReasons.BUSY};
  if (test === "NONE") {
    const rehearsal = p.update?.rehearsal;
    if (rehearsal?.prepared && rehearsal.kind === "client") label.splice(0, 2, "Test world copy", "Probar copia del mundo");
    if (client?.phase === "assets_required") {
      const approval = currentApproval(p, assetsKind);
      return {action: "assets", label: prepareLabel, art: client.reason === "GAME_FILES_MISSING" ? "planning" : "repair", approval,
        hint: approval?.state === "GRANTED" ?
          ["One online preparation approved. Choose Prepare game files to start it.",
           "Se aprobó una preparación en línea. Elige Preparar archivos del juego para iniciarla."] :
          gameHint(client.reason, true)};
    }
    if (client?.phase === "failed") return {action: "test", label, art: "repair", hint: gameHint(client.reason, false)};
    return {action: "test", label, art: "ready"};
  }
  // Unsafe files can prevent reading the version itself. Reviewing issues never requires a build grant.
  if (["STALE", "UNSAFE"].includes(build?.reason)) {
    return {action: "changes", label: ["Review changes", "Revisar cambios"], art: "repair",
      hint: buildBlocks[build.reason] || releaseReasons[build.reason]};
  }
  // A blocked client on an otherwise valid JAR is not an invitation to rebuild.
  if (!build || release.package?.enabled || (p.version && p.version !== release.version)) return {label, art: "repair", hint: releaseReasons[test]};
  const plan = chatPlans.get(p);
  if (plan === undefined) return {label, art: "planning", hint: ["Checking pending changes…", "Comprobando los cambios pendientes…"]};
  if ((plan?.steps?.length && !plan.launched) || actionableDesigns(p).length) {
    return {label, art: "planning", hint: ["Review the proposed changes before building.", "Revisa los cambios propuestos antes de compilar."]};
  }
  const available = build.enabled && build.reason === "NONE" && !!build.revision;
  const approval = available && currentApproval(p, buildKind);
  const prepare = {label, art: "planning", hint: ["Build changes first. You’ll choose whether to open Minecraft afterward.",
    "Primero se compilarán los cambios. Después decides si quieres abrir Minecraft."]};
  if (approval?.state === "GRANTED") return {...prepare, action: "run", approval,
    hint: ["One build approved. You’ll choose whether to open Minecraft afterward.",
      "Una compilación aprobada. Después decides si quieres abrir Minecraft."]};
  if (approval) return {...prepare, action: "review", approval};
  const blocked = buildBlocks[build.reason] || releaseReasons[build.reason] || releaseReasons.UNVERIFIED;
  const error = build.error || (p.status === "BUILD_FAILED" && p.job?.job === "build" && p.job.error);
  if (error || test === "FAILED" || p.status === "BUILD_FAILED") return {action: "error", label: ["Review error", "Revisar error"], art: "repair",
    error, retry: available, hint: available ? releaseReasons.FAILED : blocked};
  const buildLabel = build.rebuild ? [`Rebuild ${p.name}`, `Recompilar ${p.name}`] : [`Build ${p.name}`, `Compilar ${p.name}`];
  if (!available) return {label: buildLabel, art: "repair", hint: build.reason === "NONE" ? releaseReasons.UNVERIFIED : blocked};
  return {...prepare, action: "build"};
}
function renderMascot(state = "") {
  const host = qs("release-mascot");
  if (host.dataset.state === state) return;
  host.dataset.state = state;
  host.replaceChildren();
  if (!state) return;
  const image = el("img");
  image.alt = "";
  if (state === "building") {
    const picture = el("picture"), animated = el("source");
    animated.media = "(prefers-reduced-motion: no-preference)";
    animated.type = "image/webp"; animated.srcset = "/building-192.webp";
    image.src = "/building-still.png";
    image.onerror = () => { image.onerror = null; animated.remove(); };
    picture.append(animated, image); host.append(picture);
  } else {
    image.src = `/mascot-${state}.png`; host.append(image);
  }
}
function rehearsalSummary(check) {
  const report = check.report, server = check.kind === "server";
  if (!report) return server ? copy(
    "BlockMinion will check that it can restore a copy of the server test world. It may have no saved players. The saved version stays untouched.",
    "BlockMinion comprobará si puede restaurar una copia del mundo de prueba del servidor. Puede no haber jugadores guardados. La versión guardada seguirá intacta.") : copy(
    "BlockMinion will check that it can restore a copy of the Singleplayer test world. The saved version stays untouched.",
    "BlockMinion comprobará si puede restaurar una copia del mundo de prueba de Un jugador. La versión guardada seguirá intacta.");
  const lines = [
    report.restored ? copy(`Restored and checked ${report.files} files in an isolated copy.`,
      `Se restauraron y comprobaron ${report.files} archivos en una copia aislada.`) :
      copy("Restore not verified.", "Restauración sin verificar."),
    report.player_files_verified && report.players ? copy(`Saved players checked: ${report.players}.`, `Jugadores comprobados: ${report.players}.`) :
      copy("Player data could not be verified.", "No se pudieron verificar los datos de jugadores.")
  ];
  if (report.replays) {
    lines.push(copy(`Test runs with a copy: ${report.replays}.`, `Pruebas con una copia: ${report.replays}.`));
    if (report.save_observed === false) lines.push(server ? copy(
      "The server check produced no new save.", "La prueba del servidor no produjo una partida nueva.") : copy(
      "No new save detected. Prepare another copy, open it in Singleplayer, then save and quit.",
      "No se detectó un nuevo guardado. Prepara otra copia, ábrela en Un jugador, guarda y sal."));
    if (report.identity_changed) lines.push(copy(
      "The players in this copy changed. Test again with the original players before updating.",
      "Cambiaron los jugadores de esta copia. Repite la prueba con los jugadores originales antes de actualizar."));
    else if (report.progress_unchanged === false) lines.push(copy(
      "Player progress changed. Compare the inventory, XP and abilities before updating.",
      "El progreso cambió. Compara el inventario, la XP y las habilidades antes de actualizar."));
    else if (report.save_observed && report.progress_unchanged === true) {
      lines.push(copy("The saved player data we compared matched.", "Los datos de jugadores que se compararon coinciden."));
      if (report.recipe_unlocks > 0) lines.push(copy(
        `New recipes unlocked: ${report.recipe_unlocks}.`, `Recetas nuevas desbloqueadas: ${report.recipe_unlocks}.`));
    }
    else lines.push(copy("Player progress comparison unavailable.", "Comparación de progreso no disponible."));
  }
  if (check.prepared) lines.push(server ? copy(
    "The next approved server check will use the copy. Open Activity to review it.",
    "La próxima prueba de servidor aprobada usará la copia. Abre Actividad para revisarla.") : copy(
    "Choose Test and open the copied world in Singleplayer. Save and quit, then check the results here.",
    "Elige Probar y abre la copia en Un jugador. Guarda y sal para revisar el resultado aquí."));
  return lines.join("\n");
}

async function reviewWorld(p) {
  const check = p.update.rehearsal;
  const unavailable = {
    NEEDS_BUILD:["Build the update before checking a saved world.", "Compila la actualización antes de comprobar un mundo."],
    NO_SAVE:["No closed test world was found for the saved version. Normal Minecraft saves stay private.",
      "La versión guardada no tiene un mundo de prueba cerrado. Tus partidas normales se mantienen privadas."],
    UNSAFE:["The saved files could not be verified. Check the saved version before retrying.",
      "No se pudieron verificar los archivos. Revisa la versión guardada antes de reintentar."]
  };
  const title = copy("Check saved world", "Comprobar mundo guardado");
  if (!check.available && !check.prepared) return noticeBox(copy(...(unavailable[check.reason] || unavailable.UNSAFE)), {title});
  const action = check.prepared ? "cancel" : check.report ? "prepare" : "check";
  const label = action === "cancel" ? copy("Cancel next copy test", "Cancelar prueba con copia") :
    action === "check" ? copy("Check restoration", "Comprobar restauración") :
    check.kind === "server" ? copy("Prepare server copy", "Preparar copia del servidor") :
      copy("Prepare test copy", "Preparar copia de prueba");
  const message = [`v${check.source_version} → v${check.target_version}`, rehearsalSummary(check),
    copy("This checks a local test copy only. Keep a separate server backup. Update compatibility is still unverified.",
      "Solo se comprueba una copia local de prueba. Guarda un respaldo del servidor aparte. La compatibilidad sigue sin verificar.")];
  if (action === "prepare") {
    if (!check.can_prepare) {
      message.push(copy(
        "This world contains unsupported files, such as a data pack. You can use Test without the copy, or start a new update from a version with a supported test world.",
        "Este mundo contiene archivos no admitidos, como un paquete de datos. Puedes usar Probar sin la copia o iniciar otra actualización desde una versión con un mundo de prueba compatible."));
      return noticeBox(message.join("\n"), {title});
    }
    message.push(copy("Preparing the copy won’t start Minecraft. You’ll approve that separately.",
      "Preparar la copia no inicia Minecraft. Se te pedirá permiso aparte."));
  }
  if (!await confirmBox(message.join("\n"), {title, ok:label, cancel:copy("Close", "Cerrar"), review:true})) return;
  if (!onProject(p) || !sameWorkspace(p) || lastProject?.update?.rehearsal?.revision !== check.revision)
    throw new Error(copy("Review the current update again.", "Vuelve a revisar la actualización actual."));
  localize(qs("check-world"), "Checking…", "Comprobando…");
  await api(`/api/project/${p.id}/rehearse-update`, {revision:check.revision, action, confirmed:true});
  if (!onProject(p) || !sameWorkspace(p)) return;
  await refreshProject(p.id, true);
  const updated = lastProject?.update?.rehearsal;
  if (!onProject(p) || !sameWorkspace(p) || !updated) return;
  if (action === "check" && updated.report) await reviewWorld(lastProject);
  if (action === "prepare" && updated.prepared) await noticeBox(rehearsalSummary(updated), {
    title:copy("Copy ready for the next test", "Copia lista para la próxima prueba")});
}

qs("check-world").onclick = async () => {
  const p = lastProject;
  if (!p?.update?.rehearsal || !onProject(p) || !sameWorkspace(p) || qs("check-world").disabled || releasePending.has(p.id)) return;
  releasePending.add(p.id); renderRelease(p);
  try { await reviewWorld(p); }
  catch (error) {
    toast(error.message, "bad");
    if (onProject(p)) await refreshProject(p.id, true);
  } finally {
    releasePending.delete(p.id);
    if (onProject(p) && lastProject?.id === p.id) renderRelease(lastProject);
  }
};

function renderUpdate(p, pack, pending) {
  const action = qs("update-draft"), status = qs("update-status"), draft = p.update;
  const active = !!draft?.key, canStart = !!draft?.next_version && pack === "NONE";
  const world = qs("check-world"), check = draft?.rehearsal;
  world.classList.toggle("hidden", !active || !check);
  world.disabled = !check || pending || pack === "BUSY";
  localize(world, ...(check?.prepared ? ["Test copy ready", "Copia lista"] :
    check?.report ? ["World check results", "Resultado del mundo"] : ["Check saved world", "Comprobar mundo"]));
  status.classList.toggle("hidden", !active);
  action.classList.toggle("hidden", !active && !canStart);
  action.disabled = pending || pack === "BUSY" || (!active && !canStart);
  if (active) {
    localize(status, `Update draft · v${draft.base_version} saved`, `Borrador · v${draft.base_version} guardada`);
    localize(action, "Discard draft", "Descartar borrador");
  } else localize(action, "New update", "Nueva actualización");
}
qs("update-draft").onclick = async () => {
  const p = lastProject, draft = p?.update;
  if (!p || !onProject(p) || qs("update-draft").disabled || releasePending.has(p.id)) return;
  const discard = !!draft?.key;
  const title = discard ? copy("Discard this draft?", "¿Descartar este borrador?") :
    copy(`Start v${draft.next_version}?`, `¿Empezar la v${draft.next_version}?`);
  const description = discard ? copy(
    `Return to ${p.name} v${draft.base_version}. This permanently removes the draft’s edits, chat changes and test worlds.`,
    `Vuelve a ${p.name} v${draft.base_version}. Se eliminarán los cambios, los mensajes nuevos y los mundos de prueba de este borrador.`
  ) : copy(
    `Edit a separate copy of ${p.name}. Your build and test worlds for v${p.version} will stay intact. You can reopen the draft or discard it later.`,
    `Edita una copia de ${p.name}. La compilación y los mundos de prueba de la v${p.version} se conservarán. Podrás reabrir el borrador o descartarlo más adelante.`
  );
  releasePending.add(p.id); renderRelease(p);
  try {
    const ok = discard ? copy("Discard draft", "Descartar borrador") : copy("Start draft", "Crear borrador");
    if (!await confirmBox(description, {title, ok, cancel: copy("Cancel", "Cancelar"), danger: discard, review: discard})) return;
    if (!onProject(p) || p !== lastProject) throw new Error(copy("Review the current version again.", "Revisa la versión actual otra vez."));
    const identity = discard ? {key: draft.key, revision: draft.revision} : releaseIdentity(p);
    const result = await api(`/api/project/${p.id}/${discard ? "discard-update" : "start-update"}`, {...identity, confirmed:true});
    if (result.cleanup_pending) toast(copy("Saved version restored. Some draft files could not be removed.",
      "Versión restaurada. No se pudieron eliminar algunos archivos del borrador."), "bad");
    else if (result.needs_rebuild) toast(copy("Saved version restored. Your build tools changed. Rebuild before testing.",
      "Versión restaurada. Las herramientas cambiaron. Vuelve a compilar antes de probar."));
    if (onProject(p)) await openProject(p.id, true);
  } catch (error) {
    toast(error.message, "bad");
    if (onProject(p)) await refreshProject(p.id, true);
  } finally {
    releasePending.delete(p.id);
    if (onProject(p) && lastProject?.id === p.id) renderRelease(lastProject);
  }
};
function renderRelease(p) {
  const test = releaseReason(p, "test"), pack = releaseReason(p, "package"), pending = releasePending.has(p.id);
  renderUpdate(p, pack, pending);
  const primary = primaryAction(p), button = qs("test-mod");
  const buildOnly = qs("build-mod"), prepare = ["build", "review", "run"].includes(primary.action);
  buildOnly.classList.toggle("hidden", !prepare);
  buildOnly.disabled = pending || !prepare;
  if (prepare) {
    localize(buildOnly, ...(p.release.build.rebuild ? ["Rebuild", "Recompilar"] : ["Build", "Compilar"]));
    localize(buildOnly, "Build only, without opening Minecraft", "Solo compilar, sin abrir Minecraft", "title");
  }
  button.classList.toggle("game-transition", primary.action === "assets" || primary.running === "game");
  localize(button.querySelector("span"), ...primary.label);
  localize(button, ...primary.label, "title");
  button.disabled = pending || !primary.action;
  button.querySelector("svg").classList.toggle("hidden", primary.action !== "test" && !prepare);
  renderMascot(primary.art);
  for (const control of document.querySelectorAll("[data-test-client]")) {
    control.disabled = pending || primary.action !== "test";
    localize(control, ...(primary.hint || releaseReasons[test]), "title");
  }
  qs("package-mod").disabled = qs("package-bundle").disabled = pending || pack !== "NONE";
  localize(qs("package-mod"), ...releaseReasons[pack], "title");
  localize(qs("release-reason"), ...(primary.hint || releaseReasons[pack]));
  return primary;
}
function renderProgress(p, plan = chatPlans.get(p)) {
  chatPlans.set(p, plan);
  const primary = renderRelease(p);
  const review = plan?.steps?.length && !plan.launched;
  const designs = actionableDesigns(p);
  const current = primary.running === "game" ? 3 : primary.running === "build" ? 2 :
    isIdea(p) ? (p.spec_state === "APPROVED" ? 1 : 0) :
    review || p.guidance.stage === "model" || designs.length ? 1 : releaseReason(p, "test") === "NONE" ? 3 : 2;
  [...qs("project-progress").children].forEach((item, i) => {
    item.classList.toggle("reached", i < current);
    if (i === current) item.setAttribute("aria-current", "step"); else item.removeAttribute("aria-current");
  });
  const box = qs("project-next"), recovery = qs("project-recovery");
  box.replaceChildren(); box.classList.toggle("hidden", isIdea(p));
  recovery.replaceChildren(); recovery.classList.add("hidden");
  recovery.setAttribute("role", "alert");
  if (p.release?.recovery) {
    recovery.classList.remove("hidden");
    recovery.append(localText("p", "A previous execution stopped reporting. Check that its process has ended.", "Una ejecución anterior dejó de responder. Comprueba que el proceso haya terminado."),
      localButton("Review recovery", "Revisar recuperación", async () => {
        if (!await confirmBox(copy(
          "Confirm that the previous process has stopped. Only then can the lock be cleared. Nothing will restart.",
          "Confirma que el proceso anterior ha terminado para quitar el bloqueo. No se reiniciará nada."
        ), { title: p.name, ok: copy("Process stopped", "El proceso terminó"), cancel: copy("Cancel", "Cancelar") }) || !onProject(p)) return;
        await api(`/api/project/${p.id}/reconcile-execution`, { confirmed_stopped: true });
        await refreshProject(p.id, true);
      }));
  }
  if (isIdea(p)) return;
  const visit = tab => goTo(p.id, {tab});
  if (p.release?.recovery || primary.running || primary.action === "error" || (primary.action === "changes" && !designs.length)) {
    box.classList.add("hidden"); return;
  } else if (p.job?.queued) {
    box.append(localText("p", "This task will start automatically. You can cancel it in Activity.", "Esta tarea se iniciará automáticamente. Puedes cancelarla en Actividad."));
  } else if (p.dispatching || p.guidance.busy) {
    box.append(localText("p", "Work is in progress. Your chat is saved.", "Hay una tarea en curso. Tu chat está guardado."));
  } else if (review) {
    // The plan itself carries its action and blocking reason in the chat.
    box.classList.add("hidden");
    return;
  } else if (designs.length && !p.release?.recovery) {
    const [task] = designs, target = task.title || task.id;
    box.append(designRetry(task) ? localText("p", `3D design stopped · ${target}`, `Diseño 3D detenido · ${target}`, "bad") :
      localText("p", `Pending 3D design · ${target}`, `Diseño 3D pendiente · ${target}`), designButton(p, task));
  } else if (primary.action === "assets" || (primary.action === "test" && primary.hint)) {
    box.classList.add("hidden"); return;
  } else if (p.job?.error && p.job.job !== "build" && !gameJob(p.job.job)) {
    box.append(localText("p", "Review the failed step and its log.", "Revisa el paso fallido y su registro.", "bad"),
      localButton("View error", "Ver error", () => visit(p.status === "BUILD_FAILED" ? "verify" : "activity")));
    return;
  } else if (current === 3) {
    box.append(localText("p", "You can request an isolated test or describe a change in chat.", "Puedes solicitar una prueba aislada o describir un cambio en el chat."));
    return;
  } else if (primary.action) {
    box.classList.add("hidden"); return;
  } else {
    box.append(current === 1 ? localText("p", "Review the models still needed for this version.", "Revisa los modelos pendientes para esta versión.") :
      localText("p", "See project tasks and details.", "Consulta las tareas y los detalles del proyecto."));
  }
  box.append(localButton("Open Activity", "Abrir Actividad", () => visit("activity")));
}
const clientKind = "run_minecraft_client";
const requiresEula = ap => ["run_gametests", "run_dedicated_server_smoke"].includes(ap.kind);
const approvalExpired = ap => !!(ap.expires_at && ap.expires_at <= Date.now() / 1000);
const canReview = ap => ap?.id && ap.kind && ap.description?.trim() && ap.current !== false && !approvalExpired(ap) && (!ap.state || ap.state === "PENDING");
async function reviewApproval(p, ap, {buildNow = false, assets = false, current = () => onProject(p)} = {}) {
  if (!onProject(p) || !canReview(ap)) throw new Error(copy("Reload this approval before continuing.", "Actualiza este permiso antes de continuar."));
  if (assets !== (ap.kind === assetsKind)) throw new Error(copy("Wrong permission. Refresh the project.", "Permiso incorrecto. Actualiza el proyecto."));
  const client = ap.kind === clientKind;
  let warning;
  if (assets) {
    warning = copy(
      "Allow one online attempt? Gradle runs project and plugin code without a sandbox. It may download Minecraft assets, executable Fabric launch libraries and dependencies from repositories to this project’s local cache. This uses disk space. No build will run. The game will stay closed until you approve Test separately.",
      "¿Permitir un intento en línea? Gradle ejecuta código del proyecto y sus plugins sin sandbox. Puede descargar recursos de Minecraft, bibliotecas ejecutables de Fabric y dependencias de repositorios a la caché local del proyecto. Esto ocupa espacio en disco. No se compilará el mod. El juego seguirá cerrado hasta que autorices Probar por separado."
    );
  } else if (client) {
    warning = copy(
      "Open Minecraft once with this build and a separate save? Gradle uses cached dependencies in offline mode and runs the mod without a sandbox. Check how it plays and looks, then close the game.",
      "¿Abrir Minecraft una vez con esta compilación y una partida separada? Gradle usa las dependencias en caché en modo sin conexión y ejecuta el mod sin sandbox. Comprueba cómo funciona y se ve, y cierra el juego."
    );
  } else if (requiresEula(ap)) {
    const action = ap.kind === "run_gametests"
      ? copy("Run GameTests once on a local server?", "¿Ejecutar GameTests una vez en un servidor local?")
      : copy("Test the local server startup once?", "¿Probar una vez el inicio del servidor local?");
    warning = action + copy(
      " Gradle runs this build without a sandbox in a temporary world. You’ll review the Minecraft EULA separately.",
      " Gradle ejecuta esta compilación sin sandbox en un mundo temporal. Revisarás el EULA de Minecraft por separado."
    );
  } else {
    warning = copy(
      "Allow one build attempt? Review the project and tools below. Gradle runs code without a sandbox, may download dependencies and replaces earlier build outputs.",
      "¿Permitir un intento de compilación? Revisa el proyecto y las herramientas. Gradle ejecuta código sin sandbox, puede descargar dependencias y reemplaza los archivos compilados."
    );
  }
  const cancel = copy("Decline", "Rechazar");
  const review = (buildNow || assets) && p.release.build?.review;
  const summary = [`${p.name} · ${versionLabel(p)}`, warning];
  const check = p.update?.rehearsal;
  if (check?.prepared && ((client && check.kind === "client") ||
      (ap.kind === "run_dedicated_server_smoke" && check.kind === "server"))) {
    summary.push(client ? copy("Open the copied world in Singleplayer. Save and quit to compare progress.",
      "Abre la copia en Un jugador. Guarda y sal para comparar el progreso.") :
      copy("This server check uses a copy of your saved test world.", "Esta prueba de servidor usa una copia del mundo de prueba."));
  }
  if (review) {
    summary.push(`${copy("Project", "Proyecto")} · ${review.root}`,
      `Minecraft ${review.minecraft} · Fabric Loader ${review.loader}`,
      `Gradle ${review.gradle} · ${copy("Requires", "Requiere")} JDK ${review.jdk} · Loom ${review.loom}`,
      `Java · ${review.java}`, `${copy("Revision", "Revisión")} · ${(assets ? p.release.revision : p.release.build.revision).slice(0, 12)}`);
  } else summary.push(copy("Technical details", "Detalles técnicos"), ap.description);
  let grant = await confirmBox(summary.join("\n"), {
    title: assets ? copy(...prepareLabel) : buildNow ? copy("Review build", "Revisar compilación") : copy("Review permission", "Revisar permiso"),
    ok: assets ? copy("Allow once and prepare", "Permitir una vez y preparar") : buildNow ? copy("Approve and build", "Aprobar y compilar") :
      client ? copy("Open the game", "Abrir el juego") : copy("Allow once", "Permitir una vez"),
    details: review && {title: copy("Paths, dependencies and checksums", "Rutas, dependencias y sumas de verificación"), text: ap.description},
    cancel, review: buildNow || assets || client,
  });
  if (!current()) return false;
  if (grant && requiresEula(ap)) grant = await confirmBox(copy(
    "This isolated server writes eula=true. Review https://www.minecraft.net/eula and accept the Minecraft EULA for this run.",
    "Este servidor aislado escribe eula=true. Revisa https://www.minecraft.net/eula y acepta el EULA de Minecraft para esta ejecución."
  ), { title: "Minecraft EULA", ok: copy("I accept the EULA", "Acepto el EULA"), cancel });
  if (!current()) return false;
  if (grant && approvalExpired(ap)) throw new Error(copy("Permission expired. Review it again.", "El permiso caducó. Vuelve a revisarlo."));
  const decision = await api(`/api/project/${p.id}/decide`, {approval_id: ap.id, grant, ...(grant && requiresEula(ap) && {eula: true}),
    ...(grant && assets && {network: true})});
  if ((assets || client) && grant && (decision.id !== ap.id || decision.status !== "GRANT")) {
    throw new Error(copy("Permission was not confirmed. Review it again.", "No se confirmó el permiso. Vuelve a revisarlo."));
  }
  if (buildNow && grant && (decision.id !== ap.id || decision.status !== "GRANT")) {
    throw new Error(copy("Build permission was not confirmed. Review it again.", "No se confirmó el permiso. Vuelve a revisarlo."));
  }
  return grant;
}
function approvalButtons(p, ap) {
  const group = el("div", null, "actions");
  if (!canReview(ap)) return localButton("Refresh", "Actualizar", () => refreshProject(p.id, true));
  group.append(localButton("Review", "Revisar", async () => {
    if (ap.kind === assetsKind) return runRelease(p, "assets", ap);
    if (ap.kind === clientKind) return runRelease(p, "test", ap);
    try { await reviewApproval(p, ap); } finally { await refreshProject(p.id, true); }
  }, "mini primary"), localButton("Deny", "Rechazar", async () => {
    if (!onProject(p)) return;
    await api(`/api/project/${p.id}/decide`, {approval_id: ap.id, grant: false});
    await refreshProject(p.id, true);
  }, "mini"));
  return group;
}
async function downloadPackage(p, bundle, current) {
  const payload = releaseIdentity(p);
  if (bundle) {
    const verified = p.compatibility?.compatible === true && p.compatibility?.target_version === p.release.version;
    const status = verified
      ? copy(`Update from ${p.compatibility.source_version} verified on the rehearsed copy only.`,
        `Actualización desde ${p.compatibility.source_version} verificada solo en la copia probada.`)
      : copy("Compatibility with existing worlds is unverified. Try updates on a backup first.",
        "La compatibilidad con mundos anteriores sigue sin verificar. Prueba los cambios en una copia.");
    const ok = await confirmBox(copy(
      "Download the mod JAR, client and server instructions, required versions and a test report together. Libraries are separate.",
      "Descarga el JAR con instrucciones para cliente y servidor, versiones necesarias e informe de pruebas. Las bibliotecas se obtienen aparte.") + "\n" + status,
      {title:copy("Installation kit", "Kit de instalación") + " · " + p.name + " " + p.release.version,
        ok:copy("Download ZIP", "Descargar ZIP"), cancel:copy("Cancel", "Cancelar"),
        details:{title:copy("JAR fingerprint", "Identificador del JAR"), text:"SHA-256 · " + p.release.artifact_sha256}});
    if (!ok || !current()) return;
    payload.language = document.documentElement.lang;
  }
  const response = await api(`/api/project/${p.id}/${bundle ? "package-bundle" : "package"}`, payload, true);
  const disposition = response.headers.get("Content-Disposition") || "";
  const filename = /^attachment;\s*filename="?([A-Za-z0-9_.+-]+\.(?:jar|zip))"?$/i.exec(disposition)?.[1];
  const file = await response.blob();
  if (!filename?.endsWith(bundle ? ".zip" : ".jar") || !file.size)
    throw new Error(copy("The package could not be downloaded.", "No se pudo descargar el paquete."));
  if (!current()) return;
  const link = el("a"); link.href = URL.createObjectURL(file); link.download = filename;
  try { document.body.append(link); link.click(); }
  finally { link.remove(); setTimeout(() => URL.revokeObjectURL(link.href), 1000); }
}
async function runRelease(p, action, pendingApproval, stillCurrent = () => true) {
  if (!p || !onProject(p) || releasePending.has(p.id)) return;
  const assets = action === "assets";
  const packaging = action === "package" || action === "bundle";
  const eligible = project => packaging ? releaseReason(project, "package") === "NONE" : primaryAction(project).action === action;
  if (!eligible(p)) return;
  const start = navigation;
  const current = () => onProject(p) && navigation === start && sameWorkspace(p) && stillCurrent() && p.release.version === lastProject.release?.version &&
    p.release.revision === lastProject.release?.revision && p.release.artifact_sha256 === lastProject.release?.artifact_sha256 &&
    (!assets || p.release.client?.attempt === lastProject.release?.client?.attempt) && eligible(lastProject);
  if (!current()) return;
  const button = qs(packaging ? action === "bundle" ? "package-bundle" : "package-mod" : "test-mod");
  const restore = document.activeElement === button;
  releasePending.add(p.id); renderRelease(p);
  try {
    if (packaging) return await downloadPackage(p, action === "bundle", current);
    const endpoint = `/api/project/${p.id}`;
    const ap = pendingApproval || await api(endpoint + (assets ? "/request-assets" : "/request-client"), releaseIdentity(p));
    if (!current()) return;
    if (!ap.id || ap.kind !== (assets ? assetsKind : clientKind) || (ap.project_id && ap.project_id !== p.id) || approvalExpired(ap)) {
      throw new Error(copy("Invalid request. Review the project again.", "Solicitud no válida. Revisa el proyecto de nuevo."));
    }
    // A previously granted online operation can only resume from its own explicit header action.
    const granted = assets && ap.state === "GRANTED" && pendingApproval && currentApproval(lastProject, assetsKind)?.id === ap.id;
    if (!granted && !await reviewApproval(p, ap, {current, assets})) return;
    if (!current()) return;
    const started = await api(endpoint + (assets ? "/prepare-assets" : "/run-client"), {approval_id: ap.id});
    Activity.watch(p.id, started);
  } catch (e) { if (onProject(p)) toast(e.message, "bad"); }
  finally {
    try { if (onProject(p) && navigation === start) await refreshProject(p.id, true); }
    finally { releasePending.delete(p.id); }
    if (onProject(p)) {
      renderRelease(lastProject);
      if (restore && navigation === start && document.activeElement === document.body && !button.disabled) button.focus({preventScroll:true});
    }
  }
}
// Follow only the job started by this click. Reloading the page or discovering a
// completed build in Activity must never start a game permission request.
async function waitForTestBuild(p, started, active) {
  if (!(started?.started === true || (started?.queued === true && started.id)) ||
      started.project !== p.id || started.job !== "build" || !active()) return;
  const matches = job => job?.job === "build" && sameJob(started, job);
  await refreshProject(p.id, true);
  if (!active()) return;
  let job = lastProject.job;
  while (matches(job) && (job.queued || job.running) && active()) {
    await new Promise(resolve => setTimeout(resolve, 1500));
    if (!active()) return;
    job = await api(`/api/project/${p.id}/job`);
  }
  if (matches(job) && job.running === false && !job.error && job.result?.status === "BUILD_PASS" &&
      job.result.exit_code === 0 && job.result.evidence?.artifact_sha256) return job;
}
// Only this explicit header action can combine granting a build with starting it.
// Activity's “Allow once” and discovering an existing grant never start work.
async function runPrimary(p, buildOnly = false) {
  if (!p || !onProject(p) || releasePending.has(p.id)) return;
  const primary = primaryAction(p);
  if (!primary.action || (buildOnly && !["build", "review", "run"].includes(primary.action))) return;
  if (primary.action === "test" || primary.action === "assets") return runRelease(p, primary.action, primary.approval);
  const start = navigation, revision = p.release.build.revision;
  const active = () => onProject(p) && navigation === start && sameWorkspace(p) && p.release.version === lastProject.release?.version;
  const current = () => active() && revision === lastProject.release?.build?.revision
    && ["build", "run", "error", "review"].includes(primaryAction(lastProject).action);
  const button = qs(buildOnly ? "build-mod" : "test-mod"), restore = document.activeElement === button;
  releasePending.add(p.id);
  renderRelease(p);
  let completed, failure = "", recheck = primary.action !== "changes";
  try {
    if (primary.action === "changes") {
      recheck = await confirmBox(buildChangeDetails(p), {title: copy(...primary.label), review: true,
        ok: copy("Check again", "Volver a comprobar"), cancel: copy("Close", "Cerrar")});
      return;
    }
    if (primary.action === "error") {
      const detail = [p.name + " · " + versionLabel(p), primary.error, copy(...primary.hint)].filter(Boolean).join("\n");
      const title = copy("Build failed", "Error de compilación");
      if (!primary.retry) { await noticeBox(detail, {title}); return; }
      if (!await confirmBox(detail, {title, ok: copy("Review new permission", "Revisar permiso nuevo"),
        cancel: copy("Cancel", "Cancelar"), review: true}) || !current()) return;
    }
    const ap = primary.approval || await api(`/api/project/${p.id}/request-build`, {revision});
    if (!current()) return;
    if (ap.kind !== buildKind || !ap.id || (ap.project_id && ap.project_id !== p.id)) {
      throw new Error(copy("Invalid build request.", "Solicitud de compilación no válida."));
    }
    if (primary.action !== "run" && !await reviewApproval(p, ap, {buildNow: true, current})) return;
    if (!current()) return;
    const started = await api(`/api/project/${p.id}/build-bg`, {approval_id: ap.id});
    if (!buildOnly && primary.action !== "error") completed = await waitForTestBuild(p, started, active);
  } catch (e) {
    failure = e.message;
  } finally {
    try { if (recheck && onProject(p) && navigation === start) await refreshProject(p.id, true); }
    finally { releasePending.delete(p.id); }
    if (onProject(p)) {
      const next = renderRelease(lastProject);
      if (navigation === start) {
        if (primary.action === "changes" && recheck && p !== lastProject && next.action === "changes") {
          localize(qs("release-reason"), "Still blocked. Review the remaining issues.", "La compilación sigue bloqueada. Revisa los problemas pendientes.");
        }
        qs("release-error").textContent = failure;
        if (restore && document.activeElement === document.body && !button.disabled) button.focus({preventScroll:true});
      }
    }
  }
  // The build approval covers compilation alone. Match the new artifact and
  // obtain separate consent for game files or the freshly verified client.
  const next = completed && active() && primaryAction(lastProject);
  const ready = () => active() && lastProject.job?.job === "build" && sameJob(completed, lastProject.job) && !lastProject.job.queued &&
    lastProject.job.running === false && !lastProject.job.error && lastProject.job.result?.status === "BUILD_PASS" &&
    lastProject.release.artifact_sha256 === completed.result.evidence.artifact_sha256 &&
    releaseReason(lastProject, "package") === "NONE" && primaryAction(lastProject).action === next.action;
  if (next && ["test", "assets"].includes(next.action) && !next.approval && ready() && qs("dlg").classList.contains("hidden"))
    return runRelease(lastProject, next.action, null, ready);
}
qs("test-mod").onclick = () => runPrimary(lastProject);
qs("build-mod").onclick = () => runPrimary(lastProject, true);
qs("package-mod").onclick = () => runRelease(lastProject, "package");
qs("package-bundle").onclick = () => runRelease(lastProject, "bundle");
function clientButton(p, en, es) {
  const b = localButton(en, es, () => runRelease(p, "test"), "primary");
  b.dataset.testClient = "";
  const primary = primaryAction(p);
  b.disabled = primary.action !== "test" || releasePending.has(p.id);
  localize(b, ...(primary.hint || releaseReasons[releaseReason(p, "test")]), "title");
  b.setAttribute("aria-describedby", "release-reason");
  return b;
}
function renderNow(p) {
  const g = p.guidance;
  const primary = primaryAction(p);
  const client = p.release?.client;
  const preparing = p.job?.job === "prepare-assets";
  const game = gameJob(p.job?.job);
  const headlines = { idea: "Idea guardada, pendiente de plan", spec: "El plan está listo para tu revisión", source: "Plan aprobado, pendiente de generación" };
  const serverCopy = !g.busy && p.update?.rehearsal?.prepared && p.update.rehearsal.kind === "server";
  if (serverCopy) localize(qs("now-headline"), "Test the prepared server world copy", "Prueba la copia preparada del mundo del servidor");
  else localize(qs("now-headline"), g.headline, (!g.busy && headlines[g.stage]) || g.headline);
  localize(qs("now-detail"), g.detail || "", g.detail === "No agent has run yet." ? "Todavía no se ha ejecutado ningún agente." : g.detail || "");
  const busy = qs("now-busy"); busy.classList.toggle("hidden", !p.dispatching);
  busy.querySelector(".spinner").classList.toggle("hidden", !!p.job?.queued);
  busy.querySelector("button")?.remove();
  if (p.job?.queued) {
    localize(qs("now-headline"), ...queueLabel(p.job));
    localize(qs("now-detail"), "This task will start automatically. Canceling keeps saved changes.", "La tarea se iniciará automáticamente. Cancelarla conserva los cambios guardados.");
    localize(qs("now-busy-text"), ...queueDescription(p.job));
    busy.append(localButton("Cancel queued task", "Cancelar tarea en cola", async () => {
      if (!onProject(p) || !sameWorkspace(p) || !p.job.id) return;
      try {
        await api(`/api/project/${p.id}/cancel-job`, {id:p.job.id});
        toast(copy("Removed from queue.", "Tarea retirada de la cola."), "ok");
      } finally {
        if (onProject(p)) await refreshProject(p.id, true);
        await Activity.poll();
      }
    }, "mini secondary"));
  } else if (p.dispatching && p.job?.paired) {
    localize(qs("now-headline"), "Two agents are working on this mod", "Dos agentes están trabajando en este mod");
    localize(qs("now-detail"), "See both tasks in Agent runs.", "Consulta ambas tareas en el historial de agentes.");
    localize(qs("now-busy-text"), "Coder + Designer", "Programador + Diseñador");
  } else if (p.dispatching && game) {
    localize(qs("now-busy-text"), ...primary.label);
    localize(qs("now-headline"), ...primary.label);
    localize(qs("now-detail"), ...(primary.hint || releaseReasons.BUSY));
  } else if (p.dispatching && p.job) localize(qs("now-busy-text"), `${p.job.job} running · ${fmtDur(p.job.elapsed_s)}`, `${p.job.job} en curso · ${fmtDur(p.job.elapsed_s)}`);
  else if (!serverCopy && (client?.phase === "assets_required" || client?.phase === "failed")) {
    localize(qs("now-headline"), ...(client.phase === "assets_required" ? prepareLabel : ["Game session failed", "La sesión de juego falló"]));
    localize(qs("now-detail"), ...gameHint(client.reason, client.phase === "assets_required"));
  }
  const steps = qs("now-steps"); steps.replaceChildren();
  const jr = qs("now-job"); jr.classList.add("hidden");
  if (p.job && !p.job.queued && !p.job.running && (game || p.job.result || p.job.error)) {
    const result = p.job.result;
    const failed = p.job.error || result?.status === "BUILD_FAILED" || (game &&
      (result?.status !== (preparing ? "ASSETS_READY" : "CLIENT_CLOSED") || result?.killed || result?.timed_out ||
       (result?.exit_code != null && result.exit_code !== 0) || result?.mod_loaded === false));
    jr.classList.remove("hidden"); jr.className = "job-result " + (failed ? "bad" : "ok");
    if (game) {
      if (failed) {
        // The current release can identify a missing library in an older, generically failed launch.
        const reason = result?.reason || p.job.reason;
        const reclassified = !preparing && client?.phase === "assets_required" && (!reason || reason === "CLIENT_FAILED");
        localize(jr, ...gameHint(reclassified ? client.reason : reason || client?.reason, preparing));
      }
      else if (!preparing) localize(jr, "Game closed. Record what you observed in Verification.", "Juego cerrado. Registra tus observaciones en Verificación.");
      else if (primary.action === "test" && client?.phase !== "failed" && result.revision === p.release.revision) {
        localize(jr, "Game files ready. Choose Test to open Minecraft.", "Archivos listos. Elige Probar para abrir Minecraft.");
      } else localize(jr, "Previous game file preparation completed.", "La preparación anterior de los archivos del juego terminó.");
    } else {
      const summary = p.job.error ? `${p.job.job} failed: ${p.job.error}` : summarizeJob(p.job.job, p.job.result);
      const unknown = p.job.cost_unknown || p.job.result?.cost_unknown;
      localize(jr, unknown ? summary + " · Cost unknown" : summary, unknown ? summary + " · Coste desconocido" : summary);
    }
  }
  if (p.dispatching) return;
  const designs = actionableDesigns(p);
  if (!serverCopy && primary.action === "assets") {
    steps.append(localButton(...prepareLabel, () => runPrimary(p), "primary"));
  }
  for (const task of designs) {
    const row = el("div", null, "stepcard"), summary = el("div");
    summary.append(el("div", task.title || task.id, "lbl"));
    if (task.last_error) summary.append(el("div", task.last_error, "det bad"));
    summary.append(localText("div", `${runtimeName()} · Up to 4 calls, cost unknown`, `${runtimeName()} · Hasta 4 llamadas, coste desconocido`, "det"));
    row.append(el("span", "3D", "who agent"), summary, designButton(p, task));
    steps.append(row);
  }
  for (const s of g.steps) {
    if (client?.phase === "assets_required" && ["request-client", "run-client"].includes(s.action)) continue;
    if (["dispatch", "requeue"].includes(s.action) && designs.some(t => t.id === s.payload?.task)) continue;
    steps.append(stepCard(p, s));
  }
  if (!steps.children.length) steps.append(localText("div", "Nothing pending.", "No hay nada pendiente.", "muted"));
}

function summarizeJob(job, r) {
  if (!r) return job + " finished";
  if (job === "dispatch") return `${r.role} on ${r.task} → ${r.task_state}${!r.cost_unknown && r.cost_usd != null ? " · " + fmtMoney(r.cost_usd) : ""}${r.duration_s ? " · " + fmtDur(r.duration_s) : ""}${r.error ? "\n" + r.error : ""}`;
  if (job === "orchestrate") return `Autopilot: ${r.runs.length} agent run(s)${r.gates?.length ? ", gates: " + r.gates.map(g => g.gate + (g.status ? " → " + g.status : "")).join(", ") : ""}${!r.cost_unknown && r.total_cost_usd != null ? " · " + fmtMoney(r.total_cost_usd) : ""}\nstopped because: ${r.stopped_because}`;
  if (job === "build") return `build → ${r.status} (exit ${r.exit_code}, ${fmtDur(r.duration_s)})${r.repair ? "\nrepair task opened: " + (r.repair.task || r.repair.error) : ""}`;
  if (job === "gametest") return `GameTests: ${r.status} · ${r.junit?.tests ?? 0} test(s), ${r.junit?.failures ?? 0} failure(s)` + (r.junit?.failed?.length ? " — " + r.junit.failed.map(f => f.name).join(", ") : "") + (r.repair?.task ? ` · repair ${r.repair.task} opened` : "");
  if (job === "server-smoke") return `server smoke → ${r.status} (${fmtDur(r.duration_s)})${r.mod_errors?.length ? "\n" + r.mod_errors.join("\n") : ""}${r.repair ? "\nrepair task opened: " + (r.repair.task || r.repair.error) : ""}`;
  return JSON.stringify(r, null, 1).slice(0, 600);
}

function stepCard(p, s) {
  const c = el("div", null, "stepcard");
  const roles = {user: "tú", agent: "agente", controller: "controlador"};
  c.append(localText("span", s.who, roles[s.who] || s.who, "who " + s.who));
  const draftActions = {
    approve: ["Aprobar el plan", "Revisa los detalles en Plan. Al aprobarlo podrás generar el mod."],
    answer: [s.label.replace(/^Answer: /, "Responde a la pregunta: "), "La respuesta se añade a la idea. Después puedes volver a ejecutar el intérprete."],
    generate: ["Generar el código de Fabric", "Se crean los archivos Java, JSON, texturas provisionales y el wrapper de Gradle sin sobrescribir archivos."],
    dispatch: ["Pedir un plan al intérprete", "El intérprete propondrá el contenido, el estilo visual y las mecánicas. Puede hacerte hasta tres preguntas antes de que apruebes el resultado."],
  };
  const draft = isIdea(p) && (s.action !== "dispatch" || s.payload.task === p.id + ":SPEC") && draftActions[s.action];
  const mid = el("div"); mid.append(localText("div", s.label, draft?.[0] || s.label, "lbl"));
  if (s.detail) mid.append(localText("div", s.detail, draft?.[1] || s.detail, "det"));
  if (s.action === "dispatch" && !canDispatch(s.payload.task)) mid.append(localText("div", ...providerBlockMessage(), "det"));
  if (s.command) mid.append(codeLine(s.command)); c.append(mid);
  const right = el("div");
  if (s.action) right.append(actionButton(p, s));
  c.append(right); return c;
}

const planBlockReasons = {
  pending: ["Finish the current conversation first.", "Termina la consulta actual primero."],
  missing: ["The required model or its exports are missing. Check the original files in Features.", "Faltan el modelo o sus exportaciones. Revisa los archivos originales en Contenido."],
  mixed: ["This provider cannot run code and 3D design in one plan. Ask for separate plans or switch providers in Settings.", "Este proveedor no puede combinar código y diseño 3D en un solo plan. Pide planes separados o cambia de proveedor en Opciones."],
  unavailable: ["The selected CLI is unavailable. Check its installation or select another provider in Settings.", "No se detecta la CLI elegida. Comprueba la instalación o elige otro proveedor en Opciones."],
  source_limit: ["This project exceeds the coding size limit. Reduce the source files or choose a provider with direct editing in Settings.", "El proyecto supera el límite de tamaño. Reduce los archivos de código o elige un proveedor con edición directa en Opciones."],
  source_changed: ["Project files changed outside BlockMinion. Review the changes before continuing.", "Se modificaron archivos fuera de BlockMinion. Revisa los cambios antes de continuar."],
  source_sensitive: ["Some files may contain private data. Remove sensitive values from the project before sharing code.", "Algunos archivos pueden contener datos privados. Elimina los datos sensibles del proyecto antes de compartir código."],
  source_unsafe: ["BlockMinion could not verify the project files. Check for missing files or links, or restore a trusted backup.", "BlockMinion no pudo verificar los archivos. Comprueba si faltan archivos o hay enlaces, o restaura una copia de confianza."],
  unsupported: ["This plan includes steps this provider cannot run. Revise the plan or choose a compatible provider in Settings.", "Este plan contiene pasos incompatibles con el proveedor. Revisa el plan o elige otro proveedor en Opciones."],
  blocked: ["Check the provider and its permissions in Settings before starting.", "Comprueba el proveedor y sus permisos en Opciones antes de iniciar."]
};
function planBlockNote(reason) {
  const message = Object.hasOwn(planBlockReasons, reason) ? planBlockReasons[reason] : planBlockReasons.unsupported;
  return localText("p", ...message, "plan-error");
}
async function askAutopilotBudget(initial, maxRuns, ok, minionLimit) {
  let message = copy(
    `${runtimeName()} · Choose a spending threshold from 0.50 to 50 USD. Calls already started can exceed it.\nAutopilot pauses if the cost is unknown, the total reaches the threshold or ${maxRuns} calls have run.`,
    `${runtimeName()} · Elige un umbral de gasto de 0,50 a 50 USD. Las llamadas en curso pueden superarlo.\nAutopilot se pausa si desconoce el coste, si el gasto alcanza el umbral o tras ${maxRuns} llamadas.`
  );
  if (maxRuns > 1 && minionLimit !== 1) message += "\n" + copy(
    "With 2 or more agents, Coder and Designer can start two paid calls together before the next spending check.",
    "Con dos o más agentes, el programador y el diseñador pueden iniciar dos llamadas de pago a la vez antes de volver a comprobar el gasto.");
  const input = await promptBox(message, String(initial), { title:copy("Autopilot budget", "Presupuesto de Autopilot"), ok, multiline:false });
  return input == null ? null : spendingThreshold(input);
}
function spendingThreshold(input) {
  // A malformed threshold must never authorize a fallback amount.
  const value = input.trim().replace(",", ".");
  const amount = Number(value);
  if (!/^(?:\d+|\d*\.\d+)$/.test(value) || amount < 0.5 || amount > 50) {
    toast(copy("Enter an amount from 0.50 to 50 USD.", "Introduce un importe de 0,50 a 50 USD."), "bad");
    return null;
  }
  return amount;
}

// Consent lives alongside the reviewed plan. No provider calls on render or pause.
function codingDisclosure(plan) {
  const {max_runs:count, retry, hook_request:request, step} = plan.run;
  const box = el("div", null, "coding-disclosure");
  box.id = "coding-disclosure";
  if (request) {
    const title = plan.steps.find(s => s.step === step)?.title;
    const area = {
      common:["how the game works", "cómo funciona el juego"],
      client:["what players see", "lo que ven los jugadores"],
      both:["how the game works and what players see", "cómo funciona el juego y lo que ven los jugadores"]
    }[request.side];
    box.append(localText("strong", "Step " + step + (title ? " · " + title : ""), "Paso " + step + (title ? " · " + title : "")),
      el("div", request.reason),
      localText("div", `This step needs permission to change ${area[0]}. The change stays in your mod and can cause conflicts with other mods or crashes at startup.`,
        `Este paso necesita permiso para cambiar ${area[1]}. El cambio permanece en tu mod y puede causar conflictos con otros mods o fallos al iniciar.`, "coding-risk"));
  }
  if (retry) box.append(localText("div", count > 1 ? "Retry this step with a new run, then continue the plan." : "Retry this step with a new run.",
    count > 1 ? "Reintenta el paso con una nueva ejecución y continúa el plan." : "Reintenta el paso con una nueva ejecución."));
  box.append(localText("strong", count === 1 ? "1 Antigravity run" : `Up to ${count} Antigravity runs · one per step`,
    count === 1 ? "1 ejecución de Antigravity" : `Hasta ${count} ejecuciones de Antigravity · una por paso`),
    localText("div", "Google receives each task, eligible Java and JSON files and their paths, including earlier changes. Runs may use quota or incur charges. Exact cost is unknown.",
      "Google recibe cada tarea, los archivos Java y JSON permitidos y sus rutas, incluidos los cambios anteriores. Puede consumir cuota o generar cargos. El coste exacto se desconoce.", "muted"),
    localText("div", "Stops on errors. No new steps start after one hour. Build and Test need separate approval.",
      "Se detiene si hay errores. Después de una hora no inicia más pasos. Compilar y probar requieren otra aprobación.", "muted"));
  return box;
}

function runningPlanControls(p, prog) {
  const {run_revision, stop_requested} = p.job;
  const controls = el("div", null, "actions");
  const status = localText("span", `${prog.done} of ${prog.total} steps complete`, `${prog.done} de ${prog.total} pasos completados`);
  status.setAttribute("role", "status");
  controls.append(status);
  const pair = p.job.pair_reserved;
  if (pair) controls.append(localText("span",
    "Stopping discards pending edits from both tasks. Calls in progress may still incur charges.",
    "Detener descarta los cambios pendientes de ambas tareas. Las llamadas en curso pueden generar cargos.", "muted"));
  if (stop_requested) controls.append(pair ? localText("span", "Stopping both tasks…", "Deteniendo ambas tareas…", "muted")
    : localText("span", "Stopping after this step…", "Se detendrá tras este paso…", "muted"));
  else {
    const stop = localButton(pair ? "Stop both tasks" : "Stop after this step", pair ? "Detener ambas tareas" : "Detener tras este paso", async () => {
      if (!onProject(p) || !stop.isConnected) return;
      await api(`/api/project/${p.id}/chat-stop`, {run_revision});
      await chatRefresh(p.id);
    }, "secondary");
    stop.id = "chat-stop";
    controls.append(stop);
  }
  return controls;
}

function actionButton(p, s) {
  const id = p.id;
  if ((s.action === "dispatch" && !canDispatch(s.payload.task)) || (s.action === "orchestrate" && executionBlocked())) {
    return localButton("Settings", "Opciones", () => qs("nav-env").click());
  }
  const run = async (fn, msg) => { await fn(); if (msg) toast(msg, "ok"); await openProject(id); };
  switch (s.action) {
    case "dispatch": return localButton(s.who === "agent" ? "Run agent" : "Run", s.who === "agent" ? "Ejecutar agente" : "Ejecutar", async () => {
      const provider = runtimeId;
      const billing = /:(?:SPEC|CHAT:\d+)$/.test(s.payload.task)
        ? copy("This authorizes one call that may cost money.", "Autorizas una llamada que puede tener coste.")
        : copy("This call may cost money. If the response format is invalid, the agent may retry once at additional cost.",
          "Esta llamada puede tener coste. Si el formato de la respuesta es incorrecto, el agente puede reintentarlo una vez con coste adicional.");
      if (!await confirmBox(copy(
        `Start ONE ${runtimeName()} worker for ${s.payload.task || "the next task"}?\nUses your installed ${runtimeName()} and your session. It cannot approve, decide or build.\n${billing}`,
        `¿Ejecutar un agente de ${runtimeName()} para ${s.payload.task || "la siguiente tarea"}?\nUsará tu instalación y tu sesión. No podrá aprobar, decidir ni compilar.\n${billing}`
      ), { title: copy("Run an agent", "Ejecutar un agente"), ok: copy("Run agent", "Ejecutar agente"), cancel: copy("Cancel", "Cancelar") })) return;
      const job = await api(`/api/project/${id}/dispatch`, { task: s.payload.task, provider });
      jobNotice(job, copy("Agent started. The banner at the bottom follows it; this page stays where it is.", "El agente está en marcha. Puedes seguirlo en la barra inferior.")); await openProject(id);
    }, "primary");
    case "answer": return localButton("Answer", "Responder", async () => {
      const text = await promptBox(s.label.replace(/^Answer: /, ""), "", { title: copy("Answer the interpreter", "Responder al intérprete"), ok: copy("Send answer", "Enviar respuesta"), multiline: true, required: true });
      if (!text) return;
      await run(() => api(`/api/project/${id}/answer`, { text }), copy("Answer added. Run the interpreter again from Now.", "Respuesta guardada. Puedes volver a planificar el mod desde el chat."));
    }, "primary");
    case "approve": {
      // Both approvals refer to exactly the draft drawn here, even across the budget dialog.
      const revision = p.spec_revision;
      if (revision == null) return localButton("Reload draft", "Recargar borrador", () => openProject(id));
      const approve = (options = {}) => api(`/api/project/${id}/approve`, { ...options, spec_revision: revision });
      const wrap = el("div", null, "actions"); wrap.style.marginTop = "0";
      wrap.append(localButton("Approve spec", "Aprobar plan", () => run(approve, copy("Spec approved.", "Plan aprobado.")), "primary"));
      if (!executionBlocked()) wrap.append(localButton("Approve & continue Autopilot", "Aprobar y continuar con Autopilot", async () => {
        const provider = runtimeId;
        const budget = await askAutopilotBudget(5, 5, copy("Approve and run", "Aprobar y ejecutar"));
        if (budget == null) return;
        const job = await approve({ autopilot: true, provider, max_runs: 5, max_cost_usd: budget });
        jobNotice(job, copy("Approved. Autopilot running; it stops when it needs you.", "Plan aprobado. Autopilot se detendrá cuando te necesite.")); await openProject(id);
      }, "secondary"));
      return wrap; }
    case "generate": return localButton("Generate source", "Generar código", () => run(() => api(`/api/project/${id}/generate`, {}), copy("Source generated (unverified).", "Código generado, pendiente de verificación.")), "primary");
    case "request-build":
    case "request-smoke":
    case "request-gametest": {
      const labels = {
        "request-build": ["Request build approval", "Solicitar permiso para compilar"],
        "request-smoke": ["Request server smoke", "Solicitar prueba de servidor"],
        "request-gametest": ["Request GameTests", "Solicitar GameTests"],
      };
      return localButton(...labels[s.action], async () => {
        if (!onProject(p)) return;
        const ap = await api(`/api/project/${id}/${s.action}`, {});
        try { if (onProject(p)) await reviewApproval(p, ap); } finally { await refreshProject(id, true); }
      }, "primary");
    }
    case "decide": return approvalButtons(p, p.approvals.find(ap => ap.id === s.payload.approval_id));
    case "gametest":
    case "build":
    case "server-smoke": {
      const actions = {
        "gametest": ["Run GameTests", "Ejecutar GameTests", "gametest"],
        "build": ["Run trusted build", "Compilar con permiso", "build-bg"],
        "server-smoke": ["Run server smoke", "Iniciar prueba de servidor", "server-smoke"],
      };
      const [en, es, route] = actions[s.action];
      return localButton(en, es, async () => {
        if (!onProject(p)) return;
        try { await api(`/api/project/${id}/${route}`, {approval_id: s.payload.approval_id}); }
        finally { await refreshProject(id, true); }
      }, "primary");
    }
    case "run-client":
    case "request-client": return clientButton(p, "Launch game client", "Abrir el juego");
    case "evidence": return btn("Record evidence", () => { activeTab = "verify"; document.querySelector('[data-tab="verify"]').click(); qs("evidence-note").focus(); });
    case "orchestrate": return btn("Autopilot", async () => {
      const provider = runtimeId;
      const max_cost_usd = await askAutopilotBudget(s.payload.max_cost_usd, s.payload.max_runs, copy("Continue", "Continuar"));
      if (max_cost_usd == null) return;
      await api(`/api/project/${id}/orchestrate`, { provider, max_runs: s.payload.max_runs, max_cost_usd });
      toast(copy(`Autopilot checks the $${max_cost_usd} threshold between calls.`, `Autopilot comprueba el umbral de ${max_cost_usd} USD entre llamadas.`), "ok");
      await openProject(id);
    }, "primary");
    case "requeue": return btn("Requeue", () => run(() => api(`/api/task/${encodeURIComponent(s.payload.task)}/requeue`, {}), "Task back to READY."));
    default: return el("span");
  }
}

// ---------- spec ----------
function renderSpec(p) {
  const s = p.spec;
  if (qs("theme-text") && qs("theme-text").dataset.dirty !== "1") qs("theme-text").value = s.theme || "";
  if (qs("theme-save")) qs("theme-save").onclick = async () => { try { await api(`/api/project/${p.id}/theme`, { theme: qs("theme-text").value }); delete qs("theme-text").dataset.dirty; toast(copy("Theme saved; designer runs from now on follow it.", "Estilo guardado para los próximos diseños."), "ok"); } catch (e) { toast(e.message, "bad"); } };
  localize(qs("spec-state"), `Spec ${p.spec_state} · schema ${s.schema_version}`, `${p.spec_state === "APPROVED" ? "Plan aprobado" : "Borrador"} · esquema ${s.schema_version}`);
  const body = qs("spec-body"); body.replaceChildren();
  const grid = el("div", null, "spec-grid");
  const headings = {Items: "Objetos", Blocks: "Bloques", Mobs: "Criaturas", Recipes: "Recetas", Drops: "Botín", "Creative tab": "Pestaña de creativo"};
  const box = (title, items) => { const b = el("div", null, "spec-box"); b.append(localText("h4", title, headings[title])); const ul = el("ul"); if (!items.length) ul.append(localText("li", "none", "Sin contenido", "dim")); for (const i of items) ul.append(el("li", i)); b.append(ul); return b; };
  grid.append(box("Items", s.features.filter(f => f.kind === "item").map(f => f.label)));
  grid.append(box("Blocks", s.features.filter(f => f.kind === "block").map(f => f.label)));
  grid.append(box("Mobs", (s.mobs || []).map(m => `${m.label} (${m.behavior})`)));
  grid.append(box("Recipes", (s.recipes || []).map(r => `${r.id}: ${r.kind} → ${r.result} ×${r.count}`)));
  grid.append(box("Drops", (s.drops || []).map(d => `${d.block} → ${d.item} (${d.count_min}-${d.count_max}${d.fortune ? ", fortune" : ""}${d.silk_touch ? ", silk touch" : ""})`)));
  grid.append(box("Creative tab", s.tab ? [s.tab + (s.tab_icon ? " (icon: " + s.tab_icon + ")" : "")] : []));
  body.append(grid);
  if ((s.behaviors || []).length) {
    const wrap = el("div", null, "spec-box"); wrap.style.marginTop = "10px"; wrap.append(el("h4", `Behaviors the coder builds after generation (${s.behaviors.length})`));
    wrap.append(el("div", "Each becomes a feature card with a coder task; every acceptance criterion becomes a GameTest. Say what to change in the answer box if one is wrong.", "muted"));
    for (const b of s.behaviors) {
      const d = el("div", null, "behavior"); d.append(el("b", b.title), ...(b.kind === "capability" ? [el("span", "capability", "art-source authored")] : []), el("div", b.description, "art-concept"));
      const ul = el("ul"); for (const a of b.acceptance || []) ul.append(el("li", a)); d.append(ul);
      const meta = []; if (b.kind !== "capability" && (b.affects || []).length) meta.push("about: " + b.affects.join(", ")); if ((b.after || []).length) meta.push("after: " + b.after.join(", "));
      if (meta.length) d.append(el("small", meta.join(" · "), "muted"));
      if (b.kind === "capability") {   // who carries it: every mob as a toggle, so a wrong guess is one click away
        const bid = b.title.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 40) || "feature";
        const row = el("div", null, "carriers"); row.append(el("span", "Carried by:", "muted"));
        for (const m of s.mobs || []) {
          const on = (b.affects || []).includes(m.identifier);
          row.append(btn((on ? "✓ " : "") + m.label, async () => {
            const next = on ? b.affects.filter(x => x !== m.identifier) : [...b.affects, m.identifier];
            if (!next.length) return toast("A capability needs at least one carrier", "bad");
            try {
              const r = await api(`/api/project/${p.id}/behavior-carriers`, { behavior: bid, carriers: next });
              toast(r.task ? `Carriers saved. Coder task ${r.task}: ${r.how || "planned"}` : "Carriers saved; the spec returns to draft, approve it again", "ok");
              await openProject(p.id);
            } catch (e) { toast(e.message, "bad"); }
          }, "mini " + (on ? "primary" : "secondary")));
        }
        d.append(row);
      }
      wrap.append(d);
    }
    body.append(wrap);
  }
  const idea = el("div", null, "spec-box"); idea.style.marginTop = "10px"; idea.append(el("h4", "Idea")); idea.append(el("div", s.idea)); body.append(idea);
  if (s.assumptions?.length) { const a = el("div", null, "spec-box"); a.style.marginTop = "10px"; a.append(localText("h4", "Assumptions", "Supuestos")); const ul = el("ul"); for (const x of s.assumptions) ul.append(el("li", x)); a.append(ul); body.append(a); }
  const qbox = qs("spec-questions"); qbox.replaceChildren();
  for (const q of (s.questions || [])) {
    const qd = el("div", null, "question"); qd.append(el("div", q, "q"));
    const f = el("form", null, "form inline"); const inp = localize(el("input"), "Your answer", "Tu respuesta", "placeholder");
    inp.required = true; inp.setAttribute("aria-label", q); f.append(inp, localText("button", "Answer", "Responder", "primary"));
    f.onsubmit = async (e) => { e.preventDefault(); try { await api(`/api/project/${p.id}/answer`, { text: inp.value }); toast(copy("Answer added. Run the interpreter again from Now.", "Respuesta guardada. Puedes volver a planificar el mod desde el chat."), "ok"); await openProject(p.id); } catch (err) { toast(err.message, "bad"); } };
    qd.append(f); qbox.append(qd);
  }
}

// ---------- gallery ----------
function mobAppearance(pid, mob, card) {
  const preview = (row, path, title, texture = false) => {
    const image = el("img"), caption = el("small");
    image.src = fileUrl(pid, path);
    image.alt = "";
    image.loading = "lazy";
    if (title) localize(caption, ...title);
    else caption.textContent = path.split("/").pop();
    const button = btn("", () => openLightbox(image.src, path), texture ? "preview tex" : "preview");
    button.append(image, caption);
    row.append(button);
  };
  const render = mob.previews.find(path => path === "models/" + mob.mob + "_render.png");
  const texture = mob.installed_texture || mob.texture;
  const current = el("div", null, "previews mob-appearance");
  if (render) preview(current, render, ["Appearance", "Aspecto"]);
  if (texture) preview(current, texture, mob.installed_texture
    ? ["Installed texture", "Textura instalada"] : ["Source texture", "Textura de origen"], true);
  if (!render) current.append(localText("div", "No current render available.", "No hay vista previa actual.", "placeholder-note"));
  card.append(current);
  const clips = el("div", null, "drops-inline mob-clips");
  clips.append(localText("span", "Installed animations", "Animaciones instaladas", "muted"));
  if (!Array.isArray(mob.installed_clips)) clips.append(localText("span", "Unavailable", "No disponibles", "dim"));
  else if (!mob.installed_clips.length) clips.append(localText("span", "None", "Ninguna", "dim"));
  else for (const name of mob.installed_clips) {
    const prefix = "animation." + mob.mob + ".";
    const short = name.startsWith(prefix) ? name.slice(prefix.length) : name;
    const tag = el("span", short.charAt(0).toUpperCase() + short.slice(1), "drop-chip");
    tag.title = name;
    clips.append(tag);
  }
  card.append(clips);

  const stills = mob.previews.filter(path => path !== render);
  if (!stills.length && !mob.versions?.length) return;
  const history = el("details", null, "design-history");
  history.id = "design-history-" + mob.mob;
  history.append(localText("summary", "Design history", "Historial de diseño"));
  if (stills.length) {
    const row = el("div", null, "previews");
    history.append(localText("div", "Design stills", "Imágenes de diseño", "muted"), row);
    for (const path of stills) preview(row, path);
  }
  for (const version of [...(mob.versions || [])].reverse()) {
    const row = el("div", null, "previews");
    const label = version.run + (version.cost_usd != null ? " · " + fmtMoney(version.cost_usd) : "") + (version.created_at ? " · " + ago(version.created_at) : "");
    history.append(localText("div", "Snapshot · " + label, "Captura · " + label, "muted"), row);
    for (const path of version.previews) preview(row, path);
  }
  card.append(history);
}

async function repairMobRegistration(p, m) {
  const message = copy(
    `Update how Minecraft loads ${m.label} to remove an unnecessary warning at startup? The mob keeps its ID and your saved worlds stay untouched. Use Test to try the change.`,
    `¿Actualizar cómo Minecraft carga a ${m.label} para quitar un aviso innecesario al iniciar? El mob conserva su ID y tus mundos guardados quedan intactos. Usa Probar para ver el cambio.`);
  if (!await confirmBox(message, {title: m.label, ok: copy("Apply fix", "Aplicar corrección"), cancel: copy("Cancel", "Cancelar")})) return;
  if (!onProject(p) || !sameWorkspace(p)) return;
  await api(`/api/project/${p.id}/repair-mob-registration`, {mob: m.mob, revision: m.registration_revision, confirmed: true});
  if (!onProject(p) || !sameWorkspace(p)) return;
  toast(copy("Mob updated. Use Test to check startup.", "Mob actualizado. Usa Probar para comprobar el inicio."), "ok");
  await refreshProject(p.id);
}

async function renderGallery(p) {
  const g = qs("gallery"); g.replaceChildren();
  if (!p.gallery.length) { g.append(el("p", "This mod has no mobs. Add one with craftctl add-mob before generating, or describe it in the idea.", "muted")); return; }
  await loadArt(p.id);
  if (!onProject(p) || lastProject !== p) return;
  for (const m of p.gallery) {
    const card = el("div", null, "mob"); card.dataset.focus = "mob:" + m.mob;
    const head = el("div", null, "mob-head"); head.append(el("h4", `${m.label} · ${m.behavior} · ${m.body_plan || "quadruped"}`)); dragToChat(head.firstChild, { card: m.mob });
    const meta = el("div", null, "mob-meta");
    meta.append(el("span", m.placeholder ? "placeholder model" : "designer model", "pill " + (m.placeholder ? "warn" : "purple")));
    if (m.task_state) meta.append(el("span", "MODEL task " + m.task_state, "pill " + (m.task_state === "DONE" ? "ok" : m.task_state === "FAILED" ? "bad" : "info")));
    if (m.bbmodel) meta.append(el("span", ".bbmodel ✓", "pill ok")); if (m.geo && m.animation) meta.append(el("span", "geo + animation ✓", "pill ok"));
    meta.append(btn("Art", () => editArt(p.id, "mob", m.identifier, () => openProject(p.id)), "mini secondary"));
    if (m.registration_revision) meta.append(localButton("Fix startup warning", "Corregir aviso de inicio",
      () => repairMobRegistration(p, m), "mini secondary"));
    head.append(meta); card.append(head); card.append(artLine(artMap[`mob:${m.identifier}`]));
    mobAppearance(p.id, m, card);
    const dl = el("div", null, "drops-inline"); dl.append(el("span", "Drops on death:", "muted"));
    const drops = (m.drops || []).map(d => typeof d === "string" ? { item: d, count_min: 1, count_max: 1, chance: 1 } : d);
    if (!drops.length) dl.append(el("span", "nothing", "dim"));
    for (const d of drops) { const chip = el("span", null, "drop-chip"); const img = el("img"); img.src = dropIcon(p.id, d.item); img.alt = ""; chip.append(img, el("span", `${d.item} ×${d.count_min}${d.count_max !== d.count_min ? "–" + d.count_max : ""}${d.chance < 1 ? " @" + Math.round(d.chance * 100) + "%" : ""}`)); dl.append(chip); }
    dl.append(btn("Edit drops", () => openPicker(p.id, drops, `Drops on death — ${m.label}`, async (table) => { const out = await api(`/api/project/${p.id}/mob-drops`, { mob: m.mob, drops: table }); toast(out.note || "Drops saved.", "ok"); await openProject(p.id); }), "mini secondary"));
    card.append(dl);
    const size = el("div", null, "drops-inline size-inline"); size.append(el("span", "Size:", "muted"));
    size.append(el("span", m.scale && m.scale !== 1 ? `${m.scale}× the model` : "as modeled", m.scale && m.scale !== 1 ? "drop-chip" : "dim"));
    size.append(btn("Resize", async () => {
      const v = await promptBox("How big, compared with the model as it is? 1 = as modeled, 2 = twice as big, 0.5 = half (0.0625 to 16). The hitbox grows with it; the shape, skin and animations stay as they are, and no agent runs.",
                                String(m.scale || 1), { title: `Size — ${m.label}`, ok: "Resize", multiline: false, required: true });
      if (v == null) return;
      const out = await api(`/api/project/${p.id}/mob-scale`, { mob: m.mob, scale: Number(v) });
      toast(!out.changed ? "Same size: nothing to change." : out.how === "patched" ? out.note : out.how === "coder task" ? `Resize sent to the coder (${out.why}). Dispatch it from Now.` : "Size saved. The spec is back to draft: approve it again to generate.", "ok");
      await refreshProject(p.id);
    }, "mini secondary"));
    card.append(size);
    const moodText = (mood) => Object.entries(mood || {}).sort((x, y) => y[1] - x[1]).map(([k, v]) => `${k} ${v}`).join(" · ");
    if (moodText(m.mood)) card.append(el("div", "mood: " + moodText(m.mood), "art-ref"));
    if (m.design_notes) {   // what the designer explored before building: a record, and a menu for a redesign
      const det = document.createElement("details"); det.className = "design-notes"; det.append(el("summary", "Designer's notes: the ideas it explored"));
      const ol = el("ol"); m.design_notes.takes.forEach((t, i) => { const li = el("li", t); if (m.design_notes.chosen === i + 1) li.className = "chosen"; ol.append(li); });
      det.append(ol); if (m.design_notes.why) det.append(el("small", "It built the highlighted one: " + m.design_notes.why, "muted")); card.append(det);
    }
    if (m.feedback.length) {
      const ul = el("ul", null, "feedback-list");
      for (const f of m.feedback) ul.append(el("li", "you: " + [f.text, f.scope && f.scope !== "all" ? `(only the ${f.scope})` : "", f.take ? `(take ${f.take})` : "", f.mood ? `(mood: ${moodText(f.mood)})` : ""].filter(Boolean).join(" ")));
      card.append(el("div", "Feedback sent to the designer:", "muted")); card.append(ul);
    }
    card.append(modifyPanel(p, m), ownModelPanel(p, m));
    if (!m.placeholder && m.geo) card.append(animatePanel(p, "mob", m.mob, "Animate this mob (new moves, movement states)"));
    const fb = el("form", null, "feedback"); const ta = el("textarea");
    ta.placeholder = m.placeholder ? "Describe the creature you want, in your own words. It goes to the designer's first run, exactly as you write it" : "What should change? Leave it empty if the options below say it";
    fb.append(ta);
    // ---- everything below is optional: a redesign works with just the text, and the first design needs nothing at all
    const opts = { scope: "all", take: null, mood: { ...(m.mood || {}) } };
    const more = document.createElement("details"); more.className = "redesign-options"; more.append(el("summary", "Redesign options (all optional)"));
    const labelled = (text, control) => { const w = el("label", null, "opt-field"); w.append(el("span", text, "dlg-label"), control); return w; };
    if (!m.placeholder) {
      const scope = el("select"); for (const [v, t] of [["all", "Everything"], ["shape", "Only the shape (keep the skin's look)"], ["skin", "Only the skin (keep the shape and animations)"]]) { const o = el("option", t); o.value = v; scope.append(o); }
      scope.onchange = () => { opts.scope = scope.value; }; more.append(labelled("What to change", scope));
    }
    if (m.design_notes) {
      const box = el("div", null, "takes"); box.append(el("span", "Try another of its ideas", "dlg-label"));
      const choices = [["", "Keep going with the current one"], ...m.design_notes.takes.map((t, i) => [String(i + 1), `Take ${i + 1}${m.design_notes.chosen === i + 1 ? " (the one it built)" : ""}: ${t}`])];
      for (const [v, t] of choices) { const r = el("label", null, "take-choice"); const inp = el("input"); inp.type = "radio"; inp.name = "take-" + m.mob; inp.value = v; inp.checked = v === ""; inp.onchange = () => { opts.take = v ? Number(v) : null; }; r.append(inp, el("span", " " + t)); box.append(r); }
      more.append(box);
    }
    const moodBox = el("div", null, "mood-dials"); more.append(el("span", "Mood: how it should feel (suggestions for the artists, not rules)", "dlg-label"), moodBox);
    const drawMood = () => {
      moodBox.replaceChildren();
      for (const k of Object.keys(opts.mood)) {
        const r = el("div", null, "mood-dial"); const out = el("output", String(opts.mood[k])); const inp = el("input"); inp.type = "range"; inp.min = 0; inp.max = 1; inp.step = 0.05; inp.value = opts.mood[k];
        inp.oninput = () => { opts.mood[k] = Number(inp.value); out.textContent = String(opts.mood[k]); };
        const del = el("button", "×", "mini secondary"); del.type = "button"; del.title = "Remove this dial"; del.onclick = () => { delete opts.mood[k]; drawMood(); };
        r.append(el("span", k, "mood-name"), inp, out, del); moodBox.append(r);
      }
      const add = el("div", null, "mood-add"); const name = el("input"); name.placeholder = "add a dial: eerie, gore, cute, toon..."; name.maxLength = 24;
      const go = el("button", "Add", "mini secondary"); go.type = "button";
      go.onclick = () => { const k = name.value.trim().toLowerCase(); if (!/^[a-z][a-z '\-]{1,23}$/.test(k)) return toast("A dial is a word or two, 2 to 24 letters", "bad"); if (!(k in opts.mood)) opts.mood[k] = 0.5; drawMood(); };
      name.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); go.click(); } }; add.append(name, go); moodBox.append(add);
    };
    drawMood();
    const refs = el("div", null, "refs"); refs.append(el("span", "Reference images (optional): pictures to say 'like this'", "dlg-label"));
    if (executionBlocked()) refs.append(localText("p", "This provider receives text only. Describe the look in your notes.",
      "Este proveedor solo recibe texto. Describe el aspecto en tus notas.", "muted"));
    const thumbs = el("div", null, "ref-thumbs");
    for (const rel of m.references || []) {
      const t = el("div", null, "ref-thumb"); const img = el("img"); img.src = fileUrl(p.id, rel); img.alt = rel; img.onclick = () => openLightbox(img.src, rel);
      const del = el("button", "×", "mini secondary"); del.type = "button"; del.title = "Remove this reference";
      del.onclick = async () => { try { await api(`/api/project/${p.id}/remove-reference`, { mob: m.mob, name: rel.split("/").pop() }); await openProject(p.id); } catch (e) { toast(e.message, "bad"); } };
      t.append(img, del); thumbs.append(t);
    }
    const pick = el("input"); pick.type = "file"; pick.accept = "image/png,image/jpeg,image/webp"; pick.className = "ref-input";
    pick.onchange = async () => {
      const f = pick.files && pick.files[0]; if (!f) return;
      try {
        const data = await new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(String(r.result).split(",")[1]); r.onerror = () => rej(new Error("Could not read the image")); r.readAsDataURL(f); });
        await api(`/api/project/${p.id}/reference`, { mob: m.mob, data }); toast("Reference attached. The designer will be told about it.", "ok"); await openProject(p.id);
      } catch (e) { toast(e.message, "bad"); }
    };
    refs.append(thumbs, pick); more.append(refs); fb.append(more);
    const row = el("div", null, "actions");
    const modelTask = p.tasks.find(t => t.id === m.task);
    const feedbackLabel = executionBlocked() ? ["Save design notes", "Guardar notas de diseño"] :
      [m.placeholder && !m.feedback.length ? "Send and run designer" : "Send feedback and rerun designer", "Enviar notas al diseñador"];
    row.append(localButton(...feedbackLabel, async () => {
      const body = { mob: m.mob, text: ta.value.trim() };
      if (opts.scope !== "all") body.scope = opts.scope;
      if (opts.take) body.take = opts.take;
      if (JSON.stringify(opts.mood) !== JSON.stringify(m.mood || {})) body.mood = opts.mood;
      if (!executionBlocked() && !body.text && !body.scope && !body.take && !body.mood && (m.references || []).length) body.text = "Take the attached reference images into account.";
      if (!body.text && !body.scope && !body.take && !body.mood) throw new Error(copy("Write what should change, or open the options and pick one", "Describe el cambio o elige una opción de diseño."));
      const out = await api(`/api/project/${p.id}/feedback`, body);
      if (executionBlocked()) return openDesignRequest(p, out.task, true);
      if (!await confirmBox("Feedback saved. Start the designer now? (about $12 and 24 minutes)", { title: "Start the designer", ok: "Start designer", cancel: "Not now" })) { await openProject(p.id); return; }
      jobNotice(await api(`/api/project/${p.id}/dispatch`, { task: out.task }), "Designer started with your feedback."); await openProject(p.id);
    }, "primary"));
    if (executionBlocked()) {
      if (!m.modification && mediatedDesign(p, modelTask) && (modelTask.state === "READY" || designRetry(modelTask))) row.append(designButton(p, modelTask));
    } else if (m.task_state === "READY") row.append(btn("Run designer as is", async () => { jobNotice(await api(`/api/project/${p.id}/dispatch`, { task: m.task }), "Designer started."); await openProject(p.id); }));
    if (m.bbmodel) {
      row.append(btn("Open in Blockbench", async () => { const out = await api(`/api/project/${p.id}/open-model`, { mob: m.mob }); toast(out.note || `Opening ${out.opened.split(/[\\/]/).pop()} in ${out.app ? "Blockbench" : "the default app"}…`, "ok"); }, "secondary"));
      row.append(btn("Install my Blockbench edits", async () => {
        if (!await confirmBox(`Install what you saved to models/${m.mob}.bbmodel as this mob's model? It is checked like a designer's model first; nothing changes if it does not pass.`, { title: "Install your edits", ok: "Install" })) return;
        const out = await api(`/api/project/${p.id}/model-reinstall`, { mob: m.mob }); toast(out.note, "ok"); await refreshProject(p.id);
      }, "secondary"));
      row.append(el("span", `models/${m.mob}.bbmodel: edit and save it in Blockbench, then install your edits`, "muted"));
    }
    fb.append(row); card.append(fb); g.append(card);
  }
}

// ---------- Other content: what coders made beyond the spec, and what is in the code and tracked by nothing ----------
const MADE_KIND = { projectile: "projectile", effect: "effect", particle: "particle", entity: "entity", gui: "screen", sound: "sound", made_item: "item", made_block: "block", content: "content" };
const inventoryActive = p => onProject(p) && sameWorkspace(p);
let madeRequest = 0, scanRequest = 0, featuresRequest = 0;
function madeActions(p, id) {
  const actions = el("div", null, "actions");
  actions.append(localButton("Show on the map", "Ver en el mapa", async () => {
    if (!inventoryActive(p)) return;
    document.querySelector('[data-tab="map"]').click(); await renderMap(p);
    if (inventoryActive(p)) openCard(p, id);
  }, "mini secondary"), localButton("Send to chat", "Enviar al chat", () => inventoryActive(p) && chatPoint([id]), "mini secondary"));
  return actions;
}
async function renderMade(p, keepFound = false) {
  if (!inventoryActive(p)) return;
  const request = ++madeRequest, current = () => request === madeRequest && inventoryActive(p);
  const list = qs("made-list"); if (!list) return;
  const scan = qs("made-scan"), box = qs("made-found");
  if (!keepFound) { ++scanRequest; box.replaceChildren(); }
  scan.disabled = true; scan.onclick = null;
  list.replaceChildren();
  const generated = ["SOURCE_GENERATED_UNVERIFIED", "BUILD_PASSED_GAME_UNTESTED", "BUILD_FAILED", "GAME_VERIFIED"].includes(p.status);
  if (!generated) { list.append(el("p", "Nothing yet: the project has no source.", "muted")); return; }
  let v; try { v = await api(`/api/project/${p.id}/made`); } catch (e) { if (current()) list.replaceChildren(el("p", e.message, "muted")); return; }
  if (!current()) return;
  if (!v.entries.length) list.append(localText("p", "No other content yet. Find items and blocks in Items.", "Aún no hay otro contenido. Busca objetos y bloques en Objetos.", "muted"));
  for (const e of v.entries) {
    const row = el("div", null, "made-row"); row.dataset.id = e.id; const name = el("div", null, "fname");
    name.append(document.createTextNode(e.title || e.id.replace(/_/g, " ")), e.kind === "custom" ? localText("span", "Feature", "Función", "fk") : el("span", MADE_KIND[e.kind] || e.kind, "fk")); dragToChat(name, { card: e.id });
    const mid = el("div"); mid.append(name);
    if (e.kind !== "custom") mid.append(el("small", `${p.id}:${e.id} · ` + (e.source === "found" ? "found in the code, adopted by you" : "declared by the coder") + (e.card ? ` · made by ${e.card}` : " · no feature recorded")));
    if (e.what) mid.append(el("small", e.what));
    row.append(mid, madeActions(p, e.id)); list.append(row);
  }
  if (v.ignored.length) { const ig = el("div", "Ignored when looking in the code: ", "muted"); for (const id of v.ignored) ig.append(btn(id + " ↺", async () => {
    if (!current()) return;
    await api(`/api/project/${p.id}/made-ignore`, { id, ignored: false });
    if (current()) await renderMade(p, true);
  }, "linklike")); list.append(ig); }
  scan.disabled = false;
  scan.onclick = async () => {
    if (!current()) return;
    const token = ++scanRequest, active = () => token === scanRequest && inventoryActive(p);
    box.replaceChildren(el("p", "Reading the source…", "muted"));
    let out; try { out = await api(`/api/project/${p.id}/made-scan`, {}); } catch (e) { if (active()) box.replaceChildren(el("p", e.message, "bad")); return; }
    if (!active()) return;
    box.replaceChildren(el("div", "Found in the code", "eyebrow"), el("p", `${out.registered} things are registered in the game by this mod's code: ${out.generated} come from the spec, ${out.tracked} are tracked here, ${out.untracked.length} ${out.untracked.length === 1 ? "is" : "are"} tracked by nothing.` + (out.untracked.length ? " Adopt what is part of the mod (it becomes a card), or ignore it." : ""), "muted"));
    const features = (await chatCards(p.id)).filter((c) => c.kind === "custom");
    if (!active()) return;
    for (const f of out.untracked) {
      const row = el("div", null, "made-row found"); row.dataset.id = f.id; const name = el("div", null, "fname"); name.append(document.createTextNode(f.id), el("span", MADE_KIND[f.kind] || f.kind, "fk"));
      const mid = el("div"); mid.append(name); for (const pl of f.places.slice(0, 4)) mid.append(el("small", `${pl.registry.toLowerCase().replace(/_/g, " ")} · ${pl.file}:${pl.line}`));
      const kind = el("select"); kind.setAttribute("aria-label", "What it is"); for (const k of Object.keys(MADE_KIND)) { const o = el("option", MADE_KIND[k]); o.value = k; o.selected = k === f.kind; kind.append(o); }
      const parent = el("select"); parent.setAttribute("aria-label", "The feature it belongs to"); const none = el("option", "no feature"); none.value = ""; parent.append(none);
      for (const c of features) { const o = el("option", c.title || c.id); o.value = c.id; o.selected = c.id === f.feature; parent.append(o); }
      const right = el("div", null, "actions");
      right.append(kind, parent, btn("Adopt", async () => {
        if (!active()) return;
        await api(`/api/project/${p.id}/made-adopt`, { id: f.id, kind: kind.value, card: parent.value || null });
        if (!active()) return;
        toast(`${f.id} is tracked now: it is a card of the map.`, "ok");
        mentionCards.at = 0; row.remove();
        await Promise.all([renderMade(p, true), renderMap(p), renderFeatures(p)]);
      }, "mini primary"), btn("Ignore", async () => {
        if (!active()) return;
        await api(`/api/project/${p.id}/made-ignore`, { id: f.id });
        if (!active()) return;
        row.remove(); await renderMade(p, true);
      }, "mini secondary"));
      row.append(mid, right); box.append(row);
    }
  };
}
// ---------- The same conversation and editor stay available throughout the project. ----------
const chatState = { pid: null, polling: null, files: [], busy: 0, limits: null, seen: {}, dock: false, tasks: [], drafts: new Map(), sending: new Set() };
const inIdeaChat = () => lastProject && isIdea(lastProject);
const STEP_WORD = { done: "done", running: "running…", ready: "ready", waiting: "waiting", stopped: "stopped", skipped: "not started" };
// One step of a launched plan: where it stands and the one thing the user can do about it, right here.
function planStepRun(p, run, busy, plan) {
  const box = el("div", null, "plan-run " + run.status), start = (task, label, retry) => {
    const assignment = p.tasks.find(t => t.id === task);
    if (changedDesigner(assignment)) return designerNotice(assignment);
    if (mediatedDesign(p, assignment)) {
      const review = designButton(p, assignment, "mini primary");
      review.disabled ||= busy;
      return review;
    }
    const b = btn(label, async () => { if (retry) await api(`/api/task/${encodeURIComponent(task)}/requeue`, { reason: "retried from the plan" }); jobNotice(await api(`/api/project/${p.id}/dispatch`, { task }), `Step ${run.step} is running.`); await chatRefresh(p.id); }, retry ? "mini secondary" : "mini primary");
    if (busy || executionBlocked()) { b.disabled = true; b.title = executionBlocked() ? copy(...providerBlockMessage()) : "Another task is running: one at a time"; } return b; };
  box.append(el("span", STEP_WORD[run.status] || run.status, "plan-state " + run.status));
  if (run.tasks && run.tasks.length > 1) box.append(el("span", `${run.done_tasks} of ${run.tasks.length} parts`, "muted"));
  if (run.status === "ready" && !plan.run && !plan.progress.steps.some(s => s.stale_edit)) box.append(start(run.start, run.done_tasks ? "Start next part" : "Start"));
  if (plan.run?.hook_request && plan.run.step === run.step && run.status === "stopped") {
    box.replaceChildren(localText("span", "Waiting for your permission", "Pendiente de tu permiso", "plan-state ready"));
    return box;
  }
  if (run.stale_edit) box.append(localText("span", run.error,
    "La edición original cambió o perdió su copia de referencia. Omite este paso y solicita un plan nuevo.", "plan-error"));
  else if (run.status === "stopped" || run.status === "skipped") {
    if (run.error) box.append(el("span", run.error, "plan-error"));
    if (run.retry && run.status === "stopped" && !plan.run?.retry) box.append(start(run.retry, "Retry", true));
  }
  if (run.status === "stopped" && run.retry) box.append(btn("Ask the coordinator", () => chatPointTask({ id: run.retry, title: `Step ${run.step}`, state: "stopped" }, `Step ${run.step} stopped. What went wrong, and what do we do?`), "mini secondary"));
  if (run.can_skip && !busy) box.append(localButton("Skip", "Omitir", async () => {
    const warning = run.stale_edit
      ? copy("This removes the old step from the plan. A newer design request stays intact. Later steps may depend on the missing change.",
             "Se omitirá el paso original. Una solicitud de diseño nueva quedará intacta. Los pasos siguientes podrían depender del cambio pendiente.")
      : copy(`Go on without step ${run.step}? Its work is not done, and a later step may need what it was going to make. The steps after it stop waiting for it.`,
             `¿Continuar sin el paso ${run.step}? Los pasos siguientes dejarán de esperar, aunque podrían depender de este trabajo.`);
    if (!await confirmBox(warning, { title: copy(`Skip step ${run.step}`, `Omitir paso ${run.step}`), ok: copy("Skip it", "Omitir"), danger: true })) return;
    if (!onProject(p) || !box.isConnected) return;
    await api(`/api/project/${p.id}/chat-skip`, { step: run.step, skip_revision: plan.skip_revision }); await chatRefresh(p.id); }, "mini secondary"));
  if (run.status === "waiting") {
    if (run.waiting_for.length) box.append(el("span", "for step " + run.waiting_for.join(", "), "muted"));
    for (const b of run.blockers) { const row = el("span", null, "plan-blocker"); row.append(el("span", `needs first: ${b.title} (${b.state.toLowerCase().replace(/_/g, " ")})`, "muted")); if (b.start) row.append(start(b.start, "Start it")); if (b.retry) row.append(start(b.retry, "Retry it", true)); box.append(row); }
  }
  return box;
}
function skippedSteps(prog) {
  return (prog?.steps || []).filter(s => s.status === "skipped").map(s => s.step);
}
function planFooter(p, prog) {
  const box = el("div", null, "plan-progress " + prog.state);
  const skipped = skippedSteps(prog);
  if (prog.state === "done" && skipped.length) {
    box.append(localText("div", `Partial plan · ${prog.done} finished. Skipped: ${skipped.join(", ")}.`,
      `Plan parcial · ${prog.done} completados. Omitidos: ${skipped.join(", ")}.`, "plan-problems"),
      localText("div", "Review the changes before testing in game.", "Revisa los cambios antes de probarlos en el juego.", "muted"));
  } else if (prog.state === "done") {
    box.append(localText("div", `Done: ${prog.done} of ${prog.total} step${prog.total === 1 ? "" : "s"} finished.`,
      `Plan completado · ${prog.done} de ${prog.total} ${prog.total === 1 ? "paso" : "pasos"}`, "ok-note"),
      localText("div", "The work is ready for review. Completing a plan does not test it in game.",
        "El trabajo está listo para revisar. Completar el plan no prueba los cambios en el juego.", "muted"));
  } else {
    const word = { running: "a step is running", ready: "the next step waits for you: press Start", stopped: "a step stopped; the ones after it wait", waiting: "waiting" }[prog.state] || prog.state;
    box.append(el("div", `${prog.done} of ${prog.total} step${prog.total === 1 ? "" : "s"} finished · ${word}.`, prog.state === "stopped" ? "plan-problems" : "muted"));
  }
  return box;
}
// What the plan said since the user last looked: a toast and a mark on the Chat tab when they are somewhere else.
function chatNews(p, v) {
  const messages = v.messages, prog = v.plan && v.plan.progress;
  const notes = messages.filter((m) => m.meta && m.meta.plan_note), last = notes.length ? notes[notes.length - 1].id : 0, seen = chatState.seen[p.id];
  chatState.seen[p.id] = last; if (seen === undefined || last <= seen) return;
  const tab = document.querySelector('.tab[data-tab="chat"]'), away = (!tab.classList.contains("active") && qs("chat-dock").classList.contains("hidden")) || !isProjectView();
  const fresh = notes.filter((n) => n.id > seen), fabUp = !qs("chat-fab").classList.contains("hidden") && isProjectView();
  if (fabUp) { const m = fresh[fresh.length - 1]; sayBubble(p, m.text.split("\n")[0], m.meta.plan_state === "stopped" ? "bad" : "ok", prog); }   // the button says it
  else for (const m of fresh) toast(m.text.split("\n")[0], m.meta.plan_state === "stopped" ? "bad" : "ok");
  if (away) { tab.classList.add("has-news"); qs("chat-fab").classList.add("has-news"); }
}
// ---- the chat at hand from every tab: one conversation and one message box, shown in the Chat tab or in the small panel ----
// The same elements move between the two places (nothing is duplicated), so files, mentions and the refresh work the same in both.
function syncDock() {
  const tab = document.querySelector(".tab.active"), onChat = !tab || tab.dataset.tab === "chat", want = !inIdeaChat() && !onChat && chatState.dock;
  const target = want ? qs("chat-dock-slot") : document.querySelector(".chat-left"), box = qs("chat-messages");
  if (box.parentNode !== target) { target.append(box, qs("idea-next"), qs("chat-drop")); box.scrollTop = box.scrollHeight; }
  qs("chat-dock").classList.toggle("hidden", !want); qs("chat-fab").classList.toggle("hidden", onChat || want || inIdeaChat());
  if (qs("chat-fab").classList.contains("hidden")) hideBubble();
  if (want || onChat) for (const n of [qs("chat-fab"), document.querySelector('.tab[data-tab="chat"]')]) n.classList.remove("has-news");
  document.body.classList.toggle("dock-open", want); document.body.classList.toggle("fab-on", !qs("chat-fab").classList.contains("hidden"));   // toasts keep clear of both
  if (typeof MapView !== "undefined") MapView.invalidate();   // the map's note steps out from under the panel
}
function openDock(focus) {
  if (inIdeaChat()) document.querySelector('[data-tab="chat"]').click();
  else { chatState.dock = true; hideBubble(); syncDock(); }
  if (focus) qs("chat-text").focus();
}
// The button has a little life: it shows what the coordinator or a worker is doing, and says the news itself instead of a toast.
function fabState(v) { const prog = v.plan && v.plan.progress; qs("chat-fab").dataset.state = v.thinking ? "thinking" : prog && (prog.state === "running" || prog.busy) ? "working" : ""; }
let bubbleTimer = 0;
function hideBubble() { clearTimeout(bubbleTimer); qs("chat-bubble").classList.add("hidden"); document.body.classList.remove("bubble-on"); }
function sayBubble(p, text, tone, prog) {
  const box = qs("chat-bubble"), fab = qs("chat-fab"); box.replaceChildren(); box.className = "chat-bubble " + (tone || "");
  const words = btn(text, () => openDock(true), "bubble-text"); words.title = "Open the chat"; box.append(words);
  const ready = prog && !p.dispatching && !prog.busy && prog.steps.find((s) => s.status === "ready");
  if (ready && tone !== "bad" && canDispatch(ready.start)) box.append(btn(`Start step ${ready.step}`, async () => { hideBubble(); jobNotice(await api(`/api/project/${p.id}/dispatch`, { task: ready.start }), `Step ${ready.step} is running.`); await chatRefresh(p.id); }, "mini primary"));
  const x = btn("×", () => hideBubble(), "tag-x"); x.setAttribute("aria-label", "Dismiss"); box.append(x);
  fab.classList.remove("hop"); void fab.offsetWidth; fab.classList.add("hop");   // one small hop to catch the eye
  document.body.classList.add("bubble-on"); clearTimeout(bubbleTimer); bubbleTimer = setTimeout(hideBubble, 12000);
}
function dockStatus(p, v) {
  const box = qs("chat-dock-status"), plan = v.plan, prog = plan && plan.progress; box.replaceChildren();
  if (p.job?.queued) return box.append(localText("span", ...queueLabel(p.job)));
  if (v.thinking) return box.append("thinking…");
  if (prog) {
    const skipped = skippedSteps(prog);
    if (skipped.length) box.append(localText("span", `Plan · ${prog.done} finished, ${skipped.length} skipped`,
      `Plan · ${prog.done} completados, ${skipped.length} omitidos`));
    else box.append(prog.state === "done" ? `plan done: ${prog.done} of ${prog.total}` : `plan: ${prog.done} of ${prog.total} steps` + (prog.state === "stopped" ? " · a step stopped" : prog.state === "running" ? " · running" : ""));
    const ready = prog.steps.find((s) => s.status === "ready");
    if (ready && !prog.busy && canDispatch(ready.start)) box.append(btn(`Start step ${ready.step}`, async () => { jobNotice(await api(`/api/project/${p.id}/dispatch`, { task: ready.start }), `Step ${ready.step} is running.`); await chatRefresh(p.id); }, "mini primary"));
  } else if (plan?.removal) box.append(localText("span", "Review the removal in chat.", "Revisa la eliminación en el chat."));
  else if (plan && plan.steps && plan.steps.length) box.append("a plan is ready: open the chat to launch it");
}
// ---- dragging things of the page onto the chat points at them (the same as Send to chat) ----
const DRAG_TYPE = "application/x-blockminion";
function dragToChat(node, what) {
  if (inIdeaChat()) return;
  node.draggable = true; node.classList.add("to-chat"); node.title = (node.title ? node.title + " · " : "") + "Drag onto the chat to point at it";
  node.addEventListener("dragstart", (ev) => { ev.dataTransfer.setData(DRAG_TYPE, JSON.stringify(what)); ev.dataTransfer.setData("text/plain", what.card ? "@" + what.card + " " : what.task.title); ev.dataTransfer.effectAllowed = "copy"; document.body.classList.add("dragging-to-chat"); });
  node.addEventListener("dragend", () => document.body.classList.remove("dragging-to-chat"));
}
const carriesOurs = (ev) => !!(ev.dataTransfer && [...(ev.dataTransfer.types || [])].includes(DRAG_TYPE));
function dropOnChat(ev) {
  if (!carriesOurs(ev)) return false; ev.preventDefault(); document.body.classList.remove("dragging-to-chat");
  let what; try { what = JSON.parse(ev.dataTransfer.getData(DRAG_TYPE)); } catch (e) { return true; }
  if (what && what.card) chatPoint([String(what.card)]); else if (what && what.task && what.task.id) chatPointTask(what.task, "This task stopped. What went wrong, and what do we do?");
  return true;
}
// ---- pointing at cards: @card_id in the message (the server reads the same mentions from the text; chat.mentions) ----
const MENTION = /(^|[^A-Za-z0-9_@./])@([A-Za-z0-9_][A-Za-z0-9_:\-]*)/g;
const mentionCards = { pid: null, at: 0, list: [], folders: [] };
const MAX_POINTED = 40;
async function chatCards(pid) {
  if (mentionCards.pid === pid && Date.now() - mentionCards.at < 20000) return mentionCards.list;
  const key = workspaceKeys.get(pid);
  let data; try { data = await api(`/api/project/${pid}/map`); } catch (e) { return mentionCards.pid === pid ? mentionCards.list : []; }
  if (workspaceKeys.get(pid) !== key || selected !== pid) return [];
  const list = (data.cards || []).filter((c) => c.kind !== "tab");
  for (const [id, part] of Object.entries(data.components?.nodes || {})) {
    if (part.parent) list.push({ id, kind: part.kind, parent: part.parent, title: id.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase()) });
  }
  Object.assign(mentionCards, { pid, at: Date.now(), list, folders: mapFolders(data) });
  return list;
}
// The map's folders as the user organised them (and the automatic groups), each with the cards inside it and its subfolders.
// A folder is a shortcut for its cards: picking one writes those cards into the message. Its name is not sent anywhere.
function mapFolders(data) {
  try {
    const index = MapCore.buildIndex(data), tree = MapCore.buildTree(index, MapCore.normMeta(data.meta), MapCore.inferTags(index)), out = [];
    for (const f of tree.folders.values()) {
      if (f.id === MapCore.ROOT || !f.total) continue; const ids = [];
      for (const fid of MapCore.descendants(tree, f.id)) { const d = tree.folders.get(fid); for (const id of d.features.concat(d.refs)) if (!ids.includes(id)) ids.push(id); }
      out.push({ folder: true, id: f.id, title: f.name, where: MapCore.pathLabel(tree, f.parent), ids });
    }
    return out;
  } catch (e) { return []; }
}
const titleSlug = (c) => String(c.title || "").toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
function resolveMention(cards, word) { word = word.replace(/[:\-]+$/, ""); const w = word.toLowerCase(); return cards.find((c) => c.id === word) || cards.find((c) => c.id.toLowerCase() === w) || cards.find((c) => titleSlug(c) === w) || null; }
function mentionsIn(cards, text) { const out = [], seen = new Set(); for (const m of String(text || "").matchAll(MENTION)) { const c = resolveMention(cards, m[2]); if (c && !seen.has(c.id)) { seen.add(c.id); out.push(c); } } return out; }
// Under the box, while typing: what the message points at, so the user sees it was understood before sending.
async function renderChatPoints() {
  if (inIdeaChat()) return drawPoints(selected, []);
  const pid = selected, text = qs("chat-text").value; if (!text.includes("@")) return drawPoints(pid, []);
  const cards = await chatCards(pid); if (selected !== pid || qs("chat-text").value !== text) return;
  drawPoints(pid, mentionsIn(cards, text));
}
function drawPoints(pid, found) {
  const box = qs("chat-points"); box.replaceChildren(); if (!found.length && !chatState.tasks.length) return;
  box.append(localText("span", "Pointing at:", "Menciones:", "muted")); for (const c of found.slice(0, 14)) box.append(cardChip(pid, c));
  if (found.length > 14) box.append(el("span", `+${found.length - 14} more`, "muted"));
  for (const t of chatState.tasks) box.append(taskChip(t, () => { chatState.tasks = chatState.tasks.filter((x) => x.id !== t.id); renderChatPoints(); }));
}
function taskChip(t, onRemove) {
  const chip = el("span", null, "task-chip " + String(t.state || "").toLowerCase()); chip.dataset.task = t.id; chip.title = t.id;
  chip.append(el("small", "task"), el("span", t.title || t.id), el("small", String(t.state || "").toLowerCase().replace(/_/g, " ")));
  if (onRemove) { const x = btn("×", onRemove, "tag-x"); x.setAttribute("aria-label", "Stop pointing at this task"); chip.append(x); }
  return chip;
}
// Point at a task (a step that stopped, a failed task): the coordinator is told how it ended and where its log is.
function chatPointTask(task, suggestion) {
  if (inIdeaChat()) { openDock(true); return; }
  if (!chatState.tasks.some((t) => t.id === task.id)) chatState.tasks.push({ id: task.id, title: task.title, state: task.state });
  const ta = qs("chat-text"); if (!ta.value.trim() && suggestion) ta.value = suggestion;
  openDock(true); ta.selectionStart = ta.selectionEnd = ta.value.length; renderChatPoints(); toast("The coordinator will be told how that task ended. Send when ready.", "ok");
}
function cardChip(pid, c) {
  const b = btn("", () => {
    document.querySelector('[data-tab="map"]').click();
    setTimeout(() => { if (lastProject?.id === pid) openCard(lastProject, c.parent || c.id); }, 0);
  }, "card-chip " + c.kind);
  b.append(el("span", c.title || c.id), el("small", c.kind === "custom" ? "feature" : c.kind));
  b.title = `@${c.id} · ` + copy("show it on the map", "ver en el mapa");
  return b;
}
// The list that opens while an @word is being typed. Arrow keys move, Enter or Tab picks, Escape closes.
const mentionPop = { open: false, items: [], at: 0, start: 0 };
function closeMention() { mentionPop.open = false; qs("chat-mention").classList.add("hidden"); }
async function updateMention() {
  if (inIdeaChat()) return closeMention();
  const ta = qs("chat-text"), pid = selected, upto = ta.value.slice(0, ta.selectionStart), m = /(^|[^A-Za-z0-9_@./])@([A-Za-z0-9_:\-]*)$/.exec(upto);
  if (!m) return closeMention();
  const q = m[2].toLowerCase(), cards = await chatCards(pid); if (selected !== pid || ta.value.slice(0, ta.selectionStart) !== upto) return;
  const rank = (c) => { const id = c.id.toLowerCase(), t = String(c.title || "").toLowerCase(); return (id.startsWith(q) || t.startsWith(q) ? 0 : t.split(/[\s_]+/).some((w) => w.startsWith(q)) ? 1 : id.includes(q) || t.includes(q) ? 2 : 9) + (c.kind === "vanilla" ? 3 : 0); };
  const folderRank = (f) => { const t = f.title.toLowerCase(); return q && t.startsWith(q) ? 0.5 : q && t.includes(q) ? 2.5 : 9; };   // folders show once something is typed
  const items = cards.map((c) => [rank(c), c]).concat(mentionCards.folders.map((f) => [folderRank(f), f])).filter(([r]) => r < 9).sort((a, b) => a[0] - b[0] || (a[1].title || a[1].id).localeCompare(b[1].title || b[1].id)).slice(0, 8).map(([, c]) => c);
  if (!items.length) return closeMention();
  Object.assign(mentionPop, { open: true, items, at: 0, start: upto.length - m[2].length - 1 }); drawMention();
}
function drawMention() {
  const box = qs("chat-mention"); box.replaceChildren(); box.classList.remove("hidden");
  mentionPop.items.forEach((c, i) => { const row = btn("", () => pickMention(i), "mention-row" + (i === mentionPop.at ? " on" : "")); row.setAttribute("role", "option"); row.setAttribute("aria-selected", String(i === mentionPop.at)); row.append(el("span", c.title || c.id, "r-title"), el("span", c.folder ? `folder${c.where ? " in " + c.where : ""} · its ${c.ids.length} card${c.ids.length === 1 ? "" : "s"}` : `@${c.id} · ${c.kind === "custom" ? "feature" : c.kind}`, "r-where")); box.append(row); });
}
function pickMention(i) {
  const ta = qs("chat-text"), c = mentionPop.items[i]; if (!c) return; const end = ta.selectionStart, before = ta.value.slice(0, mentionPop.start), after = ta.value.slice(end);
  if (c.folder && c.ids.length > MAX_POINTED) toast(`${c.title} has ${c.ids.length} cards: the first ${MAX_POINTED} were added.`, "");
  const word = (c.folder ? c.ids.slice(0, MAX_POINTED).map((id) => "@" + id).join(" ") : "@" + c.id) + " ";
  ta.value = before + word + after.replace(/^ /, ""); ta.focus(); ta.selectionStart = ta.selectionEnd = before.length + word.length; closeMention(); renderChatPoints();
}
// From anywhere in the page (the map's Send to chat): put the cards in the message being written and bring the chat forward.
function chatPoint(ids) {
  const ta = qs("chat-text"), have = new Set([...ta.value.matchAll(MENTION)].map((m) => m[2])), add = ids.filter((id) => !have.has(id)).map((id) => "@" + id);
  if (add.length) ta.value = (ta.value && !/\s$/.test(ta.value) ? ta.value + " " : ta.value) + add.join(" ") + " ";
  openDock(true); ta.selectionStart = ta.selectionEnd = ta.value.length; renderChatPoints();   // the chat comes to the user: they stay where the card is
  toast(ids.length === 1 ? "Added to your message. Say what you want from it." : `${ids.length} cards added to your message. Say what you want from them.`, "ok");
}
const fileSize = (n) => (n >= 1e6 ? (n / 1e6).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1e3)) + " KB");
// One attached file as the chat shows it: a picture is a thumbnail that opens large; anything else is a named chip that downloads it.
function chatFileChip(pid, f, onRemove) {
  const chip = el("div", null, "chat-file " + f.kind); chip.dataset.id = f.id;
  if (f.kind === "image") { const img = el("img"); img.src = fileUrl(pid, f.path); img.alt = f.name; img.onclick = () => openLightbox(img.src, f.name); chip.append(img); }
  else { const a = el("a", f.kind === "pdf" ? "PDF" : "TXT", "chat-file-kind"); a.href = fileUrl(pid, f.path); a.download = f.name; a.title = "Download " + f.name; chip.append(a); }
  chip.append(el("span", f.name, "chat-file-name"), el("small", fileSize(f.bytes), "muted"));
  if (onRemove) { const x = btn("×", onRemove, "tag-x"); x.setAttribute("aria-label", "Remove " + f.name); chip.append(x); }
  return chip;
}
function renderChatFiles() {
  if (visibleChat?.pid === selected && lastProject?.id === selected && visibleChat.provider === runtimeId)
    chatConsent(lastProject, visibleChat.v);
  const box = qs("chat-files"), pid = selected, key = workspaceKeys.get(pid); box.replaceChildren();
  for (const f of chatState.files) box.append(chatFileChip(pid, f, async () => {
    if (workspaceKeys.get(pid) !== key) return;
    const out = await api(`/api/project/${pid}/chat-detach`, { id: f.id });
    if (chatState.pid === pid && workspaceKeys.get(pid) === key) { chatState.files = out.waiting; renderChatFiles(); }
  }));
  if (chatState.busy) box.append(el("div", `Attaching ${chatState.busy} file${chatState.busy === 1 ? "" : "s"}…`, "muted"));
}
// Files are uploaded one by one as soon as they are chosen, dropped or pasted; the server decides what each one is by its bytes.
async function chatAttach(fileList) {
  if (inIdeaChat()) return toast(copy("Attachments are available after generation.", "Podrás adjuntar archivos después de generar el mod."));
  if (!acceptsFiles()) return toast(copy("Attachments require Claude Code.", "Para adjuntar archivos elige Claude Code."), "bad");
  const provider = runtimeId;
  const pid = selected, files = [...(fileList || [])]; if (!pid || !files.length) return;
  const key = workspaceKeys.get(pid);
  const lim = chatState.limits || { per_message: 6, binary_bytes: 4e6, text_bytes: 1e6 };
  for (const file of files) {
    if (provider !== runtimeId || !acceptsFiles() || selected !== pid) break;
    if (chatState.files.length + chatState.busy >= lim.per_message) { toast(`A message carries at most ${lim.per_message} files.`, "bad"); break; }
    if (file.size > lim.binary_bytes) { toast(`${file.name} is too large (${fileSize(file.size)}): at most ${fileSize(lim.binary_bytes)}.`, "bad"); continue; }
    chatState.busy++; renderChatFiles();
    try {
      const data_base64 = await readBase64(file);
      if (selected !== pid || workspaceKeys.get(pid) !== key) break;
      const out = await api(`/api/project/${pid}/chat-attach`, { provider, name: file.name, data_base64 });
      if (selected === pid && workspaceKeys.get(pid) === key) chatState.files.push(out);
    }
    catch (e) { toast(`${file.name}: ${e.message}`, "bad"); }
    if (chatState.pid !== pid || workspaceKeys.get(pid) !== key) break;
    chatState.busy--; renderChatFiles();
  }
}

// Before generation the conversation belongs to SPEC. Saving a message is local.
// Starting the interpreter is a separate, explicit choice and never approves the result.
const coordinatorPlaceholder = qs("chat-text").placeholder;
const briefLabels = {
  summary:["What to include", "Qué incluir"],
  exclude:["What to leave out", "Qué dejar fuera"],
  sample:["What to try first", "Qué probar primero"],
  criteria:["How to tell it works", "Cómo saber si funciona"],
  omitted:["For later", "Para después"]
};

function briefSummary(request) {
  const list = el("dl", null, "creator-summary");
  for (const [key, label] of Object.entries(briefLabels)) {
    const value = key === "omitted" ? request.omitted?.join("\n") : request[key];
    if (value) list.append(localText("dt", ...label), el("dd", value));
  }
  return list;
}

function editPlanButton(p, editor) {
  const button = localButton("Edit plan", "Editar plan", async () => {
    if (!onProject(p) || !sameWorkspace(p) || !button.isConnected || chatState.sending.has(p.id)) return;
    const content = el("div", null, "brief-editor"), inputs = {};
    const targets = editor.targets || [], choices = [];
    if (targets.length) {
      const group = el("fieldset");
      group.append(localText("legend", "Keep in this version", "Incluir en esta versión"),
        localText("span", "Uncheck a feature to leave it for later.", "Desmarca una función para dejarla para después.", "dlg-help"));
      for (const text of targets) {
        const label = el("label"), check = el("input");
        check.type = "checkbox"; check.checked = true;
        choices.push(check);
        label.append(check, el("span", text));
        group.append(label);
      }
      content.append(group);
    }
    for (const key of ["summary", "exclude", "sample", "criteria"]) {
      const label = el("label", null, "dlg-field");
      const input = inputs[key] = el("textarea");
      input.name = key; input.maxLength = 1200; input.value = editor.fields[key] || "";
      input.rows = key === "summary" ? 3 : 2;
      input.required = key === "summary";
      if (!input.required) localize(input, "Optional", "Opcional", "placeholder");
      label.append(localText("span", ...briefLabels[key], "dlg-label"), input);
      content.append(label);
    }
    let custom = false;
    inputs.summary.oninput = () => { custom = true; };
    for (const check of choices) check.onchange = () => {
      if (!custom) inputs.summary.value = choices.every(c => c.checked) ? editor.fields.summary
        : targets.filter((_, i) => choices[i].checked).join("\n");
    };
    const issue = el("span", null, "dlg-help");
    issue.setAttribute("role", "status");
    content.append(issue);
    const omitted = () => choices.flatMap((c,i) => c.checked ? [] : [i]);
    const fields = () => Object.fromEntries(Object.entries(inputs).map(([k, node]) => [k, node.value.trim()]));
    const canSubmit = () => {
      const values = fields(), omit = omitted();
      const length = Object.values(values).join("").length + omit.reduce((n, i) => n + targets[i].length + 3, 0);
      if (choices.length && omit.length === choices.length) localize(issue, "Keep at least one feature.", "Conserva al menos una función.");
      else if (!values.summary) localize(issue, "Describe what to include.", "Describe qué incluir.");
      else if (values.summary.length > 1200 || length > 3800) localize(issue, "Shorten the summary or notes to fit one message.", "Acorta el resumen o las notas para que quepan en un mensaje.");
      else {
        localize(issue, "", "");
        return !!omit.length || Object.keys(values).some(key => values[key] !== editor.fields[key]);
      }
      return false;
    };
    const approved = isIdea(p) && p.spec_state === "APPROVED";
    const notice = approved ? copy("Saving reopens this draft for approval.", "Guardar vuelve a abrir este borrador para su aprobación.")
      : copy("You’ll review the revised plan before starting.", "Revisarás el plan actualizado antes de empezar.");
    const message = copy("Save locally. Send later to request a revision. ", "Guarda en este equipo. Envía después para pedir una revisión. ") + notice;
    let failure = "";
    while (onProject(p)) {
      // Reuse the original controls and revision on rejection. Never rebase unsaved fields onto a newer plan.
      const stale = !sameWorkspace(p) || visibleChat?.v.editor?.revision !== editor.revision;
      const wrapper = el("div");
      if (failure) wrapper.append(el("p", failure, "dlg-error"));
      wrapper.append(content);
      if (stale) {
        for (const input of Object.values(inputs)) input.readOnly = true;
        for (const choice of choices) choice.disabled = true;
        await formBox({title:copy("Your unsaved edits", "Tus cambios sin guardar"), content:wrapper, review:true,
          message:copy("The plan changed. Copy any edits you want to keep before closing.",
            "El plan cambió. Copia los cambios que quieras conservar antes de cerrar."),
          ok:copy("Close", "Cerrar"), hideCancel:true});
        return;
      }
      if (!await formBox({title:copy("Edit plan", "Editar plan"), content:wrapper, canSubmit, review:true, message,
        ok:copy("Save edits", "Guardar cambios"), cancel:copy("Cancel","Cancelar")})) return;
      if (!onProject(p)) return;
      if (!sameWorkspace(p) || visibleChat?.v.editor?.revision !== editor.revision) continue;
      if (chatState.sending.has(p.id)) {
        failure = copy("Wait for the current message before saving.", "Espera a que termine el envío para guardar.");
        continue;
      }
      try {
        await api("/api/project/" + p.id + "/chat-brief", {revision:editor.revision, fields:fields(), omit:omitted(),
          language:document.documentElement.lang});
        if (onProject(p) && sameWorkspace(p)) toast(copy("Edits saved locally.", "Cambios guardados en este equipo."), "ok");
        return;
      } catch (error) {
        failure = error.message;
      } finally {
        await chatRefresh(p.id);
      }
    }
  }, "secondary");
  button.id = "edit-plan";
  button.disabled = !!p.dispatching;
  return button;
}

function approveDraftButton(p, editor) {
  const button = localButton("Approve plan", "Aprobar plan", async () => {
    if (!onProject(p) || !sameWorkspace(p) || !button.isConnected || chatState.sending.has(p.id)) return;
    try {
      await api("/api/project/" + p.id + "/chat-approve-draft",
        {revision:editor.revision, spec_revision:editor.spec_revision});
    } finally {
      await chatRefresh(p.id);
    }
  }, "primary");
  button.id = "approve-draft";
  return button;
}

function sendBriefButton(p, view) {
  const button = localButton("Send edits", "Enviar cambios", async () => {
    const input = qs("chat-text");
    if (!onProject(p) || !sameWorkspace(p) || !button.isConnected || visibleChat?.v !== view ||
        visibleChat.provider !== runtimeId || qs("chat-send").disabled) return;
    if (input.value || chatState.tasks.length || chatState.busy || chatState.files.length || view.pending_attachments) {
      selectChatPane("chat-messages");
      toast(copy("Use Send in chat to include your message or files.", "Usa Enviar en el chat para incluir tu mensaje o tus archivos."));
      input.focus(); return;
    }
    input.value = copy("Revise this plan using my saved edits.", "Revisa este plan con mis cambios guardados.");
    await submitChat();
  }, "primary");
  button.id = "send-plan-edits";
  button.setAttribute("aria-describedby", "brief-send-notice");
  return button;
}

function showIdeaActions(p) {
  const box = qs("idea-next"), tid = p.id + ":SPEC";
  const state = p.tasks.find(t => t.id === tid)?.state;
  const busy = p.dispatching || state === "RUNNING" || state === "LEASED";
  const retry = ["FAILED", "BLOCKED", "CANCELLED"].includes(state);
  const note = el("p"); note.setAttribute("role", "status"); box.replaceChildren(note);
  qs("chat-send").disabled = busy || chatState.sending.has(p.id);
  if (p.job?.queued) {
    localize(note, "Your idea is saved and waiting in the queue.", "Tu idea está guardada y en cola.");
    box.append(localButton("Open Activity", "Abrir Actividad", () => goTo(p.id, {tab:"activity"})));
    return;
  }
  if (busy) {
    localize(note, "Working on this project… Your messages are saved.", "Trabajando en este proyecto… Tus mensajes están guardados.");
    return;
  }
  const editor = visibleChat?.pid === p.id && visibleChat.v.editor?.spec_revision === p.spec_revision
    ? visibleChat.v.editor : null;
  if (p.spec_state === "APPROVED") {
    localize(note, "You approved this plan. You can generate the mod from Activity or revise your idea below.", "Plan aprobado. Puedes generar el mod desde Actividad o cambiar tu idea abajo.");
    box.append(localButton("Open Activity", "Abrir Actividad", () => goTo(p.id, {tab: "activity"}), "primary"));
  } else if (retry || p.spec_pending || !state || state === "READY") {
    const error = p.job?.error || (retry && p.runs_all?.find(r => r.task_id === tid)?.error);
    if (retry || error) {
      note.classList.add("bad");
      const detail = error ? "\n" + error : "";
      localize(note, "Couldn’t prepare the plan. Your idea is saved." + detail, "No se pudo crear el plan. Tu idea está guardada." + detail);
    } else localize(note, "Your idea is saved. Add details or get a plan to review.", "Idea guardada. Añade detalles o pide un plan para revisarlo.");
    const action = retry || error ? ["Try again", "Reintentar"] : ["Plan my mod", "Planificar mi mod"];
    box.append(discussionButton(p, tid, retry, action));
  } else if (p.spec.questions?.length) {
    localize(note, "Reply in the chat below.", "Responde en el chat de abajo.");
  } else {
    localize(note, "Check the details in Plan. Approve in Activity when ready.", "Revisa los detalles en Plan y apruébalo en Actividad cuando quieras.");
    if (editor) {
      localize(note, "Review the proposal. Approval saves your choice without starting work.", "Revisa la propuesta. Aprobar guarda tu decisión sin iniciar el trabajo.");
      box.append(approveDraftButton(p, editor));
    }
    box.append(localButton("Review plan", "Revisar plan", () => goTo(p.id, {tab: "spec"}), editor ? "secondary" : "primary"));
  }
  if (editor) box.append(editPlanButton(p, editor));
}

// Provider and revision are captured when consent is shown, never inferred from
// a later refresh. Draft storage and explicit consultations remain separate.
let visibleChat;
const uncertainTurns = new Map();
const chatIssues = new Map();
const acceptsFiles = () => capabilitiesFor().attachments === true && !dispatchBlocked() && !inIdeaChat();
function chatConsent(p, v) {
  const draft = isIdea(p), restricted = capabilitiesFor().attachments !== true;
  const textOnly = restricted && !!(chatState.files.length || v.pending_attachments);
  const busy = !!(p.dispatching || v.thinking || chatState.sending.has(p.id));
  visibleChat = {pid:p.id, provider:runtimeId, revision:v.pending_revision, textOnly, v};
  const scope = qs("chat-scope");
  scope.value = v.creative_scope || "medium";
  scope.disabled = busy || !v.pending_revision;
  scopeHint(scope);
  const send = qs("chat-send"), save = qs("chat-save"), attach = qs("chat-attach");
  attach.classList.toggle("hidden", !acceptsFiles());
  qs("chat-file-input").disabled = !acceptsFiles();
  save.classList.toggle("hidden", !draft);
  save.disabled = busy;
  send.disabled = busy || dispatchBlocked();
  const pending = uncertainTurns.has(p.id);
  localize(send, ...(textOnly ? ["Send text only", "Enviar solo texto"] : pending ? ["Retry send", "Reintentar envío"] : ["Send", "Enviar"]));
  const note = qs("chat-consent");
  note.replaceChildren();
  if (dispatchBlocked()) note.append(localText("span", ...providerBlockMessage(), "bad"));
  else {
    note.append(localText("span", "Send to Coordinator · " + runtimeName() + " · May use quota or incur charges.",
      "Enviar al coordinador · " + runtimeName() + " · Puede consumir cuota o tener coste."));
    if (textOnly) note.append(localText("span",
      "Files stay local. Send just the text or choose Claude Code in Settings to include files.",
      "Los archivos quedan en el proyecto. Envía solo texto o elige Claude Code en Opciones para incluir archivos."));
    else if (restricted && !draft) note.append(localText("span", "Text only. Attachments require Claude Code.",
      "Solo texto. Para adjuntar archivos elige Claude Code."));
    else if (!draft && (chatState.files.length || v.pending_attachments))
      note.append(localText("span", "Includes attached files.", "Incluye los archivos adjuntos."));
  }
  if (v.review?.brief) note.append(localText("span", "Send includes your saved edits.", "Enviar incluye tus cambios guardados."));
  if (draft && p.spec_state === "APPROVED") note.append(localText("span", "Sending changes reopens this draft.",
    "Enviar cambios vuelve a abrir este borrador."));
  const gearAction = qs("gear-edit");
  gearAction.classList.toggle("hidden", draft || !p.update?.key && !p.update?.next_version);
  gearAction.disabled = busy || !!(v.pending_turn || v.review || v.plan && v.plan.progress?.state !== "done");
  gearAction.onclick = () => gearRequest(p).catch(err => toast(err.message, "bad"));
  const warning = qs("chat-warning");
  warning.replaceChildren();
  if (chatIssues.has(p.id)) warning.append(localText("span", ...chatIssues.get(p.id)));
}
function discussionButton(p, tid, retry, labels) {
  const button = localButton(...labels, async () => {
    if (!onProject(p) || !button.isConnected) return;
    if (qs("chat-text").value.trim() || chatState.tasks.length || chatState.busy) {
      toast(copy("Use Send for your new message.", "Usa Enviar para tu nuevo mensaje.")); qs("chat-text").focus(); return;
    }
    await submitChat({task:tid, retry});
  }, "primary");
  button.disabled = p.dispatching || dispatchBlocked() || chatState.sending.has(p.id);
  return button;
}
function showConversationActions(p, v) {
  const box = qs("idea-next"), tid = v.pending_turn;
  const canAsk = !p.job?.queued && tid && ["READY", "FAILED", "BLOCKED"].includes(v.pending_state);
  box.classList.toggle("hidden", !canAsk); box.replaceChildren();
  if (!canAsk) return;
  const retry = v.pending_state !== "READY";
  const note = retry || p.job?.error ? localText("p", "Delivery uncertain. Your message is saved. Retrying may cost money.", "Resultado incierto. El mensaje está guardado. Reintentar puede tener coste.", "bad")
    : localText("p", "Message saved locally. Ask for a plan or add details.", "Mensaje guardado en este equipo. Pide un plan o añade detalles.");
  note.setAttribute("role", "status");
  const ask = discussionButton(p, tid, retry, capabilitiesFor().attachments !== true && v.pending_attachments ? ["Send text only", "Enviar solo texto"] : retry ? ["Try again", "Reintentar"] : ["Ask coordinator", "Consultar al coordinador"]);
  ask.id = "chat-ask";
  box.append(note, ask);
}

qs("chat-scope").onchange = async ({target}) => {
  const p = lastProject, prev = visibleChat;
  if (!p || !onProject(p) || prev?.pid !== p.id || target.disabled || chatState.sending.has(p.id)) return;
  chatState.sending.add(p.id);
  ++chatRequest;
  for (const control of document.querySelectorAll("#chat-send, #chat-save, #chat-scope, #idea-next button")) control.disabled = true;
  localize(qs("chat-scope-hint"), "Saving scope…", "Guardando alcance…");
  try {
    const state = await api(`/api/project/${p.id}/chat-scope`, {
      creative_scope: target.value, revision: prev.revision
    });
    Object.assign(prev.v, state);
  } catch (e) {
    if (onProject(p)) toast(e.message, "bad");
  } finally {
    chatState.sending.delete(p.id);
    if (onProject(p)) {
      if (visibleChat === prev && runtimeId === prev.provider) {
        if (isIdea(p)) showIdeaActions(p);
        else showConversationActions(p, prev.v);
        chatConsent(p, prev.v);
      }
      await chatRefresh(p.id);
    }
  }
};

function chatChoice(m, ta) {
  const {a, b, both, kind} = m.meta.choice;
  const group = el("div", null, "chat-choice"), ships = el("div", null, "choice-ships");
  group.id = "chat-choice";
  group.setAttribute("role", "group");
  group.setAttribute("aria-labelledby", "choice-question");
  if (kind === "optional") group.append(localText("span", "Optional improvement", "Mejora opcional", "choice-note"));
  const more = el("div", null, "choice-actions");
  const answers = { a, b, both: a + " + " + b, other: "" };
  // Keep any typed notes when changing a selection. A click only prepares a reply.
  function selection() {
    return Object.keys(answers).find(k => answers[k] && (ta.value === answers[k] || ta.value.startsWith(answers[k] + "\n")));
  }
  function mark(key) {
    group.dataset.pick = key || "";
    for (const control of group.querySelectorAll("button")) {
      control.setAttribute("aria-pressed", String(control.dataset.answer === key));
    }
  }
  function select(key) {
    if (!group.isConnected || chatState.sending.has(chatState.pid)) return;
    const previous = answers[selection()];
    const current = ta.value;
    const notes = previous ? current.slice(previous.length + 1) : current;
    const value = [answers[key], notes].filter(Boolean).join("\n");
    if (value.length > ta.maxLength) {
      toast(copy("Shorten the message first.", "Acorta el mensaje primero."), "bad"); ta.focus(); return;
    }
    mark(key);
    ta.value = value;
    ta.focus(); ta.setSelectionRange(value.length, value.length);
    ta.dispatchEvent(new Event("input", {bubbles:true}));
  }
  for (const [key, label, asset] of [["a", a, "scout"], ["b", b, "orbiter"]]) {
    const button = el("button", null, "choice-ship");
    button.type = "button"; button.dataset.answer = key;
    button.setAttribute("aria-pressed", "false");
    const img = el("img");
    img.src = `/ship-${asset}.png`; img.alt = "";
    button.append(img, el("strong", key.toUpperCase()), el("span", label));
    button.onclick = () => select(key);
    ships.append(button);
  }
  for (const [key, en, es] of [["both", "Both", "Ambas"], ["other", "Other idea", "Otra idea"]]) {
    if (key === "both" && both !== true) continue;
    const control = localText("button", en, es, "secondary");
    control.type = "button"; control.dataset.answer = key;
    control.setAttribute("aria-pressed", "false");
    control.onclick = () => select(key);
    more.append(control);
  }
  group.append(ships, more, localText("span", "Edit your answer before sending.", "Puedes editar la respuesta antes de enviarla.", "choice-note"));
  mark(selection());
  return group;
}

// The chat polls while workers run. Keep the reader's place without carrying
// disclosures into a different project, turn or candidate.
function disclosures(...roots) {
  const expanded = new Set(roots.flatMap(root =>
    [...root.querySelectorAll("details[open][data-brief]")].map(node => node.dataset.brief)));
  return (key, en, es, content, cls) => {
    const details = el("details", null, "plan-fold " + cls);
    details.dataset.brief = key;
    details.open = expanded.has(key);
    details.append(localText("summary", en, es), content);
    return details;
  };
}

function planSteps(p, plan, prog, fold) {
  const ol = el("ol", null, "plan-steps");
  const runs = new Map(((prog && prog.steps) || []).map((r) => [r.step, r]));
  const actionNames = {modify_model:["Edit model", "Editar modelo"], make_3d:["Create 3D model", "Crear modelo 3D"],
    animate:["Animate","Animar"], change:["Change","Modificar"], feature:["Add feature","Añadir función"], remove:["Remove","Eliminar"],
    research:["Research","Investigar"], art_pass:["Artwork","Arte"]};
  // A proposal can contain incomplete worker data. Keep the comparison usable.
  const list = value => Array.isArray(value) ? value : [];
  const labels = values => list(values).filter(v => typeof v === "string" || Number.isInteger(v));
  const string = value => typeof value === "string" ? value : "";
  for (const s of list(plan.steps)) {
    if (!string(s?.action)) {
      ol.append(localText("li", "Step details unavailable.", "Detalles del paso no disponibles.", "muted"));
      continue;
    }
    const li = el("li"), run = runs.get(s.step);
    li.value = Number.isInteger(s.step) ? s.step : ol.children.length + 1;
    if (run) li.className = "step-" + run.status;
    const action = Object.hasOwn(actionNames, s.action) ? actionNames[s.action] : [s.action, s.action];
    const title = string(s.target) || string(s.card) || labels(s.cards).join(", ") || string(s.title);
    const animations = list(s.anims).filter(a => string(a?.name)).map(a =>
      [a.name, string(a.what), string(a.when)].filter(Boolean).join(" — "));
    const description = string(s.text) || animations.join("; ");
    li.append(localText("b", ...action), el("span", " · " + title));
    if (description) {
      const text = el("div", description, "muted");
      li.append(run ? fold(plan.turn + "/step/" + s.step, "Step details", "Detalles del paso", text, "step-description") : text);
    }
    const files = labels(s.attachments), refs = labels(s.references), uses = labels(s.derived_from);
    if (files.length) li.append(localText("div", `The worker is given your file${files.length === 1 ? "" : "s"}: ${files.join(", ")}`, "Archivos para el agente · " + files.join(", "), "muted plan-files"));
    if (refs.length) li.append(localText("div", `The worker is given the reference sheet${refs.length === 1 ? "" : "s"} of step ${refs.join(", ")}`, "Referencias de los pasos " + refs.join(", "), "muted plan-files"));
    if (uses.length) li.append(localText("div", "Uses " + uses.join(", "), "Usa " + uses.join(", "), "muted"));
    if (run) li.append(planStepRun(p, run, prog.busy || p.dispatching, plan));
    ol.append(li);
  }
  return ol;
}

function gameplayChecks(container, checks, fold, key) {
  if (!Array.isArray(checks)) return;
  const list = el("ul");
  const pair = v => Array.isArray(v) && v.length === 2 && v.every(s => typeof s === "string" && s.trim());
  for (const entry of checks) {
    if (!pair(entry?.why) || !pair(entry?.check)) continue;
    const item = el("li");
    item.append(localText("strong", ...entry.why), " ", localText("span", ...entry.check));
    list.append(item);
  }
  if (list.childElementCount) container.append(fold(key + "/gameplay",
    "What to check in game", "Qué probar en el juego", list, "plan-facts gameplay-checks"));
}

// Choosing a cutoff only prepares a shorter plan. Launch and Test keep their own permissions.
async function chooseSample(sample) {
  const list = el("fieldset", null, "sample-choices");
  list.append(localText("legend", "Where should we pause?", "¿Dónde hacemos la pausa?"));
  if (sample.requested) list.append(el("p", sample.requested, "muted"));
  for (const {through, summary} of sample.options) {
    const row = el("label"), radio = el("input"), text = el("span");
    radio.type = "radio"; radio.name = "sample-end"; radio.value = through;
    text.append(localText("strong", `Through step ${through} of ${sample.total}`,
      `Hasta el paso ${through} de ${sample.total}`), el("span", summary));
    row.append(radio, text); list.append(row);
  }
  const choice = () => list.querySelector("input:checked");
  const ok = await Dlg.show({title:copy("Try a sample first", "Probar una muestra primero"),
    message:copy("Pick a point where you can try the mod. The rest will wait for your approval.",
      "Elige hasta dónde avanzar para probar el mod. El resto esperará tu aprobación."),
    content:list, canSubmit:() => !!choice(), review:true,
    ok:copy("Review sample", "Revisar muestra"), cancel:copy("Cancel", "Cancelar")});
  return ok && choice() ? Number(choice().value) : null;
}

function sampleControls(p, v, fold) {
  const s = v.sample, panel = el("section", null, "plan-sample");
  const busy = () => p.dispatching || v.pending_turn || v.thinking || chatState.sending.has(p.id);
  const current = () => panel.isConnected && onProject(p) && sameWorkspace(p) && !busy();
  const choices = el("div", null, "sample-buttons");
  function control(action, en, es, primary = false) {
    const button = localButton(en, es, async () => {
      if (!current()) return;
      const payload = {action, revision:s.revision};
      if (action === "split") {
        payload.through = await chooseSample(s);
        if (!payload.through) return;
      } else if (action === "accept" || action === "stop") {
        const accept = action === "accept";
        const text = accept ? copy(
          "Confirm you tried this build and want to continue. You’ll review the remaining plan before launching it.",
          "Confirma que probaste esta versión y quieres continuar. Podrás revisar el resto del plan antes de iniciarlo.")
          : copy("Keep the changes made so far and drop the remaining steps from this plan?",
            "¿Conservar los cambios realizados y retirar los pasos pendientes de este plan?");
        if (!await confirmBox(text, {title:copy(en, es), review:true,
          ok:accept ? copy("I tried it, continue", "Lo probé, continuar") : copy("Keep changes", "Conservar cambios"),
          cancel:copy("Cancel", "Cancelar")})) return;
        payload.confirmed = true;
      }
      if (!current()) return;
      for (const b of qs("chat-plan").querySelectorAll("button")) b.disabled = true;
      try { await api(`/api/project/${p.id}/chat-sample`, payload); }
      finally {
        if (onProject(p) && sameWorkspace(p)) {
          await chatRefresh(p.id);
          if (onProject(p) && sameWorkspace(p)) {
            selectChatPane("chat-plan");
            qs("chat-plan").querySelector(".plan-scroll")?.focus({preventScroll:true});
          }
        }
      }
    }, primary ? "mini primary" : "mini secondary");
    button.id = "sample-" + action;
    button.disabled = !!(p.dispatching || v.pending_turn || v.thinking);
    choices.append(button);
  }
  if (s.phase === "choose") {
    if (s.sample_first) panel.append(localText("strong",
      "Choose what to try first. The rest will wait.",
      "Elige qué probar primero. El resto quedará en pausa."));
    else if (s.recommended) panel.append(localText("div", "Want to try part of this plan before making the rest?",
      "¿Quieres probar una parte del plan antes de continuar?"));
    control("split", "Try a sample first", "Probar una muestra primero", s.sample_first);
  } else {
    const guidance = {
      selected:["Launch just this part. The rest will wait.", "Inicia solo esta parte. El resto quedará en pausa."],
      running:["The rest will wait for your approval.", "El resto esperará tu aprobación."],
      build:["Build this sample, then try it with Test.", "Compila la muestra y usa Probar para jugar."],
      ready:["Use Test to try this build before continuing.", "Usa Probar para comprobar esta versión antes de continuar."],
      incomplete:["Some steps were skipped. Review what’s missing before making another plan.",
        "Se omitieron pasos. Revisa lo que falta antes de hacer otro plan."]
    };
    panel.append(localText("strong", `Sample · ${s.through} of ${s.total} steps`,
      `Muestra · ${s.through} de ${s.total} pasos`), localText("div", ...guidance[s.phase]));
    if (s.remaining?.length) {
      const items = el("ul");
      for (const text of s.remaining) items.append(el("li", text));
      panel.append(fold("sample/" + v.plan.turn, "Saved for later", "Para después", items, "plan-facts"));
    }
    if (s.phase === "selected") control("restore", "Restore full plan", "Recuperar plan completo");
    if (s.phase === "ready") control("accept", "Review the rest", "Revisar el resto", true);
    if (["build", "ready", "incomplete"].includes(s.phase)) control("stop", "Stop here", "Terminar aquí");
  }
  if (choices.childElementCount) panel.append(choices);
  return panel;
}

function discardPlanButton(p, v) {
  const revision = v.plan.discard_revision;
  const discard = localButton("Discard plan", "Descartar plan", async () => {
    if (!revision || !discard.isConnected || !onProject(p) || !sameWorkspace(p) || chatState.sending.has(p.id)) return;
    try { await api(`/api/project/${p.id}/chat-discard`, {revision}); }
    finally { await chatRefresh(p.id); }
  }, "secondary");
  discard.disabled = !revision || !!v.pending_turn || !!v.thinking || !!p.dispatching;
  return discard;
}

// Describe the controller's verified target, never a provider's claim about what will be deleted.
function removalPanel(p, v, fold, panel) {
  const {turn, removal: review} = v.plan;
  const body = el("div", null, "plan-brief plan-scroll");
  body.id = "removal-summary";
  const reasons = {
    ownership:["We can’t confirm which files belong only to this recipe. Keep it until its files are verified.",
      "No podemos confirmar qué archivos son exclusivos de esta receta. Consérvala hasta verificarlos."],
    dependency:["Another feature depends on this recipe. Ask the Coordinator to review that connection first.",
      "Otra función depende de esta receta. Pide al coordinador que revise esa relación primero."],
    changed:["The project changed. Review the latest version before trying again.",
      "El proyecto cambió. Revisa la última versión antes de volver a intentarlo."],
    unsafe:["The project files could not be verified. Check the project before continuing.",
      "No se pudieron verificar los archivos. Revisa el proyecto antes de continuar."],
    busy:["Finish the pending work and review this plan again.",
      "Termina el trabajo pendiente y revisa este plan de nuevo."],
    world:["Removing this could affect existing worlds. It will stay in your mod until player data can be protected.",
      "Eliminarlo podría afectar a mundos existentes. Se conservará hasta poder proteger los datos de los jugadores."],
    provider:["Select a coding provider in Settings and review this plan again.",
      "Elige un proveedor de programación en Ajustes y vuelve a revisar el plan."],
    unsupported:["Only tracked recipes and their recipe book unlocks can be removed here.",
      "Aquí solo puedes eliminar recetas registradas y sus desbloqueos en el libro de recetas."]
  };
  const reason = review.provider !== runtimeId ? "provider" : review.blocker;
  const blocked = !!(reason || !turn || !review.recipe || !review.revision || v.pending_turn || v.thinking || p.dispatching);
  if (blocked) {
    body.append(el("strong", review.title || review.card, "plan-result"),
      localText("p", ...(Object.hasOwn(reasons, reason) ? reasons[reason] : reasons.busy), "plan-problems"));
  } else {
    const recipe = removalName(review.recipe);
    const unlock = review.delete.length > 1 || review.edit.length > 0;
    body.append(localText("p",
      unlock ? `Remove the ${recipe} recipe and its recipe book unlock.` : `Remove the ${recipe} recipe.`,
      unlock ? `Eliminar la receta de ${recipe} y su desbloqueo en el libro de recetas.` : `Eliminar la receta de ${recipe}.`, "plan-result"));
    const keep = review.keep.map(removalName).join(", ");
    body.append(localText("p", keep ? "Ingredients stay available · " + keep : "All ingredients stay available.",
      keep ? "Ingredientes que se conservan · " + keep : "Se conservan todos los ingredientes."));
    const files = el("ul");
    for (const path of review.delete) files.append(localText("li", "Remove · " + path, "Eliminar · " + path));
    for (const path of review.edit) files.append(localText("li", "Update · " + path, "Actualizar · " + path));
    body.append(fold("removal/" + review.revision, "File details", "Detalles de archivos", files, "plan-facts"),
      localText("p", "Applied locally. No AI call or build will start.", "Cambio local. No se consultará a la IA ni se iniciará una compilación.", "review-note"));
  }
  const actions = el("div", null, "actions");
  const launch = localButton("Launch removal", "Iniciar eliminación", async () => {
    if (blocked || review.provider !== runtimeId || !launch.isConnected || !onProject(p) ||
        !sameWorkspace(p) || chatState.sending.has(p.id)) return;
    for (const control of actions.children) control.disabled = true;
    let removed = false;
    try {
      await api(`/api/project/${p.id}/chat-remove`, {turn, revision:review.revision});
      removed = true;
    } finally {
      await chatRefresh(p.id);
      if (removed && onProject(p) && sameWorkspace(p) && document.activeElement === document.body) {
        qs("chat-text").focus({preventScroll:true});
      }
    }
  }, "danger");
  launch.id = "chat-launch";
  launch.setAttribute("aria-describedby", body.id);
  launch.disabled = blocked;
  actions.append(launch, discardPlanButton(p, v));
  panel.append(body, actions);
}

function removalName(id) {
  return id.split(":").pop().replaceAll("_", " ").replace(/\b[a-z]/g, c => c.toUpperCase());
}

function planBrief(p, plan, fold, slot) {
  const box = el("div", null, "plan-brief");
  const key = slot + "/" + plan.turn;
  const prog = plan.progress;
  const skipped = skippedSteps(prog);
  const outcomes = plan.outcomes;
  const covered = new Set();
  const valid = Array.isArray(outcomes) && outcomes.length && outcomes.every(item => {
    if (!item || typeof item.summary !== "string" || !item.summary.trim() ||
        !Array.isArray(item.details) || item.details.some(d => typeof d !== "string" || !d.trim()) ||
        !Array.isArray(item.steps) || !item.steps.length) return false;
    for (const n of item.steps) covered.add(n);
    return true;
  }) && plan.steps.every((step, i) => covered.has(step?.step ?? i + 1));
  const result = typeof plan.result === "string" ? plan.result.trim() : "";
  if (valid) {
    outcomes.forEach(({summary, details, steps}, index) => {
      const item = el("div", null, "plan-outcome");
      item.append(el("div", summary, "plan-result"));
      if (steps.some(n => skipped.includes(n))) item.append(localText("div",
        "Incomplete · Part of this change was skipped.", "Incompleto · Se omitió parte de este cambio.", "plan-problems"));
      if (details.length) {
        const facts = el("ul");
        for (const detail of details) facts.append(el("li", detail));
        const more = fold(key + "/fact/" + index, "Details", "Detalles", facts, "plan-facts");
        if (outcomes.length > 1) localize(more.firstChild, "Details · " + summary, "Detalles · " + summary, "aria-label");
        item.append(more);
      }
      box.append(item);
    });
  } else if (result) box.append(el("div", result, "plan-result"));

  if (plan.creator_brief) box.append(fold(key + "/edits", "Your approved edits", "Tus cambios aprobados",
    briefSummary(plan.creator_brief), "plan-facts"));
  gameplayChecks(box, plan.game_design, fold, key);
  const count = plan.steps.length;
  const inProgress = prog && (prog.state !== "done" || prog.steps.some(s => s.status !== "done"));
  const steps = planSteps(p, plan, inProgress ? prog : null, fold);
  const original = valid && result && !outcomes.some(o => o.summary === result) ? el("div", result, "muted") : null;
  // Step controls, blockers, costs and files shared with workers stay visible.
  if (inProgress || (!valid && !result)) {
    if (original) box.append(fold(key + "/original", "Original proposal", "Propuesta original", original, "plan-original"));
    box.append(steps);
  }
  else {
    for (const file of steps.querySelectorAll(".plan-files")) {
      const n = file.parentElement.value;
      const note = el("div", null, "plan-sharing");
      note.append(localText("span", "Step " + n + " · ", "Paso " + n + " · "), file);
      box.append(note);
    }
    const full = fold(key + "/steps", count === 1 ? "View 1 development step" : `View ${count} development steps`,
      count === 1 ? "Ver 1 paso de desarrollo" : `Ver ${count} pasos de desarrollo`, steps, "plan-development");
    if (original) steps.before(original);
    box.append(full);
  }
  if (plan.problems?.length) box.append(localText("div",
    "Cannot run as written: " + plan.problems.join("; ") + " — tell the coordinator.",
    "El plan necesita cambios. Informa al coordinador. " + plan.problems.join("; "), "plan-problems"));
  return box;
}

function reviewBusy(p, view) {
  return !view.review?.revision || !!(view.pending_turn || view.thinking || p.dispatching);
}

function planReview(p, view, fold) {
  const {revision, candidate, brief, conflict, unsent} = view.review;
  const box = el("div", null, "plan-review"), actions = el("div", null, "actions");
  const body = el("div", null, "plan-scroll");
  const busy = reviewBusy(p, view);
  const ready = Array.isArray(candidate?.steps) && candidate.steps.length > 0;
  body.append(localText("div",
    ready ? "Choose a plan to keep. Nothing launches yet." : "Your current plan is saved. Continue in chat or keep this plan.",
    ready ? "Elige el plan que quieres conservar. Aún no se ejecutará nada." : "Tu plan actual está guardado. Continúa en el chat o conserva este plan.", "review-note"));
  if (brief) {
    body.replaceChildren(localText("strong", "Your requested changes", "Cambios solicitados", "review-heading"), briefSummary(brief));
    if (conflict === "workspace") body.append(localText("p",
      "These edits belong to a previous workspace. Discard the edits to continue.",
      "Estos cambios corresponden a otra versión del proyecto. Descártalos para continuar.", "plan-problems"));
    else if (conflict === "excluded") body.append(localText("p",
      "The proposal still includes a cost you excluded or leaves the work unchanged. Ask for a revision in chat.",
      "La propuesta mantiene un coste que excluiste o deja el trabajo sin cambios. Pide una revisión en el chat.", "plan-problems"));
    else if (conflict === "omitted") body.append(localText("p",
      "The proposal still includes a feature you deferred. Ask for another revision in chat.",
      "La propuesta aún incluye una función que dejaste para después. Pide otra revisión en el chat.", "plan-problems"));
    else if (ready) body.append(localText("p",
      "Compare the proposal below with your request. Approval saves this plan. Launch starts work separately.",
      "Compara la propuesta con tu solicitud. Aprobar guarda el plan. Iniciar comienza el trabajo por separado.", "review-note"));
    else if (unsent && !busy) {
      const notice = localText("p",
        "Saved locally. Send edits to " + runtimeName() + " to request a revision. This may use quota or incur charges.",
        "Cambios guardados en este equipo. Envíalos a " + runtimeName() + " para pedir una revisión. Puede consumir cuota o tener coste.", "review-note");
      notice.id = "brief-send-notice";
      body.append(notice);
    } else body.append(localText("p", "Continue in chat to finish the revision.", "Continúa en el chat para terminar la revisión.", "review-note"));
  }
  const current = planBrief(p, view.plan, fold, "current");
  if (ready) {
    const proposed = planBrief(p, candidate, fold, "candidate/" + revision);
    // Keep comparison reachable even when the proposal is several screens long.
    const compare = fold("compare/" + revision, "Compare with current plan", "Comparar con el plan actual", current, "plan-compare");
    body.append(compare, localText("strong", "Revised plan", "Plan revisado", "review-heading"), proposed);
  } else if (brief) body.append(fold("original/" + revision, "Current plan", "Plan actual", current, "plan-compare"));
  else body.append(current);
  box.append(body);
  const decide = async decision => {
    if (busy || !box.isConnected || !onProject(p) || !sameWorkspace(p) || chatState.sending.has(p.id)) return;
    for (const button of actions.children) button.disabled = true;
    try {
      await api(`/api/project/${p.id}/chat-review`, {revision, decision});
      if (onProject(p) && sameWorkspace(p)) toast(decision === "replace"
        ? copy("Revised plan selected.", "Plan revisado seleccionado.")
        : copy("Current plan kept.", "Se conservó el plan actual."), "ok");
    } finally {
      await chatRefresh(p.id);
    }
  };
  if (ready && !conflict) {
    const replace = localButton(...(brief ? ["Approve revision", "Aprobar revisión"] : ["Use revised plan", "Usar plan revisado"]), () => decide("replace"), "primary");
    replace.id = "approve-revision";
    actions.append(replace);
  } else if (brief && unsent && !busy && !conflict && !dispatchBlocked()) actions.append(sendBriefButton(p, view));
  const keep = localButton(...(brief ? ["Discard edits", "Descartar cambios"] : ["Keep current plan", "Conservar plan actual"]), () => decide("keep"), "secondary");
  keep.id = "keep-plan";
  actions.append(keep);
  for (const button of actions.children) button.disabled = busy || chatState.sending.has(p.id);
  box.append(actions);
  return box;
}

function selectChatPane(pane) {
  for (const button of qs("chat-panes").children)
    button.setAttribute("aria-pressed", String(button.getAttribute("aria-controls") === pane));
}
for (const button of qs("chat-panes").children)
  button.onclick = () => selectChatPane(button.getAttribute("aria-controls"));

let chatRequest = 0;
async function renderChat(p) {
  if (selected !== p.id || !isProjectView()) return;
  const box = qs("chat-messages"), planBox = qs("chat-plan"), ta = qs("chat-text"), send = qs("chat-send");
  const request = ++chatRequest, draft = isIdea(p), switching = chatState.pid !== p.id || chatState.workspace !== p.update?.key;
  if (switching) {
    if (chatState.pid && (ta.value || chatState.tasks.length)) chatState.drafts.set(chatState.pid,
      { text: ta.value, start: ta.selectionStart, end: ta.selectionEnd, tasks: chatState.tasks });
    const saved = chatState.drafts.get(p.id);
    ta.value = saved?.text || ""; chatState.drafts.delete(p.id);
    if (saved) ta.setSelectionRange(saved.start, saved.end);
    clearTimeout(chatState.polling); closeMention();
    Object.assign(chatState, { pid: p.id, workspace: p.update?.key, polling: null, files: [], busy: 0, tasks: saved?.tasks || [], dock: false });
    box.replaceChildren(); planBox.replaceChildren(); renderChatFiles(); renderChatPoints();
  }
  if (switching || draft || ta.hasAttribute("data-idea")) {
    selectChatPane("chat-messages");
    qs("idea-next").classList.toggle("hidden", !draft);
    document.querySelector(".chat-right").classList.add("hidden");
  }
  if (switching || visibleChat?.provider !== runtimeId) {
    visibleChat = null; send.disabled = qs("chat-scope").disabled = true;
    qs("chat-save").disabled = true;
    qs("chat-attach").classList.toggle("hidden", draft || !acceptsFiles());
  }
  if (draft) {
    showIdeaActions(p);
    ta.removeAttribute("aria-describedby");
    localize(ta, "Add to your idea", "Añade detalles a tu idea", "aria-label");
    localize(ta, "Add a detail or answer a question…", "Añade un detalle o responde a una pregunta…", "placeholder");
  } else {
    ta.setAttribute("aria-describedby", "chat-help");
    localize(ta, "Message", "Mensaje", "aria-label");
    if (switching || ta.hasAttribute("data-idea")) localize(ta, coordinatorPlaceholder, "Describe un cambio…", "placeholder");
  }
  ta.toggleAttribute("data-idea", draft);
  syncDock();
  const current = () => selected === p.id && request === chatRequest && isProjectView();
  let v; try { v = await api(`/api/project/${p.id}/chat`); }
  catch (e) {
    if (current()) {
      planBox.replaceChildren();
      document.querySelector(".chat-right").classList.add("hidden");
      box.replaceChildren(el("div", e.message, "bad"), localButton("Reload chat", "Recargar chat", () => chatRefresh(p.id)));
    }
    return;
  }
  if (!current()) return;
  const prior = uncertainTurns.get(p.id);
  if (prior && prior.id === v.last_request_id) {
    // The request committed even though its HTTP response was lost. This
    // receipt acknowledges persistence only. Never infer that a call succeeded.
    uncertainTurns.delete(p.id);
    if (!prior.task && ta.value === prior.original) {
      ta.value = "";
      chatState.tasks = chatState.tasks.filter(t => !prior.tasks.includes(t.id));
      closeMention(); renderChatPoints();
    }
    chatIssues.set(p.id, ["Message saved. Check Activity before retrying. Another call may cost money.",
      "Mensaje guardado. Revisa Actividad antes de reintentar. Otra consulta puede tener coste."]);
  }
  chatConsent(p, v);
  if (draft) showIdeaActions(p);
  qs("chat-send").disabled ||= dispatchBlocked();
  renderProgress(p, v.plan || null);
  if (!draft) showConversationActions(p, v);
  const revision = JSON.stringify([p.id, p.update?.key, v.plan?.turn, v.review?.revision, v.review?.candidate?.turn, v.sample?.phase]);
  const unchanged = !switching && planBox.dataset.revision === revision;
  const scroll = planBox.querySelector(".plan-scroll");
  const top = unchanged ? scroll?.scrollTop || 0 : 0, panelTop = unchanged ? planBox.scrollTop : 0;
  const focused = unchanged && planBox.contains(document.activeElement) ? document.activeElement : null;
  const focusedFold = focused?.matches("summary") && focused.parentNode.dataset.brief;
  const revised = !!v.review?.candidate?.steps?.length;
  const label = revised ? ["Revised plan", "Plan revisado"] : ["Current plan", "Plan actual"];
  localize(qs("chat-plan-title"), ...label);
  localize(qs("chat-panes").lastElementChild, ...label);
  planBox.dataset.revision = revision;
  const last = v.messages.at(-1);
  const reply = last && ["coordinator", "interpreter"].includes(last.role) ? String(last.id ?? v.messages.length) : "";
  const incoming = reply && reply !== box.dataset.reply;
  box.dataset.reply = reply;
  if (!v.plan?.steps?.length || incoming) selectChatPane("chat-messages");
  document.querySelector(".chat-right").classList.toggle("hidden", draft || !v.plan?.steps?.length);
  chatState.limits = v.file_limits || chatState.limits; fabState(p.job?.queued ? {} : v); chatNews(p, v); dockStatus(p, v);
  if (!chatState.busy && v.waiting_files) { chatState.files = v.waiting_files; renderChatFiles(); }   // files attached and not sent yet survive a reload
  const stick = box.scrollTop + box.clientHeight >= box.scrollHeight - 8;
  const fold = disclosures(box, planBox);
  box.replaceChildren();
  if (!v.messages.length && !draft) box.append(localText("div", "No messages yet. Try: what you want to add, change or see in the game.", "Aún no hay mensajes. Describe lo que te gustaría añadir, cambiar o ver en el juego.", "placeholder-note"));
  const names = { user: ["You", "Tú"], interpreter: ["Interpreter", "Intérprete"], coordinator: ["Coordinator", "Coordinador"], system: ["BlockMinion", "BlockMinion"] };
  for (const m of v.messages) {
    const text = el("div", m.text, "chat-text");
    if (m.role === "system" && m.meta?.completion) {
      const {done, skipped, checks, model} = m.meta.completion;
      const lines = [`${done} ${done === 1 ? "paso completado" : "pasos completados"}.`];
      if (skipped.length) lines.push("Pasos omitidos · " + skipped.join(", "));
      lines.push("Revisa los cambios. Aún no se han probado en el juego.");
      if (checks.length) lines.push("Qué probar en el juego", ...checks.map(check => "• " + check));
      if (model) lines.push("Revisa la vista previa del modelo en Más → Contenido → Mobs.");
      lines.push("Cuando la compilación esté al día, pulsa Probar. Nada se inicia automáticamente.");
      localize(text, m.text, lines.join("\n"));
    } else if (m.role === "system" && m.meta?.removal) {
      localize(text, m.text, `Se eliminó la receta de ${removalName(m.meta.removal)}. Usa Probar para comprobar el cambio.`);
    } else if (m.role === "system" && m.meta?.brief_saved) {
      localize(text, m.text, "Cambios guardados en este equipo. Envíalos para solicitar una revisión.");
    } else if (m.role === "system" && m.meta?.plan_decision === "keep") {
      localize(text, m.text, "Se conservó el plan actual.");
    } else if (m.role === "system" && m.meta?.plan_decision === "replace") {
      localize(text, m.text, "Se seleccionó el plan revisado. Todavía no ha comenzado la ejecución.");
    } else if (m.role === "system" && m.meta?.gear_edit) {
      localize(text, m.text, m.text.replace(/^Durability ·/, "Durabilidad ·").replace(/^Damage ·/, "Daño ·"));
    } else if (m.role === "system" && /^Draft ready for review\.(?=\s|$)/.test(m.text)) {
      localize(text, m.text, m.text.replace(/^Draft ready for review\./, "Borrador listo para revisar."));
    }
    const d = el("div", null, `chat-msg ${m.role}`);
    const choice = m.meta?.choice;
    const author = choice?.fallback === true ? names.system : names[m.role];
    d.append(localText("div", ...(author || ["Tool", "Herramienta"]), "chat-who"));
    // Only fold a proven duplicate. Extra warnings or questions in a reply stay visible.
    if (m.role === "coordinator" && m.meta?.plan && !choice && m.text.length > 360 &&
        [v.plan, v.review?.candidate].some(plan => plan && !plan.outcomes?.length &&
          plan.result === m.text.trim() && !plan.problems?.length)) {
      d.append(fold("message/" + m.id, "Read full proposal", "Leer propuesta completa", text, "plan-message"));
    } else d.append(text);
    if (draft && ["interpreter", "system"].includes(m.role)) {
      if (m === last && v.editor?.saved) d.append(fold("edits/" + v.editor.revision, "Your requested changes",
        "Cambios solicitados", briefSummary(v.editor.fields), "plan-facts"));
      gameplayChecks(d, m.meta?.game_design, fold, "message/" + m.id);
    }
    if (choice && ["interpreter", "coordinator"].includes(m.role)) {
      if (m === v.messages.at(-1) && !v.thinking) {
        text.id = "choice-question";
        d.append(chatChoice(m, ta));
      } else d.append(el("div", `A · ${choice.a}\nB · ${choice.b}`, "chat-text choice-note"));
    }
    const pointed = (m.meta && m.meta.cards) || [], about = (m.meta && m.meta.tasks) || [];
    if (pointed.length || about.length) { const row = el("div", null, "chat-points sent"); for (const c of pointed.slice(0, 14)) row.append(cardChip(p.id, c)); if (pointed.length > 14) row.append(el("span", `+${pointed.length - 14} more`, "muted")); for (const t of about) row.append(taskChip(t)); d.append(row); }
    const sent = (m.meta && m.meta.attachments) || []; if (sent.length) { const row = el("div", null, "chat-files sent"); for (const f of sent) row.append(chatFileChip(p.id, f)); d.append(row); }
    box.append(d); }
  if (v.thinking && !p.job?.queued) box.append(localText("div", "Coordinator is thinking…", "El coordinador está pensando…", "chat-msg thinking"));
  if (switching || stick || v.thinking) box.scrollTop = box.scrollHeight;
  planBox.replaceChildren();
  if (draft) return;
  const plan = v.plan;
  if (!plan || !plan.steps?.length) {
    planBox.append(localText("div", "No plan yet. When the coordinator has understood enough, the steps appear here: what will be done, in what order, by whom, and what you will have at the end.", "Aún no hay un plan. Cuando el coordinador tenga suficiente información, aquí verás los pasos, quién los hará y qué obtendrás.", "placeholder-note"));
  } else if (v.review) {
    planBox.append(planReview(p, v, fold));
  } else if (plan.removal) {
    removalPanel(p, v, fold, planBox);
  } else {
    const prog = plan.progress;
    const brief = planBrief(p, plan, fold, "current");
    const recommendSample = v.sample?.revision && v.sample.phase === "choose" && v.sample.recommended;
    if (v.sample?.revision) {
      const sample = sampleControls(p, v, fold);
      if (v.sample.phase === "choose" && !recommendSample) brief.append(sample);
      else brief.prepend(sample);
    }
    brief.classList.add("plan-scroll");
    planBox.append(brief);
    const est = v.designer_cost || {}; const coders = plan.steps.filter((s) => ["change", "feature", "art_pass"].includes(s.action)).length, designers = plan.steps.filter((s) => ["make_3d", "animate", "modify_model"].includes(s.action)).length, researchers = plan.steps.filter((s) => s.action === "research").length;
    const n = plan.steps.length;
    const totals = (a,b,c) => [coders && a + " " + coders, designers && b + " " + designers, researchers && c + " " + researchers].filter(Boolean).join(" · ");
    const breakdown = localText("div",
      n + (n === 1 ? " step · " : " steps · ") + totals("Code", "Design", "Research"),
      n + (n === 1 ? " paso · " : " pasos · ") + totals("Código", "Diseño", "Investigación"), "muted");
    (planBox.querySelector(".plan-development") || planBox).append(breakdown);
    if (designers && est.runs) planBox.append(localText("div", "Average design cost $" + est.avg_usd,
      "Coste medio de diseño $" + est.avg_usd, "muted"));
    const acts = el("div", null, "actions");
    const review = plan.run;
    const supportsPlan = () => plan.steps.every(s => capabilitiesFor().actions?.includes(s.action));
    const hook = review?.hook_request;
    const coding = review?.coding === true && review.bounded === true && !!review.revision
      && Number.isInteger(review.max_runs) && review.max_runs > 0 && review.max_runs <= Math.min(n, 12)
      && plan.steps.every(s => ["feature", "change"].includes(s.action));
    const validHook = () => !hook || (coding && plan.launched && review.retry === true && review.fabric_hooks === true
      && capabilitiesFor().fabric_hooks === true && ["common", "client", "both"].includes(hook.side)
      && typeof hook.reason === "string" && hook.reason.trim() && plan.steps.some(s => s.step === review.step));
    const canRun = () => review && validHook() && runtimeId === review.provider && !dispatchBlocked() && !plan.resume_blocked
      && (coding ? capabilitiesFor().coding === "reviewed" && supportsPlan() : !review.coding && !executionBlocked());
    const runPlan = async (button, resume) => {
      const current = () => onProject(p) && button.isConnected && canRun() && !chatState.sending.has(p.id);
      if (!current()) return;
      const ok = resume ? copy("Resume plan", "Reanudar plan") : copy("Run plan", "Ejecutar plan");
      const consent = coding ? {bounded:true, share_source:true, ...(hook ? {hook_side:hook.side} : {})}
        : {max_cost_usd:await askAutopilotBudget(5, review.max_runs, ok, review.minion_limit)};
      if ((!coding && consent.max_cost_usd == null) || !current()) return;
      const started = await api(`/api/project/${p.id}/${resume ? "chat-resume" : "chat-launch"}`, {
        turn: plan.turn, provider: review.provider, plan_revision: plan.launch?.revision,
        automatic: true, run_revision: review.revision, max_runs: review.max_runs, ...consent
      });
      Activity.watch(p.id, started);
      await chatRefresh(p.id);
    };
    if (!coding && canRun()) planBox.append(localText("p",
      "Run this plan and its follow-up tasks. Pauses for decisions or after an hour. Building and testing need separate approval.",
      "Ejecuta el plan y sus tareas derivadas. Se pausa si hace falta una decisión o tras una hora. Compilar y probar requieren otra aprobación.", "muted"));
    if (p.job?.queued && prog) {
      planBox.append(localText("p", ...queueLabel(p.job), "muted"));
    } else if (p.job?.running && p.job.run_revision && prog) {
      planBox.append(runningPlanControls(p, prog));
    } else if (plan.launched && prog) {
      if (plan.launched.automatic && (prog.state === "ready" || (coding && review.retry))) {
        planBox.append(localText("div", `${prog.done} of ${prog.total} steps complete`, `${prog.done} de ${prog.total} pasos completados`, "muted"));
      } else planBox.append(planFooter(p, prog));
      if (plan.resume_blocked || (review && !canRun())) planBox.append(planBlockNote(plan.resume_blocked));
      else if (canRun() && !prog.busy && !p.dispatching && !v.pending_turn) {
        if (coding) planBox.append(codingDisclosure(plan));
        const label = hook ? ["Allow for this step", "Permitir para este paso"]
          : coding && review.retry ? ["Retry and continue", "Reintentar y continuar"] : ["Resume plan", "Reanudar plan"];
        const resume = localButton(...label, () => runPlan(resume, true), "primary");
        resume.id = "chat-resume";
        if (coding) resume.setAttribute("aria-describedby", "coding-disclosure");
        acts.append(resume);
        if (hook) {
          // No run is active while permission is pending. Pausing shares nothing.
          const pause = localButton("Pause", "Pausar", () => {
            const paused = localText("span", "Plan paused.", "Plan en pausa.");
            const show = localButton("Review permission", "Revisar permiso", () => {
              acts.replaceChildren(resume, pause);
              resume.focus();
            }, "secondary");
            acts.replaceChildren(paused, show);
            show.focus();
          }, "secondary");
          acts.append(pause);
        }
      }
    }
    else if (plan.launched) acts.append(el("div", "Launched. Follow the tasks in Now.", "ok-note"));
    else {
      const provider = runtimeId, policy = plan.launch;
      const mediated = policy?.mode === "mediated" && capabilitiesFor().design === "reviewed" && supportsPlan();
      const blocked = !plan.turn || v.pending_turn || policy?.mode === "blocked" || dispatchBlocked(provider)
        || (review && (!canRun() || policy?.mode !== (coding ? "coding" : "direct")))
        || (executionBlocked(provider) && (!(mediated || coding) || !policy?.revision))
        || (policy?.mode === "mediated" && !mediated) || (policy?.mode === "coding" && !coding);
      if (blocked) planBox.append(planBlockNote(v.pending_turn ? "pending" : policy?.reason));
      else if (mediated) planBox.append(localText("p",
        "Review each design before starting it. Check the preview for unintended changes to colors or details.",
        "Revisa cada diseño antes de iniciarlo. Comprueba en la vista previa que los colores y detalles sean correctos.", "muted"));
      if (coding && !blocked) planBox.append(codingDisclosure(plan));
      const label = v.sample?.phase === "selected" ? ["Launch sample", "Iniciar muestra"]
        : recommendSample ? ["Launch full plan", "Iniciar plan completo"]
        : coding ? ["Launch plan", "Iniciar plan"] : ["Launch", "Iniciar"];
      const launch = localButton(...label, async () => {
        if (blocked || provider !== runtimeId || !onProject(p) || !launch.isConnected || chatState.sending.has(p.id)) return;
        if (review) return runPlan(launch, false);
        const out = await api(`/api/project/${p.id}/chat-launch`, {turn: plan.turn, provider, plan_revision: policy?.revision});
        if (!onProject(p) || provider !== runtimeId) return;
        if (mediated && out.first) return openDesignRequest(p, out.first, true);
        const job = !mediated && out.first && await api(`/api/project/${p.id}/dispatch`, { task: out.first, provider });
        jobNotice(job, copy("Plan started. Start each next step here.", "Plan iniciado. Inicia los siguientes pasos aquí."));
        await chatRefresh(p.id);
      }, recommendSample && v.sample.sample_first ? "secondary" : "primary");
      launch.disabled = !!blocked || !!p.dispatching;
      if (coding && !blocked) launch.setAttribute("aria-describedby", "coding-disclosure");
      launch.id = "chat-launch";
      acts.append(launch);
      if (v.editor?.revision && !v.pending_turn && !v.thinking) acts.append(editPlanButton(p, v.editor));
      if (v.sample?.phase !== "selected") acts.append(discardPlanButton(p, v));
    }
    planBox.append(acts);
  }
  const content = planBox.querySelector(".plan-scroll");
  if (content) {
    content.tabIndex = 0;
    content.setAttribute("aria-labelledby", "chat-plan-title");
    content.scrollTop = top;
    planBox.scrollTop = panelTop;
    const restore = focusedFold ? [...planBox.querySelectorAll("details")].find(d => d.dataset.brief === focusedFold)?.firstChild
      : focused && focused === scroll ? content : focused?.id && qs(focused.id);
    if (restore && planBox.contains(restore)) restore.focus({preventScroll:true});
  }
  const working = v.thinking || (p.job?.running && p.job.run_revision) || (plan && plan.progress && (plan.progress.state === "running" || plan.progress.busy));   // while something runs, the panel keeps itself current
  if (working && !chatState.polling) chatState.polling = setTimeout(() => { chatState.polling = null; chatRefresh(p.id); }, 3000);
}
// The chat refreshes on its own (the page-wide refresh waits while the cursor is in a field, and here it always is).
async function chatRefresh(id) {
  if (selected !== id || !isProjectView()) return;
  try {
    const p = await api("/api/project/" + encodeURIComponent(id));
    if (selected !== id || !isProjectView()) return;
    if (fingerprint(p) !== lastFp) await renderProject(p);
    else await renderChat(lastProject);
  } catch (e) {
    if (selected === id) toast(e.message, "bad");
  }
}
// Stable comparisons can start an isolated copy. Only a fresh comparison in
// that copy can commit exact checked IDs. Other messages stay with the coordinator.
function gearComparison(view) {
  const table = el("div", null, "gear-comparison");
  const count = el("span", null, "gear-count");
  count.setAttribute("role", "status");
  const inputs = [];
  const impact = el("p", null, "muted");
  const ids = () => inputs.filter(c => c.checked && !c.disabled).map(c => c.value);
  table.append(count);
  for (const row of view.rows) {
    const line = el("label", null, "gear-row");
    const input = el("input");
    input.type = "checkbox";
    input.value = row.id;
    input.disabled = row.after == null;
    input.checked = !view.ambiguous && !input.disabled;
    inputs.push(input);
    const name = el("span", row.label);
    name.append(el("small", "@" + row.id, "muted"));
    line.append(input, name);
    if (row.after != null) {
      const values = el("strong", row.before + " → " + row.after);
      if (row.rounded) values.append(localText("small", "Rounded", "Redondeado", "muted"));
      line.append(values);
    } else {
      line.append(localText("span", row.before == null ? "Needs review" : row.before + " · No valid change",
        row.before == null ? "Requiere revisión" : row.before + " · Sin cambio válido", "muted"));
    }
    table.append(line);
  }
  if (view.rows.some(r => r.after == null)) table.append(localText("p",
    "Unavailable rows stay unchanged. Check your number or ask the Coordinator to review custom gear.",
    "Las filas no disponibles no cambiarán. Revisa la cifra o pide al coordinador que revise el equipo personalizado.", "muted"));
  table.append(impact);
  function update() {
    const selected = new Set(ids()), rows = view.rows.filter(r => selected.has(r.id));
    const shared = new Set(rows.flatMap(r => r.shared || []).filter(id => !selected.has(id)));
    count.textContent = copy(selected.size + " selected", selected.size + " seleccionados");
    impact.textContent = shared.size ? copy("Same material, unchanged", "Mismo material, sin cambios") +
      " · " + [...shared].map(id => "@" + id).join(", ") : "";
    if (rows.some(r => r.custom)) impact.append(localText("span",
      "Powers that use durability as energy may last longer or run out sooner. Their rules stay the same.",
      "Los poderes que consumen durabilidad pueden durar más o agotarse antes. Sus reglas no cambian."));
  }
  update();
  table.addEventListener("change", update);
  return {table, ids};
}

async function compareGear(p, text, direct = false) {
  const current = () => onProject(p) && sameWorkspace(p);
  const ta = qs("chat-text");
  const original = ta.value;
  const view = await api(`/api/project/${p.id}/gear-preview`, {text});
  if (!current() || ta.value !== original) return true;
  if (!view.matched) {
    if (direct) toast(copy("Try an item name and one number, or ask the Coordinator.",
      "Usa el nombre de un objeto y una cifra o pide ayuda al coordinador."));
    return direct;
  }
  const title = view.stat === "damage" ? copy("Attack damage", "Daño de ataque") : copy("Durability", "Durabilidad");
  if (view.rows.every(row => row.after == null)) {
    await Dlg.show({title, content:gearComparison(view).table, hideCancel:true, ok:copy("Close", "Cerrar")});
    return true;
  }
  if (view.pending || !view.draft && !p.update?.next_version) {
    await noticeBox(view.pending ? copy("Finish pending tasks before editing gear.",
      "Completa las tareas pendientes antes de editar el equipo.") : copy(
      "Build this version first so you can edit a copy without changing the original.",
      "Compila esta versión para editar una copia sin cambiar el original."), {title:copy("Edit gear", "Editar equipo")});
    return true;
  }
  if (!view.draft) {
    if (lastProject?.update?.next_version !== p.update.next_version || qs("update-draft").disabled) return true;
    await qs("update-draft").onclick();
    if (!onProject(p) || !lastProject.update?.key || lastProject.update.base_revision !== p.release.revision) return true;
    // Keep the typed request on cancel, even after entering the fresh draft.
    if (!ta.value) ta.value = original;
    if (direct) gearDrafts.set(p.id, text);
    return compareGear(lastProject, text, true);
  }
  const {table, ids} = gearComparison(view);
  const message = view.ambiguous ? copy("Which items did you mean? Choose the ones to change.",
    "¿Qué objetos quieres cambiar? Selecciona los que correspondan.") : copy(
    "Only checked items in your update draft will change.", "Solo cambiarán los objetos marcados en el borrador.");
  const ok = await Dlg.show({title, message, review:true, content:table,
    canSubmit:() => ids().length > 0, ok:copy("Apply to draft", "Aplicar al borrador"), cancel:copy("Cancel", "Cancelar")});
  if (!ok || !current()) return true;
  await api(`/api/project/${p.id}/gear-apply`, {text, ids:ids(), revision:view.revision, confirmed:true});
  if (current()) {
    if (gearDrafts.get(p.id) === text) gearDrafts.delete(p.id);
    if (ta.value === original && original.trim() === text) {
      ta.value = "";
      closeMention();
      renderChatPoints();
    }
    toast(copy("Draft updated. Use Test to try it.", "Borrador actualizado. Usa Probar para comprobarlo."), "ok");
    selectChatPane("chat-messages");
    await refreshProject(p.id, true);
  }
  return true;
}

// Keep failed and cancelled comparisons separate from a creator's chat draft.
// Cleared when the active workspace changes or the project is removed.
const gearDrafts = new Map();
async function gearRequest(p) {
  const text = await promptBox(copy(
    "Compare damage or durability locally, without using AI. Try “Increase the durability of all shields by 20%” or “Set ruby axe damage to 9”.",
    "Compara daño o durabilidad localmente sin usar IA. Prueba «Aumenta la durabilidad de todos los escudos un 20%» o «Sube el daño de la espada en 2»."),
    gearDrafts.get(p.id) ?? qs("chat-text").value, {title:copy("Edit gear", "Editar equipo"), ok:copy("Compare", "Comparar"), multiline:true});
  if (!text?.trim() || !onProject(p) || !sameWorkspace(p)) return;
  gearDrafts.set(p.id, text.trim());
  await compareGear(p, text.trim(), true);
}

async function submitChat({task, retry, local = false} = {}) {
  const ta = qs("chat-text"), p = lastProject, original = ta.value, text = original.trim(), consent = visibleChat;
  if (!p || !onProject(p) || chatState.sending.has(p.id) || (local ? qs("chat-save") : qs("chat-send")).disabled) return;
  if (!consent || consent.pid !== p.id || consent.provider !== runtimeId) {
    toast(copy("Provider changed. Check it before sending.", "El proveedor cambió. Revísalo antes de enviar."), "bad");
    return chatRefresh(p.id);
  }
  if (chatState.busy) return toast(copy("Wait for files to finish attaching.", "Espera a que se adjunten los archivos."), "bad");
  const files = acceptsFiles() ? chatState.files.map(f => f.id) : [], tasks = chatState.tasks.map(t => t.id);
  if (!task && !text && !files.length && !tasks.length) {
    toast(copy("Say something first", "Escribe un mensaje primero"), "bad"); ta.focus(); return;
  }
  const payload = {provider: consent.provider, revision: consent.revision, text_only: consent.textOnly,
    ...(task ? {task, retry} : {text, attachments:files, tasks})};
  // A saved message advances the conversation revision. That does not make
  // retrying the same intent a new message. The controller checks its receipt.
  const key = JSON.stringify([task || "", text]), prior = uncertainTurns.get(p.id);
  payload.request_id = prior?.key === key ? prior.id :
    Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2,"0")).join("");
  chatState.sending.add(p.id);
  for (const button of document.querySelectorAll("#chat-send, #chat-save, #gear-edit, #chat-scope, #idea-next button, #chat-launch, .plan-review button")) button.disabled = true;
  try {
    if (local && p.spec_state === "APPROVED" && !await confirmBox(copy(
      "Saving this change puts your approved plan back in draft. You’ll review it again before generation.",
      "Guardar el cambio devuelve el plan aprobado a borrador. Tendrás que revisarlo antes de generar el mod."
    ), { title: copy("Edit the approved plan?", "¿Editar el plan aprobado?"), ok: copy("Save change", "Guardar cambio"), cancel: copy("Cancel", "Cancelar") })) return;
    if (!sameWorkspace(p)) return;
    if (!task && !local && !isIdea(p) && !prior && !chatState.files.length && !tasks.length && !consent.v.pending_attachments
        && !consent.v.pending_turn && !consent.v.review && (!consent.v.plan || consent.v.plan.progress?.state === "done")
        && /\b(durability|durabilidad|damage|daño|dano)\b/i.test(text) && /\d/.test(text)) {
      try {
        if (await compareGear(p, text)) return;
      } catch (e) {
        if (onProject(p)) toast(e.message, "bad");
        return;
      }
      if (!onProject(p) || !sameWorkspace(p) || consent.provider !== runtimeId || ta.value !== original) return;
    }
    const out = local ? await api(`/api/project/${p.id}/answer`, {text}) :
      await api(`/api/project/${p.id}/chat-send`, payload);
    if (!sameWorkspace(p)) return;
    if (!local && !out.started && !out.queued && !out.saved) throw new Error("Unknown response");
    uncertainTurns.delete(p.id);
    chatIssues.delete(p.id);
    if (!local && !out.started && !out.queued) chatIssues.set(p.id, [
      "Saved. The result is uncertain. Check the conversation before retrying. Another call may cost money.",
      "Guardado. Resultado incierto. Revisa la conversación antes de reintentar. Otra consulta puede tener coste."]);
    if (chatState.pid === p.id) selectChatPane("chat-messages");
    if (!task && chatState.pid === p.id) {
      if (ta.value === original) ta.value = "";
      chatState.tasks = chatState.tasks.filter(t => !tasks.includes(t.id)); closeMention(); renderChatPoints();
      chatState.files = chatState.files.filter(f => !files.includes(f.id)); renderChatFiles();
    } else if (!task && chatState.drafts.get(p.id)?.text === original) chatState.drafts.delete(p.id);
  } catch (e) {
    if (!sameWorkspace(p)) return;
    if (local || e.rejected) chatIssues.set(p.id, [e.message, e.message]);
    else {
      uncertainTurns.set(p.id, {key, id:payload.request_id, task, original, tasks});
      chatIssues.set(p.id, ["Delivery uncertain. Check the chat before retrying. Another call may cost money.",
        "Envío incierto. Revisa el chat antes de reintentar. Otra consulta puede tener coste."]);
    }
    if (onProject(p)) toast(e.message, "bad");
  } finally {
    if (onProject(p)) ++chatRequest;
    try { if (onProject(p)) await refreshProject(p.id, true); }
    finally {
      chatState.sending.delete(p.id);
      if (onProject(p) && visibleChat?.pid === p.id && visibleChat.provider === runtimeId) {
        const v = visibleChat.v;
        if (isIdea(lastProject)) showIdeaActions(lastProject);
        else showConversationActions(lastProject, v);
        chatConsent(lastProject, v);
        // A reply or a rejected request may have rendered review actions while Send held its lock.
        if (v.review) for (const button of document.querySelectorAll(".plan-review > .actions > button"))
          button.disabled = reviewBusy(lastProject, v);
      }
    }
  }
}
qs("chat-send").onclick = () => submitChat();
qs("chat-save").onclick = () => submitChat({local:true});
qs("chat-text").addEventListener("keydown", (ev) => {
  if (mentionPop.open) {
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") { ev.preventDefault(); const n = mentionPop.items.length; mentionPop.at = (mentionPop.at + (ev.key === "ArrowDown" ? 1 : n - 1)) % n; drawMention(); return; }
    if ((ev.key === "Enter" && !ev.ctrlKey && !ev.metaKey) || ev.key === "Tab") { ev.preventDefault(); pickMention(mentionPop.at); return; }
    if (ev.key === "Escape") { ev.preventDefault(); closeMention(); return; }
  }
  if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) qs("chat-send").click();
});
qs("chat-text").addEventListener("input", () => { updateMention(); renderChatPoints(); });
qs("chat-text").addEventListener("click", () => updateMention());
qs("chat-text").addEventListener("blur", () => setTimeout(() => { if (!qs("chat-mention").contains(document.activeElement)) closeMention(); }, 150));
for (const t of document.querySelectorAll(".tab")) t.addEventListener("click", () => syncDock());
qs("chat-fab").onclick = () => openDock(true);
qs("chat-dock-close").onclick = () => { chatState.dock = false; syncDock(); };
qs("chat-dock-open").onclick = () => document.querySelector('.tab[data-tab="chat"]').click();
qs("chat-attach").onclick = () => qs("chat-file-input").click();
qs("chat-file-input").onchange = async () => { const input = qs("chat-file-input"), picked = [...input.files]; input.value = ""; await chatAttach(picked); };
qs("chat-text").addEventListener("paste", (ev) => { const files = [...((ev.clipboardData && ev.clipboardData.files) || [])]; if (files.length) { ev.preventDefault(); chatAttach(files); } });   // a pasted screenshot becomes a file; pasted text stays text
for (const type of ["dragenter", "dragover"]) qs("chat-drop").addEventListener(type, (ev) => { if (ev.dataTransfer && ([...(ev.dataTransfer.types || [])].includes("Files") || carriesOurs(ev))) { ev.preventDefault(); qs("chat-drop").classList.add("over"); } });
for (const id of ["chat-fab", "chat-dock"]) {   // the button and the panel take what is dragged onto them too
  for (const type of ["dragenter", "dragover"]) qs(id).addEventListener(type, (ev) => { if (carriesOurs(ev)) { ev.preventDefault(); qs(id).classList.add("over"); } });
  qs(id).addEventListener("dragleave", (ev) => { if (!qs(id).contains(ev.relatedTarget)) qs(id).classList.remove("over"); });
  qs(id).addEventListener("drop", (ev) => { qs(id).classList.remove("over"); dropOnChat(ev); });
}
qs("chat-drop").addEventListener("dragleave", (ev) => { if (!qs("chat-drop").contains(ev.relatedTarget)) qs("chat-drop").classList.remove("over"); });
qs("chat-drop").addEventListener("drop", (ev) => { qs("chat-drop").classList.remove("over"); if (dropOnChat(ev)) { ev.stopPropagation(); return; } const files = ev.dataTransfer && ev.dataTransfer.files; if (files && files.length) { ev.preventDefault(); chatAttach(files); } });

// ---------- Hold: how a 3D item sits in the hand, computed from three facts; previews before any build ----------
function holdPanel(p, f) {
  const box = document.createElement("details"); box.className = "hold-panel"; box.dataset.item = f.identifier;
  const h = f.hold || {};
  const STYLE_TEXT = { aim: "pointed at something", wield: "swung or carried upright", carry: "held like any object" };
  box.append(el("summary", h.style ? `How it is held: ${STYLE_TEXT[h.style]} · front ${h.front}${h.size && h.size !== 1 ? ` · size ×${h.size}` : ""}` : "How it is held: not set yet"));
  // 1. what the controller already produced
  const prev = el("div", null, "previews");
  for (const rel of f.hold_previews || []) { const pv = el("div", null, "preview"); const img = el("img"); img.src = fileUrl(p.id, rel); img.alt = rel; pv.append(img, el("small", rel.includes("firstperson") ? "first person (you)" : "third person (others)")); pv.onclick = () => openLightbox(img.src, rel); prev.append(pv); }
  if (!(f.hold_previews || []).length) prev.append(el("div", "No preview yet: set how it is held and press Apply.", "placeholder-note"));
  box.append(el("div", "These pictures are computed from the model, before any build. If they look right here, they look right in the game.", "muted"), prev);
  // 2. one question at a time
  const step = (n, q, help) => { const d = el("div", null, "hold-step"); d.append(el("div", `${n}. ${q}`, "dlg-label"), el("div", help, "muted")); return d; };
  const choice = (name, opts, cur) => { const w = el("div", null, "hold-choices"); for (const [v, label] of opts) { const l = el("label", null, "part-choice"); const r = el("input"); r.type = "radio"; r.name = `${name}-${f.identifier}`; r.value = v; r.checked = v === cur; l.append(r, el("span", " " + label)); w.append(l); } return w; };
  const s1 = step(1, "What kind of thing is it?", "This decides the pose the game uses.");
  const styleC = choice("style", [["aim", "Aimed at something: a gun, a crossbow, a wand"], ["wield", "Swung or carried upright: a sword, an axe, a staff"], ["carry", "Anything else: it is just held"]], h.style || "carry"); s1.append(styleC);
  const s2 = step(2, "Which way does its front point in the model?", "Where the muzzle, blade tip or wand tip points. In Blockbench, −Z is toward you from the front view, +X is to the right, +Y is up. If it comes out backwards, flip the sign.");
  const frontC = choice("front", [["-z", "−Z (toward the front view)"], ["+z", "+Z (away)"], ["+x", "+X (right)"], ["-x", "−X (left)"], ["+y", "+Y (up)"], ["-y", "−Y (down)"]], h.front || "-z"); s2.append(frontC);
  const s3 = step(3, "How big should it be in the hand?", "1 = the computed size. The slider changes only this item; the Advanced panel below changes every item of the same kind.");
  const size = el("input"); size.type = "range"; size.min = "0.5"; size.max = "2"; size.step = "0.05"; size.value = String(h.size || 1); size.className = "hold-size";
  const sizeOut = el("span", `×${Number(size.value).toFixed(2)}`, "mono"); size.oninput = () => { sizeOut.textContent = `×${Number(size.value).toFixed(2)}`; }; s3.append(size, sizeOut);
  const adv = document.createElement("details"); adv.className = "hold-advanced"; adv.append(el("summary", "Advanced: where its top points"));
  const top = el("select"); top.className = "hold-top"; for (const o of ["auto", "+y", "-y", "+x", "-x", "+z", "-z"]) { const op = el("option", o === "auto" ? "auto (from the model)" : o); op.value = o; if (o === (h.top || "auto")) op.selected = true; top.append(op); }
  adv.append(el("div", "Where its sights or its back face. Only needed if it comes out upside down.", "muted"), top);
  const picked = (w) => w.querySelector("input:checked")?.value;
  box.append(s1, s2, s3, adv, btn("Apply", async () => {
    const out = await api(`/api/project/${p.id}/hold`, { item: f.identifier, style: picked(styleC), front: picked(frontC), top: top.value === "auto" ? null : top.value, size: Number(size.value) });
    toast(`Held as ${out.hold.style}, front ${out.hold.front}${out.hold.size ? `, size ×${out.hold.size}` : ""}. Previews updated; F3+T in the game reloads it.`, "ok"); await refreshProject(p.id);
  }, "primary"));
  return box;
}

// Project-wide fine tuning of a hold style: offsets added to the computed pose for every item held that way.
function holdStylePanel(p, data) {
  const box = document.createElement("details"); box.className = "hold-style-panel";
  box.append(el("summary", "Advanced: fine-tune a kind of hold for the whole project"));
  const style = el("select"); style.className = "hs-style"; for (const s of data.all) { const o = el("option", s); o.value = s; style.append(o); }
  const ctx = el("select"); ctx.className = "hs-context"; for (const c of ["thirdperson_righthand", "firstperson_righthand", "ground", "fixed", "head"]) { const o = el("option", c); o.value = c; ctx.append(o); }
  const nums = {}; const row = el("div", null, "hold-row"); row.append(style, ctx);
  for (const key of ["rotation", "translation"]) for (const ax of "xyz") { const i = el("input"); i.type = "number"; i.step = key === "rotation" ? "5" : "0.5"; i.className = `hs-${key}-${ax}`; i.placeholder = `${key[0]}${ax}`; i.style.width = "4.5em"; nums[`${key}-${ax}`] = i; row.append(i); }
  const sc = el("input"); sc.type = "number"; sc.step = "0.05"; sc.className = "hs-scale"; sc.placeholder = "×scale"; sc.style.width = "5em"; row.append(sc);
  const load = () => { const t = ((data.styles || {})[style.value] || {})[ctx.value] || {}; for (const key of ["rotation", "translation"]) "xyz".split("").forEach((ax, i) => { nums[`${key}-${ax}`].value = t[key] ? t[key][i] : ""; }); sc.value = t.scale ?? ""; };
  style.onchange = load; ctx.onchange = load; load();
  row.append(btn("Apply", async () => {
    const tweaks = JSON.parse(JSON.stringify((data.styles || {})[style.value] || {}));
    const t = {}; for (const key of ["rotation", "translation"]) { const v = "xyz".split("").map((ax) => Number(nums[`${key}-${ax}`].value || 0)); if (v.some((x) => x !== 0)) t[key] = v; }
    if (sc.value) t.scale = Number(sc.value);
    if (Object.keys(t).length) tweaks[ctx.value] = t; else delete tweaks[ctx.value];
    const out = await api(`/api/project/${p.id}/hold-style`, { style: style.value, tweaks });
    toast(`${style.value} tuned; ${out.recomputed.length} item(s) recomputed. F3+T in the game reloads them.`, "ok"); await refreshProject(p.id);
  }, "mini"), btn("Reset style", async () => { const out = await api(`/api/project/${p.id}/hold-style`, { style: style.value, tweaks: {} }); toast(`${style.value} back to the computed pose (${out.recomputed.length} item(s)).`, "ok"); await refreshProject(p.id); }, "mini secondary"));
  box.append(el("div", "For when a whole kind (every gun, every sword) needs nudging: pick the kind and the view, then offsets on top of the computed pose: rotation in degrees, position in pixels, and a scale factor. Empty fields change nothing. F3+T in the game reloads.", "muted"), row);
  return box;
}

// ---------- Animate: what it does (designer) and when it plays (coder); the model's shape and texture stay locked ----------
function animatePanel(p, kind, ident, title) {
  const box = document.createElement("details"); box.className = "animate-panel"; box.dataset.target = `${kind}:${ident}`;
  box.append(el("summary", title || "Animate"));
  const key = `ANIMATE:${kind}:${ident}`;
  const existing = executionBlocked() && pendingDesign(p, key);
  const replace = canReplaceAnimation(p, existing);
  if (existing) {
    box.append(replace ? localText("p", "Retry uses the original request and model snapshot.",
      "Reintentar usa la solicitud y la copia del modelo originales.", "muted") :
      localText("p", "Animation request saved.", "Solicitud de animación guardada.", "muted"));
    if (mediatedDesign(p, existing) && (existing.state === "READY" || designRetry(existing))) box.append(designButton(p, existing));
    else box.append(localButton("View tasks", "Ver tareas", () => goTo(p.id, {tab: "tasks"})));
    if (!replace) return box;
    box.append(localText("p", "If the model has changed, describe the animation again below. Saving replaces the failed request and uses the current model.",
      "Si el modelo cambió, describe la animación de nuevo. Al guardar se reemplazará la solicitud fallida y se usará el modelo actual.", "muted"));
  }
  box.append(el("div", "Describe each animation: what it does (the designer animates it; the model's shape and texture stay as they are) and when it plays (a coder makes it play then).", "muted"));
  const rows = el("div", null, "anim-rows"); box.append(rows);
  const addRow = () => {
    const r = el("div", null, "anim-row");
    const field = (label, input) => { const w = el("label", null, "opt-field"); w.append(el("span", label, "dlg-label"), input); return w; };
    const name = el("input"); name.placeholder = "reload, open, roar…"; name.className = "anim-name"; name.maxLength = 24;
    const what = el("textarea"); what.placeholder = "what moves, and how"; what.className = "anim-what"; what.rows = 2; what.maxLength = 800;
    const when = el("input"); when.placeholder = "what happens in the game at that moment"; when.className = "anim-when"; when.maxLength = 300;
    const loopL = el("label", null, "part-choice"); const loop = el("input"); loop.type = "checkbox"; loop.className = "anim-loop"; loopL.append(loop, el("span", " lasts while it happens (loops)"));
    r.append(field("Name (one word)", name), field("What it does", what), field("When it plays", when), loopL);
    if (kind === "item") { const body = el("textarea"); body.placeholder = "optional: arms, torso, head"; body.className = "anim-player"; body.rows = 2; body.maxLength = 800; r.append(field("The player's body during it", body)); }
    rows.append(r);
  };
  addRow();
  const remove = el("input"); remove.placeholder = "clips to remove (names, comma separated), optional"; remove.className = "anim-remove";
  box.append(btn("Add another", () => addRow(), "mini secondary"), remove);
  const submitLabel = replace ? ["Save replacement", "Guardar reemplazo"] : ["Animate", "Animar"];
  box.append(localButton(...submitLabel, async () => {
    const anims = [...rows.querySelectorAll(".anim-row")].map((r) => ({ name: r.querySelector(".anim-name").value.trim(), what: r.querySelector(".anim-what").value.trim(),
      when: r.querySelector(".anim-when").value.trim(), loop: r.querySelector(".anim-loop").checked,
      ...(r.querySelector(".anim-player")?.value.trim() ? { player: r.querySelector(".anim-player").value.trim() } : {}) })).filter((a) => a.name || a.what || a.when);
    const rm = remove.value.split(",").map((x) => x.trim()).filter(Boolean);
    if (!anims.length && !rm.length) throw new Error("Describe at least one animation");
    if (executionBlocked()) return saveDesign(p, key, "animate", { kind, ident, anims, remove: rm }, replace ? existing : null);
    const out = await api(`/api/project/${p.id}/animate`, { kind, ident, anims, remove: rm });
    const steps = (out.plan || []).map((s, i) => `${i + 1}. ${s.role}: ${s.why}`).join("\n");
    const chained = (out.plan || []).length > 1;
    if (await confirmBox((chained ? "Some of these moments do not exist in the code yet, so a coder makes them first and the designer follows:\n\n" : "Saved. ") + steps + "\n\nStart now? Each step is an agent run.",
                         { title: chained ? "Start the plan" : "Start the designer", ok: chained ? "Start the plan" : "Start designer", cancel: "Not now" })) {
      jobNotice(await api(`/api/project/${p.id}/dispatch`, { task: out.first }), chained ? "Coder started; the designer follows when it is done." : "Designer animating…");
    }
    await refreshProject(p.id);
  }, "primary"));
  return box;
}

// ---------- open a model's .bbmodel in the user's Blockbench (mob, 3D item or 3D projectile) ----------
async function openModel(p, which) {
  const out = await api(`/api/project/${p.id}/open-model`, which);
  toast(out.note || `Opening ${out.opened.split(/[\\/]/).pop()} in ${out.app ? "Blockbench" : "the default app"}…`, "ok");
}

// ---------- 3D model for one item ----------
// Opt-in, one item at a time: it costs a designer run, so the dialog says what earlier designer runs cost before anything starts.
async function make3d(p, f) {
  if (executionBlocked()) {
    const [type, route, field] = f.projectile ? ["PROJ3D", "proj3d", "projectile"] :
      f.kind === "block" ? ["BLOCK3D", "block3d", "block"] : ["ITEM3D", "item3d", "item"];
    return requestMediatedModel(p, f.label, type, route, field, f.identifier);
  }
  const est = await api(`/api/project/${p.id}/item3d-estimate`, {});
  const cost = est.runs ? `Your ${est.runs} earlier designer run(s) averaged $${est.avg_usd} and ${est.avg_minutes} min (the most expensive: $${est.max_usd}). A 3D model usually takes more than an icon.`
                        : "There are no earlier designer runs to estimate from yet; a 3D model takes more than an icon.";
  const notes = await formBox({ title: `3D model — ${f.label}`, message: (f.projectile ? `The designer builds a 3D model of ${f.label} that flies nose first; then a coder switches its renderer. `
           : f.kind === "block" ? `The designer builds a 3D model of ${f.label}; in the world it replaces the cube (its item keeps the icon). ` : `The designer builds a 3D model of ${f.label}: in the hand, on the ground and in frames it replaces the flat icon; the inventory keeps the icon. `) + cost,
    fields: [{ name: "notes", label: f.model3d ? "What should change in the current model? (and what should animate when it is used, hits or is drawn)" : "Notes for the designer (optional): how it looks, and what should animate when it is used, hits or is drawn", value: "", multiline: true }], ok: "Ask the designer" });
  if (notes == null) return;
  const out = f.projectile ? await api(`/api/project/${p.id}/proj3d`, { projectile: f.identifier, notes: (notes.notes || "").trim() })
            : f.kind === "block" ? await api(`/api/project/${p.id}/block3d`, { block: f.identifier, notes: (notes.notes || "").trim() })
                           : await api(`/api/project/${p.id}/item3d`, { item: f.identifier, notes: (notes.notes || "").trim() });
  if (await confirmBox("Request saved. Start the designer now?", { title: "Start the designer", ok: "Start designer", cancel: "Not now" })) {
    jobNotice(await api(`/api/project/${p.id}/dispatch`, { task: out.task }), "Designer building the 3D model…");
  }
  await refreshProject(p.id);
}

// ---------- modify an existing model / use your own ----------
// A modification keeps the model and changes only what is asked; the controller refuses the result if it touched a part that
// was not ticked here. Nothing is ticked by default: the designer may only add.
function modifyPanel(p, m) {
  const box = document.createElement("details"); box.className = "modify-panel";
  box.append(el("summary", "Modify this model (keep everything else)"));
  if (m.placeholder || !m.geo) { box.append(el("div", "There is no finished model yet: the first design comes from the designer, or use your own model.", "placeholder-note")); return box; }
  if (m.modification) {
    box.open = true;
    const pend = el("div", null, "modify-pending");
    pend.append(el("span", `Pending: “${m.modification.text}”` + (m.modification.may_change.length ? ` (may change: ${m.modification.may_change.join(", ")})` : " (it only adds)"), "art-ref"));
    if (executionBlocked()) {
      const task = actionableDesigns(p).find(t => t.id === m.task);
      if (task) pend.append(designButton(p, task, "mini primary"));
      else pend.append(localButton("View tasks", "Ver tareas", () => goTo(p.id, {tab: "tasks"})));
    } else pend.append(btn("Run designer", async () => { jobNotice(await api(`/api/project/${p.id}/dispatch`, { task: m.task }), "Designer started on the modification."); await refreshProject(p.id); }, "mini"));
    pend.append(btn("Cancel modification", async () => { await api(`/api/project/${p.id}/model-edit-cancel`, { mob: m.mob }); toast("Modification cancelled. The model stays as it is.", "ok"); await refreshProject(p.id); }, "mini secondary"));
    box.append(pend);
    return box;
  }
  const ta = el("textarea"); ta.placeholder = "What to change, in your words: add a tail, a horn on the forehead, longer claws..."; ta.maxLength = 2000;
  const parts = el("div", null, "modify-parts"); parts.append(el("span", "Parts it may also change (leave all unticked and it only adds; everything unticked is protected)", "dlg-label"));
  for (const b of m.bones || []) { const l = el("label", null, "part-choice"); const c = el("input"); c.type = "checkbox"; c.value = b; l.append(c, el("span", " " + b)); parts.append(l); }
  const go = btn("Modify", async () => {
    const text = ta.value.trim(); if (!text) throw new Error("Write what to change on the model");
    const may_change = [...parts.querySelectorAll("input:checked")].map((c) => c.value);
    const out = await api(`/api/project/${p.id}/model-edit`, { mob: m.mob, text, may_change });
    if (executionBlocked()) return openDesignRequest(p, out.task, true);
    if (await confirmBox("Modification saved. Start the designer now? It works on this model and only on what you asked.", { title: "Start the designer", ok: "Start designer", cancel: "Not now" })) {
      jobNotice(await api(`/api/project/${p.id}/dispatch`, { task: out.task }), "Designer started on the modification.");
    }
    await refreshProject(p.id);
  }, "primary");
  box.append(ta, parts, go);
  return box;
}

const readBase64 = (file) => new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(String(r.result).split(",")[1]); r.onerror = () => rej(new Error("Could not read " + file.name)); r.readAsDataURL(file); });

function ownModelPanel(p, m) {
  const box = document.createElement("details"); box.className = "own-model";
  box.append(el("summary", "Use your own model"));
  box.append(el("div", "A Blockbench model you made or downloaded (.bbmodel, box UV). It replaces this mob's model after the same checks as a designer's model; then you can modify it like any other. No agent runs.", "muted"));
  const bb = el("input"); bb.type = "file"; bb.accept = ".bbmodel,application/json"; bb.className = "own-bbmodel";
  const png = el("input"); png.type = "file"; png.accept = "image/png"; png.className = "own-png";
  const field = (label, input) => { const w = el("label", null, "opt-field"); w.append(el("span", label, "dlg-label"), input); return w; };
  box.append(field(".bbmodel", bb), field("Its texture (PNG), only if it is not inside the .bbmodel", png));
  box.append(btn("Install this model", async () => {
    const f = bb.files && bb.files[0]; if (!f) throw new Error("Choose the .bbmodel file first");
    const body = { mob: m.mob, bbmodel_base64: await readBase64(f) };
    if (png.files && png.files[0]) body.png_base64 = await readBase64(png.files[0]);
    if (!m.placeholder && !await confirmBox(`Replace ${m.label}'s current model with ${f.name}?`, { title: "Use your own model", ok: "Replace" })) return;
    const out = await api(`/api/project/${p.id}/model-import`, body); toast(out.note, "ok"); await refreshProject(p.id);
  }, "secondary"));
  return box;
}

// ---------- drop picker ----------
let pickerState = { catalog: null, selected: new Set(), table: [], onSave: null, pid: null };
const vanillaIcon = (pid, kind, name) => `/api/project/${encodeURIComponent(pid)}/vanilla-texture?kind=${kind}&name=${encodeURIComponent(name)}&token=${encodeURIComponent(token)}`;
const modIcon = (pid, kind, name) => fileUrl(pid, `src/main/resources/assets/${pid}/textures/${kind}/${name}.png`);
function dropIcon(pid, id) {
  if (id.startsWith("minecraft:")) { const n = id.slice(10); const c = pickerState.catalog; const kind = c && c.vanilla.items.includes(n) ? "item" : "block"; return vanillaIcon(pid, kind, n); }
  const n = id.includes(":") ? id.split(":")[1] : id; const c = pickerState.catalog; const kind = c && c.mod.blocks.includes(n) && !c.mod.items.includes(n) ? "block" : "item"; return modIcon(pid, kind, n);
}
async function openPicker(pid, initial, title, onSave) {
  pickerState = { catalog: null, selected: new Set(), table: (initial || []).map(d => typeof d === "string" ? { item: d, count_min: 1, count_max: 1, chance: 1 } : { ...d }), onSave, pid };
  qs("picker-title").textContent = title; qs("picker-search").value = ""; qs("picker").classList.remove("hidden");
  qs("picker-grid").replaceChildren(el("div", "Loading items…", "muted")); renderDropTable();
  try { pickerState.catalog = await api(`/api/project/${pid}/items`); } catch (e) { toast(e.message, "bad"); pickerState.catalog = { mod: { items: [], blocks: [] }, vanilla: { items: [], blocks: [] }, note: e.message }; }
  qs("picker-note").textContent = pickerState.catalog.note || ""; renderPickerGrid();
}
function pickerEntries() {
  const c = pickerState.catalog; if (!c) return [];
  const q = qs("picker-search").value.trim().toLowerCase();
  const all = [...c.mod.items.map(n => ({ id: n, kind: "item", mod: true })), ...c.mod.blocks.map(n => ({ id: n, kind: "block", mod: true })),
               ...c.vanilla.items.map(n => ({ id: "minecraft:" + n, kind: "item" })), ...c.vanilla.blocks.map(n => ({ id: "minecraft:" + n, kind: "block" }))];
  return q ? all.filter(e => e.id.includes(q)) : all;
}
function renderPickerGrid() {
  const grid = qs("picker-grid"); grid.replaceChildren();
  const entries = pickerEntries(); qs("picker-count").textContent = `(${entries.length})`;
  const frag = document.createDocumentFragment();
  for (const e of entries.slice(0, 400)) {
    const d = el("div", null, "pick" + (e.mod ? " mod" : "") + (pickerState.selected.has(e.id) ? " sel" : "")); const img = el("img"); img.loading = "lazy"; img.alt = "";
    img.src = e.mod ? modIcon(pickerState.pid, e.kind, e.id) : vanillaIcon(pickerState.pid, e.kind, e.id.slice(10));
    d.append(img, el("div", e.mod ? e.id + " (mod)" : e.id.slice(10)));
    d.onclick = () => { if (pickerState.selected.has(e.id)) pickerState.selected.delete(e.id); else pickerState.selected.add(e.id); d.classList.toggle("sel"); };
    frag.append(d);
  }
  if (entries.length > 400) frag.append(el("div", `${entries.length - 400} more — refine the search`, "muted"));
  grid.append(frag);
}
function renderDropTable() {
  const t = qs("picker-table"); t.replaceChildren();
  const head = el("div", null, "drop-head"); for (const h of ["", "item", "min", "max", "chance", ""]) head.append(el("span", h)); t.append(head);
  if (!pickerState.table.length) t.append(el("div", "Empty — select items on the left and add them.", "muted"));
  pickerState.table.forEach((d, i) => {
    const row = el("div", null, "drop-row"); const img = el("img"); img.src = dropIcon(pickerState.pid, d.item); img.alt = "";
    const num = (key, min, max, step) => { const inp = el("input"); inp.type = "number"; inp.min = min; inp.max = max; inp.step = step; inp.value = d[key]; inp.oninput = () => { d[key] = Number(inp.value); }; return inp; };
    const x = el("button", "×", "x"); x.type = "button"; x.onclick = () => { pickerState.table.splice(i, 1); renderDropTable(); };
    row.append(img, el("span", d.item, "mono"), num("count_min", 0, 64, 1), num("count_max", 0, 64, 1), num("chance", 0.01, 1, 0.05), x); t.append(row);
  });
}
qs("picker-search").oninput = renderPickerGrid;
qs("picker-add").onclick = () => { for (const id of pickerState.selected) if (!pickerState.table.some(d => d.item === id)) pickerState.table.push({ item: id, count_min: 1, count_max: 1, chance: 1 }); pickerState.selected.clear(); renderPickerGrid(); renderDropTable(); };
qs("picker-cancel").onclick = () => qs("picker").classList.add("hidden");
qs("picker-save").onclick = async () => {
  for (const d of pickerState.table) { if (!(d.count_min <= d.count_max)) return toast(`${d.item}: min must be ≤ max`, "bad"); if (!(d.chance > 0 && d.chance <= 1)) return toast(`${d.item}: chance must be between 0 and 1`, "bad"); }
  try { await pickerState.onSave(pickerState.table.map(d => ({ ...d }))); qs("picker").classList.add("hidden"); } catch (e) { toast(e.message, "bad"); }
};
function dropsSummary(drops) { return drops.length ? drops.map(d => `${d.item} ×${d.count_min}${d.count_max !== d.count_min ? "–" + d.count_max : ""}${d.chance < 1 ? " @" + Math.round(d.chance * 100) + "%" : ""}`).join(", ") : "nothing"; }

let addMobDrops = [];
qs("am-drops-btn").onclick = () => openPicker(selected, addMobDrops, "Drops on death — new mob", async (table) => { addMobDrops = table; qs("am-drops-summary").textContent = dropsSummary(table); });
qs("addmob-form").onsubmit = async (e) => {
  e.preventDefault(); if (!selected) return;
  const drops = addMobDrops;
  try {
    const spawn = qs("am-spawn").checked ? { biomes: qs("am-biomes").value.split(",").map(s => s.trim()).filter(Boolean), weight: Number(qs("am-weight").value), min_group: Number(qs("am-gmin").value), max_group: Number(qs("am-gmax").value) } : null;
    const out = await api(`/api/project/${selected}/add-mob`, { identifier: qs("am-id").value.trim(), label: qs("am-label").value.trim(), behavior: qs("am-behavior").value, body_plan: qs("am-body-plan").value, drops, spawn });
    const desc = qs("am-desc").value.trim();
    if (desc) await api(`/api/project/${selected}/feedback`, { mob: qs("am-id").value.trim(), text: desc }).catch(() => {});
    qs("addmob-form").reset(); addMobDrops = []; qs("am-drops-summary").textContent = "nothing"; closeModal("modal-mob");
    toast(out.tasks ? `Mob added. Files written; the coder registers it (${out.tasks[0]}), then the designer models it.` : "Mob added to the spec (re-approve before generating).", "ok");
    await openProject(selected);
  } catch (err) { toast(err.message, "bad"); }
};
qs("am-label").oninput = () => { if (!qs("am-id").dataset.touched) qs("am-id").value = qs("am-label").value.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 50); };
qs("am-id").oninput = () => { qs("am-id").dataset.touched = "1"; };


// ---------- items & blocks ----------
// ---------- art direction ----------
let artMap = {};
async function loadArt(pid, current) {
  const key = workspaceKeys.get(pid);
  let art;
  try { art = await api(`/api/project/${pid}/art`); } catch (e) { art = {}; }
  if (selected === pid && key === workspaceKeys.get(pid) && (!current || current())) artMap = art;
}
function artLine(a) {
  const wrap = el("div", null, "art-line");
  if (!a) return wrap;
  wrap.append(el("div", a.concept, "art-concept"));
  const tags = el("div", null, "art-tags");
  for (const t of (a.tags || []).slice(0, 8)) tags.append(el("span", t, "art-tag"));
  tags.append(el("span", a.source === "derived" ? "auto from theme" : "written", "art-source " + a.source));
  wrap.append(tags);
  if (a.reference) wrap.append(el("div", "like: " + a.reference, "art-ref"));
  if ((a.avoid || []).length) wrap.append(el("div", "not: " + a.avoid.join(", "), "art-ref art-avoid"));
  return wrap;
}
// kind: item | block | food | mob | set (concept + visual cues) | tool | armor (one piece: its own concept)
async function editArt(pid, kind, identifier, onDone) {
  const a = artMap[`${kind}:${identifier}`] || { concept: "", tags: [], silhouette: "", source: "derived", label: identifier };
  const pieceOnly = kind === "tool" || kind === "armor";
  const fields = [{ name: "concept", label: "What it looks like, and why", multiline: true, rows: 4, value: a.source === "derived" ? "" : a.concept,
                    help: "One or two sentences, concrete: shapes, materials, wear. Empty = derive from the theme." }];
  if (!pieceOnly) fields.push({ name: "tags", label: "Visual cues", multiline: true, rows: 2, value: a.source === "derived" ? "" : (a.tags || []).join(", "),
                                help: "Comma separated, e.g. serrated edge, bone teeth, hammered iron, rust red. Empty = derive from the theme." },
                              { name: "reference", label: "It should resemble", value: a.reference || "", help: "A creature or character the designer cannot see, e.g. the Tank from Left 4 Dead, a vanilla pig." },
                              { name: "avoid", label: "It must NOT look like", value: (a.avoid || []).join(", "), help: "Comma separated, e.g. cartoon, bright saturated colours, stripes. This wins over every default." });
  const out = await formBox({ title: `Art direction: ${a.label || identifier}`, fields, ok: "Save art direction" });
  if (out === null) return;
  const tags = pieceOnly ? [] : (out.tags || "").split(",").map(x => x.trim()).filter(Boolean);
  const avoid = pieceOnly ? [] : (out.avoid || "").split(",").map(x => x.trim()).filter(Boolean);
  await api(`/api/project/${pid}/set-art`, { kind, identifier, concept: out.concept.trim(), tags, silhouette: a.silhouette || "", reference: pieceOnly ? "" : (out.reference || "").trim(), avoid });
  toast("Art direction saved", "ok");
  if (onDone) await onDone();
}

// Search and pages for the items list (sets stay whole; plain items are paged)
const featuresView = { q: "", page: 1, size: 12 };
const featureMatches = (f) => !featuresView.q || `${f.label || ""} ${f.identifier || ""} ${f.kind || ""} ${f.material || ""}`.toLowerCase().includes(featuresView.q);
const pageSlice = (arr) => { const pages = Math.max(1, Math.ceil(arr.length / featuresView.size)); if (featuresView.page > pages) featuresView.page = pages; const s = (featuresView.page - 1) * featuresView.size; return arr.slice(s, s + featuresView.size); };
function drawFeaturesPager(redraw, total) {
  const pager = qs("features-pager"); if (!pager) return; pager.replaceChildren();
  const pages = Math.max(1, Math.ceil(total / featuresView.size)); if (total <= featuresView.size && !featuresView.q) return;
  const from = total ? (featuresView.page - 1) * featuresView.size + 1 : 0, to = Math.min(total, featuresView.page * featuresView.size);
  pager.append(btn("‹", () => { featuresView.page = Math.max(1, featuresView.page - 1); redraw(); }, "mini secondary"),
               el("span", `${from}–${to} of ${total}${featuresView.q ? " matching" : ""}`, "muted"),
               btn("›", () => { featuresView.page = Math.min(pages, featuresView.page + 1); redraw(); }, "mini secondary"));
  pager.querySelector("button").disabled = featuresView.page <= 1; pager.querySelectorAll("button")[1].disabled = featuresView.page >= pages;
}
async function renderFeatures(p) {
  if (!inventoryActive(p)) return;
  const request = ++featuresRequest, current = () => request === featuresRequest && inventoryActive(p);
  const list = qs("features-list"); list.replaceChildren();
  featureCache = [];
  qs("features-pager").replaceChildren();
  qs("sheet-box").classList.add("hidden");
  qs("restore-sprites-btn")?.remove();
  const search = qs("features-search");
  if (featuresView.pid !== p.id || featuresView.key !== p.update?.key) {
    Object.assign(featuresView, {pid: p.id, key: p.update?.key, q: "", page: 1});
    search.value = "";
  }
  search.oninput = null;
  let feats = []; try { feats = await api(`/api/project/${p.id}/features`); } catch (e) { if (current()) list.append(el("p", e.message, "muted")); return; }
  if (!current()) return;
  featureCache = feats.filter(f => !f.made); // Sprite batches are limited to generator-owned items.
  await loadArt(p.id, current);
  if (!current()) return;
  const bar = document.querySelector("#sub-items .add-bar");
  if (bar && !bar.querySelector("#restore-sprites-btn")) { const rb = btn("Restore designer icons", async () => { const out = await api(`/api/project/${p.id}/restore-sprites`, {}); toast(`Restored ${out.installed.length} file(s)${Object.keys(out.rejected || {}).length ? "; rejected: " + Object.keys(out.rejected).join(", ") : ""}. Rebuild to apply.`, "ok"); await openProject(p.id); }, "secondary"); rb.id = "restore-sprites-btn"; bar.append(rb); }
  try { const sheet = await api(`/api/project/${p.id}/contact-sheet`); if (!current()) return; const box = qs("sheet-box"); if (sheet.path) { box.classList.remove("hidden"); qs("sheet-img").src = fileUrl(p.id, sheet.path); qs("sheet-preview").onclick = () => openLightbox(qs("sheet-img").src, "sprites contact sheet"); } else box.classList.add("hidden"); } catch {}
  if (!current()) return;
  const generated = ["SOURCE_GENERATED_UNVERIFIED", "BUILD_PASSED_GAME_UNTESTED", "BUILD_FAILED", "GAME_VERIFIED"].includes(p.status);
  if (generated) {   // Ask: say what you want; a planner turns it into the ordered requests
    const ask = el("div", null, "ask-box"); const ta = el("textarea"); ta.className = "ask-text"; ta.rows = 2; ta.maxLength = 2000;
    ta.placeholder = "What do you want next? In your words: a behaviour, a model, an animation, a fix... A planner turns it into the steps (coder, designer) in the right order.";
    ask.append(el("div", "Ask", "eyebrow"), ta, btn("Plan it", async () => {
      const text = ta.value.trim(); if (!text) throw new Error("Say what you want first");
      const out = await api(`/api/project/${p.id}/ask`, { text });
      if (await confirmBox("The planner reads the project and writes the plan (one agent run); the steps then appear in Now and start in order. Start it?", { title: "Plan it", ok: "Start planner", cancel: "Not now" })) {
        jobNotice(await api(`/api/project/${p.id}/dispatch`, { task: out.task }), "Planner working… the plan's tasks appear in Now.");
      }
      ta.value = ""; await refreshProject(p.id);
    }, "primary"));
    list.append(ask);
  }
  if (generated && feats.some((f) => f.model3d && f.kind !== "block")) {   // at least one 3D item: offer the project-wide hold tuning
    try {
      const styles = await api(`/api/project/${p.id}/hold-styles`);
      if (current()) list.append(holdStylePanel(p, styles));
    } catch (e) { /* the items still render */ }
    if (!current()) return;
  }
  const uploadInput = (onFile) => { const up = el("input"); up.type = "file"; up.accept = "image/png"; up.style.display = "none"; up.onchange = async () => { const file = up.files[0]; if (!file) return; const b64 = await new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(r.result.split(",")[1]); r.onerror = rej; r.readAsDataURL(file); }); try { await onFile(b64); } catch (err) { toast(err.message, "bad"); } up.value = ""; }; return up; };
  const featureRow = (f) => {
    const row = el("div", null, "feature"); const img = el("img"); img.alt = "";
    if (f.texture) img.src = fileUrl(p.id, f.texture); else img.style.visibility = "hidden";
    const mid = el("div"); const nm = el("div", null, "fname"); nm.append(document.createTextNode(f.label), el("span", f.kind, "fk")); mid.append(nm, el("div", `${p.id}:${f.identifier}`, "fid"));
    if (f.made) {
      row.dataset.id = f.identifier;
      localize(nm.lastChild, f.kind, f.kind === "block" ? "bloque" : "objeto");
      dragToChat(nm, {card: f.identifier});
      row.append(img, mid, madeActions(p, f.identifier));
      return row;
    }
    const bits = []; if (f.recipes?.length) bits.push("recipes: " + f.recipes.join(", ")); if (f.drop) bits.push(`drops ${f.drop.item} ${f.drop.count_min}-${f.drop.count_max}`);
    if (f.food) bits.push(`nutrition ${f.food.nutrition} · saturation ${f.food.saturation}` + (f.food.effects?.length ? " · " + f.food.effects.map(e => e.effect.replace("minecraft:", "")).join(", ") : ""));
    if (f.ore) bits.push(`worldgen: ${f.ore.vein_size}-block veins ×${f.ore.veins_per_chunk}/chunk, y ${f.ore.min_y}..${f.ore.max_y}`);
    if (bits.length) mid.append(el("small", bits.join(" · ")));
    mid.append(artLine(artMap[`${f.kind}:${f.identifier}`]));
    const right = el("div", null, "actions"); right.style.marginTop = "0";
    if (f.kind === "block" && !f.ore) right.append(btn("Generate in world", async () => { const spec = await promptBox(`Ore veins for ${f.identifier}: "size count minY maxY [biomes]" — e.g. "9 8 -64 64 overworld"`, "9 8 -64 64 overworld"); if (!spec) return; const [sz, cnt, mn, mx, ...bi] = spec.trim().split(/\s+/); const out = await api(`/api/project/${p.id}/add-ore`, { block: f.identifier, vein_size: Number(sz), veins_per_chunk: Number(cnt), min_y: Number(mn), max_y: Number(mx), biomes: bi.length ? bi : ["overworld"] }); toast(out.generated ? `Worldgen written; the coder registers it (${out.task}) — see Now.` : "Worldgen added to the spec.", "ok"); await openProject(p.id); }, "mini secondary"));
    const up = uploadInput(async (b64) => { const out = await api(`/api/project/${p.id}/set-texture`, { kind: f.kind === "block" ? "block" : "item", identifier: f.identifier, png_base64: b64 }); toast(out.note, "ok"); await openProject(p.id); });
    if (generated && f.can3d) {
      const pending = executionBlocked() && pendingDesign(p, (f.kind === "block" ? "BLOCK3D:" : "ITEM3D:") + f.identifier);
      const label = pending ? ["Saved 3D request", "Solicitud 3D guardada"] :
        f.model3d ? ["3D model…", "Modelo 3D…"] : ["Make it 3D", "Crear en 3D"];
      right.append(localButton(...label, () => make3d(p, f), f.model3d ? "mini secondary" : "mini"));
    }
    if (generated && f.model3d) right.append(btn("Open in Blockbench", () => openModel(p, f.kind === "block" ? { block: f.identifier } : { item: f.identifier }), "mini secondary"));
    if (generated && f.model3d && f.kind === "block") mid.append(animatePanel(p, "block", f.identifier, "Animate this block"));
    if (generated && f.model3d && f.kind !== "block") mid.append(holdPanel(p, f));
    if (generated && f.model3d && f.kind !== "block") {
      right.append(btn("Reinstall", async () => { const out = await api(`/api/project/${p.id}/reinstall-3d`, { item: f.identifier });
        toast(out.anim_task ? `Reinstalled; its actions (${out.actions.join(", ")}) go to a coder: ${out.anim_task}` : "Reinstalled.", "ok"); await refreshProject(p.id); }, "mini secondary"));
      mid.append(animatePanel(p, "item", f.identifier, "Animate this item"));
    }
    right.append(up, btn("Upload icon", () => up.click(), "mini secondary"), btn("Redesign", () => openSpritesDialog([f.identifier]), "mini secondary"), btn("Art", () => editArt(p.id, f.kind, f.identifier, () => openProject(p.id)), "mini secondary"));
    right.append(btn("Rename", async () => { const label = await promptBox("Display name for " + f.identifier + ":", f.label); if (!label || label === f.label) return; const out = await api(`/api/project/${p.id}/rename-feature`, { identifier: f.identifier, label }); toast(out.note || "Renamed.", "ok"); await openProject(p.id); }, "mini secondary"));
    if (!f.material) { if (!generated) right.append(btn("Remove", async () => { if (!await confirmBox(`Remove ${f.identifier} from the spec?`, { title: "Remove from the spec", ok: "Remove", danger: true })) return; await api(`/api/project/${p.id}/remove-feature`, { identifier: f.identifier }); toast("Removed.", "ok"); await openProject(p.id); }, "mini secondary")); else { const nb = btn("Remove", () => {}, "mini secondary"); nb.disabled = true; nb.title = "Removing content after generation needs a coder task (coming later)"; right.append(nb); } }
    dragToChat(nm, { card: f.material || f.identifier });   // a piece of a set points at its set, which is the card
    row.append(img, mid, right); return row;
  };
  // Material sets: one card per material with the set-level actions once, pieces inside.
  const materials = [...new Set(feats.filter(f => f.material).map(f => f.material))];
  const sets = [];
  for (const mat of materials) {
    const pieces = feats.filter(f => f.material === mat); const hasArmor = pieces.some(f => f.kind === "armor");
    const card = el("div", null, "mob"); card.dataset.focus = "set:" + mat; const head = el("div", null, "mob-head"); head.append(el("h4", `${mat} set · ${pieces.length} piece(s)`));
    const acts = el("div", null, "actions"); acts.style.marginTop = "0";
    acts.append(btn("Set art", () => editArt(p.id, "set", mat, () => openProject(p.id)), "mini secondary"));
    card.append(artLine(artMap[`set:${mat}`]));
    if (hasArmor) {
      const helmet = pieces.find(f => f.armor_previews) || pieces.find(f => f.kind === "armor");
      const is3d = pieces.some(f => f.armor_style === "3d");
      head.append(el("span", is3d ? "3D GeckoLib armor" : "textured armor", "pill"));
      if (is3d && executionBlocked()) {
        const pending = pendingDesign(p, "ARMOR3D:" + mat);
        const labels = pending ? ["Saved 3D request", "Solicitud 3D guardada"] : ["Design 3D armor", "Diseñar armadura 3D"];
        acts.append(localButton(...labels, () => requestMediatedModel(p, mat, "ARMOR3D", "armor3d-design", "material", mat), "mini primary"));
      } else if (is3d) acts.append(btn("Design 3D armor", async () => { const notes = await promptBox(`Notes for the designer about the ${mat} 3D armor (silhouette, crest, pauldrons, colours), or leave empty:`, ""); if (notes === null) return; const out = await api(`/api/project/${p.id}/armor3d-design`, { material: mat, notes }); if (await confirmBox(`Task ${out.task} created. Start the designer now? (~$1–2, 3–6 min)`)) { jobNotice(await api(`/api/project/${p.id}/dispatch`, { task: out.task }), "Designer modelling the armor in Blockbench; renders appear here when done."); } await openProject(p.id); }, "mini primary"));
      else acts.append(btn("Design worn armor", async () => { const notes = await promptBox(`Notes for the designer about the ${mat} worn armor (style, motifs, colours), or leave empty:`, ""); if (notes === null) return; const out = await api(`/api/project/${p.id}/armor-design`, { material: mat, notes }); if (await confirmBox(`Task ${out.task} created. Start the designer now? (~$1, 2–4 min)`)) { jobNotice(await api(`/api/project/${p.id}/dispatch`, { task: out.task }), "Designer painting the worn armor; renders appear here when done."); } await openProject(p.id); }, "mini primary"));
      acts.append(btn("Retint worn armor", async () => { const choice = await promptBox(`Worn armor for "${mat}":\n• leave EMPTY = match the icon's colours automatically\n• or type a colour like #2a9d8f`, ""); if (choice === null) return; const payload = choice.trim() ? { material: mat, color: choice.trim() } : { material: mat, match_icon: true }; const out = await api(`/api/project/${p.id}/retint-armor`, payload); toast(out.note, "ok"); await openProject(p.id); }, "mini secondary"));
      for (const layer of ["1", "2"]) { const upA = uploadInput(async (b64) => { const out = await api(`/api/project/${p.id}/set-texture`, { kind: "armor_layer_" + layer, identifier: mat, png_base64: b64 }); toast(out.note, "ok"); await openProject(p.id); }); acts.append(upA, btn(`Upload layer ${layer} (64×32)`, () => upA.click(), "mini secondary")); }
      head.append(acts); card.append(head);
      const previews = (pieces.find(f => f.armor_previews)?.armor_previews) || [];
      if (previews.length) { const pv = el("div", null, "previews"); for (const rel of previews) { const box = el("div", null, "preview"); const img = el("img"); img.src = fileUrl(p.id, rel); img.alt = rel; img.style.width = "140px"; img.style.height = "140px"; box.append(img, el("small", rel.split("/").pop())); box.onclick = () => openLightbox(img.src, rel); pv.append(box); } card.append(pv); }
      else card.append(el("div", "Worn armor: tinted placeholder. Use Design worn armor (designer, renders it worn) or upload your own layers.", "placeholder-note"));
    } else { head.append(acts); card.append(head); }
    for (const f of pieces) card.append(featureRow(f));
    sets.push({pieces, card});
  }
  const plain = feats.filter(f => !f.material);
  if (!plain.length && !materials.length) list.append(el("p", "No items or blocks yet.", "muted"));
  // Filter this refresh's data locally. Keep the editor and hold controls intact.
  let visible = [];
  const redraw = () => {
    if (!current()) return;
    for (const node of visible) node.remove();
    const matches = plain.filter(featureMatches);
    visible = sets.filter(set => set.pieces.some(featureMatches)).map(set => set.card);
    visible.push(...pageSlice(matches).map(featureRow));
    list.append(...visible);
    drawFeaturesPager(redraw, matches.length);
  };
  search.oninput = () => {
    featuresView.q = search.value.trim().toLowerCase();
    featuresView.page = 1;
    redraw();
  };
  if (featuresView.q !== search.value.trim().toLowerCase()) search.oninput();
  else redraw();
  const addForm = qs("addfeature-form");
  addForm.onsubmit = async (e) => {
    e.preventDefault();
    try {
      const variants = [...qs("af-variants").querySelectorAll("input:checked")].map(i => i.value);
      const out = await api(`/api/project/${p.id}/add-feature`, { kind: qs("af-kind").value, label: qs("af-label").value.trim(), identifier: qs("af-id").value.trim(), shape: qs("af-shape").value, color: qs("af-color-hex").value, tool: qs("af-tool").value, mining_level: qs("af-level").value, variants });
      if (qs("af-kind").value === "block" && qs("af-ore").checked) { try { await api(`/api/project/${p.id}/add-ore`, { block: out.identifier, ...oreFromForm() }); } catch (e2) { toast("Block added but worldgen failed: " + e2.message, "bad"); } }
      addForm.reset(); delete qs("af-id").dataset.touched; closeModal("modal-feat"); qs("af-kind").onchange();
      toast(out.generated ? `Added. Files written; the coder registers it (${out.task}) — see Now.` : "Added to the spec. Re-approve before generating.", "ok");
      await openProject(p.id);
    } catch (err) { toast(err.message, "bad"); }
  };
}
let featureCache = [];
function openSpritesDialog(preselect = []) {
  if (!selected) return;
  const pre = new Set(preselect);
  const list = qs("sprites-list"); list.replaceChildren();
  for (const f of featureCache) { const l = el("label"); const c = el("input"); c.type = "checkbox"; c.value = f.identifier; c.checked = pre.has(f.identifier); l.append(c, document.createTextNode(` ${f.label} (${f.kind})`)); list.append(l); }
  const mats = [...new Set(featureCache.filter(f => f.kind === "armor").map(f => f.material))];
  if (mats.length) { list.append(el("div", "Worn-armor layers (64×32, what you see on the body):", "muted")); for (const m of mats) { const l = el("label"); const c = el("input"); c.type = "checkbox"; c.value = m; c.dataset.armor = "1"; c.checked = pre.has("armor:" + m); l.append(c, document.createTextNode(` ${m} armor set`)); list.append(l); } }
  qs("sprites-notes").value = ""; qs("modal-sprites").classList.remove("hidden"); qs("sprites-notes").focus();
}
qs("sprites-btn").onclick = () => openSpritesDialog([]);
qs("sprites-all").onclick = () => { for (const c of qs("sprites-list").querySelectorAll("input")) c.checked = true; };
qs("sprites-none").onclick = () => { for (const c of qs("sprites-list").querySelectorAll("input")) c.checked = false; };
qs("sprites-go").onclick = async () => {
  const identifiers = [...qs("sprites-list").querySelectorAll("input:checked:not([data-armor])")].map(c => c.value);
  const armor = [...qs("sprites-list").querySelectorAll("input:checked[data-armor]")].map(c => c.value);
  if (!identifiers.length && !armor.length) return toast("Pick at least one icon or armor set to redesign", "bad");
  try {
    const out = await api(`/api/project/${selected}/sprites`, { identifiers, notes: qs("sprites-notes").value, armor });
    closeModal("modal-sprites");
    if (await confirmBox(`Redesign ${out.task} created for ${identifiers.length} icon(s)${armor.length ? " + " + armor.length + " armor set(s)" : ""}. Start the designer now?`)) { jobNotice(await api(`/api/project/${selected}/dispatch`, { task: out.task }), "Designer painting… the contact sheet appears in Items when done."); }
    await openProject(selected);
  } catch (err) { toast(err.message, "bad"); }
};
for (const [c, h] of [["mt-color", "mt-color-hex"], ["mt-accent", "mt-accent-hex"], ["fd-color", "fd-color-hex"], ["af-color", "af-color-hex"]]) { qs(c).oninput = () => { qs(h).value = qs(c).value; }; qs(h).oninput = () => { if (/^#[0-9a-fA-F]{6}$/.test(qs(h).value)) qs(c).value = qs(h).value; }; }
qs("mt-color").addEventListener("input", () => { const hex = qs("mt-color").value; const n = parseInt(hex.slice(1), 16); const l = [16, 8, 0].map(s => Math.min(255, ((n >> s) & 255) + Math.round((255 - ((n >> s) & 255)) * 0.35))); const acc = "#" + l.map(x => x.toString(16).padStart(2, "0")).join(""); qs("mt-accent").value = acc; qs("mt-accent-hex").value = acc; });
const MAT_PRESETS = { iron: [250, 6, 2, "iron", 14, "2 6 5 2", 15, 0, 0], diamond: [1561, 8, 3, "diamond", 10, "3 8 6 3", 33, 2, 0], netherite: [2031, 9, 4, "netherite", 15, "3 8 6 3", 37, 3, 0.1] };
qs("mt-preset").onchange = () => { const v = MAT_PRESETS[qs("mt-preset").value]; if (!v) return; [qs("mt-durability").value, qs("mt-speed").value, qs("mt-attack").value, qs("mt-level").value, qs("mt-ench").value, qs("mt-defense").value, qs("mt-adur").value, qs("mt-tough").value, qs("mt-kb").value] = v; };
for (const id of ["mt-durability", "mt-speed", "mt-attack", "mt-level", "mt-ench", "mt-defense", "mt-adur", "mt-tough", "mt-kb"]) qs(id).oninput = () => { qs("mt-preset").value = "custom"; };
qs("mt-label").oninput = () => { if (!qs("mt-id").dataset.touched) qs("mt-id").value = qs("mt-label").value.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 40); };
qs("mt-id").oninput = () => { qs("mt-id").dataset.touched = "1"; };
qs("addmat-form").onsubmit = async (e) => {
  e.preventDefault(); if (!selected) return;
  const checked = (box) => [...qs(box).querySelectorAll("input:checked")].map(i => i.value);
  const defense = qs("mt-defense").value.trim().split(/\s+/).map(Number);
  try {
    const out = await api(`/api/project/${selected}/add-material`, { identifier: qs("mt-id").value.trim(), label: qs("mt-label").value.trim(), ingredient: qs("mt-ingredient").value.trim(),
      tools: checked("mt-tools"), armor: checked("mt-armor"), durability: Number(qs("mt-durability").value), mining_speed: Number(qs("mt-speed").value), attack_damage_bonus: Number(qs("mt-attack").value),
      mining_level: qs("mt-level").value, enchantability: Number(qs("mt-ench").value), armor_defense: defense, armor_durability: Number(qs("mt-adur").value), toughness: Number(qs("mt-tough").value),
      knockback_resistance: Number(qs("mt-kb").value), recipes: qs("mt-recipes").checked, color: qs("mt-color-hex").value, accent: qs("mt-accent-hex").value, armor_style: qs("mt-style").value });
    qs("addmat-form").reset(); delete qs("mt-id").dataset.touched; qs("mt-preset").onchange(); closeModal("modal-mat");
    toast(out.generated ? `Set added. Files written; the coder registers it (${out.task}) — see Now.` : `Set added to the spec (${(out.items || []).length} items). Re-approve before generating.`, "ok");
    await openProject(selected);
  } catch (err) { toast(err.message, "bad"); }
};
qs("fd-label").oninput = () => { if (!qs("fd-id").dataset.touched) qs("fd-id").value = qs("fd-label").value.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 50); };
qs("fd-id").oninput = () => { qs("fd-id").dataset.touched = "1"; };
qs("addfood-form").onsubmit = async (e) => {
  e.preventDefault(); if (!selected) return;
  const effects = qs("fd-effect").value ? [{ effect: qs("fd-effect").value, duration: Number(qs("fd-duration").value), amplifier: Number(qs("fd-amplifier").value), chance: 1.0 }] : [];
  try {
    const out = await api(`/api/project/${selected}/add-food`, { identifier: qs("fd-id").value.trim(), label: qs("fd-label").value.trim(), nutrition: Number(qs("fd-nutrition").value), saturation: Number(qs("fd-saturation").value), effects, always_edible: qs("fd-always").checked, fast: qs("fd-fast").checked, color: qs("fd-color-hex").value });
    qs("addfood-form").reset(); delete qs("fd-id").dataset.touched; closeModal("modal-food");
    toast(out.generated ? `Food added. Files written; the coder registers it (${out.task}) — see Now.` : "Food added to the spec. Re-approve before generating.", "ok");
    await openProject(selected);
  } catch (err) { toast(err.message, "bad"); }
};
qs("af-kind").onchange = () => { const b = qs("af-kind").value === "block"; qs("af-block-row").style.display = b ? "" : "none"; qs("af-ore-row").style.display = b ? "" : "none"; qs("af-variants-row").style.display = b ? "" : "none"; }; qs("af-kind").onchange();
qs("en-label").oninput = () => { if (!qs("en-id").dataset.touched) qs("en-id").value = qs("en-label").value.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 50); };
qs("en-id").oninput = () => { qs("en-id").dataset.touched = "1"; };
qs("ench-form").onsubmit = async (e) => {
  e.preventDefault(); if (!selected) return;
  try {
    const out = await api(`/api/project/${selected}/add-enchantment`, { identifier: qs("en-id").value.trim(), label: qs("en-label").value.trim(), kind: qs("en-kind").value, max_level: Number(qs("en-level").value), items: qs("en-items").value || null, weight: Number(qs("en-weight").value) });
    qs("ench-form").reset(); delete qs("en-id").dataset.touched; closeModal("modal-ench");
    toast(out.generated ? out.note : "Enchantment added to the spec (re-approve before generating).", "ok"); await openProject(selected);
  } catch (err) { toast(err.message, "bad"); }
};
qs("af-ore").onchange = () => { qs("af-ore-fields").style.display = qs("af-ore").checked ? "" : "none"; };
const oreFromForm = () => ({ vein_size: Number(qs("af-ore-size").value), veins_per_chunk: Number(qs("af-ore-count").value), min_y: Number(qs("af-ore-miny").value), max_y: Number(qs("af-ore-maxy").value), biomes: qs("af-ore-biomes").value.split(",").map(s => s.trim()).filter(Boolean), discard_on_air: Number(qs("af-ore-discard").value) });
qs("am-spawn").onchange = () => { qs("am-spawn-row").style.display = qs("am-spawn").checked ? "" : "none"; };
// ---- World-Gen tab ----
async function renderWorldgen(p) {
  const list = qs("wg-list"); if (!list) return; list.replaceChildren();
  let wg; try { wg = await api(`/api/project/${p.id}/worldgen`); } catch (e) { list.append(el("p", e.message, "muted")); return; }
  const section = (title, items, fmt) => { if (!items.length) return; list.append(el("div", title, "eyebrow")); for (const it of items) { const row = el("div", null, "feature"); const mid = el("div"); const nm = el("div", null, "fname"); nm.append(document.createTextNode(it.label || it.identifier || it.block), el("span", title.replace(/s$/, ""), "fk")); mid.append(nm, el("small", fmt(it))); row.append(el("div"), mid); list.append(row); } };
  section("ores", wg.ores, o => `${o.block}: ${o.vein_size}-block veins ×${o.veins_per_chunk}/chunk, y ${o.min_y}..${o.max_y}, ${(o.biomes || []).join(", ")}`);
  section("structures", wg.structures, s => `${s.layers[0][0].length}×${s.layers.length}×${s.layers[0].length} · every ${s.spacing} chunks (min ${s.separation}) · ${(s.biomes || []).join(", ")} · ${s.step.replace("_structures", "")}`);
  section("biomes", wg.biomes, b => `${b.base}-based · temp ${b.temperature} · sky ${b.sky_color}${b.mobs?.length ? " · mobs: " + b.mobs.join(", ") : ""}`);
  section("dimensions", wg.dimensions, d => `${(d.biomes || []).join(", ") || "plains"} · ${d.sky} sky · ${d.noise.replace("minecraft:", "")} · key: ${d.key_item || d.identifier + "_key"}`);
  if (!wg.ores.length && !wg.structures.length && !wg.biomes.length && !wg.dimensions.length) list.append(el("p", "Nothing yet. Ores live on blocks (Items tab); add structures, biomes and dimensions below.", "muted"));
  const checks = (box, ids) => { const b = qs(box); b.replaceChildren(); for (const id of ids) { const l = el("label"); const c = el("input"); c.type = "checkbox"; c.value = id; l.append(c, document.createTextNode(" " + id)); b.append(l); } if (!ids.length) b.append(el("span", "none yet", "muted")); };
  checks("bi-mobs", wg.mobs); checks("dm-biomes", wg.biomes.map(b => b.identifier));
  for (const b of document.querySelectorAll('#sub-worldgen [data-modal]')) { b.disabled = !!wg.generated; b.title = wg.generated ? "After generation, request worldgen as a change on the Map" : ""; }
}
for (const [c, h] of [["bi-sky", "bi-sky-hex"], ["bi-fog", "bi-fog-hex"], ["bi-water", "bi-water-hex"]]) { qs(c).oninput = () => { qs(h).value = qs(c).value; }; qs(h).oninput = () => { if (/^#[0-9a-fA-F]{6}$/.test(qs(h).value)) qs(c).value = qs(h).value; }; }
const slugify = (label, id) => { if (!qs(id).dataset.touched) qs(id).value = qs(label).value.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 50); };
for (const [l, i] of [["st-label", "st-id"], ["bi-label", "bi-id"], ["dm-label", "dm-id"]]) { qs(l).oninput = () => slugify(l, i); qs(i).oninput = () => { qs(i).dataset.touched = "1"; }; }
qs("struct-form").onsubmit = async (e) => {
  e.preventDefault(); if (!selected) return;
  const layers = qs("st-layers").value.replace(/\r/g, "").split(/\n\s*\n/).map(b => b.split("\n").map(r => r.replace(/\s+$/, "")).filter(Boolean)).filter(b => b.length);
  const legend = Object.fromEntries(qs("st-legend").value.split(",").map(s => s.trim()).filter(Boolean).map(kv => { const [k, ...v] = kv.split("="); return [k.trim(), v.join("=").trim()]; }));
  try {
    await api(`/api/project/${selected}/add-structure`, { identifier: qs("st-id").value.trim(), label: qs("st-label").value.trim(), layers, legend, spacing: Number(qs("st-spacing").value), separation: Number(qs("st-sep").value), biomes: qs("st-biomes").value.split(",").map(s => s.trim()).filter(Boolean), step: qs("st-step").value });
    qs("struct-form").reset(); delete qs("st-id").dataset.touched; closeModal("modal-struct"); toast("Structure added to the spec (re-approve before generating).", "ok"); await openProject(selected);
  } catch (err) { toast(err.message, "bad"); }
};
qs("biome-form").onsubmit = async (e) => {
  e.preventDefault(); if (!selected) return;
  try {
    await api(`/api/project/${selected}/add-biome`, { identifier: qs("bi-id").value.trim(), label: qs("bi-label").value.trim(), base: qs("bi-base").value, temperature: Number(qs("bi-temp").value), downfall: Number(qs("bi-down").value), sky_color: qs("bi-sky-hex").value, fog_color: qs("bi-fog-hex").value, water_color: qs("bi-water-hex").value, grass_color: qs("bi-grass").value.trim(), foliage_color: qs("bi-foliage").value.trim(), mobs: [...qs("bi-mobs").querySelectorAll("input:checked")].map(c => c.value) });
    qs("biome-form").reset(); delete qs("bi-id").dataset.touched; closeModal("modal-biome"); toast("Biome added to the spec.", "ok"); await openProject(selected);
  } catch (err) { toast(err.message, "bad"); }
};
qs("dim-form").onsubmit = async (e) => {
  e.preventDefault(); if (!selected) return;
  try {
    await api(`/api/project/${selected}/add-dimension`, { identifier: qs("dm-id").value.trim(), label: qs("dm-label").value.trim(), biomes: [...qs("dm-biomes").querySelectorAll("input:checked")].map(c => c.value), sky: qs("dm-sky").value, noise: qs("dm-noise").value, fixed_time: Number(qs("dm-time").value) });
    qs("dim-form").reset(); delete qs("dm-id").dataset.touched; closeModal("modal-dim"); toast("Dimension added to the spec (a key item comes with it).", "ok"); await openProject(selected);
  } catch (err) { toast(err.message, "bad"); }
};
qs("af-label").oninput = () => { if (!qs("af-id").dataset.touched) qs("af-id").value = qs("af-label").value.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 50); };
qs("af-id").oninput = () => { qs("af-id").dataset.touched = "1"; };

// ---------- activity ----------
function renderRuns(p) {
  const list = qs("runs-list"); list.replaceChildren();
  const runs = (p.runs_all || []).slice().reverse();
  if (!runs.length) { list.append(el("p", "No agent runs yet.", "muted")); return; }
  list.append(el("p", "History of what each worker did and asked for. Anything still pending for you is in the Now panel at the top, as buttons.", "muted"));
  const lastEvidenceAt = Math.max(0, ...(p.evidence || []).map(e => e.created_at));
  for (const r of runs) {
    const card = el("div", null, "run"); card.dataset.run = r.id; const head = el("div", null, "head");
    head.append(el("span", r.state, "state " + r.state), el("b", `${r.role} → ${r.task_id}`), el("small", [r.duration_s != null ? fmtDur(r.duration_s) : "running", r.turns != null ? r.turns + " turns" : null, r.cost_usd != null ? fmtMoney(r.cost_usd) : null, ago(r.created_at)].filter(Boolean).join(" · "), "muted"));
    card.append(head);
    const h = r.handoff;
    if (h) {
      if (h.scope) card.append(el("div", h.scope, "muted"));
      if (h.changed_files?.length) card.append(el("div", "changed: " + h.changed_files.join(", "), "risk"));
      if (h.evidence) card.append(el("div", "evidence claimed: " + h.evidence.level + (h.evidence.pointer ? " — " + h.evidence.pointer : ""), "risk"));
      const asked = (h.needs_user || []).filter((c) => typeof c === "string" && c.trim() && !isToolCommand(c));   // questions in the worker's words; commands are never shown (older runs listed them)
      if (asked.length) {
        const superseded = (r.finished_at || r.created_at) < lastEvidenceAt || r.task_id.endsWith(":SPEC") && p.spec_state === "APPROVED";
        const n = el("div", null, "needs" + (superseded ? " past" : "")); n.append(el("b", superseded ? "The worker asked you (already handled since):" : "The worker asked you:"));
        for (const c of asked) n.append(el("div", c, "asked"));
        const task = (p.tasks || []).find((t) => t.id === r.task_id), latest = !runs.some((o) => o.task_id === r.task_id && (o.created_at || 0) > (r.created_at || 0));
        if (task && latest && canAnswer(task)) n.append(answerForm(p, task));   // the place to answer is where the question is
        card.append(n);
      }
      if (h.risks?.length) card.append(el("div", "risks: " + h.risks.join(" · "), "risk"));
      if (h.sprites) { const sp = h.sprites; const d = el("div", null, "needs"); d.append(el("b", `Sprites installed: ${sp.installed.length}` + (Object.keys(sp.rejected || {}).length ? ` · rejected: ${Object.keys(sp.rejected).length}` : ""))); for (const rel of sp.installed) d.append(el("code", rel.split("/").pop())); for (const [k, why] of Object.entries(sp.rejected || {})) d.append(el("code", `✗ ${k}: ${why}`)); card.append(d); }
      if (h.model) card.append(el("div", `model installed: ${h.model.bones.length} bones, ${h.model.cubes} cubes, ${h.model.animations.length} animations` + (h.model.texture ? `, ${h.model.texture[0]}×${h.model.texture[1]} skin` : "") + (h.model.face ? (h.model.face.ok ? ", face reads well" : h.model.face.flat ? ", ⚠ face is flat (eyes and mouth do not stand out)" : ", face is weak") : ""), "risk"));
      if (h.questions?.length) card.append(el("div", "questions: " + h.questions.join(" · "), "risk"));
    }
    if (r.error) card.append(el("div", "⚠ " + r.error, "needs"));
    const render = (d) => (d.live && d.live.length) ? d.live.join("\n") + (d.state === "RUNNING" ? "\n…" : "") : (d.log_tail || (r.state === "RUNNING" ? "(waiting for the worker's first output…)" : "(empty)"));
    const showLog = async (raw) => { const d = await api("/api/run/" + r.id); let box = card.querySelector(".log"); if (!box) { box = el("pre", null, "log"); card.append(box); } box.classList.remove("hidden"); box.textContent = raw ? (d.log_tail || "(empty)") : render(d); lb.textContent = "Hide log"; if (!raw) { const atBottom = true; if (atBottom) box.scrollTop = box.scrollHeight; } };
    const lb = btn(openLogs.has(r.id) ? "Hide log" : "Worker log", async () => { if (openLogs.has(r.id)) { openLogs.delete(r.id); const box = card.querySelector(".log"); if (box) box.classList.add("hidden"); lb.textContent = "Worker log"; return; } openLogs.add(r.id); await showLog(false); }, "mini secondary"); card.append(lb);
    card.append(btn("Raw log", () => { openLogs.add(r.id); return showLog(true); }, "mini secondary"));
    if (openLogs.has(r.id)) showLog(false);
    list.append(card);
  }
}
function renderEvents(p) {
  const box = qs("events-list"); box.replaceChildren();
  for (const ev of p.events) { const pl = ev.payload || {}; const extra = pl.state || pl.level || pl.status || pl.error || pl.reason || pl.task || pl.mob || ""; const row = el("div", null, "event"); row.append(el("span", ev.kind, "ek"), el("span", ev.actor + " · " + ago(ev.created_at), "ea"), el("span", String(extra).slice(0, 160))); box.append(row); }
}

// ---------- verification ----------
// A poll can replace the project summary while a note is being edited. Keep the
// observation bound to the exact build the user saw when they began typing.
const observationDrafts = new Map();
function renderObservation(p) {
  const form = qs("evidence-form"), note = qs("evidence-note"), level = qs("evidence-level");
  const submit = form.querySelector("button"), context = qs("evidence-context");
  const selection = p.release?.revision ? releaseIdentity(p) : null;
  if (form.dataset.pid !== p.id) {
    const draft = observationDrafts.get(p.id);
    note.value = draft?.text || "";
    level.value = draft?.level || "CLIENT_BOOT_PASS";
    form.dataset.pid = p.id;
  }
  const matches = draft => selection && draft?.revision === selection.revision && draft.version === selection.version;
  const update = () => {
    const current = releaseReason(p, "package") === "NONE";
    const stale = note.value && !matches(observationDrafts.get(p.id));
    submit.disabled = !current || !!stale;
    if (stale) localize(context, "This note belongs to an earlier build. Clear it before recording a new observation.",
      "Esta nota corresponde a otra compilación. Bórrala antes de registrar una observación nueva.");
    else if (!current) localize(context, ...releaseReasons[releaseReason(p, "package")]);
    else localize(context, `Build v${selection.version} · ${selection.revision.slice(0, 12)}`, `Compilación v${selection.version} · ${selection.revision.slice(0, 12)}`);
  };
  note.oninput = level.onchange = () => {
    if (note.value) observationDrafts.set(p.id, {...(observationDrafts.get(p.id) || selection), text: note.value, level: level.value});
    else observationDrafts.delete(p.id);
    update();
  };
  update();
  form.onsubmit = async e => {
    e.preventDefault();
    if (submit.disabled || !onProject(p) || !note.value.trim() || !matches(observationDrafts.get(p.id))) return;
    const observation = {...selection, level: level.value, note: note.value};
    submit.disabled = true;
    try {
      await api(`/api/project/${p.id}/evidence`, observation);
      if (sameWorkspace(p) && observationDrafts.get(p.id)?.text === observation.note) {
        observationDrafts.delete(p.id);
        if (form.dataset.pid === p.id) note.value = "";
      }
      if (onProject(p)) toast(copy("Observation recorded.", "Observación registrada."), "ok");
    } catch (err) { toast(err.message, "bad"); }
    finally {
      if (form.dataset.pid === p.id && sameWorkspace(p)) update();
      await refreshProject(p.id, true);
    }
  };
}
function renderVerify(p) {
  qs("project-technical").textContent = [p.id, p.spec.package].filter(Boolean).join(" · ");
  const c = p.compatibility;
  if (c?.compatible === true && c.source_version && c.target_version) {
    localize(qs("compatibility"), `Compatible update verified: ${c.source_version} → ${c.target_version}`, `Actualización compatible verificada: ${c.source_version} → ${c.target_version}`);
  } else localize(qs("compatibility"), "Update compatibility unverified.", "Compatibilidad de actualización sin verificar.");
  const lv = qs("levels"); lv.replaceChildren();
  for (const L of ["BUILD_PASS", "SERVER_BOOT_PASS", "CLIENT_BOOT_PASS", "CONTENT_VERIFIED"]) lv.append(el("div", (p.guidance.levels.includes(L) ? "✓ " : "○ ") + L, "level " + (p.guidance.levels.includes(L) ? "on" : "")));
  const list = qs("evidence-list"); list.replaceChildren();
  const row = (e) => { const r = el("div", null, "evidence"); r.append(el("span", e.level, "state DONE"), el("span", e.note || ""), el("small", e.actor + " · " + ago(e.created_at) + (e.artifact_sha256 ? " · jar " + e.artifact_sha256.slice(0, 12) : ""))); return r; };
  const cur = p.evidence.filter(e => e.current), old = p.evidence.filter(e => !e.current);
  if (!cur.length) list.append(el("p", old.length ? "Nothing recorded on the current source yet (the source changed since the earlier evidence below)." : "No evidence recorded yet.", "muted"));
  for (const e of cur.slice().reverse()) list.append(row(e));
  if (old.length) { const det = document.createElement("details"); det.append(el("summary", `Earlier sources (${old.length}) — no longer counts; the code changed since`)); for (const e of old.slice().reverse()) det.append(row(e)); list.append(det); }
  renderObservation(p);
  const acts = qs("verify-actions"); acts.replaceChildren(); qs("validate-box").textContent = ""; qs("build-log").classList.add("hidden"); qs("diagnose-box").replaceChildren();
  const generated = ["SOURCE_GENERATED_UNVERIFIED", "BUILD_PASSED_GAME_UNTESTED", "BUILD_FAILED", "GAME_VERIFIED"].includes(p.status);
  if (!generated) { qs("validate-box").textContent = "Generate source first."; return; }
  acts.append(btn("Check files unchanged", async () => { const v = await api(`/api/project/${p.id}/validate`); qs("validate-box").textContent = v.status === "PASS" ? `PASS · ${v.checked} files intact · ${v.revisions} accepted revision(s)` : `${v.status} · ${(v.problems || []).join("; ")}`; qs("validate-box").className = v.status === "PASS" ? "ok" : "bad"; }));
  acts.append(btn("Build log", async () => { const r = await api(`/api/project/${p.id}/logs`); const b = qs("build-log"); b.textContent = r.text; b.classList.remove("hidden"); }));
  acts.append(clientButton(p, "Launch game client", "Abrir el juego"));
  acts.append(btn("Diagnose last build", async () => { const d = await api(`/api/project/${p.id}/diagnose`); const box = qs("diagnose-box"); box.replaceChildren(); if (d.status === "NO_LOG") { box.append(el("p", d.note, "muted")); return; } if (!d.classifications.length) { box.append(el("p", "No known failure pattern matched.", "muted")); return; } for (const c of d.classifications) { const w = el("div", null, "warning"); w.append(el("b", c.kind), el("div", c.symptom), el("div", c.guidance, "muted")); box.append(w); } }));
}

// ---------- tasks ----------
function renderTasks(p) {
  const t = qs("task-list"); t.replaceChildren();
  for (const task of p.tasks) {
    const row = el("div", null, "task"); row.append(el("span", task.state, "state " + task.state)); dragToChat(row.firstChild, { task: { id: task.id, title: task.title, state: task.state } });
    const mid = el("div"); mid.append(el("div", task.title, "ttl"), el("small", task.id + " · " + task.role + (task.last_error ? " · " + task.last_error : ""))); row.append(mid);
    const right = el("div");
    if (["FAILED", "WAITING_USER", "BLOCKED"].includes(task.state)) right.append(btn("Send to chat", () => chatPointTask(task, "This task stopped. What went wrong, and what do we do?"), "mini secondary"));
    if (changedDesigner(task)) right.append(designerNotice(task));
    else if (mediatedDesign(p, task) && (task.state === "READY" || designRetry(task))) right.append(designButton(p, task, "mini primary"));
    else if (["FAILED", "WAITING_USER", "BLOCKED"].includes(task.state)) right.append(btn("Requeue", async () => { await api(`/api/task/${encodeURIComponent(task.id)}/requeue`, {}); await openProject(p.id); }, "mini"));
    if (task.state === "READY" && !p.dispatching && canDispatch(task.id)) right.append(actionButton(p, {action: "dispatch", who: "agent", payload: {task: task.id}}));
    row.append(right); t.append(row);
    if (canAnswer(task) && task.state === "WAITING_USER") { const wrap = el("div", null, "task-answer"); wrap.append(answerForm(p, task)); t.append(wrap); }
  }
  const a = qs("approvals-list"); a.replaceChildren();
  if (!p.approvals.length) a.append(el("p", "No approvals yet.", "muted"));
  for (const ap of p.approvals) {
    const expired = approvalExpired(ap) && ap.state !== "CONSUMED";
    const row = el("div", null, "task");
    const state = expired ? "EXPIRED" : ap.current === false && ap.state === "PENDING" ? "STALE" : ap.state;
    const style = {GRANTED: "READY", CONSUMED: "DONE", PENDING: "WAITING_USER"}[state] || "FAILED";
    row.append(el("span", state, "state " + style));
    const mid = el("div"); mid.append(el("div", ap.kind.replace(/_/g, " "), "ttl"), el("small", ap.description)); row.append(mid);
    if (state === "PENDING") row.append(approvalButtons(p, ap));
    a.append(row);
  }
}

// ---------- boot ----------
(async function boot() {
  if (!token) { toast("Missing local access token. Start with: craftctl ui", "bad"); return; }
  const projects = await renderProjectList();
  await api("/api/settings").then(useRuntime).catch(() => {});
  if (!navigation) { if (projects.length) await openProject(projects[0].id); else show("new"); }
  Activity.start({
    selected: () => selected, goTo,
    // while an agent works on the project you are looking at, bring the page up to date every few seconds, without moving you
    onTick: (running) => {
      // A short SPEC can finish between banner polls, without an onFinished event.
      if (selected && (running.has(selected) || lastProject?.dispatching || lastProject?.release?.operation) && Date.now() - lastRefreshAt > 4000) {
        lastRefreshAt = Date.now(); refreshProject(selected);
      }
    },
    onFinished: (pid, entry) => {
      if (!entry) { if (pid === selected) refreshProject(pid); return; }
      const name = entry.name || pid, what = Activity.stepLabel(entry);
      const failed = entry.state === "failed";
      const outcome = failed ? copy("failed", "con errores") : entry.state === "waiting" ? copy("needs you", "pendiente") : copy("finished", "finalizada");
      const detail = failed ? " " + (gameJob(entry.job) ? copy(...gameHint(entry.reason, entry.job === "prepare-assets")) :
        entry.error || (entry.job === "build" ? copy("Review the error in the project.", "Revisa el error en el proyecto.") :
        copy("See the banner or Now.", "Consulta Actividad."))) : "";
      toast(`${name}: ${what} ${outcome}.${detail}`, failed ? "bad" : "ok");
      if (pid === selected) refreshProject(pid);
    },
  });
})();

// ---------- mod map ----------
// The map lives in mapcore.js (logic) and mapview.js (drawing): renderMap, openCard and mapState come from there.
qs("feature-form").onsubmit = async (e) => {
  e.preventDefault(); if (!selected) return;
  const acceptance = qs("ft-accept").value.split("\n").map(s => s.trim()).filter(Boolean);
  const derived_from = qs("ft-from").value.split(",").map(s => s.trim()).filter(Boolean);
  try {
    const out = await api(`/api/project/${selected}/feature`, { title: qs("ft-title").value, description: qs("ft-desc").value, acceptance, derived_from });
    qs("feature-form").reset(); closeModal("modal-feature");
    if (await confirmBox(`Card "${out.card.title}" created and task ${out.task} queued. Start the coder now?`)) { jobNotice(await api(`/api/project/${selected}/dispatch`, { task: out.task }), "Coder implementing the feature; the card updates when it finishes."); }
    await openProject(selected);
  } catch (err) { toast(err.message, "bad"); }
};
