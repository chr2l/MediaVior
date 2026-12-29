// Accueil du premier lancement (version PC) : formats préférés, dossiers, autres réglages.
// Montré tant que la personne ne l'a ni fini ni passé (serveur : "welcome" de /api/local/settings).
// Tout ce qui est choisi ici s'enregistre tout de suite, avec les mêmes adresses que les Réglages.
// « Passer le didacticiel » ferme l'accueil pour de bon ; « Revoir l'accueil » (Réglages) le rouvre.

(() => {
  const dlg = document.getElementById("welcomeDialog");
  if (!dlg) return;
  const steps = [...dlg.querySelectorAll(".welcome__step")];
  const dots = [...document.getElementById("welcomeDots").children];
  const backBtn = document.getElementById("welcomeBack");
  const nextBtn = document.getElementById("welcomeNext");
  const msg = h("p", { class: "hint welcome__msg", role: "status" });
  dlg.querySelector(".yt-dialog__foot").before(msg);
  let step = 0;
  let settings = null;

  // Les petits avis s'affichent dans l'accueil : ceux de la page resteraient derrière la fenêtre
  const say = (text) => { msg.textContent = text || ""; };

  const show = (n) => {
    step = n;
    steps.forEach((s, i) => { s.hidden = i !== n; });
    dots.forEach((d, i) => d.classList.toggle("is-on", i <= n));
    backBtn.hidden = n === 0;
    const last = n === steps.length - 1;
    nextBtn.textContent = n === 0 ? t("Commencer") : last ? t("C'est parti") : t("Suivant");
    document.getElementById("welcomeSkip").hidden = last;
    say("");
    nextBtn.focus();
  };

  // Fini ou passé : l'accueil ne revient plus au lancement
  const finish = async () => {
    if (dlg.open) dlg.close();
    try {
      await api("/api/local/settings", { method: "POST", body: { welcome_done: true } });
    } catch (e) {
      /* il reviendra au prochain lancement : pas grave */
    }
  };
  document.getElementById("welcomeSkip").addEventListener("click", finish);
  dlg.addEventListener("cancel", () => { finish(); }); // touche Échap = passer
  backBtn.addEventListener("click", () => show(Math.max(0, step - 1)));
  nextBtn.addEventListener("click", async () => {
    if (step === 1 && !(await saveFormats())) return;
    if (step === steps.length - 1) {
      finish();
      return;
    }
    show(step + 1);
  });

  // --- Étape 1 : langue (la page se recharge, l'accueil revient à cette étape) ---
  const langSel = document.getElementById("welcomeLang");
  langSel.value = window.LANG === "en" ? "en" : "fr";
  langSel.addEventListener("change", () => setLang(langSel.value));

  // --- Étape 2 : formats préférés (mêmes préférés que le signet des listes de formats) ---
  const audioSel = document.getElementById("welcomeAudio");
  const videoSel = document.getElementById("welcomeVideo");
  const qualitySel = document.getElementById("welcomeQuality");
  const loadFormats = async () => {
    try {
      const prefs = await api("/api/preferences");
      if (prefs.audio) audioSel.value = prefs.audio;
      if (prefs.video) videoSel.value = prefs.video;
      if (prefs.quality !== null && prefs.quality !== undefined) qualitySel.value = prefs.quality;
    } catch (e) {
      /* valeurs par défaut */
    }
  };
  const saveFormats = async () => {
    try {
      for (const [kind, sel] of [["audio", audioSel], ["video", videoSel], ["quality", qualitySel]]) {
        await api("/api/preferences", { method: "POST", body: { kind, container: sel.value } });
      }
      if (typeof loadFavorites === "function") loadFavorites(); // les listes de la page suivent
      return true;
    } catch (e) {
      say(e.message);
      return false;
    }
  };

  // --- Étape 3 : dossiers ---
  const folderEl = document.getElementById("welcomeFolder");
  const splitBox = document.getElementById("welcomeSplit");
  const kindsBox = document.getElementById("welcomeKinds");
  const audioEl = document.getElementById("welcomeAudioFolder");
  const videoEl = document.getElementById("welcomeVideoFolder");
  const pickButtons = [...dlg.querySelectorAll("#welcomePick, [data-welcome-kind], #welcomeMusic")];
  const showFolders = (s) => {
    settings = s;
    folderEl.textContent = s.folder;
    const split = Boolean(s.audio_folder || s.video_folder);
    if (split) splitBox.checked = true;
    kindsBox.hidden = !splitBox.checked;
    audioEl.textContent = s.audio_folder || s.folder;
    videoEl.textContent = s.video_folder || s.folder;
    const autoRow = document.getElementById("welcomeAutostartRow");
    autoRow.hidden = s.autostart === null;
    document.getElementById("welcomeAutostart").checked = !!s.autostart;
  };
  const save = async (body) => showFolders(await api("/api/local/settings", { method: "POST", body }));
  // Une seule fenêtre de choix à la fois ; sans fenêtre de choix, on demande le chemin
  const pickFolder = async (body, current) => {
    pickButtons.forEach((b) => { b.disabled = true; });
    try {
      const { path, manual } = await api("/api/local/pick-folder", { method: "POST", body });
      return manual ? prompt(t("Chemin complet du dossier :"), current || "") : path;
    } finally {
      pickButtons.forEach((b) => { b.disabled = false; });
    }
  };

  document.getElementById("welcomePick").addEventListener("click", async () => {
    try {
      const path = await pickFolder({ title: t("Dossier des médias MediaVior") }, folderEl.textContent);
      if (!path) return;
      await save({ folder: path.trim(), move: true });
      say(t("Les prochains médias arriveront dans ce dossier."));
      if (typeof loadLibrary === "function") loadLibrary();
    } catch (e) {
      say(e.message);
    }
  });
  splitBox.addEventListener("change", async () => {
    kindsBox.hidden = !splitBox.checked;
    if (splitBox.checked) return; // la personne choisit ensuite chaque dossier
    try {
      await save({ audio_folder: "", video_folder: "" });
      say(t("Sons et vidéos arriveront de nouveau dans le dossier principal."));
    } catch (e) {
      say(e.message);
    }
  });
  dlg.querySelectorAll("[data-welcome-kind]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const kind = btn.dataset.welcomeKind;
      try {
        const path = await pickFolder({
          kind,
          title: t(kind === "audio" ? "Dossier des sons MediaVior" : "Dossier des vidéos MediaVior"),
        }, (kind === "audio" ? audioEl : videoEl).textContent);
        if (!path) return;
        await save({ [`${kind}_folder`]: path.trim() });
        say(t(kind === "audio" ? "Les prochains sons arriveront dans ce dossier." : "Les prochaines vidéos arriveront dans ce dossier."));
      } catch (e) {
        say(e.message);
      }
    });
  });

  // Dossier de musique déjà sur le PC : lu sur place, rien n'est copié ni déplacé
  const linkedList = document.getElementById("welcomeLinked");
  const showLinked = (folders) => linkedList.replaceChildren(...folders.map((f) =>
    h("li", { class: "settings-linked__row" },
      h("code", { class: "settings-path", title: f.path }, f.path),
      h("span", { class: "settings-linked__count" }, f.missing ? t("introuvable")
        : t(f.count > 1 ? "{n} sons" : "{n} son", { n: f.count })))));
  const musicBtn = document.getElementById("welcomeMusic");
  musicBtn.addEventListener("click", async () => {
    const label = musicBtn.textContent;
    try {
      const path = await pickFolder({ kind: "music", title: t("Dossier de musique à lire") }, "");
      if (!path) return;
      musicBtn.disabled = true;
      musicBtn.textContent = t("Lecture du dossier…");
      const r = await api("/api/local/dossiers", { method: "POST", body: { path: path.trim() } });
      showLinked(r.folders);
      say(r.added ? t(r.added > 1 ? "{n} sons ajoutés au coffre" : "{n} son ajouté au coffre", { n: r.added }) + "." : "");
      if (typeof loadLibrary === "function") loadLibrary();
    } catch (e) {
      say(e.message);
    } finally {
      musicBtn.disabled = false;
      musicBtn.textContent = label;
    }
  });

  // --- Étape 4 : démarrage avec l'ordinateur, extension, téléphone ---
  const autoBox = document.getElementById("welcomeAutostart");
  autoBox.addEventListener("change", async () => {
    try {
      await save({ autostart: autoBox.checked });
    } catch (e) {
      autoBox.checked = !autoBox.checked;
      say(e.message);
    }
  });
  // Les fenêtres Navigateur et Téléphone s'ouvrent par-dessus l'accueil, qui reste ouvert derrière
  document.getElementById("welcomeExt").addEventListener("click", () => document.getElementById("extBtn")?.click());
  document.getElementById("welcomePhone").addEventListener("click", () => document.getElementById("phoneBtn")?.click());

  const open = async (s) => {
    showFolders(s);
    await loadFormats();
    api("/api/local/dossiers").then(showLinked).catch(() => {});
    show(0);
    if (!dlg.open) dlg.showModal();
  };

  // « Revoir l'accueil » dans Réglages
  document.getElementById("settingsWelcome")?.addEventListener("click", async () => {
    document.getElementById("settingsDialog")?.close();
    try {
      await open(await api("/api/local/settings"));
    } catch (e) {
      showToast(e.message);
    }
  });

  // Premier lancement
  api("/api/local/settings").then((s) => { if (s.welcome) open(s); }).catch(() => {});
})();
