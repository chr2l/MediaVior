"""Accès admin (seulement pour le mainteneur) : la même appli que tout le monde, mais avec son
jeton GitHub elle suit la branche dev, liste ce qui attend d'être mis en ligne et met en ligne.

- Caché : la fenêtre s'ouvre par cinq clics sur le numéro de version des Réglages. Sans jeton,
  rien ne change pour l'appli.
- Avec le jeton, l'appli (Windows) se met à jour vers les constructions de la branche dev
  (voir check_dev_build dans mediavior.py et .github/workflows/installeurs.yml). Jeton effacé :
  la mise à jour suivante ramène à la version publique.
- « À mettre en ligne » : les PR fusionnées dans dev qui ne sont pas encore dans main.
- Chaque PR doit avoir été testée au moins une fois : le bouton « Testée » ne marche que si
  la version qui tourne contient la PR (ou si la PR ne touche que la doc ou le relais, qui ne
  sont pas dans l'appli).
- « Mettre en ligne » : seulement quand toutes les PR sont testées. Crée la PR dev → main et la
  fusionne, ce qui publie la version publique (installeurs).

Le jeton GitHub reste sur ce PC (~/.mediavior/dev.json) et n'est jamais renvoyé à la page.
"""
import asyncio
import json
import os
import re
import time
from pathlib import Path
from typing import Optional
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from fastapi import APIRouter, HTTPException, Request as FastRequest
from pydantic import BaseModel

REPO = "chr2l/MediaVior"
API = f"https://api.github.com/repos/{REPO}"
COMMIT = os.environ.get("MEDIAVIOR_COMMIT") or ""
CANAL = os.environ.get("MEDIAVIOR_CANAL") or "public"  # branche de la construction qui tourne
STATE_FILE = Path(os.environ.get("MEDIAVIOR_STATE_DIR") or Path.home() / ".mediavior") / "dev.json"
# Fichiers qui ne vont pas dans l'appli (mêmes règles que paths-ignore d'installeurs.yml) : une PR
# qui ne touche qu'eux n'a rien à tester dans l'appli.
HORS_APPLI = re.compile(r"^(docs/|relais/|[^/]+\.md$)")
# Page GitHub qui prépare le jeton (il reste à choisir le dépôt MediaVior et à valider)
TOKEN_URL = ("https://github.com/settings/personal-access-tokens/new?name=MediaVior%20dev"
             "&description=Version%20dev%20de%20MediaVior%20%3A%20mises%20%C3%A0%20jour%20et%20mise%20en%20ligne"
             "&target_name=chr2l&expires_in=365&contents=write&pull_requests=write&actions=read")

router = APIRouter()
_cache: dict = {}  # (merge_sha, build) → contenu ; numéro de PR → hors appli


def _load() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _gh(path: str, token: str, method: str = "GET", body: Optional[dict] = None):
    url = path if path.startswith("https://") else API + path
    data = json.dumps(body).encode() if body is not None else None
    req = Request(url, data=data, method=method, headers={
        "User-Agent": "MediaVior", "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2022-11-28",
        **({"Content-Type": "application/json"} if data else {})})
    try:
        with urlopen(req, timeout=20) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else {}
    except HTTPError as exc:
        try:
            msg = json.loads(exc.read()).get("message") or ""
        except ValueError:
            msg = ""
        if exc.code == 401:
            raise HTTPException(401, "Jeton GitHub refusé (expiré ou effacé) : colle un nouveau jeton.")
        if exc.code in (403, 404):
            raise HTTPException(403, f"Le jeton GitHub n'a pas le droit de faire ça ({msg or exc.code}). "
                                     "Vérifie qu'il donne accès au dépôt MediaVior, avec les droits demandés.")
        raise HTTPException(502, f"GitHub a répondu : {msg or exc.code}")
    except OSError as exc:
        raise HTTPException(502, f"GitHub injoignable : {exc}")


def _token() -> str:
    token = _load().get("token")
    if not token:
        raise HTTPException(400, "Colle d'abord ton jeton GitHub.")
    return token


def _only_this_page(request: FastRequest) -> None:
    """Mise en ligne et jeton : seulement depuis la page de l'appli elle-même (pas une extension
    ni un autre site)."""
    origin = request.headers.get("origin")
    if origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
        raise HTTPException(403, "Seulement depuis la fenêtre de MediaVior.")


def _contains(token: str, sha: str) -> bool:
    """La version qui tourne ici contient-elle ce commit ?"""
    if not COMMIT:
        return False
    if sha == COMMIT:
        return True
    key = (sha, COMMIT)
    if key not in _cache:
        res = _gh(f"/compare/{sha}...{COMMIT}", token)
        _cache[key] = res.get("status") in ("ahead", "identical")
    return _cache[key]


def _outside_app(token: str, number: int) -> bool:
    key = ("fichiers", number)
    if key not in _cache:
        files = _gh(f"/pulls/{number}/files?per_page=100", token)
        _cache[key] = bool(files) and all(HORS_APPLI.match(f["filename"]) for f in files)
    return _cache[key]


def _status(token: str) -> dict:
    """Ce qui est dans dev et pas encore dans main, PR par PR."""
    state = _load()
    tested = state.get("testees") or {}
    cmp = _gh("/compare/main...dev", token)
    dev_head = cmp["commits"][-1]["sha"] if cmp.get("commits") else None
    shas = {c["sha"] for c in cmp.get("commits") or []}
    prs = []
    if shas:
        merged = _gh("/pulls?state=closed&base=dev&sort=updated&direction=desc&per_page=100", token)
        for pr in merged:
            if not pr.get("merged_at") or pr.get("merge_commit_sha") not in shas:
                continue
            n = pr["number"]
            inside = _contains(token, pr["merge_commit_sha"])
            outside = not inside and _outside_app(token, n)
            prs.append({"number": n, "title": pr["title"], "url": pr["html_url"],
                        "merged_at": pr["merged_at"], "in_build": inside, "outside_app": outside,
                        "tested": str(n) in tested, "tested_at": (tested.get(str(n)) or {}).get("at")})
        prs.sort(key=lambda p: p["merged_at"])
    open_prs = _gh("/pulls?state=open&base=main&head=chr2l:dev", token)
    return {
        "commit": COMMIT, "dev_head": dev_head, "ahead": cmp.get("ahead_by", 0),
        "prs": prs, "up_to_date": bool(COMMIT) and dev_head == COMMIT,
        "can_publish": bool(prs) and all(p["tested"] for p in prs),
        "open_pr": open_prs[0]["html_url"] if open_prs else None,
    }


async def _run(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(None, fn, *args)


def _check_update() -> None:
    """Jeton ajouté ou effacé : la mise à jour (vers dev, ou retour au public) est cherchée tout
    de suite, sans attendre la vérification suivante (6 h)."""
    import main
    if main.APP_UPDATE_CHECK:
        try:
            main.APP_UPDATE_CHECK()
        except Exception as exc:
            print(f"Vérification de la version impossible : {exc}")


@router.get("/api/local/dev")
async def dev_state(court: bool = False):
    """court=1 : seulement « jeton présent ? » (au chargement de la page, sans appeler GitHub)."""
    state = _load()
    base = {"commit": COMMIT, "canal": CANAL, "token": bool(state.get("token")),
            "login": state.get("login"), "token_url": TOKEN_URL}
    if court or not state.get("token"):
        return base
    return {**base, **await _run(_status, state["token"])}


class TokenIn(BaseModel):
    token: str


@router.post("/api/local/dev/jeton")
async def dev_token(payload: TokenIn, request: FastRequest):
    _only_this_page(request)
    token = payload.token.strip()
    state = _load()
    if not token:  # effacer le jeton
        state.pop("token", None)
        state.pop("login", None)
        _save(state)
        await _run(_check_update)  # construction de dev : retour à la version publique proposé
        return {"ok": True}
    user = await _run(_gh, "https://api.github.com/user", token)
    repo = await _run(_gh, "", token)
    if not (repo.get("permissions") or {}).get("push"):
        raise HTTPException(403, "Ce jeton ne peut pas écrire sur le dépôt MediaVior.")
    state.update(token=token, login=user.get("login"))
    _save(state)
    await _run(_check_update)
    return {"ok": True, "login": user.get("login")}


class TestIn(BaseModel):
    number: int
    tested: bool = True


@router.post("/api/local/dev/testee")
async def dev_tested(payload: TestIn, request: FastRequest):
    _only_this_page(request)
    token = _token()
    state = _load()
    tested = state.setdefault("testees", {})
    if not payload.tested:
        tested.pop(str(payload.number), None)
        _save(state)
        return {"ok": True}
    pr = await _run(_gh, f"/pulls/{payload.number}", token)
    if not pr.get("merged_at"):
        raise HTTPException(409, "Cette PR n'est pas encore dans dev.")
    if not (await _run(_contains, token, pr["merge_commit_sha"])
            or await _run(_outside_app, token, payload.number)):
        raise HTTPException(409, "Cette PR n'est pas dans la version qui tourne ici : "
                                 "mets à jour l'appli dev, puis teste-la.")
    tested[str(payload.number)] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "commit": COMMIT}
    _save(state)
    return {"ok": True}


class PublishIn(BaseModel):
    dev_head: str  # dev tel que la page l'a montré : si dev a bougé depuis, on ne publie pas


@router.post("/api/local/dev/mettre-en-ligne")
async def dev_publish(payload: PublishIn, request: FastRequest):
    _only_this_page(request)
    token = _token()
    st = await _run(_status, token)
    if not st["prs"]:
        raise HTTPException(409, "Rien à mettre en ligne : main a déjà tout ce qu'il y a dans dev.")
    missing = [p for p in st["prs"] if not p["tested"]]
    if missing:
        raise HTTPException(409, "Pas encore testées : " + ", ".join(f"#{p['number']}" for p in missing))
    if st["dev_head"] != payload.dev_head:
        raise HTTPException(409, "Une nouvelle PR vient d'arriver dans dev : recharge la liste.")
    lines = [f"- #{p['number']} {p['title']}" for p in st["prs"]]
    body = ("Mise en ligne depuis la version dev de MediaVior. Chaque PR a été testée au moins "
            "une fois dans l'appli dev.\n\n" + "\n".join(lines))
    if st["open_pr"]:
        number = int(st["open_pr"].rstrip("/").rsplit("/", 1)[1])
        await _run(lambda: _gh(f"/pulls/{number}", token, "PATCH", {"body": body}))
    else:
        title = "Mise en ligne du " + time.strftime("%d/%m/%Y")
        pr = await _run(lambda: _gh("/pulls", token, "POST",
                                    {"title": title, "head": "dev", "base": "main", "body": body}))
        number = pr["number"]
    await _run(lambda: _gh(f"/pulls/{number}/merge", token, "PUT",
                           {"merge_method": "merge", "sha": payload.dev_head}))
    state = _load()
    state["testees"] = {}  # tout est dans main : la liste repart de zéro
    _save(state)
    return {"ok": True, "url": f"https://github.com/{REPO}/pull/{number}", "count": len(st["prs"])}
