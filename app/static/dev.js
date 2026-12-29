// Accès admin (mainteneur) : jeton GitHub, bascule sur la branche dev, PR à tester puis mise en
// ligne (voir app/version_dev.py). Version PC seulement. Caché : la fenêtre s'ouvre par cinq clics
// sur le numéro de version des Réglages ; le bouton du panneau n'apparaît qu'avec le jeton.

(() => {
  const dialog = document.getElementById("devDialog");
  const tokenBox = document.getElementById("devTokenBox");
  const listBox = document.getElementById("devListBox");
  const list = document.getElementById("devPrs");
  const buildEl = document.getElementById("devBuild");
  const msg = document.getElementById("devMsg");
  const publishBtn = document.getElementById("devPublish");
  const tokenInput = document.getElementById("devTokenInput");
  const devBtn = document.getElementById("devBtn");
  let state = null;

  const showButton = (hasToken) => { devBtn.hidden = !hasToken; };
  api("/api/local/dev?court=1").then((s) => showButton(s.token)).catch(() => {});

  // Le jeton change la version à installer (dev, ou retour au public) : bouton « Mettre à jour »
  const refreshUpdate = () => api("/api/local/maj")
    .then((rel) => typeof showUpdateButton === "function" && showUpdateButton(rel)).catch(() => {});

  const say = (text) => {
    msg.textContent = text || "";
    msg.hidden = !text;
  };

  function prRow(pr) {
    let status;
    if (pr.tested) status = t("Testée");
    else if (pr.in_build) status = t("Dans cette version : à tester");
    else if (pr.outside_app) status = t("Ne change pas l'appli (doc ou relais) : rien à tester ici");
    else status = t("Pas encore dans cette version : mets à jour l'appli dev");
    const canMark = pr.tested || pr.in_build || pr.outside_app;
    const btn = h("button", { type: "button", class: pr.tested ? "btn btn--quiet btn--sm" : "btn btn--ghost btn--sm" },
      pr.tested ? t("Annuler") : t("Je l'ai testée"));
    btn.disabled = !canMark;
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        await api("/api/local/dev/testee", { method: "POST", body: { number: pr.number, tested: !pr.tested } });
        await load();
      } catch (e) {
        say(e.message);
        btn.disabled = false;
      }
    });
    return h("li", { class: "dev-pr" + (pr.tested ? " is-tested" : "") },
      h("span", { class: "dev-pr__mark" }, icon(pr.tested ? "check" : "clock")),
      h("div", { class: "dev-pr__text" },
        h("a", { href: pr.url, target: "_blank", rel: "noopener" }, `#${pr.number} ${pr.title}`),
        h("span", { class: "hint" }, status)),
      btn);
  }

  function render(s) {
    state = s;
    showButton(s.token);
    tokenBox.hidden = s.token;
    listBox.hidden = !s.token;
    document.getElementById("devTokenLink").href = s.token_url;
    if (!s.token) return;
    const short = (s.commit || "").slice(0, 7) || "?";
    if (s.canal !== "dev") buildEl.textContent = t("Tu as encore la version publique. La version de dev arrive par la mise à jour (Réglages > Mise à jour), dès qu'une construction de dev est plus récente.");
    else if (s.up_to_date) buildEl.textContent = t("Cette version ({c}) est la dernière de dev.", { c: short });
    else buildEl.textContent = t("Cette version : {c}. Une version plus récente de dev existe : mets à jour l'appli (Réglages > Mise à jour) pour tester les dernières PR.", { c: short });
    list.replaceChildren(...s.prs.map(prRow));
    if (!s.prs.length) list.append(h("li", { class: "hint" }, t("Rien à mettre en ligne : la version publique a déjà tout.")));
    const left = s.prs.filter((p) => !p.tested).length;
    publishBtn.disabled = !s.can_publish;
    publishBtn.title = left ? t("Encore {n} PR à tester", { n: left }) : "";
  }

  async function load() {
    say("");
    try {
      render(await api("/api/local/dev"));
    } catch (e) {
      say(e.message);
    }
  }

  document.getElementById("devClose").append(icon("close"));
  document.getElementById("devClose").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (e) => e.target === dialog && dialog.close());
  const open = () => {
    dialog.showModal();
    load();
  };
  devBtn.addEventListener("click", open);
  // Entrée cachée : cinq clics rapides sur « MediaVior version … » dans les Réglages
  const versionEl = document.getElementById("settingsVersion");
  let clicks = [];
  versionEl?.addEventListener("click", () => {
    const now = Date.now();
    clicks = clicks.filter((c) => now - c < 3000).concat(now);
    if (clicks.length >= 5) {
      clicks = [];
      document.getElementById("settingsDialog")?.close();
      open();
    }
  });
  document.getElementById("devReload").addEventListener("click", load);

  document.getElementById("devTokenSave").addEventListener("click", async () => {
    try {
      const res = await api("/api/local/dev/jeton", { method: "POST", body: { token: tokenInput.value } });
      tokenInput.value = "";
      showToast(t("Jeton enregistré pour {login}.", { login: res.login || "GitHub" }));
      await load();
      refreshUpdate();
    } catch (e) {
      say(e.message);
    }
  });
  document.getElementById("devForget").addEventListener("click", async () => {
    if (!confirm(t("Effacer le jeton GitHub de ce PC ? La prochaine mise à jour te ramènera à la version publique."))) return;
    await api("/api/local/dev/jeton", { method: "POST", body: { token: "" } }).catch((e) => say(e.message));
    await load();
    refreshUpdate();
  });

  publishBtn.addEventListener("click", async () => {
    if (!state || !state.can_publish) return;
    const n = state.prs.length;
    if (!confirm(t(n > 1
      ? "Mettre en ligne ces {n} PR ? La version publique sera construite pour tout le monde (environ 15 minutes)."
      : "Mettre en ligne cette PR ? La version publique sera construite pour tout le monde (environ 15 minutes).", { n }))) return;
    publishBtn.disabled = true;
    publishBtn.textContent = t("Mise en ligne…");
    try {
      const res = await api("/api/local/dev/mettre-en-ligne", { method: "POST", body: { dev_head: state.dev_head } });
      showToast(t("C'est en ligne : la version publique se construit."));
      say(t("Mise en ligne faite : {url}", { url: res.url }));
      await load();
    } catch (e) {
      say(e.message);
    }
    publishBtn.textContent = t("Mettre en ligne");
  });
})();
