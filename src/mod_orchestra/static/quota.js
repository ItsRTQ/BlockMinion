"use strict";

// A separate selector lets creators compare accounts without changing the AI
// provider used for work. Opening Settings only reads the local snapshot.
const Quota = (() => {
  const AGY = "antigravity-cli";
  const periods = {five_hour:["5 hours", "5 horas"], seven_day:["Weekly", "Semanal"],
    daily:["Daily", "Diario"], unspecified:["Plan limit", "Límite del plan"]};
  const statuses = {allowed:["Allowed", "Permitido"], allowed_warning:["Near limit", "Cerca del límite"],
    rejected:["Limit reached", "Límite alcanzado"], credits_required:["Credits required", "Se necesitan créditos"]};
  const problems = {
    blocked:["Antigravity’s safety checks blocked the request.", "Los controles de seguridad de Antigravity bloquearon la consulta."],
    unavailable:["Antigravity CLI was not detected.", "No se detectó Antigravity CLI."],
    unsupported:["Quota checks are unavailable for this sign-in method.", "Este método de acceso no permite consultar la cuota."],
    timeout:["The quota check timed out. Try again.", "Se agotó el tiempo de espera. Inténtalo de nuevo."],
    empty:["Google didn’t report quota for this account.", "Google no indicó la cuota de esta cuenta."],
    busy:["A check is already in progress. Try again shortly.", "Ya hay una consulta en curso. Inténtalo en unos instantes."],
    invalid:["Couldn’t read Google’s quota report. Check your CLI version.", "No se pudo leer la cuota de Google. Revisa la versión de la CLI."],
    failed:["Couldn’t check quota. Check your Antigravity sign-in and try again.", "No se pudo consultar la cuota. Revisa tu sesión de Antigravity y vuelve a intentarlo."]
  };
  const drafts = new Map();
  let providers = {}, viewing = "", busy = false, reload = false, timer;
  const time = (seconds, lang) => new Date(seconds * 1000).toLocaleString(lang, {dateStyle:"medium", timeStyle:"short"});
  const left = (row, lang) => {
    const pct = row.remaining_pct;
    if (pct == null) return row.remaining_count.toLocaleString(lang);
    if (pct > 0 && pct < 0.1) return "<" + (0.1).toLocaleString(lang) + "%";
    if (pct < 100 && pct > 99.9) return ">" + (99.9).toLocaleString(lang) + "%";
    return pct.toLocaleString(lang, {maximumFractionDigits:1}) + "%";
  };
  function note(en, es, warning = false) {
    localize(qs("quota-status"), en, es).className = warning ? "warn-text" : "muted";
  }
  function readings() {
    clearTimeout(timer);
    const now = Date.now() / 1000, list = qs("quota-readings"), rows = providers[viewing].rows;
    let next = Infinity;
    const focus = [...list.querySelectorAll("button")].indexOf(document.activeElement);
    list.replaceChildren();
    if (!rows.length) list.append(localText("p", "No readings yet.", "Todavía no hay lecturas.", "muted"));
    for (const row of rows) {
      const expired = row.resets_at != null && row.resets_at <= now;
      const staleAt = row.checked_at + 900, manual = row.source === "manual";
      if (!expired) next = Math.min(next, row.resets_at ?? Infinity, staleAt > now ? staleAt : Infinity);
      const item = el("div", null, "quota-reading");
      const title = el("div");
      const windowLabel = Object.hasOwn(periods, row.window) ? periods[row.window] : [row.window, row.window];
      const name = [(row.group || "All models") + " · " + windowLabel[0], (row.group || "Todos los modelos") + " · " + windowLabel[1]];
      title.append(localText("strong", ...name), localText("small",
        (manual ? "Manual · " : "CLI · Checked ") + time(row.checked_at, "en"),
        (manual ? "Manual · " : "CLI · Consulta ") + time(row.checked_at, "es"), "muted"));
      const balance = el("div", null, "quota-balance");
      if (expired) {
        balance.append(localText("strong", "Reading expired", "Lectura vencida", "muted"));
      } else {
        if (staleAt <= now || providers[viewing].last_check_failed)
          balance.append(localText("small", "Last known", "Última lectura", "muted"));
        if (row.remaining_pct != null || row.remaining_count != null) {
          balance.append(localText("strong", left(row, "en") + " left", "Queda " + left(row, "es")));
          if (row.remaining_pct != null && row.remaining_count != null)
            balance.append(localText("small", row.remaining_count.toLocaleString("en") + " left",
              "Cantidad disponible · " + row.remaining_count.toLocaleString("es"), "muted"));
          if (row.remaining_pct != null) {
            const meter = el("meter");
            meter.min = 0; meter.max = 100; meter.value = row.remaining_pct;
            localize(meter, name[0] + " left", name[1] + " disponible", "aria-label");
            balance.append(meter);
          }
        }
        if (Object.hasOwn(statuses, row.status) && (row.status !== "allowed" || row.remaining_pct == null))
          balance.append(localText("small", ...statuses[row.status], row.status === "allowed" ? "muted" : "warn-text"));
      }
      const reset = row.resets_at == null ? localText("small", "Reset unknown", "Reinicio desconocido", "muted")
        : localText("small", (expired ? "Reset " : "Resets ") + time(row.resets_at, "en"),
          (expired ? "Reinicio " : "Se reinicia el ") + time(row.resets_at, "es"), "muted");
      item.append(title, balance, reset);
      if (manual) {
        const clear = localButton("Clear", "Borrar", () => request({group:row.group, window:row.window, clear:true}), "mini secondary");
        localize(clear, "Clear manual reading for " + name[0], "Borrar lectura manual de " + name[1], "aria-label");
        clear.disabled = busy;
        item.append(clear);
      }
      list.append(item);
    }
    if (focus >= 0) list.querySelectorAll("button")[focus]?.focus({preventScroll:true});
    // Only relabel local values as they age. No automatic quota probes.
    if (Number.isFinite(next)) timer = setTimeout(() => {
      if (inSettings()) readings();
    }, Math.min(86400000, Math.ceil((next - now) * 1000) + 1));
  }
  function showProvider(id) {
    const manual = qs("quota-manual"), group = qs("quota-group"), period = qs("quota-window");
    const percent = qs("quota-percent"), reset = qs("quota-reset");
    if (viewing && viewing !== AGY) drafts.set(viewing, {group:group.value, period:period.value, percent:percent.value, reset:reset.value, open:manual.open});
    viewing = id;
    const {models, available} = providers[id], check = qs("quota-check");
    qs("quota-partial").classList.toggle("hidden", !providers[id].partial);
    qs("quota-provider").value = id;
    localize(qs("quota-models"), models.length ? "Configured models · " + models.join(", ") : "Provider default model",
      models.length ? "Modelos configurados · " + models.join(", ") : "Modelo predeterminado del proveedor");
    manual.classList.toggle("hidden", id === AGY);
    note("", "");
    if (id === AGY) {
      localize(check, "Check quota", "Consultar cuota");
      localize(qs("quota-help"), "Check shared model limits with Google. No prompt or mod files are sent.",
        "Consulta los límites compartidos con Google. No se envían mensajes ni archivos del mod.");
      if (!available) note(...problems.unavailable, true);
    } else {
      localize(check, "Reload readings", "Recargar lecturas");
      if (id === "claude-code") localize(qs("quota-help"),
        "Updates when Claude Code reports a limit during a run. Check /usage in Claude Code for a full reading.",
        "Se actualiza cuando Claude Code informa de un límite durante una tarea. Consulta /usage en Claude Code para ver toda la cuota.");
      else localize(qs("quota-help"), "Check /stats model in Gemini CLI and record the remaining quota here.",
        "Consulta /stats model en Gemini CLI y anota aquí la cuota disponible.");
      const draft = drafts.get(id);
      manual.open = !!draft?.open;
      const all = localText("option", "All models", "Todos los modelos"); all.value = "";
      group.replaceChildren(all);
      for (const model of models) group.append(el("option", model));
      if (draft?.group && !models.includes(draft.group)) {
        const removed = localText("option", draft.group + " (removed)", draft.group + " (eliminado)");
        removed.value = draft.group; removed.disabled = true; group.append(removed);
      }
      group.value = draft?.group || ""; period.value = draft?.period || "unspecified";
      percent.value = draft?.percent || ""; reset.value = draft?.reset || "";
    }
    readings();
  }
  function lock(value) {
    busy = value;
    for (const node of qs("quota-card").querySelectorAll("select, button, input")) node.disabled = value;
    if (!value && !viewing) qs("quota-provider").disabled = true;
  }
  // Serialize local reloads with clicks, including when the user leaves and
  // reopens Settings before the CLI returns.
  async function request(action) {
    if (busy) { if (!action) reload = true; return; }
    lock(true);
    const check = action === "check" && viewing === AGY, edit = typeof action === "object";
    if (check) note("Checking quota…", "Consultando cuota…");
    else if (action) note("Updating…", "Actualizando…");
    try {
      const snapshot = check ? await api("/api/quota/refresh", {provider:AGY})
        : edit ? await api("/api/quota/manual", {provider:viewing, ...action}) : await api("/api/quota");
      const ids = Object.keys(RUNTIME_LABELS).filter(id => snapshot.providers?.[id]);
      if (!ids.length || (action && !ids.includes(viewing))) throw new Error();
      providers = snapshot.providers;
      const choice = qs("quota-provider");
      choice.replaceChildren();
      for (const id of ids) {
        const label = runtimeName(id), option = id === snapshot.current
          ? localText("option", label + " · Active", label + " · Activo") : el("option", label);
        option.value = id; choice.append(option);
      }
      if (edit && !action.clear) {
        qs("quota-percent").value = ""; qs("quota-reset").value = "";
      }
      const target = action ? viewing : snapshot.current;
      const failedCheck = check && !["ok", "partial"].includes(snapshot.result);
      if (check) providers[AGY].last_check_failed = failedCheck;
      showProvider(ids.includes(target) ? target : ids[0]);
      if (failedCheck) note(...(problems[snapshot.result] || problems.failed), true);
      else if (edit && action.clear) note("Manual reading cleared.", "Lectura manual borrada.");
      else if (edit) note("Manual reading saved.", "Lectura manual guardada.");
      else if (action) note("Readings updated.", "Lecturas actualizadas.");
    } catch {
      if (check) { providers[AGY].last_check_failed = true; readings(); }
      if (!viewing) localize(qs("quota-check"), "Reload readings", "Recargar lecturas");
      if (edit) note("Couldn’t update this reading. Check the fields and retry.", "No se pudo actualizar la lectura. Revisa los datos e inténtalo de nuevo.", true);
      else note("Couldn’t load quota. Try again.", "No se pudo cargar la cuota. Inténtalo de nuevo.", true);
    } finally {
      qs("quota-card").classList.remove("hidden");
      lock(false);
      if (reload) { reload = false; if (inSettings()) load(); }
    }
  }
  function load() {
    qs("quota-provider").onchange = e => showProvider(e.target.value);
    qs("quota-check").onclick = () => request(viewing ? "check" : undefined);
    qs("quota-form").onsubmit = e => {
      e.preventDefault();
      const group = qs("quota-group").value, amount = qs("quota-percent").value.trim().replace(",", ".");
      const reset = qs("quota-reset").value, resets_at = reset ? Date.parse(reset) / 1000 : null;
      if (group && !providers[viewing].models.includes(group)) {
        note("Choose a saved model.", "Elige un modelo guardado.", true); qs("quota-group").focus(); return;
      }
      if (!/^\d+(?:\.\d+)?$/.test(amount) || Number(amount) > 100) {
        note("Enter a percentage from 0 to 100.", "Escribe un porcentaje de 0 a 100.", true); qs("quota-percent").focus(); return;
      }
      if (reset && (!Number.isFinite(resets_at) || resets_at <= Date.now() / 1000)) {
        note("Choose a future reset time.", "Elige una hora de reinicio futura.", true); qs("quota-reset").focus(); return;
      }
      return request({group, window:qs("quota-window").value, remaining_pct:Number(amount), resets_at});
    };
    return request();
  }
  return {load};
})();
