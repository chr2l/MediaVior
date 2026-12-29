// Version dev privée : PR à tester puis mise en ligne (voir app/version_dev.py).
// Chargé seulement dans l'appli dev.

(() => {
  const dialog = document.getElementById("devDialog");
  const tokenBox = document.getElementById("devTokenBox");
  const listBox = document.getElementById("devListBox");
  const list = document.getElementById("devPrs");
  const buildEl = document.getElementById("devBuild");
  const msg = document.getElementById("devMsg");
  const publishBtn = document.getElementById("devPublish");
  const tokenInput = document.getElementById("devTokenInput");
  let state = null;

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
    tokenBox.hidden = s.token;
    listBox.hidden = !s.token;
    document.getElementById("devTokenLink").href = s.token_url;
    if (!s.token) return;
    const short = (s.commit || "").slice(0, 7) || "?";
    buildEl.textContent = s.up_to_date
      ? t("Cette version ({c}) est la dernière de dev.", { c: short })
      : t("Cette version : {c}. Une version plus récente de dev existe : mets à jour l'appli (Réglages > Mise à jour) pour tester les dernières PR.", { c: short });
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
  document.getElementById("devBtn").addEventListener("click", () => {
    dialog.showModal();
    load();
  });
  document.getElementById("devReload").addEventListener("click", load);

  document.getElementById("devTokenSave").addEventListener("click", async () => {
    try {
      const res = await api("/api/local/dev/jeton", { method: "POST", body: { token: tokenInput.value } });
      tokenInput.value = "";
      showToast(t("Jeton enregistré pour {login}.", { login: res.login || "GitHub" }));
      await load();
    } catch (e) {
      say(e.message);
    }
  });
  document.getElementById("devForget").addEventListener("click", async () => {
    if (!confirm(t("Effacer le jeton GitHub de ce PC ?"))) return;
    await api("/api/local/dev/jeton", { method: "POST", body: { token: "" } }).catch((e) => say(e.message));
    await load();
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
