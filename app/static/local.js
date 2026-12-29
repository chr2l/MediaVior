// Version PC (ouvrir le dossier, quitter) et prompt pour installer MediaVior chez soi.

const openFolderBtn = document.getElementById("openFolderBtn");
if (openFolderBtn) {
  openFolderBtn.addEventListener("click", () => {
    api("/api/local/open-folder", { method: "POST" }).catch((e) => showToast(e.message));
  });
}

const quitBtn = document.getElementById("quitBtn");
if (quitBtn) {
  quitBtn.addEventListener("click", async () => {
    const busy = document.querySelector("#queueList li");
    if (busy && !confirm(t("Des téléchargements sont en cours. Quitter quand même ?"))) return;
    try {
      await api("/api/local/quit", { method: "POST" });
    } catch (e) {
      /* le serveur s'arrête : rien à afficher */
    }
    document.body.replaceChildren(
      h("div", { class: "quit-screen" },
        h("p", {}, t("MediaVior est fermé. Tu peux fermer cette fenêtre.")),
        h("p", { class: "hint" }, t("Pour le rouvrir : double-clic sur l'icône MediaVior du bureau."))),
    );
    // Fenêtre Windows de MediaVior : elle se ferme d'elle-même
    if (window.pywebview && window.pywebview.api) setTimeout(() => window.pywebview.api.fermer(), 1500);
    setTimeout(() => window.close(), 400);
  });
}

const promptDialog = document.getElementById("promptDialog");
const promptOpen = document.getElementById("promptOpen");
const promptText = document.getElementById("promptText");
const promptCopy = document.getElementById("promptCopy");
document.getElementById("promptClose").append(icon("close"));
document.getElementById("promptClose").addEventListener("click", () => promptDialog.close());
promptDialog.addEventListener("click", (e) => {
  if (e.target === promptDialog) promptDialog.close(); // clic sur le fond
});

async function loadPrompt() {
  if (promptText.value) return promptText.value;
  const res = await fetch(`/api/prompt?lang=${LANG}`);
  if (!res.ok) throw new Error(t("Prompt introuvable."));
  promptText.value = await res.text();
  return promptText.value;
}

// Met en avant le bouton de téléchargement du système de la personne
const userOs = (() => {
  const ua = navigator.userAgent;
  // Téléphone ou tablette (un iPad se présente comme un Mac, mais tactile) : rien à mettre en avant
  if (/Android|iPhone|iPad|Mobile/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) return "";
  return /Windows/.test(ua) ? "win" : /Macintosh|Mac OS X/.test(ua) ? "mac" : /Linux/.test(ua) ? "linux" : "";
})();
for (const box of document.querySelectorAll(".dl-buttons")) {
  const mine = userOs && box.querySelector(`[data-os="${userOs}"]`);
  if (!mine) continue;
  mine.classList.add("is-mine");
  mine.lastChild.textContent = t("Télécharger pour {os}", { os: mine.lastChild.textContent });
  box.prepend(mine);
}

for (const opener of [promptOpen, document.getElementById("showcasePrompt")]) {
  if (!opener) continue;
  opener.addEventListener("click", async () => {
    promptDialog.showModal();
    try {
      await loadPrompt();
    } catch (e) {
      promptText.value = e.message;
    }
  });
}

promptCopy.addEventListener("click", async () => {
  try {
    const text = await loadPrompt();
    try {
      await navigator.clipboard.writeText(text);
    } catch (e) {
      // http:// sur le réseau local : pas d'accès au presse-papiers moderne
      promptText.select();
      document.execCommand("copy");
    }
    promptCopy.textContent = t("Copié ✓");
    setTimeout(() => (promptCopy.textContent = t("Copier le prompt")), 2000);
  } catch (e) {
    showToast(e.message);
  }
});

// ---------------------------------------------------------------------------
// Téléphone relié (QR code) : voir app/jumelage.py
// ---------------------------------------------------------------------------

const phoneDialog = document.getElementById("phoneDialog");
if (phoneDialog) {
  const qrBox = document.getElementById("phoneQr");
  const status = document.getElementById("phoneStatus");
  const forgetBtn = document.getElementById("phoneForget");
  let poll = null;
  let shownAt = 0;

  const setStatus = (text, kind = "") => {
    status.textContent = text;
    status.className = "phone-dialog__status" + (kind ? " is-" + kind : "");
  };

  const showStatus = (s) => {
    forgetBtn.hidden = !s.jumeles;
    if (!s.dispo) return setStatus(t(s.raison || "Indisponible pour l'instant."), "error");
    if (s.nouveau > shownAt) return setStatus(t("Téléphone relié ✓ Tu peux fermer cette fenêtre."), "ok");
    if (s.erreur && !s.connecte) return setStatus(t(s.erreur), "error");
    if (!s.connecte) return setStatus(t("Connexion au relais…"));
    const n = s.jumeles;
    if (!n) return setStatus(t("En attente du téléphone…"));
    const linked = t(n > 1 ? "{n} téléphones reliés" : "{n} téléphone relié", { n });
    const online = s.en_ligne
      ? t(s.en_ligne > 1 ? ", {n} connectés en ce moment" : ", {n} connecté en ce moment", { n: s.en_ligne })
      : "";
    setStatus(`${linked}${online}.`);
  };

  const newQr = async () => {
    qrBox.replaceChildren(h("span", { class: "hint" }, t("Préparation du QR code…")));
    try {
      const s = await api("/api/local/telephone/qr", { method: "POST" });
      shownAt = Date.now() / 1000;
      qrBox.replaceChildren(h("img", { src: s.qr, alt: t("QR code à scanner avec le téléphone") }));
      showStatus(s);
    } catch (e) {
      qrBox.replaceChildren(h("span", { class: "hint" }, e.message));
    }
  };

  const refresh = async () => {
    try {
      showStatus(await api("/api/local/telephone"));
    } catch (e) {
      /* fenêtre en cours de fermeture */
    }
  };

  document.getElementById("phoneClose").append(icon("close"));
  document.getElementById("phoneClose").addEventListener("click", () => phoneDialog.close());
  phoneDialog.addEventListener("click", (e) => e.target === phoneDialog && phoneDialog.close());
  phoneDialog.addEventListener("close", () => clearInterval(poll));
  document.getElementById("phoneNewQr").addEventListener("click", newQr);
  forgetBtn.addEventListener("click", async () => {
    if (!confirm(t("Oublier tous les téléphones reliés ? Il faudra rescanner un QR code."))) return;
    try {
      await api("/api/local/telephone/oublier", { method: "POST" });
      await newQr();
    } catch (e) {
      showToast(e.message);
    }
  });
  document.getElementById("phoneBtn").addEventListener("click", () => {
    phoneDialog.showModal();
    newQr();
    clearInterval(poll);
    poll = setInterval(refresh, 2000);
  });
}

// ---------------------------------------------------------------------------
// Extension de navigateur, sans le Chrome Web Store : voir /api/local/extension
// ---------------------------------------------------------------------------

const extDialog = document.getElementById("extDialog");
if (extDialog) {
  const pathEl = document.getElementById("extPath");
  const prepareBtn = document.getElementById("extPrepare");
  const copyBtn = document.getElementById("extCopy");
  const showPath = (text, kind = "") => {
    pathEl.textContent = text;
    pathEl.className = "ext-steps__path" + (kind ? " is-" + kind : "");
  };

  document.getElementById("extClose").append(icon("close"));
  document.getElementById("extClose").addEventListener("click", () => extDialog.close());
  extDialog.addEventListener("click", (e) => e.target === extDialog && extDialog.close());
  document.getElementById("extBtn").addEventListener("click", async () => {
    extDialog.showModal();
    try {
      const info = await api("/api/local/extension");
      if (info.ready) showPath(t("Dossier prêt : {folder}", { folder: info.folder }), "ok");
    } catch (e) {
      /* pas grave : le bouton « Préparer » refera la demande */
    }
  });
  prepareBtn.addEventListener("click", async () => {
    prepareBtn.disabled = true;
    try {
      const { folder } = await api("/api/local/extension", { method: "POST" });
      showPath(t("Dossier prêt : {folder}", { folder }), "ok");
    } catch (e) {
      showPath(e.message, "error");
    }
    prepareBtn.disabled = false;
  });
  copyBtn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText("chrome://extensions");
      copyBtn.textContent = t("Copié ✓");
      setTimeout(() => (copyBtn.textContent = t("Copier")), 2000);
    } catch (e) {
      showToast(t("Copie impossible : sélectionne l'adresse et copie-la à la main."));
    }
  });
}

// ---------------------------------------------------------------------------
// Nouvelle version de l'appli prête à installer (.exe, .dmg, AppImage)
// ---------------------------------------------------------------------------

const localBar = document.querySelector(".side__foot");

// Écran d'installation dans la fenêtre de l'appli (plus de fenêtre d'installeur Windows) :
// téléchargement avec pourcentage, puis installation ; MediaVior s'arrête pendant ce temps,
// et la page se recharge toute seule dès que la nouvelle version répond.
function showInstall(version) {
  document.querySelectorAll("dialog[open]").forEach((d) => d.close()); // ex. les Réglages
  const fill = h("div", { class: "progress__fill" });
  const pct = h("span", { class: "progress__text" }, "0 %");
  const bar = h("div", { class: "progress" }, h("div", { class: "progress__track" }, fill), pct);
  const status = h("p", { class: "hint" }, t("Téléchargement de la nouvelle version…"));
  const help = h("p", { class: "hint", hidden: true },
    t("C'est plus long que prévu. Si rien ne bouge, rouvre MediaVior depuis l'icône du bureau."));
  const box = h("div", { class: "install-box" },
    h("h2", {}, t("Mise à jour vers MediaVior {version}", { version })),
    bar, status, help);
  const screen = h("div", { class: "install-screen", role: "status", "aria-live": "polite" }, box);
  document.body.append(screen);
  const started = Date.now();
  let restarting = false;
  const tick = async () => {
    let r = null;
    try {
      r = await api("/api/local/maj");
    } catch (e) {
      /* MediaVior est arrêté pendant l'installation : on attend qu'il revienne */
    }
    const ins = r && r.install;
    if (r && (r.current === version || (restarting && !ins))) {
      status.textContent = t("C'est fait ! MediaVior redémarre…");
      fill.style.width = "100%";
      bar.classList.add("is-done");
      setTimeout(() => location.reload(), 800);
      return;
    }
    if (ins && ins.phase === "error") {
      status.textContent = t("Mise à jour impossible : {error}", { error: ins.error });
      const close = h("button", { type: "button", class: "btn btn--ghost btn--sm" }, t("Fermer"));
      close.addEventListener("click", () => location.reload());
      box.append(close);
      return;
    }
    if (ins && ins.phase === "download") {
      fill.style.width = ins.percent + "%";
      pct.textContent = ins.percent + " %";
    } else {
      restarting = true;
      bar.classList.add("is-busy");
      fill.style.width = "100%";
      pct.textContent = "";
      status.textContent = t("Installation… MediaVior se ferme puis se rouvre tout seul.");
    }
    help.hidden = Date.now() - started < 3 * 60 * 1000;
    setTimeout(tick, 700);
  };
  tick();
}

// Petite fenêtre de confirmation dans le style de l'appli (remplace confirm() du navigateur).
// Renvoie true si la personne clique sur le bouton principal.
function askConfirm(title, text, okLabel) {
  return new Promise((resolve) => {
    const dlg = document.createElement("dialog");
    dlg.className = "yt-dialog risk-dialog";
    const h = document.createElement("h2");
    h.className = "panel__title";
    h.textContent = title;
    const p = document.createElement("p");
    p.className = "hint";
    p.textContent = text;
    const foot = document.createElement("div");
    foot.className = "yt-dialog__foot";
    const no = document.createElement("button");
    no.type = "button";
    no.className = "btn btn--ghost btn--sm";
    no.textContent = t("Annuler");
    const yes = document.createElement("button");
    yes.type = "button";
    yes.className = "btn btn--solid btn--sm";
    yes.textContent = okLabel;
    foot.append(no, yes);
    dlg.append(h, p, foot);
    let ok = false;
    no.onclick = () => dlg.close();
    yes.onclick = () => { ok = true; dlg.close(); };
    dlg.addEventListener("close", () => { dlg.remove(); resolve(ok); });
    document.body.append(dlg);
    dlg.showModal();
    yes.focus();
  });
}

// Installe la nouvelle version (même chose depuis le panneau ou depuis les Réglages)
async function installUpdate(rel, btn) {
  const ok = rel.auto
    ? await askConfirm(t("Installer la nouvelle version ?"),
      t("MediaVior se ferme et se rouvre tout seul. Les téléchargements en cours sont arrêtés."), t("Mettre à jour"))
    : await askConfirm(t("Télécharger la nouvelle version ?"),
      t("Ouvre ensuite le fichier et glisse MediaVior dans Applications."), t("Télécharger"));
  if (!ok) return;
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = t("Mise à jour…");
  try {
    await api("/api/local/maj", { method: "POST" });
    if (rel.auto) return showInstall(rel.version);
  } catch (e) {
    showToast(e.message);
  }
  btn.disabled = false;
  btn.textContent = label;
}

// Bouton « Mettre à jour » en bas du panneau, et petit rond « ! » sur « Réglages »
let pendingRelease = null;
function showUpdateButton(rel) {
  if (!localBar || !rel.version) return;
  pendingRelease = rel;
  const gear = document.getElementById("settingsBtn");
  if (gear && !gear.querySelector(".side-tool__badge")) {
    gear.classList.add("side-tool--alert");
    gear.title = t("Nouvelle version disponible : {version}.", { version: rel.version });
    gear.append(h("span", { class: "side-tool__badge", "aria-hidden": "true" }, "!"));
  }
  let btn = document.getElementById("updateBtn");
  if (!btn) {
    btn = h("button", { type: "button", class: "btn btn--ghost btn--sm", id: "updateBtn" });
    btn.addEventListener("click", () => installUpdate(btn._rel, btn));
    localBar.prepend(btn);
  }
  btn._rel = rel;
  btn.textContent = t("Mettre à jour ({version})", { version: rel.version });
}

if (localBar) {
  const checkUpdate = async () => {
    try {
      showUpdateButton(await api("/api/local/maj"));
    } catch (e) {
      /* pas de réponse : on réessaiera plus tard */
    }
  };
  setTimeout(checkUpdate, 8000);
  setInterval(checkUpdate, 30 * 60 * 1000);
}

// ---------------------------------------------------------------------------
// Sources avec abonnement branchées : pastilles dans les Réglages, et ligne sous la case du lien
// ---------------------------------------------------------------------------

const SERVICES = [["qobuz", "Qobuz", "streamrip"], ["deezer", "Deezer", "streamrip"], ["spotify", "Spotify", "votify"]];

// all : aussi les services pas encore réglés (dans les Réglages), sinon seulement les branchés
function renderServiceChips(box, state, all) {
  box.replaceChildren();
  SERVICES.forEach(([key, name, tool]) => {
    // Spotify marche aussi sans Votify : le morceau est retrouvé sur Deezer
    const viaDeezer = key === "spotify" && !state.spotify && Boolean(state.deezer);
    const on = Boolean(state[key]) || viaDeezer;
    const available = state[tool] || (key === "spotify" && state.streamrip);
    if ((!all && !on) || !available) return;
    box.append(h("span", { class: `svc-chip${on ? " is-on" : ""}` },
      h("span", { class: "svc-chip__dot", "aria-hidden": "true" }),
      h("span", { class: "svc-chip__name" }, name),
      h("span", { class: "svc-chip__state" }, viaDeezer ? t("via Deezer") : on ? t("branché") : t("pas réglé"))));
  });
}

const subsLine = document.getElementById("subsLine");
function renderSubsLine(state) {
  if (!subsLine) return;
  const on = state && SERVICES.some(([key]) => state[key]);
  subsLine.classList.toggle("hidden", !on);
  if (!on) return;
  const chips = h("span", { class: "svc-chips" });
  renderServiceChips(chips, state, false);
  subsLine.replaceChildren(h("span", { class: "subs__label" }, t("Abonnements branchés")), chips);
}
if (subsLine && localBar) {
  subsLine.addEventListener("click", () => {
    document.getElementById("settingsBtn")?.click();
    setTimeout(() => document.getElementById("settingsStreamripRow")?.scrollIntoView({ block: "center" }), 300);
  });
  api("/api/local/settings").then((s) => renderSubsLine(s.streamrip)).catch(() => {});
}

// ---------------------------------------------------------------------------
// Réglages : dossiers des médias, connexion du navigateur, démarrage, langue, mise à jour
// ---------------------------------------------------------------------------

const settingsDialog = document.getElementById("settingsDialog");
if (settingsDialog) {
  const folderEl = document.getElementById("settingsFolder");
  const pickBtn = document.getElementById("settingsPick");
  const moveBox = document.getElementById("settingsMove");
  const autoBox = document.getElementById("settingsAutostart");
  const autoRow = document.getElementById("settingsAutostartRow");
  const versionEl = document.getElementById("settingsVersion");
  const splitBox = document.getElementById("settingsSplit");
  const kindsBox = document.getElementById("settingsKinds");
  const audioEl = document.getElementById("settingsAudio");
  const videoEl = document.getElementById("settingsVideo");
  const loginSel = document.getElementById("settingsLogin");
  const loginError = document.getElementById("settingsLoginError");
  const srRow = document.getElementById("settingsStreamripRow");
  const srState = document.getElementById("settingsStreamripState");
  const srForm = document.getElementById("settingsStreamripForm");
  const srEmail = document.getElementById("settingsQobuzEmail");
  const srPass = document.getElementById("settingsQobuzPassword");
  const srArl = document.getElementById("settingsDeezerArl");
  const srSpDc = document.getElementById("settingsSpotifySpDc");
  const riskDialog = document.getElementById("riskDialog");
  const riskAgree = document.getElementById("riskAgree");
  const riskOk = document.getElementById("riskOk");
  // Avertissement à chaque activation d'une connexion ou d'un compte : true si la personne accepte
  const askRisk = () => new Promise((resolve) => {
    riskAgree.checked = false;
    riskOk.disabled = true;
    const done = (ok) => {
      riskDialog.removeEventListener("close", onClose);
      riskDialog.close();
      resolve(ok);
    };
    const onClose = () => done(false);
    riskOk.onclick = () => done(true);
    document.getElementById("riskCancel").onclick = () => done(false);
    riskDialog.addEventListener("close", onClose);
    riskDialog.showModal();
  });
  riskAgree.addEventListener("change", () => { riskOk.disabled = !riskAgree.checked; });

  const show = (s) => {
    folderEl.textContent = s.folder;
    if (openFolderBtn) openFolderBtn.title = s.folder;
    moveBox.parentElement.hidden = !s.count;
    autoRow.hidden = s.autostart === null;
    autoBox.checked = !!s.autostart;
    versionEl.textContent = s.version ? t("MediaVior version {v}", { v: s.version }) : "";
    updateRow.hidden = !s.version; // seulement l'appli installée (.exe, .dmg, AppImage)
    if (pendingRelease && !foundRel) showFound(pendingRelease); // déjà détectée en arrière-plan
    const split = Boolean(s.audio_folder || s.video_folder);
    if (split || !kindsBox.hidden) {
      splitBox.checked = true;
      kindsBox.hidden = false;
    }
    loginSel.value = s.login_browser || "";
    loginError.hidden = !(s.login_browser && s.login_error);
    loginError.textContent = s.login_error
      ? t("La dernière lecture de la connexion a échoué, le téléchargement s'est fait sans : {err}", { err: s.login_error }) : "";
    srRow.hidden = !s.streamrip; // seulement si streamrip est installé
    if (s.streamrip) {
      renderServiceChips(srState, s.streamrip, true);
      renderSubsLine(s.streamrip);
      srForm.querySelectorAll("[data-tool]").forEach((el) => { el.hidden = !s.streamrip[el.dataset.tool]; });
      srEmail.value = s.streamrip.qobuz || "";
    }
    audioEl.textContent = s.audio_folder || s.folder;
    videoEl.textContent = s.video_folder || s.folder;
    showWindowRow(s.window);
  };
  const save = async (body) => show(await api("/api/local/settings", { method: "POST", body }));

  // « Rechercher une mise à jour » : redemande tout de suite à GitHub
  const updateRow = document.getElementById("settingsUpdateRow");
  const checkBtn = document.getElementById("settingsCheck");
  const installBtn = document.getElementById("settingsInstall");
  const updateMsg = document.getElementById("settingsUpdateMsg");
  let foundRel = null;
  // Une seule ligne de texte et un seul bouton à la même place : la boîte garde sa taille
  const showFound = (rel) => {
    foundRel = rel;
    updateMsg.textContent = t("Version {version} disponible.", { version: rel.version });
    updateMsg.hidden = false;
    installBtn.textContent = t("Mettre à jour");
    installBtn.hidden = false;
    checkBtn.hidden = true;
  };
  checkBtn.addEventListener("click", async () => {
    checkBtn.disabled = true;
    checkBtn.textContent = t("Recherche…");
    installBtn.hidden = true;
    try {
      const res = await api("/api/local/maj/verifier", { method: "POST" });
      foundRel = null;
      if (res.release && res.release.version) {
        showFound(res.release);
        showUpdateButton(res.release);
      } else {
        updateMsg.textContent = t("MediaVior est à jour.");
      }
    } catch (e) {
      updateMsg.textContent = e.message;
    }
    updateMsg.hidden = false;
    checkBtn.disabled = false;
    checkBtn.textContent = t("Rechercher une mise à jour");
  });
  installBtn.addEventListener("click", () => foundRel && installUpdate(foundRel, installBtn));

  // Fenêtre aux couleurs de MediaVior : installer l'appli dans Edge/Chrome (une seule fois).
  // Ensuite le lanceur ouvre cette fenêtre-là, et la page dessine la barre du haut (.titlebar).
  const winRow = document.getElementById("settingsWindowRow");
  const winBtn = document.getElementById("settingsWindow");
  const winDesc = document.getElementById("settingsWindowDesc");
  const ownTitlebar = matchMedia("(display-mode: window-controls-overlay)");
  let installPrompt = null;
  let winState = null;
  function showWindowRow(state) {
    if (state !== undefined) winState = state;
    winRow.hidden = !winState || winState.installed || !winState.browser || ownTitlebar.matches;
  }
  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault(); // pas de bandeau du navigateur : le bouton des réglages s'en charge
    installPrompt = e;
  });
  window.addEventListener("appinstalled", () => {
    installPrompt = null;
    if (winState) winState.installed = true;
    showWindowRow();
    showToast(t("C'est fait : MediaVior s'ouvrira désormais dans sa fenêtre."));
  });
  winBtn.addEventListener("click", async () => {
    if (installPrompt) {
      installPrompt.prompt();
      await installPrompt.userChoice.catch(() => null);
      return;
    }
    try {
      // La fenêtre de l'appli n'a pas le bouton « Installer » : un onglet ordinaire, si.
      await api("/api/local/fenetre", { method: "POST" });
      showToast(t("Edge ou Chrome s'ouvre : clique sur « Installer » dans les réglages qui s'affichent."));
    } catch (e) {
      showToast(e.message);
    }
  });
  // Onglet ouvert par le bouton ci-dessus : on montre directement le bouton « Installer »
  if (new URLSearchParams(location.search).has("fenetre")) {
    history.replaceState(null, "", "/");
    setTimeout(() => {
      document.getElementById("settingsBtn").click();
      winRow.scrollIntoView({ block: "center" });
      // Pas de proposition du navigateur (déjà installé, ou navigateur qui ne le permet pas) :
      // on explique où cliquer.
      setTimeout(() => {
        if (installPrompt) return;
        winBtn.hidden = true;
        winDesc.textContent = t("Clique sur l'icône « Installer » au bout de la barre d'adresse (ou menu ⋯ > Applications > Installer MediaVior).");
      }, 2500);
    }, 400);
  }

  document.getElementById("settingsClose").append(icon("close"));
  document.getElementById("settingsClose").addEventListener("click", () => settingsDialog.close());
  settingsDialog.addEventListener("click", (e) => e.target === settingsDialog && settingsDialog.close());
  document.getElementById("settingsBtn").addEventListener("click", async () => {
    settingsDialog.showModal();
    try {
      // Nouvelle version déjà connue du lanceur (vérifiée au lancement puis toutes les 6 h)
      if (!pendingRelease) api("/api/local/maj").then((rel) => {
        showUpdateButton(rel);
        if (rel.version && !foundRel) showFound(rel);
      }).catch(() => {});
      show(await api("/api/local/settings"));
    } catch (e) {
      showToast(e.message);
    }
  });

  loginSel.addEventListener("change", async () => {
    try {
      if (loginSel.value && !(await askRisk())) {
        show(await api("/api/local/settings")); // remet le choix précédent
        return;
      }
      await save({ login_browser: loginSel.value, accept_risks: Boolean(loginSel.value) });
      showToast(loginSel.value
        ? t("Connexion activée : les prochains téléchargements l'utiliseront.")
        : t("Connexion désactivée."));
    } catch (e) {
      showToast(e.message);
    }
  });

  document.getElementById("settingsStreamripBtn").addEventListener("click", () => { srForm.hidden = !srForm.hidden; });
  const saveStreamrip = async (body, done) => {
    try {
      await save(body);
      srPass.value = "";
      srArl.value = "";
      srSpDc.value = "";
      showToast(done);
    } catch (e) {
      showToast(e.message);
    }
  };
  // Petit bouton « ? » à côté de chaque case : ouvre / ferme son mode d'emploi
  const toggleHelp = (id, open) => {
    const box = document.getElementById(id);
    const btn = srForm.querySelector(`[aria-controls="${id}"]`);
    const show = open ?? box.hidden;
    box.hidden = !show;
    btn.setAttribute("aria-expanded", String(show));
  };
  srForm.querySelectorAll(".help-q").forEach((btn) =>
    btn.addEventListener("click", () => toggleHelp(btn.getAttribute("aria-controls"))));
  document.getElementById("settingsStreamripSave").addEventListener("click", async () => {
    const body = { qobuz_email: srEmail.value, qobuz_password: srPass.value, deezer_arl: srArl.value,
      spotify_sp_dc: srSpDc.value };
    // Champs vides = garder l'existant : rien à envoyer pour eux
    ["qobuz_password", "deezer_arl", "spotify_sp_dc"].forEach((k) => { if (!body[k].trim()) delete body[k]; });
    // Valeur trop courte : souvent un copier-coller incomplet (le jeton arl fait environ 190 caractères)
    if ((body.deezer_arl && body.deezer_arl.trim().length < 100) || (body.spotify_sp_dc && body.spotify_sp_dc.trim().length < 50)) {
      if (body.deezer_arl && body.deezer_arl.trim().length < 100) toggleHelp("helpDeezer", true);
      if (body.spotify_sp_dc && body.spotify_sp_dc.trim().length < 50) toggleHelp("helpSpotify", true);
      showToast(t("Cette clé semble incomplète : copie toute la valeur (double-clic dessus, puis copier)."));
      return;
    }
    if (Object.values(body).some((v) => v.trim()) && !(await askRisk())) return;
    saveStreamrip({ ...body, accept_risks: true }, t("Identifiants enregistrés."));
  });
  document.getElementById("settingsStreamripClear").addEventListener("click", () =>
    saveStreamrip({ qobuz_email: "", deezer_arl: "", spotify_sp_dc: "" }, t("Identifiants effacés.")));

  // Une seule fenêtre de choix à la fois : les trois boutons « Choisir » attendent ensemble.
  const pickButtons = [pickBtn, ...settingsDialog.querySelectorAll("[data-pick-kind]")];
  const pickFolder = async (body) => {
    pickButtons.forEach((b) => { b.disabled = true; });
    try {
      return await api("/api/local/pick-folder", { method: "POST", body });
    } finally {
      pickButtons.forEach((b) => { b.disabled = false; });
    }
  };

  pickBtn.addEventListener("click", async () => {
    try {
      let { path, manual } = await pickFolder({ title: t("Dossier des médias MediaVior") });
      if (manual) path = prompt(t("Chemin complet du dossier où ranger les médias :"), folderEl.textContent);
      if (path) {
        await save({ folder: path.trim(), move: moveBox.checked });
        showToast(t("Les prochains médias arriveront dans ce dossier."));
        if (moveBox.checked && typeof loadLibrary === "function") loadLibrary();
      }
    } catch (e) {
      showToast(e.message);
    }
  });

  // Un dossier pour les sons, un pour les vidéos (ou le même pour les deux)
  splitBox.addEventListener("change", async () => {
    kindsBox.hidden = !splitBox.checked;
    if (splitBox.checked) return; // la personne choisit ensuite chaque dossier
    try {
      await save({ audio_folder: "", video_folder: "" });
      showToast(t("Sons et vidéos arriveront de nouveau dans le dossier principal."));
    } catch (e) {
      showToast(e.message);
    }
  });
  settingsDialog.querySelectorAll("[data-pick-kind]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const kind = btn.dataset.pickKind;
      const current = (kind === "audio" ? audioEl : videoEl).textContent;
      try {
        let { path, manual } = await pickFolder({
          kind,
          title: t(kind === "audio" ? "Dossier des sons MediaVior" : "Dossier des vidéos MediaVior"),
        });
        if (manual) path = prompt(t("Chemin complet du dossier :"), current);
        if (path) {
          await save({ [`${kind}_folder`]: path.trim() });
          showToast(t(kind === "audio" ? "Les prochains sons arriveront dans ce dossier." : "Les prochaines vidéos arriveront dans ce dossier."));
        }
      } catch (e) {
        showToast(e.message);
      }
    });
  });

  // Dossiers de musique : MediaVior lit leurs sons sans rien copier ni déplacer
  const linkedList = document.getElementById("settingsLinked");
  const linkAdd = document.getElementById("settingsLinkAdd");
  const linkRescan = document.getElementById("settingsLinkRescan");
  const linkFolderBtn = document.getElementById("linkFolderBtn");
  pickButtons.push(linkAdd);
  if (linkFolderBtn) pickButtons.push(linkFolderBtn);
  const showLinked = (folders) => {
    linkedList.replaceChildren(...folders.map((f) => h("li", { class: "settings-linked__row" },
      h("code", { class: "settings-path", title: f.path }, f.path),
      h("span", { class: "settings-linked__count" }, f.missing ? t("introuvable")
        : t(f.count > 1 ? "{n} sons" : "{n} son", { n: f.count })),
      h("button", { type: "button", class: "btn btn--quiet btn--sm", onclick: () => removeLinked(f) }, t("Retirer")))));
    linkRescan.hidden = !folders.length;
  };
  const loadLinked = async () => {
    try {
      showLinked(await api("/api/local/dossiers"));
    } catch (e) {
      /* rien à afficher */
    }
  };
  const doneMsg = (r) => {
    const parts = [];
    if (r.added) parts.push(t(r.added > 1 ? "{n} sons ajoutés au coffre" : "{n} son ajouté au coffre", { n: r.added }));
    if (r.removed) parts.push(t(r.removed > 1 ? "{n} sons qui n'y sont plus enlevés" : "{n} son qui n'y est plus enlevé", { n: r.removed }));
    return parts.length ? `${parts.join(", ")}.` : t("Rien de nouveau dans tes dossiers.");
  };
  const busy = (btn, on, label) => {
    btn.disabled = on;
    btn.classList.toggle("is-loading", on);
    if (label) btn.textContent = label;
  };
  const addLinked = async (btn) => {
    const label = btn.textContent;
    try {
      let { path, manual } = await pickFolder({ kind: "music", title: t("Dossier de musique à lire") });
      if (manual) path = prompt(t("Chemin complet du dossier de musique :"), "");
      if (!path) return;
      busy(btn, true, t("Lecture du dossier…"));
      const r = await api("/api/local/dossiers", { method: "POST", body: { path: path.trim() } });
      showLinked(r.folders);
      showToast(doneMsg(r));
      if (typeof loadLibrary === "function") loadLibrary();
    } catch (e) {
      showToast(e.message);
    } finally {
      busy(btn, false, label);
    }
  };
  const removeLinked = async (f) => {
    if (!confirm(t("Ne plus lire ce dossier ?\n{path}\nSes sons quittent le coffre, mais les fichiers restent où ils sont.", { path: f.path }))) return;
    try {
      const r = await api("/api/local/dossiers/retirer", { method: "POST", body: { path: f.path } });
      showLinked(r.folders);
      showToast(t("Dossier retiré. Tes fichiers n'ont pas bougé."));
      if (typeof loadLibrary === "function") loadLibrary();
    } catch (e) {
      showToast(e.message);
    }
  };
  linkAdd.addEventListener("click", () => addLinked(linkAdd));
  if (linkFolderBtn) linkFolderBtn.addEventListener("click", () => addLinked(linkFolderBtn));
  linkRescan.addEventListener("click", async () => {
    const label = linkRescan.textContent;
    busy(linkRescan, true, t("Lecture du dossier…"));
    try {
      const r = await api("/api/local/dossiers/relire", { method: "POST" });
      showLinked(r.folders);
      showToast(doneMsg(r));
      if (typeof loadLibrary === "function") loadLibrary();
    } catch (e) {
      showToast(e.message);
    } finally {
      busy(linkRescan, false, label);
    }
  });
  document.getElementById("settingsBtn").addEventListener("click", loadLinked);

  // Langue de l'appli (même choix que le lien « English / Français » en bas de page)
  const langSel = document.getElementById("settingsLang");
  langSel.value = window.LANG === "en" ? "en" : "fr";
  langSel.addEventListener("change", () => setLang(langSel.value));

  autoBox.addEventListener("change", async () => {
    try {
      await save({ autostart: autoBox.checked });
    } catch (e) {
      autoBox.checked = !autoBox.checked;
      showToast(e.message);
    }
  });
}

// ---------------------------------------------------------------------------
// Barre du haut dessinée par la page (style.css, « Barre du haut dessinée par la page ») :
// fenêtre Windows de MediaVior (boutons réduire / agrandir / fermer dessinés ici), ou appli
// installée dans Edge/Chrome en mode « window-controls-overlay » (boutons du navigateur).
// ---------------------------------------------------------------------------
(() => {
  const bar = document.querySelector(".titlebar");
  if (!bar) return;
  const body = document.body;
  const wco = matchMedia("(display-mode: window-controls-overlay)");
  const syncWco = () => {
    if (body.classList.contains("native-window")) return;
    body.classList.toggle("own-titlebar", wco.matches);
    body.classList.toggle("wco", wco.matches);
  };
  syncWco();
  wco.addEventListener("change", syncWco);

  const maxBtn = document.getElementById("winMax");
  const setMax = (on) => {
    maxBtn.textContent = on ? "" : "";
    maxBtn.title = t(on ? "Restaurer" : "Agrandir");
    maxBtn.setAttribute("aria-label", maxBtn.title);
    body.classList.toggle("win-max", on);
  };
  let started = false;
  const start = async () => {
    const api = window.pywebview && window.pywebview.api;
    if (started || !api || !api.fenetre) return;
    started = true;
    const info = await api.fenetre().catch(() => null);
    if (!info || !info.barre) return; // barre de Windows gardée
    body.classList.add("native-window", "own-titlebar");
    body.classList.remove("wco");
    if (!info.glisser_natif) {
      // Glisser de secours (pywebview) et double-clic pour agrandir
      bar.classList.add("pywebview-drag-region");
      bar.addEventListener("dblclick", async (e) => {
        if (!e.target.closest(".titlebar__ctl")) setMax(await api.agrandir());
      });
    }
    setMax(info.agrandie);
    document.getElementById("winMin").addEventListener("click", () => api.reduire());
    maxBtn.addEventListener("click", async () => setMax(await api.agrandir()));
    document.getElementById("winClose").addEventListener("click", () => api.fermer());
    bar.querySelectorAll(".titlebar__grip").forEach((grip) => grip.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      api.redimensionner(grip.dataset.bord);
    }));
    let timer = 0;
    window.addEventListener("resize", () => {
      clearTimeout(timer);
      timer = setTimeout(async () => setMax(await api.agrandie()), 150);
    });
  };
  if (window.pywebview && window.pywebview.api) start();
  else window.addEventListener("pywebviewready", start);
})();
