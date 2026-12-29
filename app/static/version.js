// « Autre version » d'un ou plusieurs sons du coffre, ou de tout un dossier (version PC) :
// meilleure qualité (cherchée ailleurs), plus léger à qualité égale (FLAC), ou plus léger avec une
// différence inaudible (MP3 320, AAC 256, Opus 160). Voir /api/version/* dans app/main.py.

const versionDialog = document.getElementById("versionDialog");
const versionWhat = document.getElementById("versionWhat");
const versionInfo = document.getElementById("versionInfo");
const versionList = document.getElementById("versionList");
const versionError = document.getElementById("versionError");
const versionGo = document.getElementById("versionGo");
const versionTarget = document.getElementById("versionTarget");
const versionReplace = document.getElementById("versionReplace");
const versionWhere = document.getElementById("versionWhere");
const versionFolderBtn = document.getElementById("versionFolder");
const versionDjNote = document.getElementById("versionDjNote");

let versionTracks = []; // sons analysés : { key, title, size, quality, plans, … }
let versionFolderPath = null;
let versionFound = new Map(); // key → { state: "searching" | "done" | "error", results, pick, message }
let versionBusy = false;
let versionRun = 0; // change à chaque ouverture : une recherche d'avant ne touche plus la liste

document.getElementById("versionClose").append(icon("close"));
document.getElementById("versionClose").addEventListener("click", () => versionDialog.close());
versionDialog.addEventListener("click", (e) => e.target === versionDialog && versionDialog.close());

const versionMode = () => versionDialog.querySelector("input[name=versionMode]:checked").value;

function versionShowError(message) {
  versionError.textContent = message || "";
  versionError.classList.toggle("hidden", !message);
}

// Ce que le choix actuel ferait de ce son
function versionPlan(track) {
  const mode = versionMode();
  return mode === "small" ? track.plans.small[versionTarget.value] : track.plans[mode];
}

function qualityText(q) {
  const parts = [q.name];
  if (q.lossless) {
    if (q.bits) parts.push(t("{n} bits", { n: q.bits }));
    if (q.rate) parts.push(`${(q.rate / 1000).toLocaleString(LOCALE)} kHz`);
  } else if (q.kbps) {
    parts.push(`${q.kbps} kb/s`);
  }
  return parts.join(" · ");
}

async function openVersion({ items = [], folder = null } = {}) {
  versionRun++;
  versionTracks = [];
  versionFound = new Map();
  versionFolderPath = folder;
  versionList.replaceChildren();
  versionShowError("");
  versionReplace.checked = false;
  versionWhat.textContent = folder || (items.length === 1
    ? items[0].title
    : t("{n} sons choisis", { n: items.length }));
  versionInfo.textContent = items.length || folder ? t("Lecture des fichiers…") : t("Choisis des sons dans le coffre (« Sélectionner »), ou un dossier.");
  versionGo.disabled = true;
  if (!versionDialog.open) versionDialog.showModal();
  if (!items.length && !folder) {
    versionRender();
    return;
  }
  const run = versionRun;
  try {
    const res = await api("/api/version/analyse", { method: "POST", body: { ids: items.map((i) => i.id), folder } });
    if (run !== versionRun) return;
    versionTracks = res.tracks;
    if (res.skipped) versionShowError(t(res.skipped > 1 ? "{n} fichiers ignorés : ce ne sont pas des sons lisibles (vidéo, zip…)." : "{n} fichier ignoré : ce n'est pas un son lisible (vidéo, zip…).", { n: res.skipped }));
  } catch (e) {
    if (run !== versionRun) return;
    versionShowError(e.message);
  }
  versionRender();
}

function versionRender() {
  const mode = versionMode();
  versionTarget.closest(".version-target").classList.toggle("hidden", mode !== "small");
  const anyAiff = versionTracks.some((tr) => tr.quality.name === "AIFF" && versionPlan(tr).ok);
  versionDjNote.classList.toggle("hidden", !(anyAiff && mode === "same"));
  versionWhere.textContent = versionReplace.checked
    ? t("L'original est effacé seulement une fois la nouvelle version prête. Pour un son de tes dossiers de musique, la nouvelle version prend sa place dans le dossier.")
    : mode === "better"
      ? t("La nouvelle version arrive dans le coffre, à côté de l'ancienne.")
      : versionFolderPath
        ? t("Les versions allégées vont dans un nouveau dossier « {name} (plus léger) », à côté de l'original.", { name: versionFolderPath.split(/[\\/]/).filter(Boolean).pop() || "" })
        : t("La version allégée est ajoutée à côté de l'original.");

  const todo = versionTracks.filter((tr) => versionPlan(tr).ok);
  const rows = versionTracks.map((tr) => versionRow(tr));
  versionList.replaceChildren(...rows);

  if (!versionTracks.length) {
    if (versionInfo.textContent === t("Lecture des fichiers…")) versionInfo.textContent = t("Aucun son trouvé.");
    versionGo.textContent = t("Lancer");
    versionGo.disabled = true;
    return;
  }
  const n = todo.length;
  if (mode === "better") {
    const picks = versionPicks();
    const searched = todo.filter((tr) => versionFound.get(tr.key)?.state === "done").length;
    if (!n) versionInfo.textContent = t("Tous ces sons sont déjà sans perte : rien de mieux à chercher.");
    else if (versionBusy) versionInfo.textContent = t("Recherche… {done} sur {n}", { done: searched, n });
    else if (!searched) versionInfo.textContent = t(n > 1 ? "{n} sons à chercher en meilleure qualité." : "{n} son à chercher en meilleure qualité.", { n });
    else versionInfo.textContent = t("Vérifie que c'est bien le même morceau (pas un remix) avant de le prendre.");
    if (picks.length) {
      versionGo.textContent = t(picks.length > 1 ? "Télécharger les {n} versions choisies" : "Télécharger la version choisie", { n: picks.length });
      versionGo.dataset.action = "download";
    } else {
      versionGo.textContent = searched ? t("Chercher à nouveau") : t("Chercher");
      versionGo.dataset.action = "search";
    }
    versionGo.disabled = versionBusy || !n;
    return;
  }
  const gain = todo.reduce((sum, tr) => sum + Math.max(0, tr.size - (versionPlan(tr).estimate || tr.size)), 0);
  const left = versionTracks.length - n;
  versionInfo.textContent = n
    ? t(n > 1 ? "{n} sons à alléger · environ {size} gagnés." : "{n} son à alléger · environ {size} gagnés.", { n, size: formatBytes(gain) })
      + (left ? " " + t("{n} déjà au plus léger.", { n: left }) : "")
    : t("Rien à alléger avec ce choix.");
  versionGo.textContent = n ? t(n > 1 ? "Alléger {n} sons" : "Alléger ce son", { n }) : t("Lancer");
  versionGo.dataset.action = "lighten";
  versionGo.disabled = versionBusy || !n;
}

function versionRow(tr) {
  const mode = versionMode();
  const plan = versionPlan(tr);
  const now = [qualityText(tr.quality), tr.duration ? formatDuration(tr.duration) : null, formatBytes(tr.size)].filter(Boolean).join(" · ");
  let after;
  if (!plan.ok) {
    after = h("div", { class: "version-row__skip" }, t(plan.reason, plan.params));
  } else if (mode === "better") {
    after = versionResults(tr);
  } else {
    const pct = Math.round((1 - plan.estimate / tr.size) * 100);
    after = h("div", { class: "version-row__to" }, "→ ",
      t("{to} · environ {size} ({pct} %)", { to: plan.to, size: formatBytes(plan.estimate), pct: `−${pct}` }));
  }
  return h("li", { class: `version-row${plan.ok ? "" : " is-muted"}` },
    h("div", { class: "version-row__title", title: tr.filename }, tr.title),
    h("div", { class: "version-row__meta" }, tr.path ? `${tr.path} · ${now}` : now),
    after);
}

// Résultats d'une recherche « meilleure qualité » : un choix par son (ou garder l'actuel)
function versionResults(tr) {
  const found = versionFound.get(tr.key);
  if (!found) return h("div", { class: "version-row__skip" }, t("À chercher"));
  if (found.state === "searching") return h("div", { class: "version-row__skip" }, t("Recherche…"));
  if (found.state === "error") return h("div", { class: "version-row__skip is-error" }, found.message);
  if (!found.results.length) {
    return h("div", { class: "version-row__skip" }, found.failed?.length
      ? t("Rien de mieux trouvé. Recherche impossible sur : {sites}.", { sites: found.failed.join(", ") })
      : t("Rien de mieux trouvé pour « {q} ».", { q: found.query }));
  }
  const name = `pick-${tr.key}`;
  const option = (value, checked, ...content) => h("label", { class: "version-pick" },
    h("input", { type: "radio", name, value, checked, onchange: () => {
      found.pick = value === "" ? null : Number(value);
      versionRender();
    } }), ...content);
  return h("div", { class: "version-picks" },
    option("", found.pick === null, h("span", { class: "version-pick__body" }, t("Garder l'actuel"))),
    ...found.results.map((r, i) => {
      const q = r.quality;
      const badge = q.lossless
        ? h("span", { class: "better__badge better__badge--lossless" }, t("{codec} sans perte", { codec: q.codec || "" }).trim())
        : h("span", { class: "better__badge" }, q.kbps ? `${q.codec || ""} ${q.kbps} kb/s`.trim() : (q.codec || ""));
      const gap = r.duration && tr.duration ? Math.abs(r.duration - tr.duration) : 0;
      const meta = [r.site, r.artist, r.duration ? formatDuration(r.duration) : ""].filter(Boolean).join(" · ")
        + (gap > 5 ? ` · ${t("durée différente de {s} s", { s: Math.round(gap) })}` : "");
      return option(String(i), found.pick === i,
        h("span", { class: "version-pick__body" },
          h("span", { class: "version-pick__title" }, badge, r.title),
          h("span", { class: "version-pick__meta" }, meta)),
        h("a", { class: "btn btn--quiet btn--sm", href: r.url, target: "_blank", rel: "noopener" }, t("Écouter")));
    }));
}

function versionPicks() {
  return versionTracks.flatMap((tr) => {
    const found = versionFound.get(tr.key);
    if (!found || found.state !== "done" || found.pick === null || found.pick === undefined) return [];
    const r = found.results[found.pick];
    return r ? [{ key: tr.key, url: r.url, title: r.artist ? `${r.artist} - ${r.title}` : r.title, thumbnail: r.thumbnail || null, lossless: Boolean(r.quality.lossless) }] : [];
  });
}

async function versionSearchAll() {
  const run = versionRun;
  const todo = versionTracks.filter((tr) => versionPlan(tr).ok);
  todo.forEach((tr) => versionFound.set(tr.key, { state: "searching" }));
  versionBusy = true;
  versionRender();
  // Deux recherches à la fois : chacune interroge plusieurs sites
  const queue = [...todo];
  const worker = async () => {
    while (queue.length) {
      const tr = queue.shift();
      let found;
      try {
        const res = await api("/api/version/chercher", { method: "POST", body: { key: tr.key } });
        // Pré-choisi seulement si la durée colle à 3 s près : sinon, à la personne de choisir
        const first = res.results[0];
        const sure = first && first.duration && tr.duration && Math.abs(first.duration - tr.duration) <= 3;
        found = { state: "done", results: res.results, failed: res.failed, query: res.query, pick: sure ? 0 : null };
      } catch (e) {
        found = { state: "error", message: e.message };
      }
      if (run !== versionRun) return;
      versionFound.set(tr.key, found);
      versionRender();
    }
  };
  await Promise.all([worker(), worker()]);
  if (run !== versionRun) return;
  versionBusy = false;
  versionRender();
}

function versionConfirmReplace(n) {
  return !versionReplace.checked || confirm(t(n > 1
    ? "Remplacer les {n} originaux ?\nChacun est effacé une fois sa nouvelle version prête."
    : "Remplacer l'original ?\nIl est effacé une fois la nouvelle version prête.", { n }));
}

versionGo.addEventListener("click", async () => {
  const action = versionGo.dataset.action;
  versionShowError("");
  if (action === "search") {
    versionSearchAll();
    return;
  }
  try {
    if (action === "download") {
      const picks = versionPicks();
      if (!picks.length || !versionConfirmReplace(picks.length)) return;
      versionGo.disabled = true;
      await api("/api/version/telecharger", { method: "POST", body: { picks, replace: versionReplace.checked } });
      showToast(t(picks.length > 1 ? "{n} téléchargements ajoutés à la file." : "Téléchargement ajouté à la file.", { n: picks.length }));
    } else {
      const keys = versionTracks.filter((tr) => versionPlan(tr).ok).map((tr) => tr.key);
      if (!keys.length || !versionConfirmReplace(keys.length)) return;
      versionGo.disabled = true;
      await api("/api/version/alleger", { method: "POST", body: { keys, mode: versionMode(), target: versionTarget.value, replace: versionReplace.checked } });
      showToast(t("C'est parti : suis l'avancée dans « En cours »."));
    }
    versionDialog.close();
    if (typeof setSelecting === "function" && selecting) setSelecting(false);
    startPolling();
  } catch (e) {
    versionShowError(e.message);
    versionRender();
  }
});

versionDialog.querySelectorAll("input[name=versionMode]").forEach((r) => r.addEventListener("change", versionRender));
versionTarget.addEventListener("change", versionRender);
versionReplace.addEventListener("change", versionRender);

// Version PC : tous les sons d'un dossier (sous-dossiers compris)
if (versionFolderBtn) {
  versionFolderBtn.addEventListener("click", async () => {
    try {
      let { path, manual } = await api("/api/local/pick-folder", { method: "POST", body: { kind: "music", title: t("Dossier de sons à améliorer ou alléger") } });
      if (manual) path = prompt(t("Chemin complet du dossier :"), "");
      if (path) openVersion({ folder: path.trim() });
    } catch (e) {
      versionShowError(e.message);
    }
  });
}
