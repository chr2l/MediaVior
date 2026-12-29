const IS_LOCAL = document.body.hasAttribute("data-local"); // version PC
const ACTIVE = new Set(["queued", "downloading", "converting", "processing"]);

const urlInput = document.getElementById("url");
const analyzeBtn = document.getElementById("analyzeBtn");
const errorEl = document.getElementById("error");
const resultEl = document.getElementById("result");
const downloadBtn = document.getElementById("downloadBtn");
const batchEl = document.getElementById("batch");
const batchInput = document.getElementById("batchInput");
const batchCount = document.getElementById("batchCount");
const batchError = document.getElementById("batchError");
const batchBtn = document.getElementById("batchBtn");
const queueList = document.getElementById("queueList");
const queueEmpty = document.getElementById("queueEmpty");
const libraryList = document.getElementById("libraryList");
const libraryFilter = document.getElementById("libraryFilter");
const libraryEmpty = document.getElementById("libraryEmpty");
const libraryStats = document.getElementById("libraryStats");

function showError(message) {
  errorEl.textContent = message;
  errorEl.classList.remove("hidden");
}

function clearError() {
  errorEl.classList.add("hidden");
}

// ---------------------------------------------------------------------------
// Trois blocs sous la barre : un lien (aperçu), plusieurs liens (zip), titres.
// Plus d'onglets : chaque bloc s'affiche quand il a quelque chose à montrer.
// ---------------------------------------------------------------------------

function setWay(name, { scroll = false } = {}) {
  const el = document.querySelector(`.way[data-way="${name}"]`);
  if (!el) return;
  el.classList.remove("hidden");
  if (scroll) el.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function hideWay(name) {
  const el = document.querySelector(`.way[data-way="${name}"]`);
  if (el) el.classList.add("hidden");
}

// ---------------------------------------------------------------------------
// Options Vidéo / Audio (même bloc pour un lien seul et pour plusieurs liens)
// ---------------------------------------------------------------------------

// Explications courtes affichées sous le choix du format
const VIDEO_HINTS = {
  original: t("Meilleure qualité possible : la vidéo est gardée telle que le site la fournit, sans conversion "
    + "(souvent WebM en VP9 ou AV1). Parfait sur ordinateur ou avec VLC, mais pas toujours lu par un iPhone ou Photos Windows."),
  mp4: t("Lisible partout : téléphones, TV, logiciels de montage (H.264 + AAC). Si le site ne fournit pas ce format "
    + "à la qualité choisie (souvent au-delà du 1080p), le serveur convertit la vidéo, ce qui peut être long."),
  mov: t("Comme le MP4, mais dans le format préféré des logiciels Apple (Final Cut, iMovie)."),
};
const AUDIO_HINTS = {
  original: t("Meilleure qualité que le site fournit, gardée sans réencodage. Si le site propose un fichier "
    + "sans perte (FLAC, WAV), c'est lui qui est pris."),
  mp3: t("Le format le plus compatible, partout. Réencodé depuis la source : à 320 kb/s, la différence est inaudible."),
  flac: t("Sans perte, mais pas meilleur que l'original : les sites diffusent déjà en audio compressé. "
    + "Utile pour l'archivage ou les logiciels qui demandent du FLAC."),
  wav: t("Non compressé, très lourd (≈ 10 Mo par minute). Pour les logiciels de montage audio."),
  aiff: t("Non compressé comme le WAV, mais avec titre, artiste et pochette : lu par Rekordbox, Serato et les platines CDJ. Pas meilleur que l'original : les sites diffusent déjà du son compressé."),
};

// Préférés (signet dans les listes) : format de la vidéo, format du son, qualité de la vidéo.
// Gardés par l'appli (/api/preferences) : l'extension et le téléphone relié voient les mêmes.
const FAV_TEXTS = {
  favorite: t("Préféré"),
  mark: t("Choisir comme format préféré"),
  unmark: t("Ne plus en faire le format préféré"),
};
const QUALITY_FAV_TEXTS = {
  favorite: t("Préférée"),
  mark: t("Choisir comme qualité préférée"),
  unmark: t("Ne plus en faire la qualité préférée"),
};
const FAV_KINDS = ["video", "audio", "quality"];
const formatPickers = []; // { kind: "video" | "audio" | "quality", select, picker }
let favorites = { video: null, audio: null, quality: null };

function addFormatPicker(select, kind, alignRight) {
  const picker = MediaViorFormats.enhance(select, {
    texts: kind === "quality" ? QUALITY_FAV_TEXTS : FAV_TEXTS,
    alignRight,
    onFavorite: (value) => saveFavorite(kind, value),
  });
  formatPickers.push({ kind, select, picker });
}

// Qualité préférée absente de ce média : la plus haute en dessous (sinon la plus basse).
// "" = meilleure disponible.
function closestQuality(select, fav) {
  const values = [...select.options].map((o) => o.value);
  if (values.includes(fav)) return fav;
  const heights = values.filter((v) => v !== "").map(Number).sort((a, b) => b - a);
  if (!heights.length) return values[0];
  if (fav === "") return String(heights[0]);
  const below = heights.find((h) => h <= Number(fav));
  return String(below ?? heights[heights.length - 1]);
}

// Montre le préféré dans une liste ; avec apply, il devient aussi le choix affiché
function applyFavorite(p, value, apply) {
  p.picker.setFavorite(value, apply && p.kind !== "quality");
  if (apply && p.kind === "quality" && value !== null && p.select.options.length) {
    const v = closestQuality(p.select, value);
    if (v != null && p.select.value !== v) {
      p.select.value = v;
      p.select.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }
}

async function saveFavorite(kind, container) {
  favorites = { ...favorites, [kind]: container };
  // Les autres listes du même type (un lien / plusieurs liens) passent aussi sur le préféré
  formatPickers.forEach((p) => p.kind === kind && applyFavorite(p, container, true));
  try {
    favorites = await api("/api/preferences", { method: "POST", body: { kind, container } });
  } catch (e) {
    showError(e.message);
  }
}

// Au lancement et au retour sur la page (le préféré a pu changer dans l'extension ou le téléphone)
async function loadFavorites() {
  let prefs;
  try {
    prefs = await api("/api/preferences");
  } catch (e) {
    return;
  }
  FAV_KINDS.forEach((kind) => {
    const value = prefs[kind] ?? null;
    const changed = value !== favorites[kind];
    formatPickers.forEach((p) => p.kind === kind && applyFavorite(p, value, changed));
  });
  favorites = { video: prefs.video ?? null, audio: prefs.audio ?? null, quality: prefs.quality ?? null };
}

// Qualité réelle de la piste son : jamais « d'origine » quand le site ne diffuse que du compressé
function qualityLabel(best) {
  const name = [best.codec, best.kbps && !best.lossless ? `${best.kbps} kb/s` : ""].filter(Boolean).join(" ");
  return best.lossless ? t("{codec} sans perte", { codec: best.codec || "" }).trim() : t("{name} compressé", { name }).trim();
}

function bestHint(best, source, login) {
  if (best.lossless) {
    return t("Ce site fournit ce son sans perte ({codec}) : c'est la meilleure copie possible, gardée telle quelle.",
      { codec: best.codec || "FLAC" });
  }
  let text = t("Ce site ne diffuse que du son compressé ({name}) : c'est la meilleure copie qu'il donne, "
    + "gardée sans réencodage, mais ce n'est pas le fichier d'origine de l'artiste.",
    { name: [best.codec, best.kbps ? `${best.kbps} kb/s` : ""].filter(Boolean).join(" ") });
  const pc = !!document.getElementById("settingsBtn");
  if (pc && !login && /^(youtube|soundcloud)/i.test(source)) {
    text += " " + t("Avec YouTube Premium, ou si l'artiste autorise le téléchargement sur SoundCloud, active "
      + "« Utiliser ma connexion du navigateur » dans les Réglages pour une meilleure qualité.");
  }
  return text;
}

function setupOptions(root) {
  root.append(document.getElementById("optionsTpl").content.cloneNode(true));
  const $ = (selector) => root.querySelector(selector);
  const quality = $(".js-quality");
  const container = $(".js-container");
  const audioContainer = $(".js-audio-container");
  addFormatPicker(quality, "quality", false);
  addFormatPicker(container, "video", true);
  addFormatPicker(audioContainer, "audio", false);
  const audioQuality = $(".js-audio-quality");
  const videoHint = $(".js-video-hint");
  const audioHint = $(".js-audio-hint");
  let mode = "video";
  let duration = 0;
  let audioSize = 0;
  let audioBest = null; // piste son prise par « Meilleure qualité du site » : codec, débit, sans perte
  let source = "";
  let login = false;
  let searchQuery = ""; // « Artiste Titre » pour chercher une meilleure source
  let mediaUrl = "";
  let mediaDuration = 0;
  const better = $(".js-better");
  const betterBtn = $(".js-better-btn");
  const betterInfo = $(".js-better-info");
  const betterList = $(".js-better-list");
  betterBtn.querySelector("[data-icon]").append(icon("search"));
  betterBtn.addEventListener("click", () => findBetter());

  // Même titre sur Bandcamp / SoundCloud (et Deezer en FLAC avec un compte réglé, version PC), avec la qualité de chaque résultat. La personne choisit.
  async function findBetter() {
    betterBtn.disabled = true;
    betterList.replaceChildren();
    betterInfo.hidden = false;
    betterInfo.textContent = t("Recherche de « {q} » en meilleure qualité…", { q: searchQuery });
    try {
      const res = await api("/api/meilleure-source", { method: "POST", body: { query: searchQuery, url: mediaUrl, duration: mediaDuration || null } });
      const current = audioBest;
      const upgrades = res.results.filter((r) => r.quality.lossless
        || (!current?.lossless && (r.quality.kbps || 0) > (current?.kbps || 0)));
      if (!res.results.length) betterInfo.textContent = t("Rien trouvé sur {sites} pour « {q} ».", { sites: res.sites || "Bandcamp, SoundCloud", q: res.query });
      else if (!upgrades.length) betterInfo.textContent = t("Trouvé, mais pas en meilleure qualité qu'ici. Le lien actuel reste le meilleur choix.");
      else betterInfo.textContent = t("Vérifie que c'est bien le même morceau (pas un remix) avant de le prendre.");
      if (res.hidden) betterInfo.textContent += " " + t("{n} résultat(s) écarté(s) : durée trop différente (autre version ou extrait).", { n: res.hidden });
      if (res.failed.length) betterInfo.textContent += " " + t("Recherche impossible sur : {sites}.", { sites: res.failed.join(", ") });
      res.results.forEach((r) => betterList.append(betterItem(r)));
    } catch (e) {
      betterInfo.textContent = e.message;
    } finally {
      betterBtn.disabled = false;
    }
  }

  function betterItem(r) {
    const q = r.quality;
    const badge = q.lossless
      ? h("span", { class: "better__badge better__badge--lossless" }, t("{codec} sans perte", { codec: q.codec || "" }).trim())
      : h("span", { class: "better__badge" }, qualityLabel(q));
    const meta = [r.site, r.artist, r.duration ? formatDuration(r.duration) : ""].filter(Boolean).join(" · ");
    const gap = r.duration && mediaDuration ? Math.abs(r.duration - mediaDuration) : 0;
    return h("li", { class: "yt-results__item" },
      h("div", { class: "yt-results__body" },
        h("div", { class: "yt-results__title" }, badge, r.title),
        h("div", { class: "yt-results__meta" }, meta,
          gap > 10 ? ` · ${t("durée différente de {s} s", { s: Math.round(gap) })}` : "")),
      h("a", { class: "btn btn--quiet btn--sm", href: r.url, target: "_blank", rel: "noopener" }, t("Écouter")),
      h("button", { type: "button", class: "btn btn--ghost btn--sm", onclick: () => {
        urlInput.value = r.url;
        autoGrow();
        analyze(r.url);
      } }, t("Prendre celui-ci")));
  }

  root.querySelectorAll(".mode-toggle__btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      mode = btn.dataset.mode;
      root.querySelectorAll(".mode-toggle__btn").forEach((b) => b.classList.toggle("is-active", b === btn));
      root.querySelectorAll(".js-video").forEach((el) => el.classList.toggle("hidden", mode !== "video"));
      root.querySelectorAll(".js-audio").forEach((el) => el.classList.toggle("hidden", mode !== "audio"));
    });
  });

  // Aide longue : deux lignes, puis « Lire la suite » (la page tient sans défiler sur un écran plein)
  function clampHint(p) {
    if (!p.moreBtn) {
      p.moreBtn = h("button", { type: "button", class: "btn-link hint-more", hidden: true }, t("Lire la suite"));
      p.moreBtn.addEventListener("click", () => {
        p.classList.remove("is-clamped");
        p.moreBtn.hidden = true;
      });
      new ResizeObserver(() => p.classList.contains("is-clamped") && fitHint(p)).observe(p);
    }
    p.append(p.moreBtn); // le texte vient d'être remplacé : le bouton revient au bout
    p.classList.add("is-clamped");
    fitHint(p);
  }
  function fitHint(p) {
    p.moreBtn.hidden = p.scrollHeight <= p.clientHeight + 1;
  }

  // Taille estimée de chaque format audio à partir de la durée (et de la vraie piste pour l'original)
  function refreshAudio() {
    audioContainer.querySelectorAll("option").forEach((opt) => {
      let size = 0;
      if (opt.value === "original") size = audioSize || (duration ? (160000 / 8) * duration : 0);
      else if (opt.value === "mp3") size = duration ? (Number(audioQuality.value) * 1000 / 8) * duration : 0;
      else size = duration ? (Number(opt.dataset.kbps) * 1000 / 8) * duration : 0;
      const label = opt.value === "original" && audioBest ? `${opt.dataset.label} · ${qualityLabel(audioBest)}` : opt.dataset.label;
      opt.textContent = size ? `${label} · ≈ ${formatBytes(size)}` : label;
    });
    // Le débit ne s'applique qu'au MP3
    audioQuality.disabled = audioContainer.value !== "mp3";
    audioHint.textContent = audioContainer.value === "original" && audioBest
      ? bestHint(audioBest, source, login) : AUDIO_HINTS[audioContainer.value];
    clampHint(audioHint);
  }

  function refreshVideo() {
    videoHint.textContent = VIDEO_HINTS[container.value];
    clampHint(videoHint);
  }

  audioContainer.addEventListener("change", refreshAudio);
  audioQuality.addEventListener("change", refreshAudio);
  container.addEventListener("change", refreshVideo);
  refreshAudio();
  refreshVideo();

  return {
    quality,
    setMedia(newDuration, newAudioSize, best, newSource, newLogin, search, url) {
      duration = newDuration || 0;
      mediaDuration = duration;
      searchQuery = search || "";
      mediaUrl = url || "";
      better.hidden = !searchQuery;
      betterBtn.hidden = !searchQuery;
      betterInfo.hidden = true;
      betterList.replaceChildren();
      audioSize = newAudioSize || 0;
      audioBest = best || null;
      source = newSource || "";
      login = !!newLogin;
      refreshAudio();
    },
    values() {
      if (mode === "video") {
        return { mode, quality: quality.value || null, container: container.value, audio_quality: null };
      }
      return {
        mode,
        quality: null,
        container: audioContainer.value,
        audio_quality: audioContainer.value === "mp3" ? audioQuality.value : null,
      };
    },
  };
}

const singleOptions = setupOptions(resultEl.querySelector(".js-options"));
const batchOptions = setupOptions(batchEl.querySelector(".js-options"));
// Plusieurs liens : la qualité choisie est un plafond (chaque média prend le meilleur en dessous)
batchOptions.quality.closest(".field").querySelector(".field-label").textContent = t("Qualité maximale");

[
  ["", t("Meilleure disponible")],
  ["2160", "4K (2160p) max"],
  ["1440", "1440p max"],
  ["1080", "1080p max"],
  ["720", "720p max"],
  ["480", "480p max"],
].forEach(([value, label]) => batchOptions.quality.append(h("option", { value }, label)));

loadFavorites();
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") loadFavorites();
});
window.addEventListener("focus", loadFavorites);

// ---------------------------------------------------------------------------
// Saisie : une seule barre. Ce qui est collé est reconnu tout seul :
// un lien → analyse, plusieurs liens → zip, un ou plusieurs titres → recherche.
// ---------------------------------------------------------------------------

const pasteBtn = document.getElementById("pasteBtn");
const intakeKind = document.getElementById("intakeKind");
const INTAKE_HINT = intakeKind.textContent;

function extractUrls(text) {
  const tokens = text
    .split(/\s+/)
    .map((t) => t.replace(/^[(<["']+/, "").replace(/[)\]>.,;!?"']+$/, ""));
  const urls = tokens.filter(
    (t) => /^https?:\/\/\S+$/i.test(t) || /^([\w-]+\.)+[a-z]{2,}(\/\S*)?$/i.test(t)
  );
  return [...new Set(urls)];
}

// Une ligne est un lien si elle contient http(s)://, ou si elle n'est qu'une adresse
// sans espace (youtu.be/…). Sinon c'est un titre à chercher (« Artiste - Titre »).
function isLinkLine(line) {
  if (/https?:\/\//i.test(line)) return true;
  return !/\s/.test(line) && /^([\w-]+\.)+[a-z]{2,}\/\S*$/i.test(line);
}

// Range ce qui est écrit dans la barre : liens d'un côté, titres de l'autre
function sortInput(text) {
  const urls = [];
  const titles = [];
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim().replace(/^(?:[-*•·]|\d{1,3}[.)])\s+/, ""); // puces et numéros de liste
    if (!line) continue;
    if (isLinkLine(line)) urls.push(...extractUrls(line));
    else titles.push(line);
  }
  return { urls: [...new Set(urls)], titles: [...new Set(titles)] };
}

// Petite phrase sous la barre : ce qui a été reconnu, et le nom du bouton qui va avec
function describeInput() {
  const text = urlInput.value.trim();
  if (!text) {
    intakeKind.textContent = INTAKE_HINT;
    analyzeBtn.textContent = t("Analyser");
    return;
  }
  const { urls, titles } = sortInput(text);
  const parts = [];
  if (urls.length) parts.push(t(urls.length > 1 ? "{n} liens" : "{n} lien", { n: urls.length }));
  if (titles.length) parts.push(t(titles.length > 1 ? "{n} titres à chercher" : "{n} titre à chercher", { n: titles.length }));
  intakeKind.textContent = parts.length ? t("Reconnu : {what}.", { what: parts.join(t(" et ")) }) : INTAKE_HINT;
  analyzeBtn.textContent = urls.length === 1 && !titles.length ? t("Analyser")
    : !urls.length ? t("Chercher")
    : t("Valider");
}

function autoGrow() {
  urlInput.style.height = "auto";
  urlInput.style.height = `${Math.min(urlInput.scrollHeight + 2, 180)}px`; // + bordures
  describeInput();
}

function clearIntake() {
  urlInput.value = "";
  autoGrow();
}

async function handleInput() {
  const text = urlInput.value.trim();
  if (!text || analyzing) return;
  clearError();
  const { urls, titles } = sortInput(text);

  // Un seul lien, rien d'autre : aperçu et choix précis de la qualité
  if (urls.length === 1 && !titles.length) {
    analyze(urls[0]);
    return;
  }

  // Plusieurs liens : ajoutés à la liste du zip (un même format pour tous)
  if (urls.length) {
    const known = batchUrls();
    batchInput.value = [...new Set([...known, ...urls])].join("\n");
    resultEl.classList.add("hidden");
    renderBatch();
  }
  // Titres : ajoutés à la liste de sons, cherchés au clic sur le bouton de la liste
  if (titles.length) {
    const ok = await addSons(titles);
    if (!ok) return; // message d'erreur déjà affiché, on garde le texte
  }
  clearIntake();
  if (urls.length) setWay("liens", { scroll: !titles.length });
  else setWay("titres", { scroll: true });
}

urlInput.addEventListener("input", autoGrow);
// Un texte collé (Ctrl+V) part tout seul : le collage suffit
urlInput.addEventListener("paste", (e) => {
  const files = [...(e.clipboardData ? e.clipboardData.files : [])];
  if (files.some((f) => f.type.startsWith("image/"))) return; // captures : gérées par sons.js
  setTimeout(() => { autoGrow(); handleInput(); }, 0);
});
urlInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    handleInput();
  }
});
analyzeBtn.addEventListener("click", handleInput);

// Bouton « Coller » : lit le presse-papier (texte, ou captures d'écran) et lance tout seul
pasteBtn.addEventListener("click", async () => {
  clearError();
  try {
    if (navigator.clipboard && navigator.clipboard.read) {
      const images = [];
      try {
        for (const item of await navigator.clipboard.read()) {
          const type = item.types.find((ty) => ty.startsWith("image/"));
          if (type) images.push(new File([await item.getType(type)], "capture", { type }));
        }
      } catch (e) {
        /* lecture fine refusée : on tente le texte seul juste en dessous */
      }
      if (images.length) {
        readScreens(images);
        setWay("titres", { scroll: true });
        return;
      }
    }
    const text = navigator.clipboard ? await navigator.clipboard.readText() : "";
    if (!text.trim()) {
      showError(t("Le presse-papier est vide : copie d'abord un lien ou des titres."));
      return;
    }
    urlInput.value = text.trim();
    autoGrow();
    handleInput();
  } catch (e) {
    urlInput.focus();
    showError(t("Le navigateur bloque le bouton Coller : fais Ctrl+V (ou appui long > Coller) dans la barre."));
  }
});

// ---------------------------------------------------------------------------
// Un seul lien
// ---------------------------------------------------------------------------

let analyzing = false;
let currentAnalysis = null;

async function analyze(url) {
  if (analyzing) return;
  analyzing = true;
  analyzeBtn.textContent = t("Analyse…");
  analyzeBtn.classList.add("is-loading");
  analyzeBtn.disabled = true;
  resultEl.classList.add("hidden");
  setWay("lien");

  try {
    // playlist : une playlist ou un album entier peut partir dans un zip
    renderResult(await api("/api/analyze", { method: "POST", body: { url, playlist: true } }));
  } catch (e) {
    showError(e.message);
  } finally {
    analyzing = false;
    analyzeBtn.textContent = t("Analyser");
    analyzeBtn.classList.remove("is-loading");
    analyzeBtn.disabled = false;
  }
}

function renderResult(data) {
  currentAnalysis = data;
  resultEl.classList.remove("hidden");
  document.getElementById("title").textContent = data.title;
  document.getElementById("source").textContent = data.source || "";
  // Album ou playlist : le nombre de morceaux à la place de la durée
  document.getElementById("duration").textContent = data.collection
    ? (data.count ? t(data.count > 1 ? "{n} morceaux" : "{n} morceau", { n: data.count }) : t(data.collection === "album" ? "Album entier" : "Playlist entière"))
    : formatDuration(data.duration);

  const thumb = document.getElementById("thumb");
  thumb.classList.toggle("hidden", !data.thumbnail);
  if (data.thumbnail) thumb.src = data.thumbnail;

  const select = singleOptions.quality;
  select.replaceChildren();
  if (data.video_formats && data.video_formats.length) {
    data.video_formats.forEach(({ height, size }) => {
      let label = `${height}p`;
      if (height >= 2160) label += " (4K)";
      else if (height >= 1440) label += " (2K)";
      if (size) label += ` · ≈ ${formatBytes(size)}`;
      select.append(h("option", { value: height }, label));
    });
  } else {
    select.append(h("option", { value: "" }, t("Meilleure disponible")));
  }
  // Qobuz, Deezer, Spotify : du son seulement
  if (data.audio_only) resultEl.querySelector('.js-options [data-mode="audio"]')?.click();
  singleOptions.setMedia(data.duration, data.audio_size, data.audio_best, data.source, data.login, data.search, data.url);
  // Qualité préférée : la même, ou la plus proche en dessous pour ce média
  formatPickers.forEach((p) => p.select === select && applyFavorite(p, favorites.quality, favorites.quality !== null));

  otherSourceBtn.classList.toggle("hidden", Boolean(data.collection));

  downloadBtn.disabled = false;
  downloadBtn.textContent = downloadLabel();
  resultEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

// Pas le bon morceau, ou pas la bonne source : les résultats YouTube / Deezer / Qobuz, au choix
const otherSourceBtn = document.getElementById("otherSourceBtn");
otherSourceBtn.addEventListener("click", () => {
  const data = currentAnalysis;
  if (data) openLinkPicker(data.search || data.title, analyzeOther);
});

// Un autre lien choisi dans la fenêtre : on l'analyse à la place
function analyzeOther(url) {
  showView("telecharger");
  setWay("lien");
  urlInput.value = url;
  autoGrow();
  analyze(url);
}

function downloadLabel() {
  const data = currentAnalysis;
  if (!data || !data.collection) return t("Mettre au coffre");
  if (data.count > 1) return t("Mettre les {n} morceaux au coffre (zip)", { n: data.count });
  return t("Mettre au coffre en zip");
}

downloadBtn.addEventListener("click", async () => {
  if (!currentAnalysis) return;
  clearError();
  downloadBtn.disabled = true;
  try {
    if (currentAnalysis.collection) {
      // Album ou playlist : chaque morceau, puis tout dans un zip au nom de l'album (comme « Plusieurs liens »)
      await api("/api/links", {
        method: "POST",
        body: {
          urls: currentAnalysis.urls,
          titles: currentAnalysis.titles,
          name: currentAnalysis.title,
          ...singleOptions.values(),
        },
      });
    } else {
      await api("/api/download", {
        method: "POST",
        body: {
          url: currentAnalysis.url,
          title: currentAnalysis.title,
          thumbnail: currentAnalysis.thumbnail,
          ...singleOptions.values(),
        },
      });
    }
    downloadBtn.textContent = t("En route vers le coffre ✓");
    urlInput.value = "";
    autoGrow();
    startPolling();
    revealQueue();
    setTimeout(() => {
      downloadBtn.textContent = downloadLabel();
      downloadBtn.disabled = false;
    }, 1500);
  } catch (e) {
    showError(e.message);
    downloadBtn.disabled = false;
  }
});

// ---------------------------------------------------------------------------
// Plusieurs liens : un même format, tout dans un seul zip
// ---------------------------------------------------------------------------

const shortUrl = (u) => u.replace(/^https?:\/\/(www\.)?/i, "");

function batchUrls() {
  return extractUrls(batchInput.value);
}

function renderBatch() {
  const n = batchUrls().length;
  batchCount.textContent = n
    ? t(n > 1 ? "{n} liens trouvés." : "{n} lien trouvé.", { n })
    : t("Jusqu'à 100 liens.");
  batchBtn.disabled = n < 1 || n > 100;
  batchBtn.textContent = n > 1 ? t("Mettre les {n} liens au coffre (zip)", { n }) : t("Mettre au coffre en zip");
}

batchInput.addEventListener("input", renderBatch);
document.getElementById("batchClear").addEventListener("click", () => {
  batchInput.value = "";
  batchError.classList.add("hidden");
  renderBatch();
  hideWay("liens");
});

batchBtn.addEventListener("click", async () => {
  const urls = batchUrls();
  if (!urls.length) return;
  batchError.classList.add("hidden");
  batchBtn.disabled = true;
  batchBtn.classList.add("is-loading");
  try {
    await api("/api/links", { method: "POST", body: { urls, ...batchOptions.values() } });
    batchInput.value = "";
    hideWay("liens");
    startPolling();
    revealQueue();
    showToast(t(urls.length > 1 ? "{n} liens en route : le zip arrivera dans le coffre." : "{n} lien en route : le zip arrivera dans le coffre.", { n: urls.length }));
  } catch (e) {
    batchError.textContent = e.message;
    batchError.classList.remove("hidden");
  } finally {
    batchBtn.classList.remove("is-loading");
    renderBatch();
  }
});

renderBatch();

// ---------------------------------------------------------------------------
// File d'attente
// ---------------------------------------------------------------------------

const queueNodes = new Map();
const seenDone = new Set();
let pollTimer = null;
let pollInFlight = false;
let pollKick = false;

function startPolling() {
  if (pollInFlight) {
    pollKick = true; // une requête part déjà : on relancera juste après
    return;
  }
  clearTimeout(pollTimer);
  pollJobs();
}

async function pollJobs() {
  pollInFlight = true;
  pollKick = false;
  let next = null;
  try {
    const jobs = await api("/api/jobs");
    renderQueue(jobs);
    sonsOnJobs(jobs);
    const newlyDone = jobs.filter((j) => j.status === "done" && !seenDone.has(j.id));
    newlyDone.forEach((j) => seenDone.add(j.id));
    if (newlyDone.length) {
      loadLibrary(newlyDone.map((j) => j.id));
      announceNewFiles(newlyDone);
    }
    if (jobs.some((j) => ACTIVE.has(j.status))) next = 1000;
    // Rien en cours : on regarde quand même de temps en temps, pour voir les
    // téléchargements lancés ailleurs (téléphone, autre onglet)
    else if (document.visibilityState === "visible") next = 4000;
  } catch (e) {
    next = 3000; // serveur momentanément injoignable : on réessaie
  }
  pollInFlight = false;
  if (pollKick) next = 0;
  if (next !== null) pollTimer = setTimeout(pollJobs, next);
}

// Plusieurs liens fini avec des ratés : reste affiché, pour aller les chercher ailleurs
const hasRetry = (job) => job.kind === "links" && !ACTIVE.has(job.status) && job.status !== "cancelled"
  && Array.isArray(job.retry) && job.retry.length > 0;

function renderQueue(jobs) {
  const visible = jobs.filter((j) => j.status !== "done" || hasRetry(j));
  queueEmpty.classList.toggle("hidden", visible.length > 0);
  setBadge("encours", visible.filter((j) => ACTIVE.has(j.status)).length);

  const ids = new Set(visible.map((j) => j.id));
  for (const [id, node] of queueNodes) {
    if (!ids.has(id)) {
      node.root.remove();
      queueNodes.delete(id);
    }
  }

  visible.forEach((job, index) => {
    let node = queueNodes.get(job.id);
    if (!node) {
      node = createJobNode();
      queueNodes.set(job.id, node);
    }
    updateJobNode(node, job);
    if (queueList.children[index] !== node.root) {
      queueList.insertBefore(node.root, queueList.children[index] || null);
    }
  });
}

function createJobNode() {
  const node = {
    thumb: h("div", { class: "job__thumb" }),
    title: h("div", { class: "job__title" }),
    fill: h("div", { class: "progress__fill" }),
    meta: h("div", { class: "job__meta" }),
    action: h("button", { type: "button", class: "btn-link" }),
    retry: h("button", { type: "button", class: "btn-link hidden" }),
    thumbSrc: undefined,
  };
  node.progress = h("div", { class: "progress progress--slim" },
    h("div", { class: "progress__track" }, node.fill));
  node.root = h("li", { class: "job" },
    node.thumb,
    h("div", { class: "job__body" }, node.title, node.progress, node.meta),
    h("div", { class: "job__actions" }, node.retry, node.action));
  node.action.addEventListener("click", () => onJobAction(node));
  node.retry.addEventListener("click", () => {
    const job = node.job;
    if (hasRetry(job)) searchFailedAsTitles(job.retry);
    else openLinkPicker(job.title, analyzeOther);
  });
  return node;
}

function jobStatusText(job) {
  const pct = `${Math.round(job.progress || 0)} %`;
  switch (job.status) {
    case "queued":
      return job.position === 1 ? t("En attente · prochain") : t("En attente · {n}ᵉ dans la file", { n: job.position });
    case "downloading": {
      const parts = [pct];
      if (job.step) parts.push(t(job.step));
      if (job.speed) parts.push(`${formatBytes(job.speed)}/s`);
      if (job.eta) parts.push(t("{time} restantes", { time: formatDuration(job.eta) }));
      return parts.join(" · ");
    }
    case "converting":
      if (job.kind === "sons" || job.kind === "links") return t("Création du zip…");
      return job.encoding ? t("Conversion… {pct}", { pct }) : t("Conversion…");
    case "processing":
      return job.kind === "version" ? t("Conversion… {pct}", { pct }) : t("Montage… {pct}", { pct });
    case "cancelled":
      return t("Annulé");
    case "error":
      return t(job.error || "Erreur");
    case "done":
      return hasRetry(job)
        ? t(job.retry.length > 1 ? "Zip dans le coffre. {n} liens n'ont pas marché." : "Zip dans le coffre. {n} lien n'a pas marché.", { n: job.retry.length })
        : "";
    default:
      return "";
  }
}

function updateJobNode(node, job) {
  node.job = job;
  node.title.textContent = t(job.title);
  node.title.title = t(job.title);

  if (node.thumbSrc !== (job.thumbnail || null)) {
    node.thumbSrc = job.thumbnail || null;
    node.thumb.replaceChildren(
      job.thumbnail
        ? h("img", { src: job.thumbnail, alt: "", referrerpolicy: "no-referrer" })
        : icon({ edit: "scissors", sons: "archive", links: "archive", version: "sparkle" }[job.kind] || "download")
    );
  }

  const active = ACTIVE.has(job.status);
  const busy = job.status === "queued" || (job.status === "converting" && !job.encoding);
  node.progress.classList.toggle("hidden", !active);
  node.progress.classList.toggle("is-busy", busy);
  node.fill.style.width = busy ? "100%" : `${job.progress || 0}%`;

  node.meta.textContent = node.cancelling && active ? t("Annulation…") : jobStatusText(job);
  node.meta.classList.toggle("is-error", job.status === "error");
  node.root.classList.toggle("is-muted", job.status === "cancelled");

  // Raté : chercher le même morceau ailleurs (YouTube / Deezer / Qobuz)
  const retry = hasRetry(job);
  node.retry.classList.toggle("hidden", !retry && !(job.kind === "download" && job.status === "error"));
  node.retry.textContent = retry
    ? t(job.retry.length > 1 ? "Chercher les {n} ratés" : "Chercher le raté", { n: job.retry.length })
    : t("Chercher ailleurs");

  node.action.textContent = active ? t("Annuler") : t("Retirer");
  node.action.disabled = Boolean(node.cancelling && active);
}

async function onJobAction(node) {
  const job = node.job;
  try {
    if (ACTIVE.has(job.status)) {
      node.cancelling = true;
      updateJobNode(node, job);
      await api(`/api/jobs/${job.id}/cancel`, { method: "POST" });
      startPolling();
    } else {
      await api(`/api/jobs/${job.id}`, { method: "DELETE" });
      node.root.remove();
      queueNodes.delete(job.id);
      queueEmpty.classList.toggle("hidden", queueNodes.size > 0);
    }
  } catch (e) {
    showError(e.message);
  }
}

// ---------------------------------------------------------------------------
// Bibliothèque
// ---------------------------------------------------------------------------

let libraryItems = [];
let vaultStats = null; // ce qui est dans les dossiers donnés à l'appli, sans doublon (/api/stats)

async function loadLibrary(highlightIds = []) {
  try {
    libraryItems = await api("/api/library");
  } catch (e) {
    return;
  }
  try {
    vaultStats = await api("/api/stats");
  } catch (e) {
    vaultStats = null; // ancienne version du serveur : stats d'après le coffre affiché
  }
  renderLibrary(highlightIds);
}

function renderLibrary(highlightIds = []) {
  const filter = libraryFilter.value.trim().toLowerCase();
  const items = filter
    ? libraryItems.filter((i) => i.title.toLowerCase().includes(filter))
    : libraryItems;

  const total = libraryItems.reduce((sum, i) => sum + i.size, 0);
  const n = libraryItems.length;
  libraryStats.textContent = n ? t(n > 1 ? "{n} médias · {size}" : "{n} média · {size}", { n, size: formatBytes(total) }) : "";
  renderStats();
  libraryFilter.classList.toggle("hidden", n < 6 && !filter);

  libraryEmpty.classList.toggle("hidden", items.length > 0);
  libraryEmpty.textContent = n
    ? t("Aucun titre ne correspond à ce filtre.")
    : t("Ton coffre est vide pour l’instant. Ce que tu mets au coffre apparaîtra ici.");

  // Rangés par jour, du plus récent au plus ancien
  const rows = [];
  let lastDay = null;
  items.forEach((item) => {
    const day = dayLabel(item.created);
    if (day !== lastDay) {
      rows.push(h("li", { class: "item-day", "aria-hidden": "true" }, day));
      lastDay = day;
    }
    rows.push(libraryRow(item, highlightIds.includes(item.id)));
  });
  libraryList.replaceChildren(...rows);
  renderSelection();
}

// ---------------------------------------------------------------------------
// En-tête « MediaVior » : petit mot et pastilles de stats
// ---------------------------------------------------------------------------

const statsEl = document.getElementById("stats");
const heroHello = document.getElementById("heroHello");

function sinceText(timestamp) {
  const minutes = Math.max(0, Math.round((Date.now() / 1000 - timestamp) / 60));
  if (minutes < 1) return t("à l'instant");
  if (minutes < 60) return t(minutes > 1 ? "il y a {n} minutes" : "il y a {n} minute", { n: minutes });
  const hours = Math.round(minutes / 60);
  if (hours < 24) return t(hours > 1 ? "il y a {n} heures" : "il y a {n} heure", { n: hours });
  const days = Math.round(hours / 24);
  return t(days > 1 ? "il y a {n} jours" : "il y a {n} jour", { n: days });
}

// Durée seule (« 10 min », « 2 h ») pour la case « à écouter » du coffre
function listenValue(seconds) {
  const hours = Math.floor(seconds / 3600);
  if (hours >= 1) return t("{n} h", { n: hours });
  return t("{n} min", { n: Math.max(1, Math.round(seconds / 60)) });
}

// Stats : d'après l'appli (dossiers donnés, sans doublon), sinon le coffre affiché
function statsNumbers() {
  if (vaultStats && typeof vaultStats.total === "number") {
    const s = vaultStats;
    return { n: s.total, audio: s.audio, video: s.video, archive: s.archive, size: s.size, seconds: s.duration, last: s.last };
  }
  const items = libraryItems;
  const count = (mode) => items.filter((i) => i.mode === mode).length;
  return {
    n: items.length, audio: count("audio"), video: count("video"), archive: count("archive"),
    size: items.reduce((sum, i) => sum + i.size, 0),
    seconds: items.reduce((sum, i) => sum + (i.duration || 0), 0),
    last: items.length ? items[0].created : null,
  };
}

function renderStats() {
  const st = statsNumbers();
  if (!st.n) {
    heroHello.textContent = t("Colle un lien pour mettre ton premier média à l'abri.");
    statsEl.replaceChildren();
    return;
  }
  heroHello.textContent = t("Dernier média rangé {since}.", { since: sinceText(st.last) });
  const size = st.size;
  const seconds = st.seconds;
  const n = st.n;
  const chip = (kind, iconName, strong, text) =>
    h("div", { class: `stat tint tint--${kind}` }, icon(iconName), h("b", {}, strong), h("span", { class: "stat__label" }, text));
  const chips = [chip("neutral", "lock", n, t(n > 1 ? "médias à l'abri" : "média à l'abri"))];
  const sons = st.audio;
  const videos = st.video;
  const zips = st.archive;
  if (sons) chips.push(chip("son", "music", sons, t(sons > 1 ? "sons" : "son")));
  if (videos) chips.push(chip("video", "film", videos, t(videos > 1 ? "vidéos" : "vidéo")));
  if (zips) chips.push(chip("zip", "box", zips, `zip${zips > 1 ? "s" : ""}`));
  chips.push(chip("neutral", "disk", formatBytes(size), t("sur le disque")));
  if (seconds) chips.push(chip("neutral", "music", listenValue(seconds), t("à écouter")));
  // Le total en titre, le détail en petites cases sur deux colonnes (chiffre au-dessus, mot en dessous)
  chips[0].classList.add("stat--total");
  statsEl.replaceChildren(...chips);
}

function dayLabel(timestamp) {
  const date = new Date(timestamp * 1000);
  const now = new Date();
  if (date.toDateString() === now.toDateString()) return t("Aujourd'hui");
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (date.toDateString() === yesterday.toDateString()) return t("Hier");
  const label = date.toLocaleDateString(LOCALE, {
    weekday: "long",
    day: "numeric",
    month: "long",
    year: date.getFullYear() === now.getFullYear() ? undefined : "numeric",
  });
  return label.charAt(0).toUpperCase() + label.slice(1);
}

function libraryRow(item, isNew) {
  const fallback = () => icon({ audio: "music", archive: "box" }[item.mode] || "film");
  const kind = { audio: "son", archive: "zip" }[item.mode] || "video";
  const thumb = item.thumbnail
    ? h("img", {
        src: item.thumbnail,
        alt: "",
        loading: "lazy",
        referrerpolicy: "no-referrer",
        onerror: (e) => e.target.replaceWith(fallback()),
      })
    : fallback();

  // Titre d'un zip (« Plusieurs liens · 3 fichiers ») : écrit par le serveur, traduit ici
  const shownTitle = item.mode === "archive" ? t(item.title) : item.title;

  // Sous le titre : le format choisi et la durée (ou le nombre de fichiers d'un zip)
  const meta = [
    item.ext.toUpperCase(),
    item.duration ? formatDuration(item.duration) : null,
    item.mode === "archive" && item.count ? t(item.count > 1 ? "{n} fichiers" : "{n} fichier", { n: item.count }) : null,
    formatBytes(item.size),
  ].filter(Boolean).join(" · ");

  if (selecting) {
    const checked = selected.has(item.id);
    return h("li", {
      class: `item item--selectable${checked ? " is-selected" : ""}`,
      "data-id": item.id,
      role: "checkbox",
      "aria-checked": String(checked),
      tabindex: "0",
      onclick: () => toggleSelected(item.id),
      onkeydown: (e) => {
        if (e.key === " " || e.key === "Enter") {
          e.preventDefault();
          toggleSelected(item.id);
        }
      },
    },
      h("span", { class: "item__check", "aria-hidden": "true" }, icon("check")),
      h("div", { class: `item__thumb tint tint--${kind}` }, thumb),
      h("div", { class: "item__body" },
        h("div", { class: "item__title", title: shownTitle }, shownTitle),
        h("div", { class: "item__meta" }, meta)));
  }

  return h("li", { class: `item${isNew ? " is-new" : ""}` },
    h("div", { class: `item__thumb tint tint--${kind}` }, thumb),
    h("div", { class: "item__body" },
      h("div", { class: "item__title", title: shownTitle }, shownTitle),
      h("div", { class: "item__meta" },
        item.edited ? h("span", { class: "tag tag--small" }, t("édité")) : null,
        meta,
        isNew ? h("span", { class: "item__stored" }, icon("lock"), t("rangé")) : null)),
    h("div", { class: "item__actions" },
      // Version PC : le fichier est déjà sur l'ordinateur, le bouton ouvre son dossier
      IS_LOCAL ? h("button", {
        type: "button",
        class: "icon-btn",
        onclick: () => api(`/api/local/reveal/${item.id}`, { method: "POST" }).catch((e) => showToast(e.message)),
        title: t("Ouvrir le dossier du fichier"),
        "aria-label": t("Ouvrir le dossier du fichier"),
      }, icon("folder")) : h("button", {
        type: "button",
        class: "icon-btn",
        onclick: () => downloadFile(`/api/file/${item.id}`),
        title: t("Retélécharger le fichier"),
        "aria-label": t("Retélécharger le fichier"),
      }, icon("download")),
      item.mode === "audio" ? h("button", {
        type: "button",
        class: "icon-btn",
        title: t("Infos du morceau : titre, interprètes, album"),
        "aria-label": t("Infos du morceau"),
        onclick: () => openTags(item),
      }, icon("tag")) : null,
      item.mode === "audio" ? h("button", {
        type: "button",
        class: "icon-btn",
        title: t("Autre version : meilleure qualité ou plus léger"),
        "aria-label": t("Autre version"),
        onclick: () => openVersion({ items: [item] }),
      }, icon("sparkle")) : null,
      item.mode === "archive" ? null : h("a", {
        class: "icon-btn",
        href: `/edit/${item.id}`,
        title: t("Couper, fondus, volume…"),
        "aria-label": t("Ouvrir dans l'éditeur"),
      }, icon("scissors")),
      h("button", {
        type: "button",
        class: "icon-btn icon-btn--danger",
        title: t("Enlever du coffre"),
        "aria-label": t("Enlever du coffre"),
        onclick: () => deleteItem(item),
      }, icon("trash"))));
}

async function deleteItem(item) {
  const question = item.linked
    ? t("Enlever « {title} » du coffre ?\nLe fichier reste dans ton dossier.", { title: item.title })
    : t("Enlever « {title} » du coffre ?\nLe fichier sera définitivement effacé.", { title: item.title });
  if (!confirm(question)) return;
  try {
    await api(`/api/library/${item.id}`, { method: "DELETE" });
    libraryItems = libraryItems.filter((i) => i.id !== item.id);
    loadLibrary(); // stats à jour (le média enlevé n'y compte plus)
  } catch (e) {
    showError(e.message);
  }
}

libraryFilter.addEventListener("input", () => renderLibrary());

// ---------------------------------------------------------------------------
// Sélection multiple : télécharger ou supprimer plusieurs fichiers d'un coup
// ---------------------------------------------------------------------------

const selectBtn = document.getElementById("selectBtn");
const selbar = document.getElementById("selbar");
const selAll = document.getElementById("selAll");
const selCount = document.getElementById("selCount");
const selDownload = document.getElementById("selDownload");
const selDelete = document.getElementById("selDelete");
const selVersion = document.getElementById("selVersion");
selDownload.append(icon("download"), t("Télécharger"));
selVersion.append(icon("sparkle"), t("Autre version"));
selDelete.append(icon("trash"), t("Enlever"));

let selecting = false;
const selected = new Set();

function visibleItems() {
  const filter = libraryFilter.value.trim().toLowerCase();
  return filter ? libraryItems.filter((i) => i.title.toLowerCase().includes(filter)) : libraryItems;
}

function setSelecting(on) {
  selecting = on;
  selected.clear();
  renderLibrary();
}

function toggleSelected(id) {
  if (selected.has(id)) selected.delete(id);
  else selected.add(id);
  // Mise à jour sur place : garde le défilement et le focus clavier
  const row = libraryList.querySelector(`[data-id="${id}"]`);
  if (row) {
    row.classList.toggle("is-selected", selected.has(id));
    row.setAttribute("aria-checked", String(selected.has(id)));
  }
  renderSelection();
}

function renderSelection() {
  // Un fichier supprimé entre-temps ne reste pas sélectionné
  const known = new Set(libraryItems.map((i) => i.id));
  for (const id of selected) if (!known.has(id)) selected.delete(id);
  if (!libraryItems.length) selecting = false;

  selectBtn.classList.toggle("hidden", !libraryItems.length);
  selectBtn.textContent = selecting ? t("Terminé") : t("Sélectionner");
  selectBtn.setAttribute("aria-pressed", String(selecting));
  document.getElementById("library").classList.toggle("is-selecting", selecting);
  selbar.classList.toggle("hidden", !selecting);
  if (!selecting) return;

  const n = selected.size;
  const visible = visibleItems();
  const allVisible = visible.length > 0 && visible.every((i) => selected.has(i.id));
  selAll.textContent = allVisible ? t("Tout désélectionner") : t("Tout sélectionner");
  selCount.textContent = n ? t(n > 1 ? "{n} sélectionnés" : "{n} sélectionné", { n }) : t("Choisis des fichiers");
  selDownload.disabled = !n;
  selDelete.disabled = !n;
  selVersion.disabled = !libraryItems.some((i) => selected.has(i.id) && i.mode === "audio");
}

selVersion.addEventListener("click", () => {
  const items = libraryItems.filter((i) => selected.has(i.id));
  if (items.length) openVersion({ items });
});
document.getElementById("versionOpenBtn")?.addEventListener("click", () => {
  // En mode sélection : les sons cochés ; sinon la fenêtre propose de choisir un dossier
  const items = selecting ? libraryItems.filter((i) => selected.has(i.id)) : [];
  openVersion({ items });
});

selectBtn.addEventListener("click", () => setSelecting(!selecting));

selAll.addEventListener("click", () => {
  const visible = visibleItems();
  const allVisible = visible.every((i) => selected.has(i.id));
  visible.forEach((i) => (allVisible ? selected.delete(i.id) : selected.add(i.id)));
  renderLibrary();
});

selDownload.addEventListener("click", () => {
  const ids = [...selected];
  if (!ids.length) return;
  // Un seul fichier : tel quel. Plusieurs : un zip (un seul téléchargement, aussi sur téléphone)
  const href = ids.length === 1 ? `/api/file/${ids[0]}` : `/api/files.zip?ids=${ids.join(",")}`;
  downloadFile(href);
  if (ids.length > 1) showToast(t("Préparation du zip ({n} fichiers)… le téléchargement va démarrer.", { n: ids.length }));
  setSelecting(false);
});

selDelete.addEventListener("click", async () => {
  const items = libraryItems.filter((i) => selected.has(i.id));
  if (!items.length) return;
  const n = items.length;
  const linked = items.filter((i) => i.linked).length;
  const question = (n === 1
    ? t("Enlever « {title} » du coffre ?\nCette action est définitive.", { title: items[0].title })
    : t("Enlever ces {n} fichiers du coffre ?\nCette action est définitive.", { n }))
    + (linked ? `\n${t("Les sons de tes dossiers de musique restent dans leur dossier.")}` : "");
  if (!confirm(question)) return;
  selDelete.disabled = true;
  selDelete.classList.add("is-loading");
  const failures = [];
  for (const item of items) {
    try {
      await api(`/api/library/${item.id}`, { method: "DELETE" });
    } catch (e) {
      failures.push(`${item.title} : ${e.message}`);
    }
  }
  selDelete.classList.remove("is-loading");
  await loadLibrary();
  setSelecting(false);
  const done = n - failures.length;
  if (done) showToast(t(done > 1 ? "{n} fichiers enlevés." : "{n} fichier enlevé.", { n: done }));
  if (failures.length) alert(`${t("Impossible d'enlever :")}\n${failures.join("\n")}`);
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && selecting && !document.querySelector("dialog[open]")) setSelecting(false);
});

// ---------------------------------------------------------------------------
// Démarrage
// ---------------------------------------------------------------------------

// Lien reçu via le partage Android (appli installée) ou via /?url=...
function consumeSharedLink() {
  const params = new URLSearchParams(location.search);
  const shared = ["url", "text", "title"].map((k) => params.get(k)).filter(Boolean).join(" ");
  if (!shared) return;
  history.replaceState(null, "", location.pathname);
  showView("telecharger");
  const urls = extractUrls(shared);
  if (!urls.length) {
    showError(t("Aucun lien trouvé dans le contenu partagé."));
    return;
  }
  urlInput.value = urls.join("\n");
  autoGrow();
  handleInput();
}

async function init() {
  loadLibrary();
  try {
    const jobs = await api("/api/jobs");
    jobs.filter((j) => j.status === "done").forEach((j) => seenDone.add(j.id));
    renderQueue(jobs);
  } catch (e) {
    /* le suivi ci-dessous réessaiera */
  }
  startPolling();
  consumeSharedLink();
}

// Retour sur l'onglet / l'appli : on rafraîchit ce qui a pu changer entre-temps
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") {
    startPolling();
    loadLibrary();
  }
});

init();
