// Liste de sons : titres écrits ou lus sur des captures, cherchés puis rendus en zip.

const sonsFiles = document.getElementById("sonsFiles");
const sonsFilesBtn = document.getElementById("sonsFilesBtn");
const sonsDrop = document.getElementById("intake"); // la barre accepte aussi les captures glissées
const sonsInfo = document.getElementById("sonsInfo");
const sonsList = document.getElementById("sonsList");
const sonsActions = document.getElementById("sonsActions");
const sonsFetchBtn = document.getElementById("sonsFetchBtn");
const sonsFormat = document.getElementById("sonsFormat");
const sonsHint = document.getElementById("sonsHint");
const sonsOptions = document.getElementById("sonsOptions");
const sonsStudio = document.getElementById("sonsStudio");
const sonsKeywords = document.getElementById("sonsKeywords");
const sonsZip = document.getElementById("sonsZip");
const sonsClear = document.getElementById("sonsClear");
const sonsProgress = document.getElementById("sonsProgress");
const sonsProgressFill = document.getElementById("sonsProgressFill");
const sonsProgressText = document.getElementById("sonsProgressText");

const sonsSource = document.getElementById("sonsSource");
const sonsSourceField = document.getElementById("sonsSourceField");
const sonsFlacOption = document.getElementById("sonsFlacOption");
const SOURCE_NAMES = { youtube: "YouTube", deezer: "Deezer", qobuz: "Qobuz" };
let sonsSources = ["youtube"]; // + deezer / qobuz quand le compte est réglé (version PC)

let sons = [];
let sonsJobActive = false;
const sonsSeenFinished = new Set();

function sonsMessage(text) {
  sonsInfo.textContent = text || "";
  sonsInfo.classList.toggle("hidden", !text);
  if (text) setWay("titres");
}

function renderSons() {
  const n = sons.length;
  setBadge("sons", n);
  // Le bloc des titres ne s'affiche que s'il a quelque chose à montrer
  const busy = sonsJobActive || !sonsInfo.classList.contains("hidden")
    || !sonsProgress.classList.contains("hidden") || !sonsZip.classList.contains("hidden");
  if (n || busy) setWay("titres");
  else hideWay("titres");
  sonsClear.classList.toggle("hidden", !n);
  sonsActions.classList.toggle("hidden", !n);
  sonsOptions.classList.toggle("hidden", !n);
  sonsHint.classList.toggle("hidden", !n);
  sonsFetchBtn.disabled = sonsJobActive;
  sonsFetchBtn.textContent = sonsJobActive
    ? t("Recherche en cours…")
    : n > 1 ? t("Chercher et mettre au coffre les {n} sons", { n }) : t("Chercher et mettre au coffre le son");

  sonsList.replaceChildren(
    ...sons.map((son) => {
      const input = h("input", {
        type: "text",
        class: "sons-list__input",
        value: son.query,
        "aria-label": t("Titre à chercher"),
        spellcheck: "false",
      });
      input.addEventListener("change", () => updateSon(son, input.value));
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") input.blur();
      });
      return h("li", { class: `sons-list__item${son.note ? " is-missing" : ""}${son.pick ? " is-picked" : ""}` },
        h("div", { class: "sons-list__body" },
          input,
          son.note
            ? h("div", { class: "sons-list__note" }, t("Introuvable : {why} · ", { why: t(son.note) }),
                h("button", { type: "button", class: "btn-link", onclick: () => openPicker([son]) }, t("choisir à la main")))
            : null,
          son.pick
            ? h("div", { class: "sons-list__pick" },
                h("span", { class: "sons-list__picked" }, icon("check"), t("Choisi")),
                h("span", { class: "sons-list__pick-title", title: son.pick.title },
                  t("{site} : {title}", { site: SOURCE_NAMES[son.pick.source || "youtube"], title: son.pick.title })),
                h("button", { type: "button", class: "btn-link", onclick: () => openPicker([son]) }, t("changer")),
                h("button", { type: "button", class: "btn-link", onclick: () => unpickSon(son) }, t("retirer")))
            : null),
        h("button", {
          type: "button",
          class: "icon-btn icon-btn--sm",
          "aria-label": t("Choisir le morceau à la main"),
          title: t("Choisir le morceau à la main"),
          onclick: () => openPicker([son]),
        }, icon("search")),
        h("button", {
          type: "button",
          class: "icon-btn icon-btn--sm",
          "aria-label": t("Retirer ce son"),
          title: t("Retirer ce son"),
          onclick: () => removeSon(son),
        }, icon("close")));
    })
  );
}

async function loadSons() {
  try {
    sons = await api("/api/sons");
  } catch (e) {
    return;
  }
  renderSons();
}

// Titres venus de la barre du haut (app.js) : ajoutés à la liste. Renvoie false si raté.
async function addSons(queries) {
  if (!queries.length) return true;
  try {
    sons = await api("/api/sons", { method: "POST", body: { queries } });
    sonsMessage("");
    renderSons();
    return true;
  } catch (e) {
    showError(e.message);
    return false;
  }
}

async function updateSon(son, query) {
  if (!query.trim()) {
    renderSons();
    return;
  }
  try {
    sons = await api(`/api/sons/${son.id}`, { method: "PATCH", body: { query } });
    renderSons();
  } catch (e) {
    sonsMessage(e.message);
  }
}

async function unpickSon(son) {
  try {
    sons = await api(`/api/sons/${son.id}/pick`, { method: "DELETE" });
    renderSons();
  } catch (e) {
    sonsMessage(e.message);
  }
}

async function removeSon(son) {
  try {
    sons = await api(`/api/sons/${son.id}`, { method: "DELETE" });
    renderSons();
  } catch (e) {
    sonsMessage(e.message);
  }
}

sonsClear.addEventListener("click", async () => {
  if (!confirm(t("Vider toute la liste de sons ?"))) return;
  try {
    sons = await api("/api/sons", { method: "DELETE" });
    renderSons();
  } catch (e) {
    sonsMessage(e.message);
  }
});

// ---------------------------------------------------------------------------
// Captures d'écran : envoyées une par une, le serveur y lit les titres
// ---------------------------------------------------------------------------

async function readScreens(files) {
  const images = [...files].filter((f) => f.type.startsWith("image/"));
  if (!images.length) return;
  sonsFilesBtn.classList.add("is-loading");
  let added = 0;
  const failures = [];
  for (const [i, file] of images.entries()) {
    sonsMessage(t("Lecture de la capture {i}/{n}…", { i: i + 1, n: images.length }));
    try {
      const res = await fetchOrRetry("/api/sons/ocr", {
        method: "POST",
        body: file,
        headers: { "Content-Type": file.type || "application/octet-stream" },
      });
      const data = await res.json().catch(() => null);
      if (!res.ok) throw new Error(t((data && data.detail) || "Le serveur a renvoyé une erreur."));
      sons = data.sons;
      added += data.added;
      renderSons();
    } catch (e) {
      failures.push(`${file.name || "capture"} : ${e.message}`);
    }
  }
  sonsFilesBtn.classList.remove("is-loading");
  const summary = added
    ? t(added > 1 ? "{n} titres ajoutés. Vérifie-les : la lecture d'image peut se tromper." : "{n} titre ajouté. Vérifie-le : la lecture d'image peut se tromper.", { n: added })
    : t("Aucun nouveau titre trouvé sur ces captures.");
  sonsMessage([summary, ...failures].join("\n"));
}

sonsFiles.addEventListener("change", () => {
  readScreens(sonsFiles.files);
  sonsFiles.value = "";
});

["dragenter", "dragover"].forEach((type) =>
  sonsDrop.addEventListener(type, (e) => {
    e.preventDefault();
    sonsDrop.classList.add("is-over");
  })
);
["dragleave", "drop"].forEach((type) =>
  sonsDrop.addEventListener(type, () => sonsDrop.classList.remove("is-over"))
);
sonsDrop.addEventListener("drop", (e) => {
  e.preventDefault();
  readScreens(e.dataTransfer.files);
});

// Une image collée n'importe où sur la page (Ctrl+V après une capture) part dans la liste
document.addEventListener("paste", (e) => {
  const files = [...(e.clipboardData ? e.clipboardData.files : [])].filter((f) => f.type.startsWith("image/"));
  if (!files.length) return;
  e.preventDefault();
  showView("telecharger");
  setWay("titres");
  readScreens(files);
});

// ---------------------------------------------------------------------------
// Recherche + téléchargement
// ---------------------------------------------------------------------------

sonsFetchBtn.addEventListener("click", async () => {
  const [container, quality] = sonsFormat.value.split(":");
  sonsFetchBtn.disabled = true;
  sonsZip.classList.add("hidden");
  try {
    await api("/api/sons/fetch", {
      method: "POST",
      body: {
        container, audio_quality: quality || null, source: sonsSource.value || "youtube",
        studio: sonsStudio.checked, keywords: sonsKeywords.value.trim().slice(0, 80),
      },
    });
    sonsJobActive = true;
    sonsMessage("");
    renderSons();
    startPolling();
  } catch (e) {
    sonsMessage(e.message);
    sonsFetchBtn.disabled = false;
  }
});

// Version studio et mots-clés : gardés d'une fois sur l'autre
try {
  sonsStudio.checked = localStorage.getItem("mediavior-sons-studio") !== "0";
  sonsKeywords.value = localStorage.getItem("mediavior-sons-keywords") || "";
} catch (e) { /* stockage bloqué */ }
sonsStudio.addEventListener("change", () => {
  try { localStorage.setItem("mediavior-sons-studio", sonsStudio.checked ? "1" : "0"); } catch (e) { /* stockage bloqué */ }
});
sonsKeywords.addEventListener("change", () => {
  try { localStorage.setItem("mediavior-sons-keywords", sonsKeywords.value.trim()); } catch (e) { /* stockage bloqué */ }
});

// Appelé à chaque rafraîchissement de la file (app.js)
function sonsOnJobs(jobs) {
  const sonsJobs = jobs.filter((j) => j.kind === "sons");
  const wasActive = sonsJobActive;
  const running = sonsJobs.find((j) => ACTIVE.has(j.status));
  sonsJobActive = Boolean(running);
  if (wasActive !== sonsJobActive) renderSons();
  showSonsProgress(running);

  for (const job of sonsJobs) {
    if (ACTIVE.has(job.status) || sonsSeenFinished.has(job.id)) continue;
    sonsSeenFinished.add(job.id);
    if (!wasActive) continue; // terminé avant l'ouverture de la page
    // Les sons introuvables s'ouvrent dans la fenêtre YouTube, pour les choisir à la main
    loadSons().then(() => {
      const missing = sons.filter((s) => s.note);
      if (missing.length && !ytDialog.open) openPicker(missing);
    });
    if (job.status === "done") showZip(job);
  }
}

// Suivi de la recherche en cours, sous le bouton
function showSonsProgress(job) {
  sonsProgress.classList.toggle("hidden", !job);
  if (!job) return;
  setWay("titres");
  const busy = job.status === "queued" || job.status === "converting";
  sonsProgress.querySelector(".progress").classList.toggle("is-busy", busy);
  sonsProgressFill.style.width = busy ? "100%" : `${job.progress || 0}%`;

  let text;
  if (job.status === "queued") text = t("En attente dans la file…");
  else if (job.status === "converting") text = t("Création du zip…");
  else {
    const parts = [`${Math.round(job.progress || 0)} %`];
    if (job.step) parts.push(job.step);
    text = parts.join(" · ");
  }
  const counts = [];
  if (job.found) counts.push(t(job.found > 1 ? "{n} trouvés" : "{n} trouvé", { n: job.found }));
  if (job.missing) counts.push(t(job.missing > 1 ? "{n} introuvables" : "{n} introuvable", { n: job.missing }));
  sonsProgressText.textContent = counts.length ? `${text} (${counts.join(", ")})` : text;
}

function showZip(job) {
  const missing = job.missing
    ? " " + t(job.missing > 1 ? "{n} sons introuvables, signalés dans la liste." : "{n} son introuvable, signalé dans la liste.", { n: job.missing })
    : "";
  sonsZip.replaceChildren(
    h("button", { type: "button", class: "btn btn--success btn--sm", onclick: () => downloadFile(`/api/file/${job.id}`) },
      icon("download"), t("Télécharger le zip")),
    h("span", { class: "hint" }, t(job.found > 1 ? "{n} sons dans le zip." : "{n} son dans le zip.", { n: job.found }) + missing)
  );
  sonsZip.classList.remove("hidden");
  setWay("titres");
}

// ---------------------------------------------------------------------------
// Fenêtre YouTube : retrouver à la main un son que la recherche n'a pas trouvé
// ---------------------------------------------------------------------------

const ytDialog = document.getElementById("ytDialog");
const ytFor = document.getElementById("ytFor");
const ytForm = document.getElementById("ytForm");
const ytQuery = document.getElementById("ytQuery");
const ytPlayer = document.getElementById("ytPlayer");
const ytInfo = document.getElementById("ytInfo");
const ytResults = document.getElementById("ytResults");
const ytRemaining = document.getElementById("ytRemaining");
const ytSkip = document.getElementById("ytSkip");
document.getElementById("ytClose").append(icon("close"));

const ytSources = document.getElementById("ytSources");
let ytQueue = [];
let ytSearchId = 0;
let ytSource = "youtube";
let ytOnChoose = null; // fenêtre ouverte pour un lien (pas pour la liste) : reçoit le lien choisi

function renderPickerSources() {
  ytSources.classList.toggle("hidden", sonsSources.length < 2);
  ytSources.replaceChildren(...sonsSources.map((k) => h("button", {
    type: "button",
    role: "tab",
    class: `ways-mini__btn${k === ytSource ? " is-active" : ""}`,
    "aria-selected": String(k === ytSource),
    onclick: () => {
      ytSource = k;
      renderPickerSources();
      searchYoutube();
    },
  }, SOURCE_NAMES[k])));
}

function openPicker(list, onChoose = null) {
  ytQueue = [...list];
  ytOnChoose = onChoose;
  // Même source que la recherche de la liste ; celle du morceau déjà choisi s'il y en a un
  const picked = list[0] && list[0].pick && list[0].pick.source;
  ytSource = sonsSources.includes(picked) ? picked : (sonsSources.includes(sonsSource.value) ? sonsSource.value : "youtube");
  renderPickerSources();
  if (!ytDialog.open) ytDialog.showModal();
  showPickerSon();
}

function showPickerSon() {
  const son = ytQueue[0];
  if (!son) {
    closePicker();
    return;
  }
  ytFor.textContent = son.query ? t("Pour : {q}", { q: son.query }) : "";
  const left = ytQueue.length - 1;
  ytRemaining.textContent = left ? t(left > 1 ? "Encore {n} sons à retrouver après celui-ci" : "Encore {n} son à retrouver après celui-ci", { n: left }) : "";
  ytSkip.textContent = left ? t("Passer") : t("Fermer");
  ytQuery.value = son.query;
  if (son.query) searchYoutube();
  else {
    ytResults.replaceChildren();
    ytMessage(t("Écris l'artiste et le titre, puis Chercher."));
    ytQuery.focus();
  }
}

function closePicker() {
  ytQueue = [];
  ytPlayer.replaceChildren();
  ytPlayer.classList.add("hidden");
  if (ytDialog.open) ytDialog.close();
}

function nextPickerSon() {
  ytQueue.shift();
  showPickerSon();
}

function ytMessage(text) {
  ytInfo.textContent = text || "";
  ytInfo.classList.toggle("hidden", !text);
}

async function searchYoutube() {
  const q = ytQuery.value.trim();
  if (!q) return;
  const searchId = ++ytSearchId;
  ytPlayer.replaceChildren();
  ytPlayer.classList.add("hidden");
  ytResults.replaceChildren();
  ytMessage(t("Recherche sur {site}…", { site: SOURCE_NAMES[ytSource] }));
  let results;
  try {
    results = await api(`/api/sons/search?q=${encodeURIComponent(q)}&source=${ytSource}`);
  } catch (e) {
    if (searchId === ytSearchId) ytMessage(e.message);
    return;
  }
  if (searchId !== ytSearchId) return; // une autre recherche est partie entre-temps
  ytMessage(results.length ? "" : t("Aucun résultat. Essaie d'autres mots."));
  ytResults.replaceChildren(...results.map(ytResultNode));
}

function ytResultNode(video) {
  const meta = [video.channel, video.duration ? formatDuration(video.duration) : null].filter(Boolean).join(" · ");
  const current = ytQueue[0] && ytQueue[0].pick;
  const chosen = current && current.id === video.id && (current.source || "youtube") === (video.source || "youtube");
  const canPreview = !video.source || video.source === "youtube" || video.preview;
  const preview = canPreview
    ? h("button", { type: "button", class: "yt-results__preview", title: t("Écouter"), onclick: () => previewVideo(video, li) },
      video.thumbnail ? h("img", { src: video.thumbnail, alt: "", loading: "lazy", referrerpolicy: "no-referrer" }) : null,
      icon("play"))
    : h("a", { class: "yt-results__preview", href: video.link, target: "_blank", rel: "noopener", title: t("Écouter sur {site}", { site: SOURCE_NAMES[video.source] }) },
      icon("play"));
  const li = h("li", { class: `yt-results__item${chosen ? " is-chosen" : ""}` },
    preview,
    h("div", { class: "yt-results__body" },
      h("div", { class: "yt-results__title", title: video.title }, video.title),
      meta ? h("div", { class: "yt-results__meta" }, meta) : null),
    h("button", { type: "button", class: "btn btn--solid btn--sm", onclick: () => pickVideo(video) },
      chosen ? t("Choisi ✓") : t("Choisir")));
  return li;
}

function previewVideo(video, li) {
  ytResults.querySelectorAll(".is-playing").forEach((el) => el.classList.remove("is-playing"));
  li.classList.add("is-playing");
  if (video.source && video.source !== "youtube") { // extrait de 30 s (Deezer)
    ytPlayer.replaceChildren(h("audio", { src: video.preview, controls: true, autoplay: true }));
    ytPlayer.classList.remove("hidden");
    return;
  }
  ytPlayer.replaceChildren(h("iframe", {
    src: `https://www.youtube-nocookie.com/embed/${video.id}?autoplay=1`,
    title: video.title,
    allow: "autoplay; encrypted-media; picture-in-picture",
    allowfullscreen: true,
  }));
  ytPlayer.classList.remove("hidden");
}

async function pickVideo(video) {
  const son = ytQueue[0];
  if (!son) return;
  if (ytOnChoose) { // un lien : on repart avec celui choisi
    const choose = ytOnChoose;
    closePicker();
    choose(!video.source || video.source === "youtube" ? `https://www.youtube.com/watch?v=${video.id}` : video.link);
    return;
  }
  try {
    sons = await api(`/api/sons/${son.id}/pick`, {
      method: "PUT", body: { video_id: video.id, title: video.title, source: video.source || "youtube" },
    });
    renderSons();
    showToast(t(sonsJobActive
      ? "Retenu pour « {q} ». La recherche en cours ne le prend pas : relance-la une fois finie."
      : "Retenu pour « {q} ». À la prochaine recherche, c'est ce morceau-là qui sera téléchargé.", { q: son.query }));
    nextPickerSon();
  } catch (e) {
    ytMessage(e.message);
  }
}

ytForm.addEventListener("submit", (e) => {
  e.preventDefault();
  searchYoutube();
});
ytSkip.addEventListener("click", nextPickerSon);
document.getElementById("ytClose").addEventListener("click", closePicker);
ytDialog.addEventListener("close", () => {
  ytQueue = [];
  ytOnChoose = null;
  ytPlayer.replaceChildren(); // coupe le son de l'aperçu
  ytPlayer.classList.add("hidden");
});

// Un lien qui échoue, ou qu'on veut prendre ailleurs : mêmes résultats YouTube / Deezer / Qobuz
function openLinkPicker(query, onChoose) {
  const q = /^https?:\/\//i.test(query || "") ? "" : (query || "").trim();
  openPicker([{ query: q }], onChoose);
}

// Liens ratés (Plusieurs liens) : ils passent dans la liste de titres, puis la fenêtre de choix s'ouvre
async function searchFailedAsTitles(titles) {
  const queries = titles.map((q) => q.replace(/\s+/g, " ").trim()).filter(Boolean);
  if (!queries.length) return;
  try {
    sons = await api("/api/sons", { method: "POST", body: { queries } });
  } catch (e) {
    showToast(e.message);
    return;
  }
  renderSons();
  showView("telecharger");
  setWay("titres");
  const wanted = new Set(queries.map((q) => q.slice(0, 200).toLowerCase()));
  const toPick = sons.filter((s) => wanted.has(s.query.toLowerCase()));
  if (toPick.length) openPicker(toPick);
}

// Sources proposées : YouTube, plus Deezer / Qobuz si le compte est branché (Réglages, version PC)
function setSonsSources(state) {
  sonsSources = ["youtube", ...["deezer", "qobuz"].filter((k) => state && state[k])];
  let saved = null;
  try { saved = localStorage.getItem("mediavior-sons-source"); } catch (e) { /* stockage bloqué */ }
  sonsSource.replaceChildren(...sonsSources.map((k) =>
    h("option", { value: k }, k === "youtube" ? "YouTube" : t("{site} (FLAC)", { site: SOURCE_NAMES[k] }))));
  sonsSource.value = sonsSources.includes(saved) ? saved : sonsSources[sonsSources.length > 1 ? 1 : 0];
  sonsSourceField.classList.toggle("hidden", sonsSources.length < 2);
  onSonsSource();
}
function onSonsSource() {
  // FLAC : seulement depuis Deezer / Qobuz (depuis YouTube, il grossirait le fichier sans rien gagner)
  const lossless = sonsSource.value !== "youtube";
  sonsFlacOption.hidden = !lossless;
  if (lossless && sonsFormat.value.startsWith("mp3")) sonsFormat.value = "flac:";
  if (!lossless && sonsFormat.value === "flac:") sonsFormat.value = "mp3:0";
}
sonsSource.addEventListener("change", () => {
  try { localStorage.setItem("mediavior-sons-source", sonsSource.value); } catch (e) { /* stockage bloqué */ }
  onSonsSource();
});

async function initSons() {
  if (document.getElementById("settingsBtn")) {
    api("/api/local/settings").then((s) => setSonsSources(s.streamrip)).catch(() => {});
  }
  await loadSons();
  try {
    sonsOnJobs(await api("/api/jobs"));
  } catch (e) {
    /* rien */
  }
}

initSons();
