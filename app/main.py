import asyncio
import hashlib
import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import sys
import subprocess
import tempfile
import threading
import time
import unicodedata
import uuid
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Dict, List, Literal, Optional
from urllib.parse import urlencode, urlparse
from urllib.request import urlopen

from fastapi import FastAPI, Request, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.background import BackgroundTask
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
import yt_dlp

if sys.platform.startswith("win"):
    class _HiddenPopen(subprocess.Popen):
        """Windows : aucune commande lancée par l'appli (ffmpeg, streamrip, Votify…) n'ouvre de
        fenêtre noire, sauf si l'appel demande lui-même d'autres options (creationflags)."""

        def __init__(self, *args, **kwargs):
            if not kwargs.get("creationflags"):
                kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
            super().__init__(*args, **kwargs)

    subprocess.Popen = _HiddenPopen
from yt_dlp.postprocessor import EmbedThumbnailPP, PostProcessor

BASE_DIR = Path(__file__).resolve().parent
DOWNLOAD_DIR = Path(os.environ.get("LECOFFRE_DOWNLOAD_DIR", "/downloads"))
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
# Les médias finis sont rangés directement dans DOWNLOAD_DIR. Leurs fiches (titre, pochette…)
# et les fichiers en cours de téléchargement vont dans ce sous-dossier caché.
ITEMS_DIR = DOWNLOAD_DIR / ".mediavior"
# Dossiers à part pour les sons et pour les vidéos (version PC, réglages). Vide = dossier principal.
AUDIO_DIR: "Optional[Path]" = Path(os.environ["LECOFFRE_AUDIO_DIR"]) if os.environ.get("LECOFFRE_AUDIO_DIR") else None
VIDEO_DIR: "Optional[Path]" = Path(os.environ["LECOFFRE_VIDEO_DIR"]) if os.environ.get("LECOFFRE_VIDEO_DIR") else None
for _d in (AUDIO_DIR, VIDEO_DIR):
    if _d:
        try:
            _d.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
# Historique des téléchargements pour les stats du coffre : il garde tout ce qui a été téléchargé,
# même si les fichiers sont ensuite déplacés ailleurs. Hors du dossier des médias (version PC :
# ~/.mediavior), pour survivre aussi à un changement de dossier.
STATE_DIR = Path(os.environ.get("MEDIAVIOR_STATE_DIR") or ITEMS_DIR)


def _prepare_items_dir(d: Path) -> None:
    d.mkdir(exist_ok=True)
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(d), 0x2)  # dossier caché
        except Exception:
            pass


_prepare_items_dir(ITEMS_DIR)
FFMPEG = os.environ.get("FFMPEG_BIN", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE_BIN", "ffprobe")

APP_NAME = "MediaVior"
GITHUB_URL = "https://github.com/chr2l/MediaVior"
# Mode local : l'appli tourne sur le PC de la personne (lancée par mediavior.py),
# pas sur un serveur. Ajoute « Ouvrir le dossier » et « Quitter », et protège l'API
# contre les autres sites ouverts dans le navigateur.
LOCAL_MODE = os.environ.get("MEDIAVIOR_LOCAL") == "1"
DEV_MODE = LOCAL_MODE and os.environ.get("MEDIAVIOR_CANAL") == "dev"  # version dev privée
QUIT_HOOK = None  # fourni par mediavior.py pour arrêter le serveur proprement
TOOLS_REPAIR_HOOK = None  # fourni par mediavior.py : réinstalle streamrip / Votify si leur Python a disparu
TOOLS_BROKEN_MSG = ("streamrip ou Votify ne trouve plus son Python (dossier effacé ou abîmé). "
                    "MediaVior le réinstalle tout seul : réessaie dans quelques minutes.")


def _tool_broken(text: str) -> bool:
    """« No Python at … » : le Python de base de l'outil a disparu. Lance la réparation."""
    if not re.search(r"No Python at|did not find executable at", text or "", re.IGNORECASE):
        return False
    if TOOLS_REPAIR_HOOK:
        try:
            TOOLS_REPAIR_HOOK()
        except Exception:
            pass
    return True
# Appli prête à installer (.exe, .dmg, AppImage) : nouvelle version publiée et installation
APP_UPDATE: Optional[dict] = None
APP_UPDATE_HOOK = None
APP_UPDATE_CHECK = None  # relance la vérification sur GitHub (bouton des Réglages)
PAGE_SEEN = False  # la page a demandé l'état de la mise à jour (après une relance : pas de 2e fenêtre)
# Version PC : numéro de version de l'appli installée, réglages gardés par mediavior.py
APP_VERSION: Optional[str] = None
FOLDER_HOOK = None  # retient le nouveau dossier des médias (config de mediavior.py)
KIND_FOLDER_HOOK = None  # retient le dossier à part des sons / des vidéos (kind, chemin ou None)
WINDOW_HOOK = None  # fenêtre installée dans Edge/Chrome : WINDOW_HOOK() → état, WINDOW_HOOK(url) ouvre un onglet
AUTOSTART_HOOK = None  # lancement au démarrage du PC : AUTOSTART_HOOK() lit, AUTOSTART_HOOK(True/False) règle

# Change à chaque démarrage : force le navigateur à recharger CSS/JS après une mise à jour
ASSET_VERSION = str(int(time.time()))
# Date de la dernière mise à jour de l'appli : le fichier de code le plus récent de l'image
UPDATED_AT = int(max(
    (p.stat().st_mtime for p in BASE_DIR.rglob("*") if p.is_file() and "__pycache__" not in p.parts),
    default=time.time(),
))

META_FILE = "meta.json"
ITEM_ID = re.compile(r"^[0-9a-f]{32}$")
AUDIO_EXTS = {".mp3", ".wav", ".aiff", ".aif", ".m4a", ".opus", ".ogg", ".flac", ".aac"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_CONTAINERS = {"original", "mp4", "mov"}
AUDIO_CONTAINERS = {"original", "mp3", "flac", "wav", "aiff"}
# Formats où yt-dlp sait intégrer une pochette (le WebM n'en accepte pas)
COVER_EXTS = {"mp3", "m4a", "opus", "ogg", "flac", "mp4", "m4v", "mkv", "mka"}
YTDLP_CHECK_EVERY = 12 * 3600  # vérification d'une nouvelle version de yt-dlp
IGNORED_SUFFIXES = {".part", ".ytdl", ".temp", ".tmp"}
ACTIVE_STATUSES = {"queued", "downloading", "converting", "processing"}
TESSERACT = os.environ.get("TESSERACT_BIN", "tesseract")
SONS_FILE = ITEMS_DIR / "liste-sons.json"
SONS_LOCK = threading.Lock()  # la liste est aussi modifiée par le job, dans un autre thread
MAX_SCREEN_BYTES = 20 * 1024 * 1024
MAX_SON_DURATION = 15 * 60  # au-delà, c'est sûrement un mix ou un album entier

# Suivi des jobs en mémoire (suffisant pour un outil mono-utilisateur auto-hébergé).
# Les fichiers terminés, eux, sont retrouvés sur le disque grâce à meta.json.
JOBS: Dict[str, dict] = {}
PROCS: Dict[str, subprocess.Popen] = {}  # ffmpeg des montages en cours, pour pouvoir les annuler
QUEUE: "asyncio.Queue[str]" = asyncio.Queue()


class JobCancelled(Exception):
    pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _cleanup_unfinished()
    tasks = [asyncio.create_task(_worker()), asyncio.create_task(_ytdlp_updater())]
    if LOCAL_MODE and _linked_folders():  # dossiers de musique ajoutés : nouveaux morceaux, effacés…
        threading.Thread(target=_scan_all_linked, daemon=True).start()
    if LOCAL_MODE:
        tasks += jumelage.setup(sys.modules[__name__])  # liaison avec le téléphone
        if EXTENSION_TARGET.is_dir():  # extension déjà ajoutée : on la garde à jour avec l'appli
            try:
                _copy_extension()
            except OSError:
                pass
    yield
    for task in tasks:
        task.cancel()


app = FastAPI(title=APP_NAME, lifespan=lifespan)
# L'extension de navigateur (dossier extension/) appelle l'API depuis sa propre origine
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^(chrome|moz)-extension://[a-z0-9-]+$",
    allow_methods=["*"],
    allow_headers=["*"],
)


if LOCAL_MODE:
    @app.middleware("http")
    async def _local_guard(request: Request, call_next):
        """En local, n'importe quel site ouvert dans le navigateur peut viser 127.0.0.1.
        On n'accepte que les requêtes adressées à localhost (contre le « DNS rebinding »)
        et, pour les actions, venant de l'appli elle-même ou de l'extension."""
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
        if host not in ("127.0.0.1", "localhost", "::1"):
            return JSONResponse({"detail": "Adresse non autorisée."}, status_code=403)
        origin = request.headers.get("origin")
        if request.method not in ("GET", "HEAD", "OPTIONS") and origin:
            o = urlparse(origin)
            same = o.hostname in ("127.0.0.1", "localhost", "::1") and o.port == request.url.port
            if not same and not re.match(r"^(chrome|moz)-extension://[a-z0-9-]+$", origin):
                return JSONResponse({"detail": "Requête refusée."}, status_code=403)
        return await call_next(request)


# Aperçu (page web publique) : les visiteurs voient l'interface, mais rien ne se télécharge sur ce
# serveur et rien du coffre n'est montré. Seul l'administrateur garde l'outil complet : la porte
# d'elie.place envoie « X-Elie-Role: admin » quand il est connecté, et efface cet en-tête s'il vient
# du navigateur. À n'activer (MEDIAVIOR_APERCU=1) que derrière cette porte.
APERCU = not LOCAL_MODE and os.environ.get("MEDIAVIOR_APERCU") == "1"
APERCU_MSG = "Ceci est un aperçu : télécharge MediaVior pour l'utiliser sur ton ordinateur."


def is_apercu(request: Request) -> bool:
    return APERCU and request.headers.get("x-elie-role") != "admin"


if APERCU:
    @app.middleware("http")
    async def _apercu_guard(request: Request, call_next):
        path = request.url.path
        if is_apercu(request):
            if path in ("/api/ping", "/api/prompt"):
                return await call_next(request)
            if request.method == "GET" and path in ("/api/library", "/api/jobs", "/api/sons"):
                return JSONResponse([])  # coffre vide pour les visiteurs
            if request.method == "GET" and path == "/api/stats":
                return JSONResponse({"total": 0})
            if request.method == "GET" and path == "/api/preferences":
                return JSONResponse({"video": None, "audio": None, "quality": None})
            if path.startswith("/api/"):
                return JSONResponse({"detail": APERCU_MSG, "apercu": True}, status_code=403)
            if path.startswith("/edit/"):
                return RedirectResponse("/", status_code=303)
        return await call_next(request)


if LOCAL_MODE:
    import jumelage  # app/jumelage.py : téléphone jumelé (QR code), version PC seulement
    app.include_router(jumelage.router)
    if DEV_MODE:
        import version_dev  # app/version_dev.py : PR testées et mise en ligne (version dev privée)
        app.include_router(version_dev.router)


app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")
templates.env.globals["local"] = LOCAL_MODE  # version PC : toutes les pages le savent (liens.js)
templates.env.globals["dev"] = DEV_MODE  # version dev privée : bouton « Version dev »


# ---------------------------------------------------------------------------
# Modèles
# ---------------------------------------------------------------------------

class AnalyzeRequest(BaseModel):
    url: str
    playlist: bool = False  # l'appli sait mettre une playlist entière dans un zip (pas l'extension)


class DownloadRequest(BaseModel):
    url: str
    mode: Literal["video", "audio"]
    quality: Optional[str] = None  # hauteur max pour la vidéo (ex: "2160")
    # "original" = tel que le site le fournit, sans réencodage (vidéo comme audio)
    container: Literal["original", "mp4", "mov", "mp3", "flac", "wav", "aiff"]
    audio_quality: Optional[str] = None  # MP3 uniquement : "320", "192", "128" ("0" = VBR V0)
    title: Optional[str] = None
    thumbnail: Optional[str] = None


class LinksRequest(BaseModel):
    """Plusieurs liens, un même format : tout finit dans un seul zip."""
    urls: list[str] = Field(min_length=1, max_length=500)
    name: Optional[str] = Field(None, max_length=200)  # album / playlist : nom du zip
    titles: Optional[list[str]] = Field(None, max_length=500)  # « Artiste - Titre » de chaque lien
    mode: Literal["video", "audio"]
    quality: Optional[str] = None
    container: Literal["original", "mp4", "mov", "mp3", "flac", "wav", "aiff"]
    audio_quality: Optional[str] = None


class SonsAddRequest(BaseModel):
    queries: list[str]


class SonUpdateRequest(BaseModel):
    query: str


class SonPickRequest(BaseModel):
    video_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,20}$")  # vidéo YouTube, ou morceau Deezer / Qobuz
    title: str = ""
    source: Literal["youtube", "deezer", "qobuz"] = "youtube"


class SonsFetchRequest(BaseModel):
    container: Literal["mp3", "wav", "aiff", "flac"] = "mp3"
    audio_quality: Optional[Literal["0", "320", "192", "128"]] = None
    # Où chercher chaque titre : YouTube, ou Deezer / Qobuz avec le compte réglé (version PC)
    source: Literal["youtube", "deezer", "qobuz"] = "youtube"
    # Version studio : écarter clips, live, remix… et préférer le son d'origine (YouTube)
    studio: bool = True
    # Mots ajoutés à chaque recherche (ex. « radio edit », « remastered »)
    keywords: str = Field("", max_length=80)


class EditRequest(BaseModel):
    start: float
    end: float
    fade_in: float = 0
    fade_out: float = 0
    gain: float = 0  # en dB
    normalize: bool = False
    mute: bool = False
    format: Optional[Literal["mp4", "mov", "mp3", "wav"]] = None  # None = même format que la source
    fast: bool = False  # coupe sans réencodage


# ---------------------------------------------------------------------------
# Mise à jour de yt-dlp
# ---------------------------------------------------------------------------
# Les sites changent souvent leur structure : un yt-dlp périmé finit par échouer.
# Le conteneur met yt-dlp à jour à chaque démarrage (entrypoint.sh). Ici, on vérifie
# régulièrement si une nouvelle version est sortie et, dès que la file est vide, on
# s'arrête proprement : Docker relance le conteneur, qui installe la nouvelle version.

def _version_tuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v))


def _latest_ytdlp() -> Optional[str]:
    with urlopen("https://pypi.org/pypi/yt-dlp/json", timeout=20) as resp:
        return json.load(resp)["info"]["version"]


async def _ytdlp_updater() -> None:
    if os.environ.get("LECOFFRE_AUTO_UPDATE") != "1":  # activé dans l'image Docker uniquement
        return
    loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(YTDLP_CHECK_EVERY)
        try:
            latest = await loop.run_in_executor(None, _latest_ytdlp)
        except Exception:
            continue
        if not latest or _version_tuple(latest) <= _version_tuple(yt_dlp.version.__version__):
            continue
        while any(j["status"] in ACTIVE_STATUSES for j in JOBS.values()):
            await asyncio.sleep(60)
        print(f"yt-dlp {latest} disponible : redémarrage pour mise à jour", file=sys.stderr, flush=True)
        os.kill(os.getpid(), signal.SIGTERM)
        return


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

def _app_page(request: Request):
    return templates.TemplateResponse(request, "index.html", {
        "v": ASSET_VERSION, "ytdlp": yt_dlp.version.__version__, "updated": UPDATED_AT,
        "version": APP_VERSION, "local": LOCAL_MODE, "github": GITHUB_URL, "folder": str(DOWNLOAD_DIR),
        "apercu": is_apercu(request),
    })


def _vitrine_page(request: Request):
    return templates.TemplateResponse(request, "vitrine.html", {
        "v": ASSET_VERSION, "github": GITHUB_URL, "apercu_url": "/apercu" if APERCU else None,
        # Page du téléphone (relais), même adresse que dans jumelage.py
        "telephone_url": os.environ.get("MEDIAVIOR_RELAIS", "https://mediavior-tel.elie.place").rstrip("/"),
    })


@app.get("/")
async def index(request: Request):
    # Site public : les visiteurs arrivent sur la vitrine ; l'appli reste visible sur /apercu
    if is_apercu(request):
        return _vitrine_page(request)
    return _app_page(request)


@app.get("/apercu")
async def apercu(request: Request):
    if not APERCU:
        return RedirectResponse("/", status_code=303)
    return _app_page(request)


@app.get("/vitrine")
async def vitrine(request: Request):
    return _vitrine_page(request)


@app.get("/legal")
async def legal(request: Request):
    return templates.TemplateResponse(request, "legal.html", {"v": ASSET_VERSION, "github": GITHUB_URL})


# ---------------------------------------------------------------------------
# Version locale (PC) : prompt d'installation, dossier, arrêt
# ---------------------------------------------------------------------------

def _prompt_file(lang: str = "fr") -> Optional[Path]:
    # app/ en local (le dépôt entier est là), /app dans l'image Docker. PROMPT.en.md = version anglaise
    names = ["PROMPT.en.md", "PROMPT.md"] if lang == "en" else ["PROMPT.md"]
    for p in (folder / name for name in names for folder in (BASE_DIR.parent, BASE_DIR)):
        if p.is_file():
            return p
    return None


@app.get("/api/ping")
async def ping():
    return {"app": "mediavior", "local": LOCAL_MODE}


@app.get("/api/prompt", response_class=PlainTextResponse)
async def install_prompt(lang: str = "fr"):
    """Le prompt à coller dans une IA pour installer MediaVior sur son propre PC."""
    p = _prompt_file(lang)
    if not p:
        raise HTTPException(status_code=404, detail="Prompt introuvable.")
    return p.read_text(encoding="utf-8")


def _local_only() -> None:
    if not LOCAL_MODE:
        raise HTTPException(status_code=404, detail="Disponible seulement dans la version PC.")


def _show_in_explorer(target: Path) -> None:
    if sys.platform.startswith("win"):
        os.startfile(str(target))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(target)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@app.post("/api/local/open-folder")
async def open_folder():
    _local_only()
    _show_in_explorer(DOWNLOAD_DIR)
    return {"ok": True}


def _reveal_in_explorer(media: Path) -> None:
    """Ouvre le dossier du fichier, le fichier déjà sélectionné quand le système le permet."""
    if sys.platform.startswith("win"):
        # Un chemin Windows ne peut pas contenir de guillemet : la commande reste sûre
        subprocess.Popen(f'explorer /select,"{media}"')
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(media)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        try:  # gestionnaires de fichiers Linux courants (Nautilus, Dolphin, Nemo…)
            subprocess.run(
                ["dbus-send", "--session", "--print-reply", "--dest=org.freedesktop.FileManager1",
                 "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1.ShowItems",
                 f"array:string:{media.as_uri()}", "string:"],
                check=True, timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            try:
                _show_in_explorer(media.parent)
            except OSError:
                raise HTTPException(status_code=500, detail="Impossible d'ouvrir le dossier sur cet ordinateur.")


@app.post("/api/local/reveal/{item_id}")
async def reveal_item(item_id: str):
    """Bouton dossier du coffre : montre le fichier dans l'explorateur de l'ordinateur."""
    _local_only()
    _item_or_404(item_id)
    media = _media_file(_item_dir(item_id))
    if not media:
        raise HTTPException(status_code=404, detail="Fichier introuvable : il a peut-être été déplacé ou effacé.")
    _reveal_in_explorer(media)
    return {"ok": True}


class OpenLinkRequest(BaseModel):
    url: str


@app.post("/api/local/open-link")
async def open_link(req: OpenLinkRequest):
    """Ouvre un lien dans le navigateur par défaut de l'ordinateur.
    La fenêtre de l'appli tourne dans Edge/Chrome : sans ça, ses liens s'ouvriraient dans ce navigateur-là."""
    _local_only()
    if urlparse(req.url).scheme not in ("http", "https"):
        raise HTTPException(status_code=400, detail="Lien non pris en charge.")
    import webbrowser
    await asyncio.get_running_loop().run_in_executor(None, webbrowser.open, req.url)
    return {"ok": True}


@app.post("/api/local/fenetre")
async def window_install_tab():
    """Ouvre MediaVior dans un onglet ordinaire d'Edge/Chrome : c'est là que le navigateur
    propose « Installer », pour avoir la fenêtre aux couleurs de l'appli."""
    _local_only()
    if not WINDOW_HOOK:
        raise HTTPException(status_code=400, detail="Impossible ici.")
    ok = await asyncio.get_running_loop().run_in_executor(
        None, WINDOW_HOOK, "/?fenetre=1")
    if not ok:
        raise HTTPException(status_code=400, detail="Edge ou Chrome est nécessaire.")
    return {"ok": True}


# Réglages de la version PC : dossier des médias, lancement au démarrage
class SettingsRequest(BaseModel):
    folder: Optional[str] = None
    move: bool = True  # déplacer aussi les médias déjà rangés vers le nouveau dossier
    autostart: Optional[bool] = None
    # Dossier à part pour les sons / pour les vidéos ; "" = revenir au dossier principal
    audio_folder: Optional[str] = None
    video_folder: Optional[str] = None
    # Navigateur dont on utilise la connexion ("" = aucun)
    login_browser: Optional[str] = None
    # streamrip (sans perte Qobuz / Deezer) : "" = effacer ; None = ne pas toucher
    qobuz_email: Optional[str] = Field(None, max_length=200)
    qobuz_password: Optional[str] = Field(None, max_length=200)
    deezer_arl: Optional[str] = Field(None, max_length=500)
    spotify_sp_dc: Optional[str] = Field(None, max_length=1000)
    # Accueil du premier lancement fini ou passé : ne plus le montrer
    welcome_done: Optional[bool] = None
    # Accord donné dans la fenêtre d'avertissement : obligatoire pour activer une connexion ou un compte
    accept_risks: bool = False


def _autostart_state() -> Optional[bool]:
    """None : réglage impossible ici (version serveur, Pinokio…)."""
    if not AUTOSTART_HOOK:
        return None
    try:
        return bool(AUTOSTART_HOOK())
    except Exception:
        return None


def _window_state() -> Optional[dict]:
    """None : pas de navigateur Edge/Chrome géré par le lanceur (Pinokio, serveur…)."""
    if not WINDOW_HOOK:
        return None
    try:
        return WINDOW_HOOK()
    except Exception:
        return None


# Accueil du premier lancement (accueil.js) : montré tant que la personne ne l'a ni fini ni passé.
# Une appli déjà utilisée (médias rangés ou format préféré choisi) ne le montre pas d'elle-même.
WELCOME_FILE = STATE_DIR / "accueil.json"


def _welcome_needed(count: int) -> bool:
    return not WELCOME_FILE.exists() and not PREFS_FILE.exists() and not count


def _settings() -> dict:
    count = sum(1 for d in ITEMS_DIR.iterdir() if d.is_dir() and ITEM_ID.match(d.name))
    return {"folder": str(DOWNLOAD_DIR), "autostart": _autostart_state(), "version": APP_VERSION,
            "window": _window_state(),
            "audio_folder": str(AUDIO_DIR) if AUDIO_DIR else None,
            "video_folder": str(VIDEO_DIR) if VIDEO_DIR else None,
            "login_browser": _login_browser(), "login_error": LOGIN_STATE["error"],
            "streamrip": _streamrip_state(),
            "count": count, "welcome": _welcome_needed(count)}


def _change_folder(new: Path, move: bool) -> None:
    """Change le dossier des médias pendant que l'appli tourne. Avec move, les médias déjà rangés
    (et leurs fiches) suivent ; sinon ils restent dans l'ancien dossier, hors de l'appli."""
    global DOWNLOAD_DIR, ITEMS_DIR, SONS_FILE
    new_items = new / ".mediavior"
    _prepare_items_dir(new_items)
    if move:
        for d in list(ITEMS_DIR.iterdir()):
            if not (d.is_dir() and ITEM_ID.match(d.name)) or (new_items / d.name).exists():
                continue
            meta = _read_meta(d)
            media = _media_file(d, meta)
            if media and meta.get("file") and not meta.get("dir"):  # sons / vidéos à part : restent
                target = _free_name(media.name, new)
                shutil.move(str(media), str(target))
                meta["file"] = target.name
                _write_meta(d, meta)
            shutil.move(str(d), str(new_items / d.name))
        new_sons = new_items / SONS_FILE.name
        if SONS_FILE.is_file() and not new_sons.exists():
            shutil.move(str(SONS_FILE), str(new_sons))
        try:
            ITEMS_DIR.rmdir()  # ancien dossier caché, vide : on ne laisse rien traîner
        except OSError:
            pass
    DOWNLOAD_DIR, ITEMS_DIR, SONS_FILE = new, new_items, new_items / SONS_FILE.name


@app.get("/api/local/settings")
async def get_settings():
    _local_only()
    return _settings()


def _writable_folder(raw: str) -> Path:
    """Chemin donné par la personne → dossier existant où l'appli peut écrire, sinon erreur claire."""
    new = Path(raw.strip()).expanduser()
    if not new.is_absolute():
        raise HTTPException(status_code=400, detail="Donne le chemin complet du dossier.")
    try:
        new = new.resolve()
    except OSError:
        raise HTTPException(status_code=400, detail="Ce dossier est introuvable.")
    if new == ITEMS_DIR.resolve() or ITEMS_DIR.resolve() in new.parents:
        raise HTTPException(status_code=400, detail="Choisis un autre dossier.")
    try:
        new.mkdir(parents=True, exist_ok=True)
        probe = new / ".mediavior-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError:
        raise HTTPException(status_code=400, detail="Impossible d'écrire dans ce dossier.")
    return new


@app.post("/api/local/settings")
async def save_settings(payload: SettingsRequest):
    global AUDIO_DIR, VIDEO_DIR
    _local_only()
    if payload.welcome_done:
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            WELCOME_FILE.write_text(json.dumps({"fait": int(time.time())}), "utf-8")
        except OSError:
            pass  # au pire, l'accueil revient au prochain lancement
    if payload.autostart is not None:
        if not AUTOSTART_HOOK:
            raise HTTPException(status_code=400, detail="Le lancement au démarrage n'est pas possible ici.")
        try:
            AUTOSTART_HOOK(payload.autostart)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Réglage impossible : {exc}")
    if payload.login_browser is not None:
        browser = payload.login_browser or None
        if browser and browser not in LOGIN_BROWSERS:
            raise HTTPException(status_code=400, detail="Navigateur inconnu.")
        if browser and browser != _login_browser() and not payload.accept_risks:
            raise HTTPException(status_code=400, detail="Accepte d'abord l'avertissement.")
        try:
            _set_login_browser(browser)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Réglage impossible : {exc}")
    fields = ("qobuz_email", "qobuz_password", "deezer_arl", "spotify_sp_dc")
    if any(getattr(payload, f) is not None for f in fields):
        if not _streamrip_state():
            raise HTTPException(status_code=400, detail="Ni streamrip ni Votify n'est installé ici.")
        if any((getattr(payload, f) or "").strip() for f in fields) and not payload.accept_risks:
            raise HTTPException(status_code=400, detail="Accepte d'abord l'avertissement.")
        creds = _streamrip_creds()
        if payload.qobuz_email is not None:
            email = payload.qobuz_email.strip()
            creds["qobuz_email"] = email
            if not email:
                creds.pop("qobuz_password", None)
        if payload.qobuz_password:  # streamrip veut l'empreinte md5 du mot de passe Qobuz
            creds["qobuz_password"] = hashlib.md5(payload.qobuz_password.encode("utf-8")).hexdigest()
        for f in ("deezer_arl", "spotify_sp_dc"):
            if getattr(payload, f) is not None:
                creds[f] = getattr(payload, f).strip()
        creds = {k: v for k, v in creds.items() if v}
        try:
            _streamrip_save(creds)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Réglage impossible : {exc}")
    for kind in ("audio", "video"):
        raw = getattr(payload, f"{kind}_folder")
        if raw is None:
            continue
        target = _writable_folder(raw) if raw.strip() else None
        if target and target == DOWNLOAD_DIR.resolve():
            target = None  # même dossier que le principal : rien de spécial
        if kind == "audio":
            AUDIO_DIR = target
        else:
            VIDEO_DIR = target
        if KIND_FOLDER_HOOK:
            KIND_FOLDER_HOOK(kind, str(target) if target else None)
    if payload.folder:
        new = Path(payload.folder).expanduser()
        if not new.is_absolute():
            raise HTTPException(status_code=400, detail="Donne le chemin complet du dossier.")
        try:
            new = new.resolve()
        except OSError:
            raise HTTPException(status_code=400, detail="Ce dossier est introuvable.")
        if new != DOWNLOAD_DIR.resolve():
            if new == ITEMS_DIR.resolve() or ITEMS_DIR.resolve() in new.parents:
                raise HTTPException(status_code=400, detail="Choisis un autre dossier.")
            if any(j["status"] in ACTIVE_STATUSES for j in JOBS.values()):
                raise HTTPException(status_code=409, detail="Attends la fin des téléchargements en cours.")
            try:
                new.mkdir(parents=True, exist_ok=True)
                probe = new / ".mediavior-test"
                probe.write_text("ok", encoding="utf-8")
                probe.unlink()
            except OSError:
                raise HTTPException(status_code=400, detail="Impossible d'écrire dans ce dossier.")
            try:
                await asyncio.get_running_loop().run_in_executor(None, _change_folder, new, payload.move)
            except OSError as exc:
                raise HTTPException(status_code=500, detail=f"Déplacement interrompu : {exc}")
            if FOLDER_HOOK:
                FOLDER_HOOK(str(new))
    return _settings()


def _app_window_win() -> int:
    """Windows : trouve la fenêtre MediaVior (celle où l'on vient de cliquer), 0 sinon."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32

    def title(hwnd) -> str:
        size = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(size + 1)
        user32.GetWindowTextW(hwnd, buf, size + 1)
        return buf.value

    front = user32.GetForegroundWindow()
    if front and "MediaVior" in title(front):
        return front
    found = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(hwnd, _):
        if user32.IsWindowVisible(hwnd) and "MediaVior" in title(hwnd):
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(proc(each), 0)
    return found[0] if found else 0


def _x11_active_window() -> Optional[str]:
    """Linux (X11) : numéro de la fenêtre au premier plan, pour y rattacher le sélecteur."""
    if not shutil.which("xdotool") or not os.environ.get("DISPLAY"):
        return None
    try:
        out = subprocess.run(["xdotool", "getactivewindow"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    wid = out.stdout.strip()
    return wid if wid.isdigit() else None


def _pick_folder_sync(start: str, title: str) -> Optional[str]:
    """Ouvre la fenêtre « Choisir un dossier » du système, au-dessus de la fenêtre MediaVior
    et rattachée à elle (modale). None si annulé ou impossible."""
    owner = 0
    flags = 0
    if sys.platform.startswith("win"):
        try:
            owner = _app_window_win()
        except Exception:  # noqa: BLE001 - sans fenêtre trouvée, on garde l'ancien comportement
            owner = 0
        start_ps = start.replace("'", "''")
        title_ps = title.replace("'", "''")
        # La fenêtre MediaVior devient « propriétaire » du sélecteur : Windows le garde
        # au-dessus d'elle et la bloque tant qu'il est ouvert, comme une vraie fenêtre de l'appli.
        ps = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
              "Add-Type -AssemblyName System.Windows.Forms; "
              "Add-Type -ReferencedAssemblies System.Windows.Forms -TypeDefinition "
              "'public class MvOwner : System.Windows.Forms.IWin32Window { "
              "public MvOwner(System.IntPtr h) { Handle = h; } "
              "public System.IntPtr Handle { get; private set; } }'; "
              "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
              f"$d.Description = '{title_ps}'; "
              f"$d.SelectedPath = '{start_ps}'; $d.ShowNewFolderButton = $true; "
              f"if ({int(owner)} -ne 0) {{ $o = New-Object MvOwner ([IntPtr]{int(owner)}) }} "
              "else { $o = New-Object System.Windows.Forms.Form -Property @{TopMost = $true} }; "
              "if ($d.ShowDialog($o) -eq 'OK') { $d.SelectedPath }")
        cmd = ["powershell", "-NoProfile", "-STA", "-Command", ps]
        flags = 0x08000000  # CREATE_NO_WINDOW : pas de fenêtre noire
    elif sys.platform == "darwin":
        # « activate » passe le sélecteur au premier plan, devant la fenêtre MediaVior.
        script = ("on run argv\n"
                  "activate\n"
                  "try\n"
                  "set here to (POSIX file (item 2 of argv)) as alias\n"
                  "return POSIX path of (choose folder with prompt (item 1 of argv) default location here)\n"
                  "on error number n\n"
                  "if n is -128 then return \"\"\n"
                  "end try\n"
                  "return POSIX path of (choose folder with prompt (item 1 of argv))\n"
                  "end run")
        cmd = ["osascript", "-e", script, title, start]
    elif shutil.which("zenity"):
        cmd = ["zenity", "--file-selection", "--directory", "--modal", f"--title={title}",
               f"--filename={start}/"]
        wid = _x11_active_window()
        if wid:
            cmd.append(f"--attach={wid}")
    elif shutil.which("kdialog"):
        cmd = ["kdialog", "--getexistingdirectory", start, "--title", title]
        wid = _x11_active_window()
        if wid:
            cmd += ["--attach", wid]
    else:
        raise FileNotFoundError("aucune fenêtre de choix")
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=600,
                             creationflags=flags)
    finally:
        if owner:  # sécurité : la fenêtre MediaVior ne doit jamais rester bloquée
            try:
                import ctypes
                ctypes.windll.user32.EnableWindow(owner, True)
                ctypes.windll.user32.SetForegroundWindow(owner)
            except Exception:  # noqa: BLE001
                pass
    path = out.stdout.strip()
    return path or None


class PickFolder(BaseModel):
    kind: Optional[str] = None  # "audio" / "video" : part du dossier déjà choisi ; "music" : dossier Musique
    title: Optional[str] = None  # titre de la fenêtre, dans la langue de l'interface


_PICKING = threading.Lock()  # une seule fenêtre de choix à la fois


@app.post("/api/local/pick-folder")
async def pick_folder(payload: Optional[PickFolder] = None):
    _local_only()
    payload = payload or PickFolder()
    current = {"audio": AUDIO_DIR, "video": VIDEO_DIR}.get(payload.kind or "")
    if payload.kind == "music":  # dossier de musique à lire : on part du dossier Musique
        music = Path.home() / "Music"
        current = music if music.is_dir() else Path.home()
    start = str(current or DOWNLOAD_DIR)
    title = (payload.title or "Dossier des médias MediaVior").strip()[:120] or "MediaVior"
    if not _PICKING.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Une fenêtre de choix est déjà ouverte.")
    try:
        path = await asyncio.get_running_loop().run_in_executor(None, _pick_folder_sync, start, title)
    except (OSError, subprocess.SubprocessError):
        return {"path": None, "manual": True}  # pas de fenêtre de choix : on demande le chemin
    finally:
        _PICKING.release()
    return {"path": path}


# Extension de navigateur (dossier extension/), ajoutée sans passer par le Chrome Web Store :
# l'appli la copie dans un dossier facile à retrouver, que Chrome/Brave/Edge chargent en « mode
# développeur ». Ce dossier est recopié à chaque lancement : l'extension suit les mises à jour.
# Dans le dépôt elle est à côté de app/, dans l'appli installée à côté de main.py.
EXTENSION_SOURCE = next((p for p in (BASE_DIR.parent / "extension", BASE_DIR / "extension")
                         if (p / "manifest.json").is_file()), None)
_DOCUMENTS = Path.home() / "Documents"
# Version dev : son propre dossier, pour ne pas remplacer l'extension de la vraie appli
EXTENSION_TARGET = (_DOCUMENTS if _DOCUMENTS.is_dir() else Path.home()) / (
    "MediaVior extension dev" if DEV_MODE else "MediaVior extension")


def _copy_extension() -> None:
    if not EXTENSION_SOURCE:
        raise HTTPException(status_code=404, detail="Extension introuvable dans cette version.")
    shutil.copytree(EXTENSION_SOURCE, EXTENSION_TARGET, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("*.zip", ".*"))


@app.get("/api/local/extension")
async def extension_info():
    _local_only()
    return {"folder": str(EXTENSION_TARGET), "ready": EXTENSION_TARGET.is_dir(),
            "available": bool(EXTENSION_SOURCE)}


@app.post("/api/local/extension")
async def extension_prepare():
    """Copie l'extension dans Documents/MediaVior extension, puis ouvre ce dossier."""
    _local_only()
    try:
        _copy_extension()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Copie impossible : {exc}")
    try:
        _show_in_explorer(EXTENSION_TARGET)
    except OSError:
        pass  # pas d'explorateur de fichiers : le chemin reste affiché dans la fenêtre
    return {"folder": str(EXTENSION_TARGET)}


@app.get("/api/local/maj")
async def app_update_info():
    """Nouvelle version de l'appli prête à installer, s'il y en a une, version installée
    (« current ») et avancement de l'installation en cours (« install »)."""
    global PAGE_SEEN
    _local_only()
    PAGE_SEEN = True
    state = APP_UPDATE or {}
    return {**(state.get("release") or {}), "current": APP_VERSION, "install": state.get("install")}


@app.post("/api/local/maj/verifier")
async def app_update_check():
    """Bouton « Rechercher une mise à jour » : redemande à GitHub la dernière version."""
    _local_only()
    if not APP_UPDATE_CHECK:
        raise HTTPException(status_code=404, detail="Recherche de mise à jour indisponible ici.")
    try:
        await asyncio.get_running_loop().run_in_executor(None, APP_UPDATE_CHECK)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Vérification impossible : {exc}")
    return {"version": APP_VERSION, "release": (APP_UPDATE or {}).get("release") or {}}


@app.post("/api/local/maj")
async def app_update_install():
    _local_only()
    if not APP_UPDATE_HOOK or not (APP_UPDATE or {}).get("release"):
        raise HTTPException(status_code=404, detail="Pas de mise à jour disponible.")
    try:
        await asyncio.get_running_loop().run_in_executor(None, APP_UPDATE_HOOK)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Mise à jour impossible : {exc}")
    return {"ok": True}


@app.post("/api/local/quit")
async def quit_app():
    _local_only()
    if QUIT_HOOK:
        asyncio.get_running_loop().call_later(0.3, QUIT_HOOK)
    return {"ok": True}


@app.get("/edit/{item_id}")
async def editor(request: Request, item_id: str):
    _item_dir(item_id)
    return templates.TemplateResponse(request, "editor.html", {"v": ASSET_VERSION, "item_id": item_id})


@app.get("/manifest.webmanifest")
async def manifest():
    data = json.loads((BASE_DIR / "static" / "manifest.webmanifest").read_text(encoding="utf-8"))
    if LOCAL_MODE:
        # Version PC installée comme appli d'Edge/Chrome : la page dessine sa propre barre
        # de titre, à côté des boutons de la fenêtre (voir .titlebar dans style.css).
        data["display_override"] = ["window-controls-overlay", "standalone"]
    return JSONResponse(data, media_type="application/manifest+json")


@app.get("/sw.js")
async def service_worker():
    # Servi à la racine pour que le service worker contrôle toute l'appli
    return FileResponse(
        BASE_DIR / "static" / "sw.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


# ---------------------------------------------------------------------------
# Préférés (signet dans les listes) : format du son, format de la vidéo, qualité de la vidéo.
# Gardé par l'appli : la page, l'extension et le téléphone relié voient le même.
# ---------------------------------------------------------------------------

PREFS_FILE = STATE_DIR / "preferences.json"
PREFS_LOCK = threading.Lock()


class PreferenceRequest(BaseModel):
    kind: Literal["video", "audio", "quality"]
    # Format ("mp4"…), ou pour la qualité : hauteur ("1080") ou "" = meilleure disponible.
    # None = plus de préféré pour ce type.
    container: Optional[str] = None


def _valid_pref(kind: str, value) -> bool:
    if kind == "quality":
        return isinstance(value, str) and (value == "" or (value.isdigit() and len(value) <= 4))
    return value in (VIDEO_CONTAINERS if kind == "video" else AUDIO_CONTAINERS)


def _prefs() -> dict:
    try:
        data = json.loads(PREFS_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {k: (data.get(k) if _valid_pref(k, data.get(k)) else None) for k in ("video", "audio", "quality")}


def set_preference(kind: str, container: Optional[str]) -> dict:
    """Retient (ou enlève, avec None) le préféré d'un type. Renvoie tous les préférés."""
    if kind not in ("video", "audio", "quality") or (container is not None and not _valid_pref(kind, container)):
        raise ValueError("Format inconnu.")
    with PREFS_LOCK:
        prefs = _prefs()
        prefs[kind] = container
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            tmp = PREFS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(prefs), "utf-8")
            tmp.replace(PREFS_FILE)
        except OSError as exc:
            raise ValueError(f"Réglage impossible : {exc}")
    return prefs


@app.get("/api/preferences")
async def get_preferences():
    return JSONResponse(_prefs(), headers={"Cache-Control": "no-cache"})


@app.post("/api/preferences")
async def save_preference(payload: PreferenceRequest):
    try:
        return set_preference(payload.kind, payload.container)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ---------------------------------------------------------------------------
# Sécurité des liens et messages d'erreur
# ---------------------------------------------------------------------------

async def _safe_url(raw: str) -> str:
    """Refuse les liens qui pointent vers le serveur lui-même ou le réseau local."""
    url = raw.strip()
    if not url:
        raise HTTPException(status_code=400, detail="Colle un lien.")
    if "://" not in url:
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(status_code=400, detail="Lien invalide : seuls les liens http(s) sont acceptés.")

    try:
        infos = await asyncio.get_running_loop().getaddrinfo(parsed.hostname, None)
    except (socket.gaierror, UnicodeError):
        raise HTTPException(status_code=400, detail="Adresse introuvable : vérifie le lien.")

    for *_, sockaddr in infos:
        ip = ipaddress.ip_address(sockaddr[0].split("%")[0])
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if not ip.is_global:
            raise HTTPException(
                status_code=400,
                detail="Les adresses locales ou internes (localhost, 10.x, 192.168.x…) ne sont pas autorisées.",
            )
    return url


ERROR_PATTERNS = [
    (r"private video|video is private", "Cette vidéo est privée : seul son propriétaire peut la voir."),
    (r"confirm your age|age[- ]restricted|inappropriate for some users",
     "Ce média est soumis à une restriction d'âge et nécessite un compte connecté."),
    (r"not available in your country|blocked it in your country|geo.?restrict|not available in your region|"
     r"not available from your location",
     "Ce média n'est pas disponible depuis le pays du serveur."),
    (r"only works when logged.in|login required|log in to|account credentials|use --cookies",
     "Ce média n'est accessible qu'avec un compte connecté sur le site."),
    (r"not a bot|sign in to confirm",
     "Le site demande une vérification anti-robot pour ce serveur. Réessaie plus tard ou mets à jour yt-dlp."),
    (r"members[- ]only|join this channel", "Ce média est réservé aux membres de la chaîne."),
    (r"premieres in|live event will begin|is upcoming", "Ce média n'a pas encore été diffusé."),
    (r"\bdrm\b", "Ce média est protégé par DRM et ne peut pas être sauvegardé."),
    (r"video (is )?unavailable|has been removed|no longer available|does not exist|http error 404|"
     r"account.*terminated",
     "Ce média n'existe plus ou a été retiré."),
    (r"unsupported url", "Ce site n'est pas pris en charge, ou le lien ne pointe pas vers un média."),
    (r"http error 429|too many requests", "Le site limite les requêtes : réessaie dans quelques minutes."),
    (r"http error 403|forbidden",
     "Le site a refusé l'accès (403). yt-dlp se met à jour tout seul : réessaie plus tard."),
    (r"unable to extract|nsig|signature|could not find .*(player|js)",
     "Le site a changé sa structure. yt-dlp se met à jour tout seul : réessaie plus tard."),
    (r"requested format is not available", "Ce format n'est pas disponible pour ce média : essaie une autre qualité."),
    (r"unable to download webpage|name or service not known|timed out|connection (refused|reset)",
     "Impossible de joindre le site. Vérifie le lien ou la connexion du serveur."),
    (r"no space left", "Le disque du serveur est plein."),
    (r"ffmpeg is not installed|ffmpeg not found", "ffmpeg est introuvable sur le serveur."),
    (r"ffmpeg|postprocess", "La conversion a échoué (ffmpeg)."),
]


YTDLP_RESTART_MSG = ("Le site a refusé l'accès (403). Une version plus récente de yt-dlp est prête : "
                     "ferme puis relance MediaVior, et réessaie.")


def _ytdlp_waiting() -> bool:
    """Appli PC : une version plus récente de yt-dlp est téléchargée mais pas encore chargée."""
    try:
        cur = json.loads((STATE_DIR / "yt-dlp" / "actuel.json").read_text("utf-8"))
        return _version_tuple(cur.get("version", "0")) > _version_tuple(yt_dlp.version.__version__)
    except (OSError, ValueError, AttributeError):
        return False


def _humanize_error(exc: Exception) -> str:
    raw = re.sub(r"\x1b\[[0-9;]*m", "", str(exc))
    if _tool_broken(raw):
        return TOOLS_BROKEN_MSG
    for pattern, message in ERROR_PATTERNS:
        if re.search(pattern, raw, re.IGNORECASE):
            if pattern.startswith("http error 403") and LOCAL_MODE and _ytdlp_waiting():
                return YTDLP_RESTART_MSG
            return message
    # Cas inconnu : on garde la première ligne, sans les préfixes techniques de yt-dlp
    line = next((l for l in raw.splitlines() if l.strip()), "Erreur inconnue.")
    line = re.sub(r"^(ERROR:\s*)?(\[[^\]]+\]\s*)?([\w-]+:\s)?", "", line.strip())
    return line[:200] or "Erreur inconnue."


# ---------------------------------------------------------------------------
# Bibliothèque (fichiers sur le disque)
# ---------------------------------------------------------------------------

def _read_meta(d: Path) -> dict:
    try:
        return json.loads((d / META_FILE).read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def _write_meta(d: Path, meta: dict) -> None:
    tmp = d / ".meta.tmp"
    tmp.write_text(json.dumps(meta, ensure_ascii=False), "utf-8")
    tmp.replace(d / META_FILE)


def _media_file(d: Path, meta: Optional[dict] = None) -> Optional[Path]:
    meta = _read_meta(d) if meta is None else meta
    if meta.get("file"):  # média fini : dossier principal, ou celui des sons / des vidéos
        media = Path(meta["dir"]) / meta["file"] if meta.get("dir") else DOWNLOAD_DIR / meta["file"]
        return media if media.is_file() else None
    candidates = [
        p for p in d.iterdir()
        if p.is_file() and not p.name.startswith(".") and p.name != META_FILE
        and p.suffix.lower() not in IGNORED_SUFFIXES
    ]
    return max(candidates, key=lambda p: p.stat().st_size, default=None)


def _item_view(d: Path) -> Optional[dict]:
    meta = _read_meta(d)
    if meta and meta.get("status") != "done":
        return None
    media = _media_file(d, meta)
    if not media:
        return None
    st = media.stat()
    return {
        "id": d.name,
        "title": meta.get("title") or media.stem,
        "filename": media.name,
        "ext": media.suffix.lstrip(".").lower(),
        "size": st.st_size,
        "created": meta.get("created") or st.st_mtime,
        "thumbnail": meta.get("thumbnail"),
        "source": meta.get("source"),
        "duration": meta.get("duration"),
        "mode": "archive" if media.suffix.lower() == ".zip"
        else "audio" if media.suffix.lower() in AUDIO_EXTS else "video",
        "edited": bool(meta.get("parent")),
        "count": meta.get("count"),  # nombre de fichiers dans un zip
        "linked": bool(meta.get("linked")),  # morceau lu dans un dossier ajouté : le fichier reste à sa place
    }


def _free_name(name: str, folder: Optional[Path] = None) -> Path:
    """Nom libre dans le dossier principal : « Titre.mp3 », sinon « Titre (2).mp3 »…"""
    folder = folder or DOWNLOAD_DIR
    target, n = folder / name, 2
    while target.exists():
        target = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
        n += 1
    return target


def _zip_kind(media: Path) -> str:
    """Ce que contient un zip : « audio » (que des sons), « video » (que des vidéos) ou « mixed »."""
    try:
        with zipfile.ZipFile(media) as zf:
            exts = {Path(n).suffix.lower() for n in zf.namelist() if not n.endswith("/")}
    except (OSError, zipfile.BadZipFile):
        return "mixed"
    exts.discard(".txt")  # « Morceaux ratés.txt »
    if exts and exts <= AUDIO_EXTS:
        return "audio"
    if exts and not exts & AUDIO_EXTS:
        return "video"
    return "mixed"


def _folder_for(media: Path) -> Path:
    """Dossier où ranger ce média : celui des sons, celui des vidéos, sinon le principal.
    Un zip suit ce qu'il contient ; s'il mélange sons et vidéos, il va dans le dossier choisi
    par la personne (sons d'abord) plutôt que dans le MediaChest par défaut."""
    ext = media.suffix.lower()
    if ext == ".zip":
        kind = _zip_kind(media)
        if kind == "audio":
            return AUDIO_DIR or DOWNLOAD_DIR
        if kind == "video":
            return VIDEO_DIR or DOWNLOAD_DIR
        return AUDIO_DIR or VIDEO_DIR or DOWNLOAD_DIR
    if ext in AUDIO_EXTS and AUDIO_DIR:
        return AUDIO_DIR
    if ext not in AUDIO_EXTS and VIDEO_DIR:
        return VIDEO_DIR
    return DOWNLOAD_DIR


def _publish(d: Path) -> Optional[Path]:
    """Sort le média fini de son dossier de travail et le range directement dans le dossier
    principal (ou celui des sons / des vidéos), à côté des autres. Sa fiche retient où."""
    meta = _read_meta(d)
    media = _media_file(d, meta)
    if not media or meta.get("file"):
        return media
    folder = _folder_for(media)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        folder = DOWNLOAD_DIR  # disque débranché… : dossier principal
    target = _free_name(media.name, folder)
    shutil.move(str(media), str(target))
    meta.setdefault("status", "done")  # anciens médias sans fiche
    meta["file"] = target.name
    if folder != DOWNLOAD_DIR:
        meta["dir"] = str(folder)
    else:
        meta.pop("dir", None)
    _write_meta(d, meta)
    return target


def _item_dir(item_id: str) -> Path:
    if not ITEM_ID.match(item_id):
        raise HTTPException(status_code=404, detail="Fichier introuvable")
    d = ITEMS_DIR / item_id
    if not d.is_dir():
        raise HTTPException(status_code=404, detail="Fichier introuvable")
    return d


def _item_or_404(item_id: str) -> dict:
    item = _item_view(_item_dir(item_id))
    if not item:
        raise HTTPException(status_code=404, detail="Fichier pas encore prêt")
    return item


def _cleanup_unfinished() -> None:
    """Au démarrage : range les médias de l'ancienne version (un sous-dossier par média),
    supprime les jobs interrompus par un redémarrage et les fiches dont le média a été effacé."""
    old_sons = DOWNLOAD_DIR / ".liste-sons.json"
    if old_sons.is_file() and not SONS_FILE.exists():
        old_sons.replace(SONS_FILE)
    for d in DOWNLOAD_DIR.iterdir():
        if d.is_dir() and ITEM_ID.match(d.name) and not (ITEMS_DIR / d.name).exists():
            try:
                d.replace(ITEMS_DIR / d.name)
            except OSError:
                pass  # fichier ouvert ailleurs : on réessaiera au prochain lancement
    for d in ITEMS_DIR.iterdir():
        if not (d.is_dir() and ITEM_ID.match(d.name)):
            continue
        meta = _read_meta(d)
        if meta and meta.get("status") != "done":
            shutil.rmtree(d, ignore_errors=True)
            continue
        if meta.get("linked") and not Path(meta["linked"]).is_dir():
            continue  # dossier ajouté absent (disque débranché…) : ses morceaux reviendront avec lui
        try:
            if not _publish(d):
                shutil.rmtree(d, ignore_errors=True)  # média supprimé depuis l'explorateur
        except OSError:
            pass
    for folder in (ITEMS_DIR, DOWNLOAD_DIR):  # zips de sélection pas encore effacés
        for z in folder.glob(".selection-*.zip"):
            z.unlink(missing_ok=True)


def _vault_items() -> list:
    """Médias du coffre, lus dans les dossiers donnés à l'appli (principal, sons, vidéos,
    dossiers de musique ajoutés). Un même fichier n'apparaît qu'une fois, même s'il a deux fiches
    (par ex. un son téléchargé puis rangé à la main dans un dossier de musique ajouté)."""
    items, seen = [], set()
    dirs = sorted((d for d in ITEMS_DIR.iterdir() if d.is_dir() and ITEM_ID.match(d.name)),
                  key=lambda d: bool(_read_meta(d).get("linked")))  # fiche d'origine d'abord
    for d in dirs:
        item = _item_view(d)
        if not item:
            continue
        media = _media_file(d)
        try:
            key = os.path.normcase(str(media.resolve())) if media else d.name
        except OSError:
            key = d.name
        if key in seen:
            continue
        seen.add(key)
        items.append(item)
    items.sort(key=lambda i: i["created"], reverse=True)
    return items


@app.get("/api/library")
async def library():
    return await asyncio.get_running_loop().run_in_executor(None, _vault_items)


def _vault_stats(items: list) -> dict:
    # Copie du même fichier ailleurs (même nom, même taille) : comptée une seule fois
    unique, seen = [], set()
    for i in items:
        key = (i["filename"].lower(), i["size"])
        if key not in seen:
            seen.add(key)
            unique.append(i)
    count = {"audio": 0, "video": 0, "archive": 0}
    for i in unique:
        count[i["mode"]] = count.get(i["mode"], 0) + 1
    return {
        "total": len(unique),
        "audio": count["audio"], "video": count["video"], "archive": count["archive"],
        "size": sum(i["size"] or 0 for i in unique),
        "duration": sum(i.get("duration") or 0 for i in unique),
        "last": max((i["created"] or 0 for i in unique), default=None),
    }


@app.get("/api/stats")
async def stats():
    """Stats du coffre : seulement ce qui est dans les dossiers donnés à l'appli, sans doublon.
    Un fichier déplacé hors de ces dossiers n'est plus compté."""
    items = await asyncio.get_running_loop().run_in_executor(None, _vault_items)
    return _vault_stats(items)


def _probe(path: Path) -> dict:
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,width,height:stream_disposition=attached_pic",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=60,
    )
    data = json.loads(out.stdout or "{}")
    streams = data.get("streams") or []
    # Les pochettes intégrées aux MP3 apparaissent comme des flux vidéo : on les ignore
    video = [s for s in streams if s.get("codec_type") == "video"
             and not (s.get("disposition") or {}).get("attached_pic")]
    return {
        "duration": float((data.get("format") or {}).get("duration") or 0),
        "has_video": bool(video),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
        "width": video[0].get("width") if video else None,
        "height": video[0].get("height") if video else None,
    }


@app.get("/api/library/{item_id}")
async def library_item(item_id: str):
    item = _item_or_404(item_id)
    media = _media_file(_item_dir(item_id))
    try:
        probe = await asyncio.get_running_loop().run_in_executor(None, _probe, media)
    except Exception:
        raise HTTPException(status_code=500, detail="Impossible de lire ce fichier (ffprobe).")
    return {**item, **probe}


@app.delete("/api/library/{item_id}")
async def delete_item(item_id: str):
    d = _item_dir(item_id)
    job = JOBS.get(item_id)
    if job and job["status"] in ACTIVE_STATUSES:
        raise HTTPException(status_code=409, detail="Ce fichier est encore en cours de traitement.")
    meta = _read_meta(d)
    media = _media_file(d, meta)
    if meta.get("linked"):  # morceau d'un dossier ajouté : on ne touche pas au fichier
        if media:
            _ignore_linked(meta["linked"], media)
    elif media and meta.get("file"):  # média rangé (dossier principal, sons ou vidéos)
        media.unlink(missing_ok=True)
    shutil.rmtree(d, ignore_errors=True)
    JOBS.pop(item_id, None)
    return {"ok": True}


@app.get("/api/file/{item_id}")
async def get_file(item_id: str, inline: bool = False):
    item = _item_or_404(item_id)
    return FileResponse(
        _media_file(_item_dir(item_id)),
        filename=item["filename"],
        content_disposition_type="inline" if inline else "attachment",
    )


def _zip_items(items: list) -> Path:
    fd, tmp = tempfile.mkstemp(prefix=".selection-", suffix=".zip", dir=ITEMS_DIR)
    os.close(fd)
    used = set()
    # Les médias sont déjà compressés : on les range tels quels (rapide, même taille)
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
        for item in items:
            name, n = item["filename"], 2
            while name.casefold() in used:
                name = f"{Path(item['filename']).stem} ({n}){Path(item['filename']).suffix}"
                n += 1
            used.add(name.casefold())
            zf.write(_media_file(ITEMS_DIR / item["id"]), name)
    return Path(tmp)


@app.get("/api/files.zip")
async def get_files_zip(ids: str):
    """Plusieurs fichiers de la bibliothèque d'un coup, dans un seul zip."""
    wanted = list(dict.fromkeys(i for i in ids.split(",") if i))
    if not wanted or len(wanted) > 500:
        raise HTTPException(status_code=400, detail="Sélection vide ou trop grande.")
    items = [_item_or_404(i) for i in wanted]
    tmp = await asyncio.get_running_loop().run_in_executor(None, _zip_items, items)
    return FileResponse(
        tmp,
        filename=f"{APP_NAME} - {len(items)} fichiers.zip",
        background=BackgroundTask(tmp.unlink, missing_ok=True),
    )


def _make_waveform(media: Path, png: Path) -> bool:
    tmp = png.with_name(".waveform-tmp.png")
    result = subprocess.run(
        [FFMPEG, "-v", "error", "-nostdin", "-y", "-i", str(media),
         "-filter_complex", "aformat=channel_layouts=mono,showwavespic=s=1600x200:scale=sqrt:colors=0x3B8CC2",
         "-frames:v", "1", str(tmp)],
        capture_output=True, timeout=600,
    )
    if result.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        return False
    tmp.replace(png)
    return True


@app.get("/api/library/{item_id}/waveform")
async def waveform(item_id: str):
    item = _item_or_404(item_id)
    d = ITEMS_DIR / item_id
    png = d / ".waveform.png"
    if not png.exists():
        ok = await asyncio.get_running_loop().run_in_executor(None, _make_waveform, _media_file(d), png)
        if not ok:
            raise HTTPException(status_code=404, detail="Pas de piste audio")
    return FileResponse(png, media_type="image/png")


# ---------------------------------------------------------------------------
# Infos des morceaux (titre, interprètes, album…) : lire, chercher, corriger
# ---------------------------------------------------------------------------
# Sources gratuites et sans compte : MusicBrainz (base musicale libre, pochettes sur Cover Art
# Archive) et Deezer en secours (sorties récentes, rap FR…). Les infos sont écrites dans le
# fichier avec mutagen (MP3, AIFF, WAV, FLAC, M4A, Opus, Ogg).

TAG_FIELDS = ("title", "artist", "album", "album_artist", "year", "genre", "track")
_ID3_FRAMES = {"title": "TIT2", "artist": "TPE1", "album": "TALB", "album_artist": "TPE2",
               "year": "TDRC", "genre": "TCON", "track": "TRCK"}
_MP4_KEYS = {"title": "\xa9nam", "artist": "\xa9ART", "album": "\xa9alb", "album_artist": "aART",
             "year": "\xa9day", "genre": "\xa9gen"}
_VORBIS_KEYS = {"title": "title", "artist": "artist", "album": "album", "album_artist": "albumartist",
                "year": "date", "genre": "genre", "track": "tracknumber"}
# ffprobe : noms des champs quand mutagen ne lit rien (WAV avec étiquettes RIFF, par exemple)
_PROBE_KEYS = {"title": "title", "artist": "artist", "album": "album", "album_artist": "album_artist",
               "year": "date", "genre": "genre", "track": "track"}
MAX_IMPORT_BYTES = 2 * 1024 ** 3  # 2 Go par fichier : large, même pour un long WAV
MAX_COVER_BYTES = 8 * 1024 * 1024
# Pochettes : seulement depuis ces sites (jamais une adresse choisie par la page)
COVER_HOSTS = ("coverartarchive.org", "archive.org", "dzcdn.net")
TAGS_UA = f"{APP_NAME}/1.0 ( {GITHUB_URL} )"  # MusicBrainz demande un nom d'appli et un contact
_MB_LOCK = threading.Lock()  # MusicBrainz : une requête par seconde au plus
_MB_LAST = [0.0]


class TagsRequest(BaseModel):
    title: Optional[str] = Field(None, max_length=300)
    artist: Optional[str] = Field(None, max_length=300)
    album: Optional[str] = Field(None, max_length=300)
    album_artist: Optional[str] = Field(None, max_length=300)
    year: Optional[str] = Field(None, max_length=10)
    genre: Optional[str] = Field(None, max_length=120)
    track: Optional[str] = Field(None, max_length=10)
    cover_url: Optional[str] = Field(None, max_length=500)
    rename: bool = False


def _mutagen_file(path: Path):
    import mutagen
    try:
        return mutagen.File(str(path))
    except Exception:
        return None


def _first(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    if isinstance(value, tuple):  # trkn des M4A : (numéro, total)
        value = value[0] or ""
    return str(value).strip()


def _read_tags(path: Path) -> dict:
    """Infos écrites dans le fichier, plus la présence d'une pochette."""
    from mutagen.id3 import ID3
    from mutagen.mp4 import MP4Tags
    tags = {k: "" for k in TAG_FIELDS}
    cover = False
    f = _mutagen_file(path)
    t = getattr(f, "tags", None) if f is not None else None
    if isinstance(t, ID3):
        for key, frame in _ID3_FRAMES.items():
            if frame in t:
                tags[key] = ", ".join(str(x) for x in t[frame].text if str(x).strip())
        cover = bool(t.getall("APIC"))
    elif isinstance(t, MP4Tags):
        for key, name in _MP4_KEYS.items():
            tags[key] = _first(t.get(name))
        tags["track"] = _first(t.get("trkn"))
        cover = bool(t.get("covr"))
    elif t is not None:  # FLAC, Opus, Ogg : commentaires Vorbis
        for key, name in _VORBIS_KEYS.items():
            tags[key] = ", ".join(v for v in (t.get(name) or []) if v.strip())
        cover = bool(getattr(f, "pictures", None)) or bool(t.get("metadata_block_picture"))
    if not any(tags.values()):  # rien de lisible par mutagen : ffprobe (étiquettes RIFF des WAV…)
        try:
            out = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format_tags", "-of", "json", str(path)],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
            found = {k.lower(): v for k, v in ((json.loads(out.stdout or "{}").get("format") or {}).get("tags") or {}).items()}
            for key, name in _PROBE_KEYS.items():
                tags[key] = str(found.get(name) or "").strip()
        except Exception:
            pass
    tags["year"] = tags["year"][:4] if re.match(r"^\d{4}", tags["year"]) else tags["year"]
    tags["track"] = tags["track"].split("/")[0]
    return {**tags, "cover": cover}


def _read_cover(path: Path) -> Optional[tuple]:
    """Pochette intégrée au fichier : (octets, type MIME), sinon None."""
    import base64
    from mutagen.id3 import ID3
    from mutagen.mp4 import MP4Tags, MP4Cover
    from mutagen.flac import Picture
    f = _mutagen_file(path)
    t = getattr(f, "tags", None) if f is not None else None
    if isinstance(t, ID3):
        pics = t.getall("APIC")
        if pics:
            front = next((p for p in pics if p.type == 3), pics[0])
            return front.data, front.mime or "image/jpeg"
    elif isinstance(t, MP4Tags):
        covr = t.get("covr") or []
        if covr:
            return bytes(covr[0]), "image/png" if covr[0].imageformat == MP4Cover.FORMAT_PNG else "image/jpeg"
    elif t is not None:
        pics = list(getattr(f, "pictures", None) or [])
        for raw in t.get("metadata_block_picture") or []:
            try:
                pics.append(Picture(base64.b64decode(raw)))
            except Exception:
                pass
        if pics:
            return pics[0].data, pics[0].mime or "image/jpeg"
    return None


def _write_tags(path: Path, values: dict, cover: Optional[tuple] = None) -> None:
    """Écrit les infos dans le fichier. Une valeur None ne touche pas au champ, "" l'efface."""
    import base64
    from mutagen import id3
    from mutagen.mp4 import MP4, MP4Cover
    from mutagen.flac import FLAC, Picture
    from mutagen.mp3 import MP3
    from mutagen.aiff import AIFF
    from mutagen.wave import WAVE
    f = _mutagen_file(path)
    if f is None:
        raise ValueError("format non reconnu")
    if f.tags is None:
        f.add_tags()  # AAC brut : pas de place pour les infos (erreur, affichée telle quelle)
    t = f.tags
    if isinstance(t, id3.ID3):
        for key, frame in _ID3_FRAMES.items():
            if values.get(key) is None:
                continue
            t.delall(frame)
            if values[key]:
                t.add(getattr(id3, frame)(encoding=3, text=[values[key]]))
        if cover:
            t.delall("APIC")
            t.add(id3.APIC(encoding=3, mime=cover[1], type=3, desc="Cover", data=cover[0]))
        # ID3v2.3 : la version que Windows, Rekordbox, Serato et la plupart des lecteurs lisent
        f.save(v2_version=3) if isinstance(f, (MP3, AIFF, WAVE)) else f.save()
        return
    if isinstance(f, MP4):
        for key, name in _MP4_KEYS.items():
            if values.get(key) is None:
                continue
            t.pop(name, None)
            if values[key]:
                t[name] = [values[key]]
        if values.get("track") is not None:
            t.pop("trkn", None)
            if values["track"].isdigit():
                t["trkn"] = [(int(values["track"]), 0)]
        if cover:
            fmt = MP4Cover.FORMAT_PNG if cover[1] == "image/png" else MP4Cover.FORMAT_JPEG
            t["covr"] = [MP4Cover(cover[0], imageformat=fmt)]
        f.save()
        return
    for key, name in _VORBIS_KEYS.items():  # FLAC, Opus, Ogg
        if values.get(key) is None:
            continue
        if name in t:
            del t[name]
        if values[key]:
            t[name] = [values[key]]
    if cover:
        pic = Picture()
        pic.type, pic.mime, pic.desc, pic.data = 3, cover[1], "Cover", cover[0]
        if isinstance(f, FLAC):
            f.clear_pictures()
            f.add_picture(pic)
        else:
            t["metadata_block_picture"] = [base64.b64encode(pic.write()).decode("ascii")]
    f.save()


def _norm(text: str) -> str:
    """Pour comparer deux titres : minuscules, sans accents ni ponctuation ni « (Official Video) »."""
    text = _strip_accents(_clean_title(text or "")).lower()
    text = re.sub(r"\b(feat|ft|featuring)\b.*$", "", text)
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _noisy(tags: dict, filename: str) -> dict:
    """Champs vides ou mal faits : à compléter par la recherche."""
    title = tags.get("title") or ""
    return {
        "title": not title or title == Path(filename).stem or _clean_title(title) != title
        or bool(_TITLE_SPLIT.match(title) and not tags.get("artist")),
        "artist": not tags.get("artist"),
        "album": not tags.get("album"),
        "year": not tags.get("year"),
        "cover": not tags.get("cover"),
    }


def _guess(tags: dict, filename: str) -> dict:
    """« Artiste » et « Titre » probables, d'après les infos du fichier ou son nom."""
    # « (2) » : ajouté par l'appli quand le nom de fichier était déjà pris
    title = _clean_title(tags.get("title") or re.sub(r"\s\(\d+\)$", "", Path(filename).stem))
    artist = tags.get("artist") or ""
    split = _TITLE_SPLIT.match(title)
    if split and (not artist or _norm(split.group(1)) in _norm(artist) or _norm(artist) in _norm(split.group(1))):
        artist, title = artist or split.group(1).strip(), split.group(2).strip()
    title = re.sub(r"\s+(?:feat\.?|ft\.?|featuring)\s.*$", "", _clean_title(title), flags=re.IGNORECASE)
    return {"artist": _clean_channel(artist) if artist else "", "title": title.strip()}


def _http_json(url: str, timeout: int = 12) -> dict:
    from urllib.request import Request as UrlRequest
    req = UrlRequest(url, headers={"User-Agent": TAGS_UA, "Accept": "application/json"})
    with urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(4 * 1024 * 1024).decode("utf-8"))


def _mb_release(recording: dict) -> dict:
    """La sortie la plus « normale » d'un enregistrement : album ou single officiel, pas une compil."""
    def rank(rel: dict) -> tuple:
        group = rel.get("release-group") or {}
        secondary = group.get("secondary-types") or []
        return (
            rel.get("status") not in (None, "Official"),
            "Compilation" in secondary or "DJ-mix" in secondary or "Live" in secondary,
            {"Album": 0, "EP": 1, "Single": 2}.get(group.get("primary-type"), 3),
            rel.get("date") or "9999",
        )
    releases = recording.get("releases") or []
    return min(releases, key=rank) if releases else {}


def _musicbrainz_search(artist: str, title: str, limit: int = 8) -> list:
    def esc(s: str) -> str:
        return re.sub(r'([+\-&|!(){}\[\]^"~*?:\\/])', r"\\\1", s)
    query = f'recording:"{esc(title)}"' + (f' AND artist:"{esc(artist)}"' if artist else "")
    with _MB_LOCK:
        wait = 1.1 - (time.time() - _MB_LAST[0])
        if wait > 0:
            time.sleep(wait)
        try:
            data = _http_json("https://musicbrainz.org/ws/2/recording?" + urlencode(
                {"query": query, "fmt": "json", "limit": limit}))
        finally:
            _MB_LAST[0] = time.time()
    results = []
    for rec in data.get("recordings") or []:
        if (rec.get("score") or 0) < 60:
            continue
        credit = "".join(f"{c.get('name', '')}{c.get('joinphrase', '')}" for c in rec.get("artist-credit") or [])
        rel = _mb_release(rec)
        group = rel.get("release-group") or {}
        media = (rel.get("media") or [{}])[0]
        track = ((media.get("track") or [{}])[0]).get("number") or ""
        date = rel.get("date") or rec.get("first-release-date") or ""
        album_artist = "".join(f"{c.get('name', '')}{c.get('joinphrase', '')}" for c in rel.get("artist-credit") or []) or credit
        results.append({
            "source": "MusicBrainz",
            "title": rec.get("title") or "",
            "artist": credit,
            "album": rel.get("title") or "",
            "album_artist": album_artist,
            "year": date[:4],
            "track": str(track) if str(track).isdigit() else "",
            "genre": "",
            "duration": round(rec["length"] / 1000) if rec.get("length") else None,
            "cover": f"https://coverartarchive.org/release-group/{group['id']}/front-250" if group.get("id") else None,
            "cover_full": f"https://coverartarchive.org/release-group/{group['id']}/front-500" if group.get("id") else None,
        })
    return results


def _deezer_search(artist: str, title: str, limit: int = 6) -> list:
    q = f'artist:"{artist}" track:"{title}"' if artist else title
    data = _http_json("https://api.deezer.com/search?" + urlencode({"q": q, "limit": limit}))
    tracks = data.get("data") or []
    if not tracks and artist:  # recherche stricte vide : en texte libre
        data = _http_json("https://api.deezer.com/search?" + urlencode({"q": f"{artist} {title}", "limit": limit}))
        tracks = data.get("data") or []
    albums: Dict[int, dict] = {}

    def album_info(album_id: int) -> dict:  # date de sortie et genre : seulement sur la fiche de l'album
        try:
            return _http_json(f"https://api.deezer.com/album/{int(album_id)}", timeout=8)
        except Exception:
            return {}
    from concurrent.futures import ThreadPoolExecutor
    ids = list(dict.fromkeys((t.get("album") or {}).get("id") for t in tracks[:4] if (t.get("album") or {}).get("id")))
    if ids:
        with ThreadPoolExecutor(max_workers=4) as pool:
            albums = dict(zip(ids, pool.map(album_info, ids)))
    results = []
    for t in tracks:
        album = t.get("album") or {}
        info = albums.get(album.get("id")) or {}
        genres = [g.get("name") for g in ((info.get("genres") or {}).get("data") or []) if g.get("name")]
        results.append({
            "source": "Deezer",
            "title": t.get("title") or "",
            "artist": (t.get("artist") or {}).get("name") or "",
            "album": album.get("title") or "",
            "album_artist": (info.get("artist") or {}).get("name") or "",
            "year": str(info.get("release_date") or "")[:4],
            "track": "",
            "genre": ", ".join(genres[:2]),
            "duration": t.get("duration"),
            "link": t.get("link") or (f"https://www.deezer.com/track/{t['id']}" if t.get("id") else ""),
            "preview": t.get("preview") or None,  # extrait de 30 s
            "cover": album.get("cover_medium"),
            "cover_full": album.get("cover_xl") or album.get("cover_big"),
        })
    return results


def _match_score(r: dict, artist: str, title: str, duration: Optional[float]) -> float:
    score = 0.0
    nt, na = _norm(title), _norm(artist)
    rt, ra = _norm(r["title"]), _norm(r["artist"])
    if nt and rt == nt:
        score += 3
    elif nt and (nt in rt or rt in nt):
        score += 1.5
    if na and ra and (na in ra or ra in na):
        score += 3
    if duration and r.get("duration"):
        gap = abs(r["duration"] - duration)
        score += 2 if gap <= 3 else 1 if gap <= 10 else -2 if gap > 30 else 0
    score += 0.5 * bool(r.get("album")) + 0.5 * bool(r.get("year")) + 0.3 * bool(r.get("cover"))
    return score


def _search_tags(artist: str, title: str, duration: Optional[float] = None) -> dict:
    """Résultats des deux sources, les plus ressemblants d'abord, sans doublons."""
    results, errors = [], []
    for search in (_musicbrainz_search, _deezer_search):
        try:
            results += search(artist, title)
        except Exception:
            errors.append(search.__name__)
    for r in results:
        r["score"] = round(_match_score(r, artist, title, duration), 2)
    results.sort(key=lambda r: r["score"], reverse=True)
    seen, unique = {}, []
    for r in results:
        key = (_norm(r["title"]), _norm(r["artist"]), _norm(r["album"]))
        if key in seen:  # même morceau sur les deux sources : on complète ce qui manque (genre…)
            kept = seen[key]
            for field in ("album_artist", "year", "track", "genre", "cover", "cover_full", "duration"):
                if not kept.get(field) and r.get(field):
                    kept[field] = r[field]
            kept["source"] = kept["source"] if r["source"] in kept["source"] else f"{kept['source']} + {r['source']}"
        else:
            seen[key] = r
            unique.append(r)
    return {"results": unique[:10], "offline": len(errors) == 2}


def _confident(r: dict, artist: str, title: str, duration: Optional[float]) -> bool:
    """Assez sûr pour remplir tout seul : même titre, même artiste, durée proche si on la connaît."""
    if not artist or _norm(r["title"]) != _norm(title):
        return False
    ra, na = _norm(r["artist"]), _norm(artist)
    if not (na and ra and (na in ra or ra in na)):
        return False
    return not (duration and r.get("duration") and abs(r["duration"] - duration) > 5)


def _fetch_cover(url: str) -> Optional[tuple]:
    """Télécharge une pochette, seulement depuis Cover Art Archive ou Deezer (redirections comprises)."""
    from urllib.request import HTTPRedirectHandler, Request as UrlRequest, build_opener

    def allowed(u: str) -> bool:
        p = urlparse(u)
        host = (p.hostname or "").lower()
        return p.scheme == "https" and any(host == h or host.endswith("." + h) for h in COVER_HOSTS)

    class OnlyCovers(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not allowed(newurl):
                raise ValueError("redirection refusée")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    if not allowed(url):
        raise HTTPException(status_code=400, detail="Pochette refusée : elle ne vient pas de MusicBrainz ou Deezer.")
    try:
        with build_opener(OnlyCovers).open(UrlRequest(url, headers={"User-Agent": TAGS_UA}), timeout=20) as r:
            data = r.read(MAX_COVER_BYTES + 1)
            mime = (r.headers.get("Content-Type") or "image/jpeg").split(";")[0]
    except Exception:
        return None
    if len(data) > MAX_COVER_BYTES or not mime.startswith("image/"):
        return None
    return data, "image/png" if mime == "image/png" else "image/jpeg"


def _safe_filename(text: str) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", text)
    return re.sub(r"\s+", " ", text).strip(" .")[:150]


def _tag_title(tags: dict, fallback: str) -> str:
    if tags.get("artist") and tags.get("title"):
        return f"{tags['artist']} - {tags['title']}"
    return tags.get("title") or fallback


def _apply_tags(d: Path, values: dict, cover: Optional[tuple], rename: bool) -> dict:
    """Écrit les infos, met à jour la fiche (titre, pochette) et renomme si demandé."""
    meta = _read_meta(d)
    media = _media_file(d, meta)
    if not media:
        raise HTTPException(status_code=404, detail="Fichier introuvable")
    try:
        _write_tags(media, values, cover)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Impossible d'écrire les infos dans ce fichier : {exc}")
    tags = _read_tags(media)
    if rename and meta.get("file") and not meta.get("linked") and tags.get("title"):
        name = _safe_filename(_tag_title(tags, media.stem))
        if name and name != media.stem:
            target = _free_name(name + media.suffix, media.parent)
            media.rename(target)
            meta["file"] = target.name
    meta["title"] = _tag_title(tags, meta.get("title") or media.stem)
    if tags.get("cover"):
        meta["thumbnail"] = f"/api/library/{d.name}/cover?v={int(time.time())}"
    _write_meta(d, meta)
    return tags


def _auto_tags(media: Path, duration: Optional[float], fill_cover: bool = True) -> Optional[dict]:
    """Complète les champs vides ou mal faits si la recherche trouve le morceau à coup sûr.
    Ne remplace jamais une info déjà correcte. Renvoie les champs remplis (ou None)."""
    try:
        tags = _read_tags(media)
        guess = _guess(tags, media.name)
        if not guess["artist"] or not guess["title"]:
            return None
        found = _search_tags(guess["artist"], guess["title"], duration)["results"]
        best = next((r for r in found if _confident(r, guess["artist"], guess["title"], duration)), None)
        noisy = _noisy(tags, media.name)
        values = {}
        if best:
            for key in ("title", "artist"):
                if noisy[key] and best[key]:
                    values[key] = best[key]
            for key in ("album", "album_artist", "year", "genre", "track"):
                if not tags.get(key) and best.get(key):
                    values[key] = best[key]
        else:  # pas trouvé : au moins « Artiste » et « Titre » d'après le nom
            if noisy["title"]:
                values["title"] = guess["title"]
            if noisy["artist"]:
                values["artist"] = guess["artist"]
        cover = _fetch_cover(best["cover_full"]) if best and fill_cover and noisy["cover"] and best.get("cover_full") else None
        if not values and not cover:
            return None
        _write_tags(media, values, cover)
        return {**values, "cover": bool(cover)}
    except Exception:
        return None  # pas d'Internet, format sans infos… : le fichier reste tel quel


@app.get("/api/library/{item_id}/tags")
async def get_tags(item_id: str):
    item = _item_or_404(item_id)
    if item["mode"] != "audio":
        raise HTTPException(status_code=400, detail="Les infos du morceau ne concernent que les sons.")
    media = _media_file(_item_dir(item_id))
    tags = await asyncio.get_running_loop().run_in_executor(None, _read_tags, media)
    return {"tags": tags, "guess": _guess(tags, media.name), "noisy": _noisy(tags, media.name),
            "filename": media.name, "duration": item.get("duration")}


@app.get("/api/library/{item_id}/cover")
async def get_cover(item_id: str):
    _item_or_404(item_id)
    found = await asyncio.get_running_loop().run_in_executor(None, _read_cover, _media_file(_item_dir(item_id)))
    if not found:
        raise HTTPException(status_code=404, detail="Pas de pochette")
    return Response(content=found[0], media_type=found[1], headers={"Cache-Control": "max-age=86400"})


@app.get("/api/tags/search")
async def search_tags(artist: str = "", title: str = "", duration: Optional[float] = None):
    artist, title = artist.strip()[:200], title.strip()[:200]
    if not title:
        raise HTTPException(status_code=400, detail="Écris au moins le titre du morceau.")
    found = await asyncio.get_running_loop().run_in_executor(None, _search_tags, artist, title, duration)
    if found["offline"]:
        raise HTTPException(status_code=502, detail="Recherche impossible : MusicBrainz et Deezer ne répondent pas. Vérifie ta connexion Internet.")
    return found


@app.put("/api/library/{item_id}/tags")
async def save_tags(item_id: str, payload: TagsRequest):
    item = _item_or_404(item_id)
    if item["mode"] != "audio":
        raise HTTPException(status_code=400, detail="Les infos du morceau ne concernent que les sons.")
    job = JOBS.get(item_id)
    if job and job["status"] in ACTIVE_STATUSES:
        raise HTTPException(status_code=409, detail="Ce fichier est encore en cours de traitement.")
    # Champ absent : laissé tel quel ; champ vide : effacé
    values = {k: (v.strip() if (v := getattr(payload, k)) is not None else None) for k in TAG_FIELDS}
    loop = asyncio.get_running_loop()
    cover = None
    if payload.cover_url:
        cover = await loop.run_in_executor(None, _fetch_cover, payload.cover_url)
        if not cover:
            raise HTTPException(status_code=502, detail="Impossible de récupérer cette pochette. Réessaie, ou enregistre sans.")
    d = _item_dir(item_id)
    tags = await loop.run_in_executor(None, _apply_tags, d, values, cover, payload.rename)
    return {"tags": tags, "item": _item_view(d)}


@app.post("/api/library/import")
async def import_file(request: Request, name: str, auto: bool = True):
    """Ajoute un fichier son de l'ordinateur au coffre (corps brut de la requête = le fichier),
    puis complète ses infos si la recherche trouve le morceau à coup sûr."""
    name = _safe_filename(Path(name).name)
    ext = Path(name).suffix.lower()
    if not name or ext not in AUDIO_EXTS:
        raise HTTPException(status_code=400, detail="Seuls les fichiers son sont acceptés (MP3, AIFF, WAV, FLAC, M4A, Opus, Ogg).")
    item_id = uuid.uuid4().hex
    d = ITEMS_DIR / item_id
    d.mkdir(parents=True)
    tmp = d / name
    size = 0
    try:
        with tmp.open("wb") as out:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_IMPORT_BYTES:
                    raise HTTPException(status_code=413, detail="Fichier trop lourd (2 Go maximum).")
                out.write(chunk)
        if not size:
            raise HTTPException(status_code=400, detail="Fichier vide.")
        loop = asyncio.get_running_loop()
        try:
            probe = await loop.run_in_executor(None, _probe, tmp)
        except Exception:
            probe = {}
        if not probe.get("has_audio"):
            raise HTTPException(status_code=400, detail="Ce fichier ne contient pas de son lisible.")
        filled = await loop.run_in_executor(None, _auto_tags, tmp, probe.get("duration")) if auto else None
        tags = await loop.run_in_executor(None, _read_tags, tmp)
        meta = {"status": "done", "kind": "import", "title": _tag_title(tags, tmp.stem),
                "created": time.time(), "duration": probe.get("duration") or None}
        if tags.get("cover"):
            meta["thumbnail"] = f"/api/library/{item_id}/cover?v={int(time.time())}"
        _write_meta(d, meta)
        await loop.run_in_executor(None, _publish, d)
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise
    return {"item": _item_view(d), "filled": filled}


# ---------------------------------------------------------------------------
# Dossiers de musique ajoutés (version PC) : MediaVior lit leurs sons sans rien copier ni déplacer.
# Chaque morceau a sa fiche dans le coffre, qui pointe vers le fichier là où il est.
# « Enlever du coffre » le retire de la liste (il est noté à part pour ne pas revenir), sans l'effacer.
# ---------------------------------------------------------------------------

LINKED_FILE = STATE_DIR / "dossiers-musique.json"
LINKED_LOCK = threading.Lock()
MAX_LINKED_FILES = 50000  # par dossier : au-delà, on s'arrête (dossier trop gros ou mal choisi)


def _linked_state() -> dict:
    try:
        data = json.loads(LINKED_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        data = {}
    folders = data.get("folders") if isinstance(data, dict) else None
    ignored = data.get("ignored") if isinstance(data, dict) else None
    return {"folders": [f for f in folders or [] if isinstance(f, str)],
            "ignored": [f for f in ignored or [] if isinstance(f, str)]}


def _save_linked(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = LINKED_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), "utf-8")
    tmp.replace(LINKED_FILE)


def _linked_folders() -> list:
    return _linked_state()["folders"] if LOCAL_MODE else []


def _ignore_linked(folder: str, media: Path) -> None:
    with LINKED_LOCK:
        state = _linked_state()
        key = str(media)
        if folder in state["folders"] and key not in state["ignored"]:
            state["ignored"].append(key)
            try:
                _save_linked(state)
            except OSError:
                pass


def _linked_items(folder: Optional[str] = None) -> Dict[str, Path]:
    """Fiches des morceaux lus dans les dossiers ajoutés : chemin du fichier → dossier de la fiche."""
    found = {}
    for d in ITEMS_DIR.iterdir():
        if not (d.is_dir() and ITEM_ID.match(d.name)):
            continue
        meta = _read_meta(d)
        if meta.get("linked") and (folder is None or meta["linked"] == folder) and meta.get("dir"):
            found[str(Path(meta["dir"]) / meta.get("file", ""))] = d
    return found


def _known_media() -> set:
    """Fichiers déjà dans le coffre (téléchargés, ajoutés…) : pour ne pas les compter deux fois."""
    known = set()
    for d in ITEMS_DIR.iterdir():
        if d.is_dir() and ITEM_ID.match(d.name):
            media = _media_file(d)
            if media:
                try:
                    known.add(str(media.resolve()))
                except OSError:
                    pass
    return known


def _audio_files(root: Path):
    """Sons du dossier et de ses sous-dossiers, sans les dossiers cachés (dont .mediavior)."""
    count = 0
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not x.startswith("."))
        for name in sorted(files):
            if name.startswith(".") or Path(name).suffix.lower() not in AUDIO_EXTS:
                continue
            yield Path(base) / name
            count += 1
            if count >= MAX_LINKED_FILES:
                return


def _add_linked_file(folder: str, media: Path) -> bool:
    """Crée la fiche d'un morceau trouvé dans un dossier ajouté (infos lues dans le fichier)."""
    try:
        tags = _read_tags(media)
    except Exception:
        tags = {}
    f = _mutagen_file(media)
    duration = getattr(getattr(f, "info", None), "length", None)
    if f is None and not tags.get("title"):  # pas lisible par mutagen : on vérifie qu'il y a du son
        try:
            probe = _probe(media)
        except Exception:
            return False
        if not probe.get("has_audio"):
            return False
        duration = probe.get("duration")
    try:
        created = media.stat().st_mtime
    except OSError:
        return False
    item_id = uuid.uuid4().hex
    d = ITEMS_DIR / item_id
    d.mkdir(parents=True)
    meta = {"status": "done", "kind": "linked", "linked": folder, "dir": str(media.parent), "file": media.name,
            "title": _tag_title(tags, media.stem), "created": created, "duration": duration or None}
    if tags.get("cover"):
        meta["thumbnail"] = f"/api/library/{item_id}/cover?v={int(created)}"
    _write_meta(d, meta)
    return True


def _scan_linked(folder: str) -> dict:
    """Relit un dossier ajouté : ajoute les nouveaux sons, oublie ceux qui n'y sont plus."""
    root = Path(folder)
    if not root.is_dir():
        return {"added": 0, "removed": 0, "missing": True}
    with LINKED_LOCK:
        ignored = set(_linked_state()["ignored"])
        items = _linked_items(folder)
        known = _known_media()
        removed = 0
        for path, d in items.items():
            if not Path(path).is_file():
                shutil.rmtree(d, ignore_errors=True)
                removed += 1
        added = 0
        for media in _audio_files(root):
            key = str(media)
            if key in items or key in ignored:
                continue
            try:
                if str(media.resolve()) in known:
                    continue
            except OSError:
                continue
            if _add_linked_file(folder, media):
                added += 1
    return {"added": added, "removed": removed, "missing": False}


def _scan_all_linked() -> None:
    for folder in _linked_folders():
        try:
            _scan_linked(folder)
        except OSError:
            pass


def _linked_view() -> list:
    items = _linked_items()
    out = []
    for folder in _linked_folders():
        n = sum(1 for d in items.values() if _read_meta(d).get("linked") == folder)
        out.append({"path": folder, "count": n, "missing": not Path(folder).is_dir()})
    return out


class LinkedFolder(BaseModel):
    path: str = Field(..., max_length=2000)


@app.get("/api/local/dossiers")
async def linked_folders():
    _local_only()
    return await asyncio.get_running_loop().run_in_executor(None, _linked_view)


@app.post("/api/local/dossiers")
async def add_linked_folder(payload: LinkedFolder):
    """Ajoute un dossier de musique : ses sons apparaissent dans le coffre, sans être copiés."""
    _local_only()
    raw = Path(payload.path.strip()).expanduser()
    if not raw.is_absolute():
        raise HTTPException(status_code=400, detail="Donne le chemin complet du dossier.")
    try:
        root = raw.resolve()
    except OSError:
        raise HTTPException(status_code=400, detail="Ce dossier est introuvable.")
    if not root.is_dir():
        raise HTTPException(status_code=400, detail="Ce dossier est introuvable.")
    items_dir = ITEMS_DIR.resolve()
    if root == items_dir or items_dir in root.parents:
        raise HTTPException(status_code=400, detail="Choisis un autre dossier.")
    if any(d and root == d.resolve() for d in (DOWNLOAD_DIR, AUDIO_DIR, VIDEO_DIR)):
        raise HTTPException(status_code=400, detail="Ce dossier est déjà celui où MediaVior range tes médias.")
    folder = str(root)
    with LINKED_LOCK:
        state = _linked_state()
        for other in state["folders"]:
            o = Path(other)
            if o == root or o in root.parents:
                raise HTTPException(status_code=400, detail="Ce dossier est déjà lu par MediaVior.")
        # Un dossier plus large que ceux déjà ajoutés les remplace (pas de morceau en double)
        inside = [o for o in state["folders"] if root in Path(o).parents]
        state["folders"] = [o for o in state["folders"] if o not in inside] + [folder]
        try:
            _save_linked(state)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Réglage impossible : {exc}")
    loop = asyncio.get_running_loop()
    for old in inside:
        await loop.run_in_executor(None, _drop_linked, old)
    result = await loop.run_in_executor(None, _scan_linked, folder)
    return {**result, "folders": await loop.run_in_executor(None, _linked_view)}


def _drop_linked(folder: str) -> int:
    """Retire du coffre les morceaux d'un dossier (les fichiers restent où ils sont)."""
    with LINKED_LOCK:
        items = _linked_items(folder)
        for d in items.values():
            shutil.rmtree(d, ignore_errors=True)
        state = _linked_state()
        state["ignored"] = [p for p in state["ignored"] if not (Path(p) == Path(folder) or Path(folder) in Path(p).parents)]
        try:
            _save_linked(state)
        except OSError:
            pass
    return len(items)


@app.post("/api/local/dossiers/retirer")
async def remove_linked_folder(payload: LinkedFolder):
    _local_only()
    with LINKED_LOCK:
        state = _linked_state()
        if payload.path not in state["folders"]:
            raise HTTPException(status_code=404, detail="Ce dossier n'est pas dans la liste.")
        state["folders"].remove(payload.path)
        try:
            _save_linked(state)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Réglage impossible : {exc}")
    loop = asyncio.get_running_loop()
    removed = await loop.run_in_executor(None, _drop_linked, payload.path)
    return {"removed": removed, "folders": await loop.run_in_executor(None, _linked_view)}


@app.post("/api/local/dossiers/relire")
async def rescan_linked_folders():
    _local_only()
    loop = asyncio.get_running_loop()
    added = removed = 0
    for folder in _linked_folders():
        r = await loop.run_in_executor(None, _scan_linked, folder)
        added += r["added"]
        removed += r["removed"]
    return {"added": added, "removed": removed, "folders": await loop.run_in_executor(None, _linked_view)}


def _auto_album(media: Optional[Path], duration: Optional[float]) -> None:
    """Après un téléchargement de son : l'album, l'année d'origine… si la recherche est sûre.
    La pochette de la vidéo reste (elle est déjà dans le fichier)."""
    if media and media.suffix.lower() in AUDIO_EXTS and media.suffix.lower() != ".aac":
        _auto_tags(media, duration, fill_cover=False)


# ---------------------------------------------------------------------------
# Analyse
# ---------------------------------------------------------------------------

# Erreur 403 : souvent un cache yt-dlp périmé, ou YouTube qui bloque un « client » précis.
# On réessaie alors une fois, cache vidé, avec d'autres clients YouTube (sans effet ailleurs).
# Un nom de client inconnu d'une future version de yt-dlp est simplement ignoré.
RETRY_403_CLIENTS = ["tv", "web_safari", "android_vr", "web_embedded"]


def _is_403(exc: Exception) -> bool:
    return bool(re.search(r"http error 403|403:? forbidden", str(exc), re.IGNORECASE))


# Son : le fichier sans perte d'abord quand le site en fournit un (Bandcamp gratuit ou à prix libre,
# Jamendo, Archive.org, fichier de l'artiste sur SoundCloud…), sinon la meilleure piste du site.
LOSSLESS_CODECS = r"^(flac|alac|wav|aiff|pcm)"
AUDIO_FORMAT = f"bestaudio[acodec~='{LOSSLESS_CODECS}']/bestaudio/best"

# « Utiliser ma connexion du navigateur » (version PC) : yt-dlp lit sur l'ordinateur les cookies
# du navigateur choisi. Débloque YouTube Premium (256 kb/s) et le fichier de l'artiste sur SoundCloud.
# Rien n'est envoyé ailleurs qu'au site du média.
LOGIN_FILE = STATE_DIR / "connexion.json"
LOGIN_BROWSERS = ("firefox", "chrome", "edge", "brave", "opera", "vivaldi", "chromium", "safari")
LOGIN_STATE = {"error": None}  # dernière lecture ratée des cookies (affichée dans les Réglages)


def _login_browser() -> Optional[str]:
    if not LOCAL_MODE:
        return None
    try:
        browser = json.loads(LOGIN_FILE.read_text("utf-8")).get("browser")
    except (OSError, ValueError, AttributeError):
        return None
    return browser if browser in LOGIN_BROWSERS else None


def _set_login_browser(browser: Optional[str]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = LOGIN_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"browser": browser}), "utf-8")
    tmp.replace(LOGIN_FILE)
    LOGIN_STATE["error"] = None


def _open_ydl(opts: dict):
    """YoutubeDL avec la connexion du navigateur si elle est choisie. Si les cookies ne se lisent pas
    (navigateur fermé à clé, chiffrement…), on continue sans, et l'erreur s'affiche dans les Réglages."""
    browser = _login_browser()
    if browser:
        ydl = yt_dlp.YoutubeDL({**opts, "cookiesfrombrowser": (browser,)})
        try:
            ydl.cookiejar  # lit les cookies tout de suite
            LOGIN_STATE["error"] = None
            return ydl
        except Exception as exc:
            ydl.close()
            LOGIN_STATE["error"] = re.sub(r"^ERROR:\s*", "", str(exc))[:300]
    return yt_dlp.YoutubeDL(opts)


def _run_ytdlp(opts: dict, run, clean: Optional[Path] = None):
    """Lance run(ydl) ; après un refus 403, réessaie une fois. clean : dossier où effacer les .part."""
    try:
        with _open_ydl(opts) as ydl:
            return run(ydl)
    except JobCancelled:
        raise
    except Exception as exc:
        if not _is_403(exc):
            raise
    if clean:  # morceaux du premier essai : leurs adresses ne sont plus valables
        for f in clean.glob("*.part*"):
            f.unlink(missing_ok=True)
    retry = {**opts, "extractor_args": {"youtube": {"player_client": RETRY_403_CLIENTS}}}
    with _open_ydl(retry) as ydl:
        ydl.cache.remove()
        return run(ydl)


def _extract_info(url: str) -> dict:
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "extract_flat": "in_playlist",  # une playlist répond vite au lieu d'analyser chaque vidéo
    }
    return _run_ytdlp(ydl_opts, lambda ydl: ydl.extract_info(url, download=False))


def _format_size(f: dict, duration: Optional[float]) -> Optional[float]:
    size = f.get("filesize") or f.get("filesize_approx")
    if not size and f.get("tbr") and duration:
        size = f["tbr"] * 1000 / 8 * duration
    return size


CODEC_NAMES = {"mp4a": "AAC", "aac": "AAC", "opus": "Opus", "vorbis": "Vorbis", "mp3": "MP3", "flac": "FLAC",
               "alac": "ALAC", "wav": "WAV", "aiff": "AIFF", "pcm": "WAV", "ec-3": "E-AC-3", "ac-3": "AC-3"}


def _is_preview(f: dict) -> bool:
    return "preview" in str(f.get("format_id") or "") or (f.get("preference") or 0) <= -10


def _best_audio(formats: list) -> Optional[dict]:
    """La piste son que AUDIO_FORMAT va prendre : codec, débit, sans perte ou non.
    Les formats de yt-dlp sont rangés du moins bon au meilleur."""
    # Extraits de 30 s (SoundCloud Go+…) : seulement s'il n'y a rien d'autre
    full = [f for f in formats if not _is_preview(f)]
    with_audio = [f for f in (full or formats) if f.get("acodec") not in (None, "none")]
    audio_only = [f for f in with_audio if f.get("vcodec") == "none"]
    lossless = [f for f in audio_only if re.match(LOSSLESS_CODECS, str(f.get("acodec")))]
    best = (lossless or audio_only or with_audio or [None])[-1]
    if not best:
        return None
    acodec = str(best.get("acodec") or best.get("ext") or "")
    key = acodec.split(".")[0].split("_")[0].lower()
    kbps = best.get("abr") or (best.get("tbr") if best.get("vcodec") == "none" else None)
    return {
        "codec": CODEC_NAMES.get(key) or key.upper() or None,
        "kbps": round(kbps) if kbps else None,
        "lossless": bool(lossless),
        "note": best.get("format_note") or None,
    }


def _size_estimates(formats: list, duration: Optional[float]):
    """Taille approximative par résolution (vidéo + meilleure piste audio)."""
    best_audio = max(
        (s for f in formats
         if f.get("vcodec") == "none" and f.get("acodec") not in (None, "none")
         and (s := _format_size(f, duration))),
        default=0,
    )
    by_height: Dict[int, Optional[float]] = {}
    for f in formats:
        h = f.get("height")
        if not h or f.get("vcodec") in (None, "none"):
            continue
        size = _format_size(f, duration)
        total = None
        if size:
            total = size if f.get("acodec") not in (None, "none") else size + best_audio
        if total and (by_height.get(h) is None or total > by_height[h]):
            by_height[h] = total
        else:
            by_height.setdefault(h, None)
    video = [{"height": h, "size": by_height[h]} for h in sorted(by_height, reverse=True)]
    return video, best_audio or None


@app.post("/api/analyze")
async def analyze(payload: AnalyzeRequest):
    url = await _expand_link(await _safe_url(payload.url))
    site = _source_site(url)
    if site and _collection_kind(site, url):  # album ou playlist Qobuz / Deezer / Spotify : un zip
        if not payload.playlist:  # extension, téléphone : un morceau à la fois
            raise HTTPException(status_code=400, detail="Lien d'album ou de playlist : colle-le dans l'appli MediaVior.")
        if not (LOCAL_MODE and _collection_ready(site)):
            raise HTTPException(status_code=400, detail=_source_problem(site, url))
        try:
            return await asyncio.get_running_loop().run_in_executor(None, _collection_analysis, site, url)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=_humanize_error(exc))
    if site:  # Qobuz, Deezer, Spotify : protégés par DRM, yt-dlp n'y arrive pas
        service = _streamrip_service(url)
        if not service:
            raise HTTPException(status_code=400, detail=_source_problem(site, url))
        return await asyncio.get_running_loop().run_in_executor(None, _source_analysis, service, url)
    try:
        info = await asyncio.get_running_loop().run_in_executor(None, _extract_info, url)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=_humanize_error(exc))

    if info.get("_type") == "playlist" and payload.playlist:  # l'appli : tout dans un zip
        try:
            return _ytdlp_collection(info, url)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=_humanize_error(exc))
    if info.get("_type") == "playlist":
        raise HTTPException(
            status_code=400,
            detail="C'est une playlist : colle plutôt les liens des médias un par un (plusieurs à la fois, c'est possible).",
        )

    duration = info.get("duration")
    video_formats, audio_size = _size_estimates(info.get("formats") or [], duration)
    return {
        "url": url,
        "title": info.get("title") or "Média sans titre",
        "thumbnail": info.get("thumbnail"),
        "duration": duration,
        "source": info.get("extractor_key") or info.get("extractor"),
        "video_formats": video_formats,
        "audio_size": audio_size,
        "audio_best": _best_audio(info.get("formats") or []),
        "login": bool(_login_browser()),
        "search": _music_query(info),
    }


# ---------------------------------------------------------------------------
# Meilleure source : le même titre sur un site qui compresse moins (Bandcamp, SoundCloud).
# La personne choisit dans la liste : un résultat peut être un remix ou un autre morceau.
# ---------------------------------------------------------------------------

NOISE_WORDS = re.compile(
    r"[\(\[][^)\]]*(official|officiel|video|vidéo|clip|audio|lyrics?|paroles|visuali[sz]er|hd|4k|hq|"
    r"remaster(ed)?|live|en direct)[^)\]]*[\)\]]", re.IGNORECASE)


def _music_query(info: dict) -> str:
    """« Artiste Titre » pour chercher ailleurs, sans « (Official Video) » et compagnie."""
    track, artist = info.get("track"), info.get("artist") or info.get("creator")
    if track and artist:
        return f"{artist.split(',')[0]} {track}"[:150]
    title = NOISE_WORDS.sub(" ", info.get("title") or "")
    title = re.sub(r"\s+", " ", re.sub(r"[|•]+", " ", title)).strip(" -")
    return title[:150]


class BetterSourceRequest(BaseModel):
    query: str = Field(..., min_length=2, max_length=200)
    url: Optional[str] = None  # lien actuel, à ne pas reproposer
    duration: Optional[float] = None  # durée du média actuel : écarte les morceaux trop différents


BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")
BANDCAMP_TRACK = re.compile(r"https://[a-z0-9-]+\.bandcamp\.com/track/[A-Za-z0-9_-]+")


def _bandcamp_search(query: str, count: int = 4) -> list:
    """Page de recherche de Bandcamp (titres seulement), puis son API de recherche en secours."""
    from urllib.parse import quote_plus
    from urllib.request import Request as UrlRequest
    urls: List[str] = []
    try:
        req = UrlRequest(f"https://bandcamp.com/search?q={quote_plus(query)}&item_type=t",
                         headers={"User-Agent": BROWSER_UA, "Accept-Language": "en"})
        with urlopen(req, timeout=12) as r:
            page = r.read().decode("utf-8", "replace")
        urls = BANDCAMP_TRACK.findall(page)
    except Exception:
        pass
    if not urls:
        body = json.dumps({"search_text": query, "search_filter": "t", "fan_id": None, "full_page": False}).encode()
        req = UrlRequest("https://bandcamp.com/api/bcsearch_public_api/1/autocomplete_elastic", data=body,
                         headers={"Content-Type": "application/json", "User-Agent": BROWSER_UA,
                                  "Origin": "https://bandcamp.com", "Referer": "https://bandcamp.com/"})
        with urlopen(req, timeout=12) as r:
            data = json.loads(r.read().decode("utf-8"))
        for e in ((data.get("auto") or {}).get("results") or []):
            link = e.get("item_url_path") or e.get("item_url_root")
            if e.get("type") == "t" and isinstance(link, str) and link.startswith("https://"):
                urls.append(link)
    return list(dict.fromkeys(urls))[:count]


def _soundcloud_search(query: str, count: int = 6) -> list:
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"scsearch{count}:{query}", download=False) or {}
    return [e["url"] for e in info.get("entries") or [] if e and isinstance(e.get("url"), str)][:count]


def _source_details(url: str) -> Optional[dict]:
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}
    try:
        with _open_ydl(opts) as ydl:
            info = ydl.extract_info(url, download=False) or {}
    except Exception:
        return None
    formats = info.get("formats") or []
    if formats and all(_is_preview(f) for f in formats):
        return None  # extrait de 30 s seulement (titre réservé aux abonnés)
    best = _best_audio(formats)
    if not best:
        return None
    return {
        "url": info.get("webpage_url") or url,
        "site": info.get("extractor_key") or "",
        "title": info.get("track") or info.get("title") or url,
        "artist": info.get("artist") or info.get("uploader") or "",
        "duration": info.get("duration"),
        "thumbnail": info.get("thumbnail"),
        "quality": best,
    }


def _close_duration(d: Optional[float], ref: Optional[float]) -> bool:
    return not d or not ref or abs(d - ref) <= max(20, ref * 0.15)


def _deezer_sources(query: str, duration: Optional[float]) -> list:
    """Version PC avec un compte Deezer réglé : le morceau sur Deezer, téléchargé en FLAC par streamrip.
    Avec une durée connue, seulement à 5 s près (même enregistrement)."""
    results = []
    for r in _deezer_search("", query, limit=6):
        if not r.get("link") or (duration and r.get("duration") and abs(r["duration"] - duration) > 5):
            continue
        results.append({"url": r["link"], "site": "Deezer", "title": r["title"], "artist": r["artist"],
                        "duration": r["duration"], "thumbnail": r.get("cover"),
                        "quality": {"codec": "FLAC", "kbps": None, "lossless": True, "note": None}})
    return results[:3]


def _better_sources(query: str, current: Optional[str], duration: Optional[float] = None) -> dict:
    from concurrent.futures import ThreadPoolExecutor
    searches = {"Bandcamp": _bandcamp_search, "SoundCloud": _soundcloud_search}
    deezer = bool((_streamrip_state() or {}).get("deezer"))
    urls, failed = [], []
    with ThreadPoolExecutor(max_workers=6) as pool:
        deezer_found = pool.submit(_deezer_sources, query, duration) if deezer else None
        found = {name: pool.submit(fn, query) for name, fn in searches.items()}
        for name, fut in found.items():
            try:
                urls += fut.result(timeout=25)
            except Exception:
                failed.append(name)
        urls = [u for u in dict.fromkeys(urls) if u != current]
        details = [d for d in pool.map(_source_details, urls) if d]
        if deezer_found:
            try:
                details += [d for d in deezer_found.result(timeout=25) if d["url"] != current]
            except Exception:
                failed.append("Deezer")
    # Autre version (mix d'une heure, extrait…) : durée trop éloignée du média actuel
    kept = [d for d in details if _close_duration(d["duration"], duration)]
    hidden = len(details) - len(kept)
    details = kept
    # Sans perte d'abord, puis le débit le plus haut
    details.sort(key=lambda d: (not d["quality"]["lossless"], -(d["quality"]["kbps"] or 0)))
    sites = ", ".join((["Deezer"] if deezer else []) + list(searches))
    return {"query": query, "results": details, "failed": failed, "hidden": hidden, "sites": sites}


@app.post("/api/meilleure-source")
async def better_source(payload: BetterSourceRequest):
    return await asyncio.get_running_loop().run_in_executor(
        None, _better_sources, payload.query.strip(), payload.url, payload.duration)


# ---------------------------------------------------------------------------
# Autre version de sons déjà au coffre (un ou plusieurs, ou tout un dossier) :
# - « better » : le même morceau en meilleure qualité, cherché comme « Chercher une meilleure source »
#   (Bandcamp, SoundCloud, Deezer avec un compte réglé). La personne choisit, puis c'est téléchargé.
# - « same » : plus léger à qualité égale. WAV / AIFF → FLAC, vérifié identique au bit près.
#   Un son déjà compressé (MP3, FLAC…) n'a rien à gagner sans perte.
# - « small » : plus léger, différence inaudible (MP3 320, AAC 256 ou Opus 160). Un son déjà compressé
#   n'est repassé que s'il est bien plus lourd que la cible : sinon on perd un peu pour presque rien.
# « Remplacer l'original » : la nouvelle version prend la place de l'ancienne (même dossier, même nom,
# autre extension), et l'ancienne est effacée seulement une fois la nouvelle prête.
# La page ne donne jamais de chemin : seulement des clés, gardées ici après l'analyse.
# ---------------------------------------------------------------------------

LOSSLESS_PREFIXES = ("flac", "alac", "wavpack", "ape", "tta", "pcm_")
SMALL_TARGETS = {
    "mp3": {"ext": ".mp3", "kbps": 320, "label": "MP3 320 kb/s",
            "args": ["-c:a", "libmp3lame", "-b:a", "320k"]},
    "aac": {"ext": ".m4a", "kbps": 256, "label": "AAC 256 kb/s",
            "args": ["-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart"]},
    "opus": {"ext": ".opus", "kbps": 160, "label": "Opus 160 kb/s",
             "args": ["-c:a", "libopus", "-b:a", "160k"]},
}
CODEC_NAMES = {"mp3": "MP3", "aac": "AAC", "opus": "Opus", "vorbis": "Vorbis", "flac": "FLAC",
               "alac": "ALAC", "wavpack": "WavPack", "ape": "APE", "tta": "TTA"}
VERSION_KEYS: Dict[str, dict] = {}  # clé → {"path", "item", "root"} des sons analysés
MAX_VERSION_FILES = 2000  # par analyse : au-delà, on s'arrête


class VersionAnalyse(BaseModel):
    ids: List[str] = Field(default_factory=list, max_length=MAX_VERSION_FILES)
    folder: Optional[str] = Field(None, max_length=2000)  # version PC : tous les sons d'un dossier


class VersionSearch(BaseModel):
    key: str = Field(..., pattern=r"^[0-9a-f]{32}$")


class VersionPick(BaseModel):
    key: str = Field(..., pattern=r"^[0-9a-f]{32}$")
    url: str = Field(..., max_length=2000)
    title: Optional[str] = Field(None, max_length=300)
    thumbnail: Optional[str] = Field(None, max_length=2000)
    lossless: bool = False


class VersionDownload(BaseModel):
    picks: List[VersionPick] = Field(min_length=1, max_length=MAX_VERSION_FILES)
    replace: bool = False


class VersionLighten(BaseModel):
    keys: List[str] = Field(min_length=1, max_length=MAX_VERSION_FILES)
    mode: Literal["same", "small"]
    target: Literal["mp3", "aac", "opus"] = "mp3"
    replace: bool = False


def _audio_quality(path: Path) -> Optional[dict]:
    """Codec, débit, fréquence, bits et durée de la piste son (ffprobe)."""
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-select_streams", "a:0", "-show_entries",
         "stream=codec_name,bit_rate,sample_rate,channels,bits_per_raw_sample,bits_per_sample"
         ":format=duration,bit_rate", "-of", "json", str(path)],
        capture_output=True, text=True, timeout=60,
    )
    data = json.loads(out.stdout or "{}")
    streams = data.get("streams") or []
    if not streams:
        return None
    s, fmt = streams[0], data.get("format") or {}
    codec = s.get("codec_name") or ""
    duration = float(fmt.get("duration") or 0) or None
    kbps = int(s.get("bit_rate") or 0) // 1000 or int(fmt.get("bit_rate") or 0) // 1000 or None
    if not kbps and duration:
        kbps = int(path.stat().st_size * 8 / duration / 1000)
    lossless = codec.startswith(LOSSLESS_PREFIXES)
    if codec.startswith("pcm_"):
        name = "AIFF" if path.suffix.lower() in (".aiff", ".aif") else "WAV"
    else:
        name = CODEC_NAMES.get(codec, codec.upper())
    return {"codec": codec, "name": name, "lossless": lossless, "float": codec.startswith("pcm_f"),
            "kbps": kbps, "rate": int(s.get("sample_rate") or 0) or None,
            "bits": int(s.get("bits_per_raw_sample") or s.get("bits_per_sample") or 0) or None,
            "duration": duration}


def _version_plans(q: dict, size: int) -> dict:
    """Ce que chaque choix ferait de ce son : à faire ou pas, et pourquoi."""
    plans, params = {}, {"codec": q["name"], "kbps": q["kbps"]}
    if q["lossless"]:
        plans["better"] = {"ok": False, "reason": "Déjà sans perte : c'est la meilleure qualité possible."}
    else:
        plans["better"] = {"ok": True}
    if q["codec"].startswith("pcm_") and not q["float"]:
        plans["same"] = {"ok": True, "to": "FLAC", "estimate": int(size * 0.6)}
    elif q["float"]:
        plans["same"] = {"ok": False, "reason": "Son en virgule flottante : le FLAC ne le garde pas au bit près."}
    elif q["lossless"]:
        plans["same"] = {"ok": False, "reason": "Déjà compressé sans perte ({codec}) : presque rien à gagner.",
                         "params": params}
    else:
        plans["same"] = {"ok": False, "reason": "Déjà compressé ({codec}) : impossible d'alléger sans perdre un peu.",
                         "params": params}
    small = {}
    for key, target in SMALL_TARGETS.items():
        estimate = int(target["kbps"] * 1000 / 8 * (q["duration"] or 0))
        if not q["duration"]:
            small[key] = {"ok": False, "reason": "Durée illisible : fichier abîmé ?"}
        elif not q["lossless"] and (q["kbps"] or 0) <= target["kbps"] * 1.25:
            small[key] = {"ok": False, "reason": "Déjà léger ({codec} {kbps} kb/s) : le repasser ferait perdre "
                                                 "un peu de qualité pour presque rien.", "params": params}
        elif estimate >= size * 0.9:
            small[key] = {"ok": False, "reason": "Déjà léger : presque rien à gagner."}
        else:
            small[key] = {"ok": True, "to": target["label"], "estimate": estimate}
    plans["small"] = small
    return plans


def _version_entry(path: Path, item: Optional[str], root: Optional[Path], title: str) -> Optional[dict]:
    try:
        q = _audio_quality(path)
        size = path.stat().st_size
    except Exception:
        return None
    if not q:
        return None
    key = uuid.uuid4().hex
    if len(VERSION_KEYS) > 20000:
        VERSION_KEYS.clear()  # analyses anciennes : il suffira de relancer l'analyse
    VERSION_KEYS[key] = {"path": str(path), "item": item, "root": str(root) if root else None}
    return {"key": key, "title": title, "filename": path.name, "size": size, "item": item,
            "quality": q, "plans": _version_plans(q, size)}


def _fiches_by_path() -> Dict[str, str]:
    """Fichier → fiche du coffre qui le montre (pour mettre la fiche à jour si on le remplace)."""
    found = {}
    for d in ITEMS_DIR.iterdir():
        if d.is_dir() and ITEM_ID.match(d.name):
            meta = _read_meta(d)
            if meta.get("status") not in (None, "done"):
                continue
            media = _media_file(d, meta)
            if media:
                try:
                    found.setdefault(os.path.normcase(str(media.resolve())), d.name)
                except OSError:
                    pass
    return found


def _version_folder(raw: str) -> Path:
    _local_only()
    path = Path(raw.strip()).expanduser()
    if not path.is_absolute():
        raise HTTPException(status_code=400, detail="Donne le chemin complet du dossier.")
    try:
        root = path.resolve()
    except OSError:
        raise HTTPException(status_code=400, detail="Ce dossier est introuvable.")
    if not root.is_dir():
        raise HTTPException(status_code=400, detail="Ce dossier est introuvable.")
    items_dir = ITEMS_DIR.resolve()
    if root == items_dir or items_dir in root.parents:
        raise HTTPException(status_code=400, detail="Choisis un autre dossier.")
    return root


def _version_analyse(ids: list, folder: Optional[Path]) -> dict:
    tracks, skipped = [], 0
    for item_id in dict.fromkeys(ids):
        if not ITEM_ID.match(item_id) or not (ITEMS_DIR / item_id).is_dir():
            continue
        item = _item_view(ITEMS_DIR / item_id)
        if not item or item["mode"] != "audio":
            skipped += 1  # vidéo, zip : pas concernés
            continue
        entry = _version_entry(_media_file(ITEMS_DIR / item_id), item_id, None, item["title"])
        if entry:
            tracks.append({**entry, "duration": item.get("duration") or entry["quality"]["duration"]})
        else:
            skipped += 1
    if folder:
        fiches = _fiches_by_path()
        count = 0
        for media in _audio_files(folder):
            count += 1
            if count > MAX_VERSION_FILES:
                break
            try:
                item = fiches.get(os.path.normcase(str(media.resolve())))
            except OSError:
                item = None
            try:
                tags = _read_tags(media)
            except Exception:
                tags = {}
            entry = _version_entry(media, item, folder, _tag_title(tags, media.stem))
            if entry:
                rel = media.relative_to(folder)
                tracks.append({**entry, "duration": entry["quality"]["duration"],
                               "path": str(rel) if len(rel.parts) > 1 else None})
            else:
                skipped += 1
    return {"tracks": tracks, "skipped": skipped, "folder": str(folder) if folder else None,
            "deezer": bool((_streamrip_state() or {}).get("deezer"))}


@app.post("/api/version/analyse")
async def version_analyse(payload: VersionAnalyse):
    folder = _version_folder(payload.folder) if payload.folder else None
    if not payload.ids and not folder:
        raise HTTPException(status_code=400, detail="Choisis des sons ou un dossier.")
    return await asyncio.get_running_loop().run_in_executor(None, _version_analyse, payload.ids, folder)


def _version_get(key: str) -> dict:
    entry = VERSION_KEYS.get(key)
    if not entry or not Path(entry["path"]).is_file():
        raise HTTPException(status_code=404, detail="Son introuvable : relance l'analyse.")
    return entry


def _version_query(path: Path) -> str:
    try:
        tags = _read_tags(path)
    except Exception:
        tags = {}
    if tags.get("artist") and tags.get("title"):
        return _music_query({"artist": tags["artist"], "track": tags["title"]})
    return _music_query({"title": path.stem})


def _version_search(entry: dict) -> dict:
    path = Path(entry["path"])
    q = _audio_quality(path) or {}
    query = _version_query(path)
    if len(query) < 2:
        return {"query": query, "results": [], "failed": [], "hidden": 0, "sites": ""}
    res = _better_sources(query, None, q.get("duration"))
    current = q.get("kbps") or 0
    # Seulement ce qui est vraiment mieux que le fichier actuel : sans perte, ou nettement plus de débit
    res["results"] = [r for r in res["results"]
                      if r["quality"]["lossless"] or (r["quality"]["kbps"] or 0) >= current * 1.2]
    return res


@app.post("/api/version/chercher")
async def version_search(payload: VersionSearch):
    entry = _version_get(payload.key)
    return await asyncio.get_running_loop().run_in_executor(None, _version_search, entry)


@app.post("/api/version/telecharger")
async def version_download(payload: VersionDownload):
    """Télécharge les meilleures versions choisies (une par son), dans la file habituelle."""
    jobs = []
    for pick in payload.picks:
        entry = _version_get(pick.key)
        url = await _expand_link(await _safe_url(pick.url))
        original = Path(entry["path"])
        # Sans perte : même format que l'original s'il était déjà sans perte (jamais le cas ici), sinon FLAC.
        # Compressé : tel que le site le donne, sans réencodage.
        container = "flac" if pick.lossless else "original"
        data = {"url": url, "mode": "audio", "quality": None, "container": container, "audio_quality": None,
                "title": pick.title, "thumbnail": pick.thumbnail}
        job = _new_job("download", pick.title or url, pick.thumbnail, data)
        job["_after"] = {"kind": "better", "replace": payload.replace, **entry, "name": original.stem}
        job_dir = ITEMS_DIR / job["id"]
        job_dir.mkdir(parents=True)
        _write_meta(job_dir, {"status": "queued", "kind": "download", "url": url, "title": pick.title,
                              "thumbnail": pick.thumbnail, "created": job["created"]})
        await QUEUE.put(job["id"])
        jobs.append(job["id"])
    return {"jobs": jobs}


def _swap_in(entry: dict, new_file: Path) -> Path:
    """Met new_file à la place de l'original (même dossier, même nom, extension de new_file), efface
    l'original et met sa fiche du coffre à jour. Renvoie le nouveau chemin."""
    original = Path(entry["path"])
    final = original.with_suffix(new_file.suffix.lower())
    if final != original and final.exists():
        final = _free_name(final.name, original.parent)
    if new_file.parent != original.parent:  # autre dossier, peut-être un autre disque : à côté d'abord
        near = original.parent / f".{uuid.uuid4().hex[:8]}.mediavior{new_file.suffix.lower()}"
        shutil.move(str(new_file), str(near))
        new_file = near
    os.replace(new_file, final)
    if final != original:
        original.unlink(missing_ok=True)
    if entry.get("item"):
        d = ITEMS_DIR / entry["item"]
        meta = _read_meta(d)
        if meta:
            meta["file"] = final.name
            _write_meta(d, meta)
    return final


def _version_after(job: dict, media: Optional[Path]) -> None:
    """Après le téléchargement d'une meilleure version : remplace l'original si c'était demandé."""
    after = job.get("_after") or {}
    if after.get("kind") != "better" or not after.get("replace") or not media or not media.is_file():
        return
    if not Path(after["path"]).is_file():
        return  # original déjà enlevé entre-temps : la nouvelle version reste dans le coffre
    final = _swap_in(after, media)
    job["filename"] = final.name
    # La fiche de l'original montre maintenant la nouvelle version (son d'un dossier hors du coffre :
    # il y retourne, sans fiche). Celle du téléchargement ne sert plus.
    shutil.rmtree(ITEMS_DIR / job["id"], ignore_errors=True)
    job["note"] = "L'ancienne version a été remplacée."


def _copy_tags(src: Path, out: Path) -> None:
    """Infos et pochette de l'original, recopiées dans la nouvelle version (mutagen)."""
    try:
        tags = _read_tags(src)
        values = {k: tags[k] for k in TAG_FIELDS if tags.get(k)}
        cover = _read_cover(src)
        if values or cover:
            _write_tags(out, values, cover)
    except Exception:
        pass  # infos absentes ou format sans infos : le son reste bon


def _audio_md5(path: Path) -> str:
    out = subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0",
                          "-c:a", "pcm_s32le", "-f", "md5", "-"], capture_output=True, text=True, timeout=3600)
    return out.stdout.strip()


def _lighten_one(job: dict, entry: dict, mode: str, target: str, replace: bool,
                 index: int, count: int) -> int:
    """Allège un son. Renvoie le nombre d'octets gagnés (0 si rien à gagner)."""
    src = Path(entry["path"])
    q = _audio_quality(src)
    if not q:
        raise RuntimeError("son illisible")
    size = src.stat().st_size
    plan = _version_plans(q, size)
    plan = plan["same"] if mode == "same" else plan["small"][target]
    if not plan["ok"]:
        return 0
    ext = ".flac" if mode == "same" else SMALL_TARGETS[target]["ext"]
    tmp = src.parent / f".{uuid.uuid4().hex[:8]}.mediavior{ext}"
    cmd = [FFMPEG, "-v", "error", "-nostdin", "-y", "-progress", "pipe:1", "-nostats", "-i", str(src),
           "-map", "0:a:0", "-map_metadata", "0"]
    if mode == "same":
        cmd += ["-c:a", "flac", "-compression_level", "8"]
    else:
        cmd += SMALL_TARGETS[target]["args"]
        if target != "opus" and (q["rate"] or 0) > 48000:
            cmd += ["-ar", "48000" if q["rate"] % 48000 == 0 else "44100"]
    log_path = ITEMS_DIR / f".{job['id']}.ffmpeg.log"
    try:
        _run_ffmpeg_part(job, cmd + [str(tmp)], q["duration"], log_path, index, count)
        if mode == "same" and _audio_md5(tmp) != _audio_md5(src):
            raise RuntimeError("le FLAC n'est pas identique à l'original, rien n'a été changé")
        if tmp.stat().st_size >= size * 0.95:
            tmp.unlink(missing_ok=True)
            return 0
        _copy_tags(src, tmp)
        gained = size - tmp.stat().st_size
        if replace:
            _swap_in(entry, tmp)
        else:
            _place_copy(entry, tmp, src)
        return gained
    finally:
        tmp.unlink(missing_ok=True)


def _place_copy(entry: dict, tmp: Path, src: Path) -> None:
    """Garde l'original : la version allégée est ajoutée à côté.
    Son du coffre : nouvelle fiche, même dossier. Son lu dans un dossier ajouté : à côté, dans ce dossier.
    Dossier choisi : dans « Nom du dossier (plus léger) », mêmes sous-dossiers."""
    name = src.stem + tmp.suffix
    if entry.get("root"):
        root = Path(entry["root"])
        dest_dir = root.parent / f"{root.name} (plus léger)" / src.parent.relative_to(root)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / name  # dossier créé par MediaVior : une version d'avant est remplacée
        dest.unlink(missing_ok=True)
        shutil.move(str(tmp), str(dest))
        return
    target = _free_name(name, src.parent)
    os.replace(tmp, target)
    d = ITEMS_DIR / entry["item"] if entry.get("item") else None
    meta = _read_meta(d) if d else {}
    if meta.get("linked"):
        _add_linked_file(meta["linked"], target)
        return
    item_id = uuid.uuid4().hex
    nd = ITEMS_DIR / item_id
    nd.mkdir(parents=True)
    new_meta = {"status": "done", "kind": "version", "version_of": entry.get("item"),
                "title": meta.get("title") or src.stem, "duration": meta.get("duration"),
                "source": meta.get("source"), "url": meta.get("url"), "created": time.time(),
                "file": target.name}
    if target.parent != DOWNLOAD_DIR:
        new_meta["dir"] = str(target.parent)
    thumb = meta.get("thumbnail")
    if thumb and thumb.startswith("/api/library/"):
        thumb = f"/api/library/{item_id}/cover?v={int(time.time())}"
    new_meta["thumbnail"] = thumb
    _write_meta(nd, new_meta)


def _run_ffmpeg_part(job: dict, cmd: list, total: Optional[float], log_path: Path, index: int, count: int) -> None:
    """ffmpeg pour un fichier d'un lot : la barre avance sur l'ensemble du lot."""
    with open(log_path, "w", encoding="utf-8", errors="replace") as log:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log, text=True)
        PROCS[job["id"]] = proc
        if job["_cancel"]:
            proc.kill()
        for line in proc.stdout:
            key, _, value = line.strip().partition("=")
            if total and key in ("out_time_us", "out_time_ms") and value.isdigit():
                part = min(1.0, int(value) / 1e6 / total)
                job["progress"] = round(min(99.0, (index + part) / count * 100), 1)
        returncode = proc.wait()
        PROCS.pop(job["id"], None)
    if job["_cancel"]:
        raise JobCancelled()
    if returncode != 0:
        detail = log_path.read_text("utf-8", errors="replace").strip().splitlines()
        log_path.unlink(missing_ok=True)
        raise RuntimeError(detail[-1] if detail else f"code {returncode}")
    log_path.unlink(missing_ok=True)


def _version_sync(job: dict) -> None:
    p = job["_payload"]
    entries = p["entries"]
    job.update(status="processing", encoding=True)
    done, gained, failed, nothing = 0, 0, [], 0
    for i, entry in enumerate(entries):
        if job["_cancel"]:
            raise JobCancelled()
        name = Path(entry["path"]).name
        if not Path(entry["path"]).is_file():
            failed.append(f"{name} : introuvable")
            continue
        try:
            won = _lighten_one(job, entry, p["mode"], p["target"], p["replace"], i, len(entries))
        except JobCancelled:
            raise
        except Exception as exc:
            if job["_cancel"]:
                raise JobCancelled()
            failed.append(f"{name} : {exc}")
            continue
        if won:
            done += 1
            gained += won
        else:
            nothing += 1
        job["progress"] = round((i + 1) / len(entries) * 100, 1)
    notes = []
    if done:
        notes.append(f"{done} son{'s' if done > 1 else ''} allégé{'s' if done > 1 else ''}, "
                     f"{_human_size(gained)} gagnés.")
    if nothing:
        notes.append(f"{nothing} déjà au plus léger.")
    if failed:
        notes.append(f"Raté : {'; '.join(failed[:5])}{' …' if len(failed) > 5 else ''}")
    job["note"] = notes or None
    if not done and failed:
        raise RuntimeError("Rien n'a pu être allégé. " + "; ".join(failed[:3]))


def _human_size(n: float) -> str:
    for unit in ("o", "Ko", "Mo", "Go"):
        if n < 1024 or unit == "Go":
            return f"{n:.0f} {unit}" if unit in ("o", "Ko") else f"{n:.1f} {unit}".replace(".", ",")
        n /= 1024
    return f"{n:.1f} Go"


@app.post("/api/version/alleger")
async def version_lighten(payload: VersionLighten):
    entries = []
    for key in dict.fromkeys(payload.keys):
        entry = VERSION_KEYS.get(key)
        if entry and Path(entry["path"]).is_file():
            entries.append(dict(entry))
    if not entries:
        raise HTTPException(status_code=404, detail="Son introuvable : relance l'analyse.")
    n = len(entries)
    label = "Même qualité, plus léger" if payload.mode == "same" else f"Plus léger · {SMALL_TARGETS[payload.target]['label']}"
    title = f"{label} · {n} son{'s' if n > 1 else ''}"
    job = _new_job("version", title, None, {"entries": entries, "mode": payload.mode,
                                             "target": payload.target, "replace": payload.replace})
    await QUEUE.put(job["id"])
    return {"job_id": job["id"]}


# ---------------------------------------------------------------------------
# File d'attente
# ---------------------------------------------------------------------------

def _public(job: dict) -> dict:
    view = {k: v for k, v in job.items() if not k.startswith("_")}
    if job["status"] == "queued":
        queued = [j for j in JOBS.values() if j["status"] == "queued"]
        view["position"] = queued.index(job) + 1
    return view


def _new_job(kind: str, title: str, thumbnail: Optional[str], payload: dict) -> dict:
    job_id = uuid.uuid4().hex
    job = {
        "id": job_id,
        "kind": kind,
        "status": "queued",
        "progress": 0,
        "title": title,
        "thumbnail": thumbnail,
        "error": None,
        "note": None,  # remarque affichée à la fin (ex. : MP3 à la place du FLAC)
        "speed": None,
        "eta": None,
        "filename": None,
        "created": time.time(),
        "finished": None,
        "_cancel": False,
        "_payload": payload,
    }
    JOBS[job_id] = job
    return job


async def _worker() -> None:
    """Traite les jobs un par un, dans l'ordre d'arrivée."""
    loop = asyncio.get_running_loop()
    while True:
        job_id = await QUEUE.get()
        job = JOBS.get(job_id)
        if not job or job["status"] != "queued":  # annulé pendant l'attente
            continue
        runner = {"download": _download_sync, "edit": _edit_sync, "sons": _sons_sync,
                  "links": _links_sync, "version": _version_sync}[job["kind"]]
        try:
            await loop.run_in_executor(None, runner, job)
            if job["_cancel"]:
                raise JobCancelled()
            media = None
            if (ITEMS_DIR / job_id).is_dir():  # « plus léger » range lui-même ses fichiers
                media = await loop.run_in_executor(None, _publish, ITEMS_DIR / job_id)
            if media:
                job["filename"] = media.name
            if job.get("_after"):  # meilleure version : remplace l'original si demandé
                try:
                    await loop.run_in_executor(None, _version_after, job, media)
                except OSError as exc:
                    job["note"] = f"Nouvelle version gardée, mais l'ancienne n'a pas pu être remplacée : {exc}"
            job.update(status="done", progress=100, speed=None, eta=None)
        except Exception as exc:
            if job["_cancel"] or isinstance(exc, JobCancelled):
                job["status"] = "cancelled"
            else:
                job.update(status="error", error=_humanize_error(exc))
            shutil.rmtree(ITEMS_DIR / job_id, ignore_errors=True)
        finally:
            job["finished"] = time.time()
            PROCS.pop(job_id, None)


@app.get("/api/jobs")
async def list_jobs():
    # Les jobs terminés depuis un moment sont dans la bibliothèque : inutile de les garder ici
    now = time.time()
    for job_id in [i for i, j in JOBS.items() if j["status"] == "done" and now - j["finished"] > 300]:
        JOBS.pop(job_id, None)
    return [_public(j) for j in JOBS.values()]


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job introuvable")
    return _public(job)


@app.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job introuvable")
    if job["status"] == "queued":
        job.update(status="cancelled", finished=time.time())
        shutil.rmtree(ITEMS_DIR / job_id, ignore_errors=True)
    elif job["status"] in ACTIVE_STATUSES:
        job["_cancel"] = True
        proc = PROCS.get(job_id)
        if proc:
            proc.kill()
    return _public(job)


@app.delete("/api/jobs/{job_id}")
async def dismiss_job(job_id: str):
    job = JOBS.get(job_id)
    if job and job["status"] in ACTIVE_STATUSES:
        raise HTTPException(status_code=409, detail="Annule le job avant de le retirer.")
    JOBS.pop(job_id, None)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Téléchargement
# ---------------------------------------------------------------------------

# Mentions qui encombrent les titres YouTube : « (Official Video) », « [Clip officiel] », « (Lyrics) »…
# « (Live) », « (Remix) » ou « (Remastered 2011) » font partie du titre et sont gardés.
_TITLE_NOISE = re.compile(
    r"\s*[(\[][^)\]]*\b(?:official|officiel(?:le)?|clip|video|vidéo|audio|lyrics?|paroles|visuali[sz]er"
    r"|hd|hq|4k|mv)\b[^)\]]*[)\]]",
    re.IGNORECASE,
)
_TITLE_TAIL = re.compile(r"\s*[|｜]\s*.*\b(?:official|officiel|clip|video|vidéo|audio|lyrics?|paroles)\b.*$", re.IGNORECASE)
_TITLE_SPLIT = re.compile(r"^(.+?)\s+[-–—]\s+(.+)$")
_CHANNEL_NOISE = re.compile(r"(?:\s*-\s*topic|vevo|\s+official|\s+officiel)$", re.IGNORECASE)


def _clean_title(title: str) -> str:
    cleaned = _TITLE_TAIL.sub("", _TITLE_NOISE.sub("", title)).strip(" -–—|")
    return cleaned or title


def _clean_channel(name: str) -> str:
    return _CHANNEL_NOISE.sub("", name.strip()).strip() or name


def _year(info: dict) -> Optional[str]:
    for key in ("release_year", "release_date", "upload_date"):
        value = str(info.get(key) or "")
        if re.match(r"^\d{4}", value):
            return value[:4]
    return None


def _file_tags(info: dict, music: bool) -> dict:
    """Propriétés écrites dans le fichier (titre, artiste, album, année, genre…).

    yt-dlp remplit déjà ces champs, mais pour une vidéo YouTube ordinaire l'artiste est la chaîne,
    le titre traîne « (Official Video) », la date est illisible (AAAAMMJJ) et le genre est la liste
    des mots-clés. On corrige ici ; ce qui est renvoyé remplace les valeurs de yt-dlp.
    """
    title = info.get("title") or ""
    channel = _clean_channel(info.get("artist") or info.get("creator") or info.get("channel")
                             or info.get("uploader") or "")
    artists = [a for a in (info.get("artists") or []) if a] or ([info["artist"]] if info.get("artist") else [])
    genres = [g for g in (info.get("genres") or []) if g] or ([info["genre"]] if info.get("genre") else [])
    tags = {}

    if music:
        track = info.get("track")
        artist = ", ".join(artists)
        if not track:
            track = _clean_title(title)
            split = _TITLE_SPLIT.match(track)
            if split and not artist:
                artist, track = split.group(1).strip(), split.group(2).strip()
        artist = artist or channel
        tags.update(title=track, artist=artist, album_artist=artists[0] if artists else artist)
        if info.get("album"):
            tags["album"] = info["album"]
        tags["date"] = _year(info) or ""
        tags["genre"] = ", ".join(genres)  # vide plutôt que les mots-clés YouTube
        if info.get("composers") or info.get("composer"):
            tags["composer"] = ", ".join(info.get("composers") or [info["composer"]])
    else:
        upload = str(info.get("upload_date") or "")
        tags.update(title=title, artist=channel)
        tags["date"] = (f"{upload[:4]}-{upload[4:6]}-{upload[6:8]}" if re.fullmatch(r"\d{8}", upload)
                        else _year(info) or "")
        tags["genre"] = ", ".join(genres or (info.get("categories") or [])[:1])
    if info.get("track_number"):
        tags["track"] = str(info["track_number"])
    tags["comment"] = info.get("webpage_url") or ""
    tags["encoded_by"] = APP_NAME
    return tags


class _FileTags(PostProcessor):
    """Prépare les propriétés du fichier ; FFmpegMetadata les écrit ensuite (champs meta_*)."""

    def __init__(self, downloader=None, music: bool = False):
        super().__init__(downloader)
        self._music = music

    def run(self, info):
        try:
            # Un clip musical téléchargé en vidéo est tagué comme un morceau
            music = self._music or bool(info.get("track")) or "Music" in (info.get("categories") or [])
            for key, value in _file_tags(info, music).items():
                info[f"meta_{key}"] = value
        except Exception as exc:  # des propriétés incomplètes ne valent pas un échec
            self.report_warning(f"propriétés du fichier incomplètes : {exc}")
        return [], info


def _tag_options(ydl_opts: dict, postprocessors: list, final_ext: Optional[str]) -> None:
    """Ajoute l'écriture des propriétés du fichier aux options yt-dlp."""
    postprocessors.append({"key": "FFmpegMetadata", "add_metadata": True})
    if final_ext == "mp3":
        # ID3v2.3 : la version que l'explorateur Windows et la plupart des lecteurs lisent sans souci
        ydl_opts["postprocessor_args"] = {"ffmpegmetadata": ["-id3v2_version", "3"]}


def _embed_cover_mp4(media: Path, image: Path) -> None:
    """Pochette d'un MP4/MOV produit par la conversion (la pochette du MKV intermédiaire est perdue)."""
    from mutagen.mp4 import MP4, MP4Cover
    fmt = MP4Cover.FORMAT_PNG if image.suffix.lower() == ".png" else MP4Cover.FORMAT_JPEG
    tagged = MP4(media)
    if tagged.tags is None:
        tagged.add_tags()
    tagged.tags["covr"] = [MP4Cover(image.read_bytes(), imageformat=fmt)]
    tagged.save()


def _wav_to_aiff(folder: Path) -> None:
    """AIFF (logiciels DJ, CDJ) : yt-dlp ne sait pas le produire. On part du WAV qu'il a fait,
    puis ffmpeg écrit l'AIFF avec titre, artiste et pochette (étiquettes ID3), sans perte."""
    wav = next((f for f in folder.iterdir() if f.suffix.lower() == ".wav"), None)
    if not wav:
        return
    cover = next((f for f in folder.iterdir() if f.suffix.lower() in IMAGE_EXTS), None)
    out = wav.with_suffix(".aiff")
    cmd = [FFMPEG, "-v", "error", "-nostdin", "-y", "-i", str(wav)]
    if cover:
        cmd += ["-i", str(cover), "-map", "0:a", "-map", "1:v", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
    cmd += ["-c:a", "pcm_s16be", "-write_id3v2", "1", "-id3v2_version", "3", str(out)]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
    if result.returncode != 0 and cover:  # pochette refusée : l'AIFF sans pochette plutôt qu'un échec
        cmd = [FFMPEG, "-v", "error", "-nostdin", "-y", "-i", str(wav), "-c:a", "pcm_s16be",
               "-write_id3v2", "1", "-id3v2_version", "3", str(out)]
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
    if result.returncode != 0:
        out.unlink(missing_ok=True)
        raise RuntimeError(f"La conversion a échoué : {result.stderr.strip()[-300:]}")
    wav.unlink(missing_ok=True)


class _CoverArt(EmbedThumbnailPP):
    """Pochette intégrée au fichier quand le format le permet, sans jamais faire échouer le téléchargement."""

    def run(self, info):
        if info.get("ext") not in COVER_EXTS or not info.get("thumbnails"):
            return [], info
        try:
            return super().run(info)
        except Exception as exc:
            self.report_warning(f"pochette non intégrée : {exc}")
            return [], info


def _stream_codecs(path: Path) -> tuple:
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries", "stream=codec_type,codec_name,pix_fmt",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=60,
    )
    streams = json.loads(out.stdout or "{}").get("streams") or []
    first = lambda kind: next((s for s in streams if s.get("codec_type") == kind), None)
    return first("video"), first("audio")


def _make_compatible(job: dict, src: Path, container: str, duration: Optional[float]) -> None:
    """Produit un MP4/MOV H.264 + AAC, lisible partout. Copie simple si les codecs conviennent déjà."""
    video, audio = _stream_codecs(src)
    out = src.with_name(f"{src.stem}.{container}")
    if out == src:
        out = src.with_name(f"{src.stem}.tmp.{container}")
    cmd = [FFMPEG, "-v", "error", "-nostdin", "-y", "-progress", "pipe:1", "-nostats", "-i", str(src),
           "-map", "0:v:0", "-map", "0:a:0?", "-map_metadata", "0"]
    if video and video.get("codec_name") == "h264" and video.get("pix_fmt") == "yuv420p":
        cmd += ["-c:v", "copy"]
    else:
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"]
    if audio and audio.get("codec_name") == "aac":
        cmd += ["-c:a", "copy"]
    else:
        cmd += ["-c:a", "aac", "-b:a", "256k"]
    cmd += ["-movflags", "+faststart", str(out)]

    job.update(status="converting", speed=None, eta=None, progress=0, encoding=True)
    _run_ffmpeg(job, cmd, duration, src.parent / ".ffmpeg.log", "La conversion a échoué")
    src.unlink(missing_ok=True)
    if out.name.endswith(f".tmp.{container}"):
        out = out.replace(src.with_name(f"{src.stem}.{container}"))


def _run_ffmpeg(job: dict, cmd: list, total: Optional[float], log_path: Path, failure: str) -> None:
    """Lance ffmpeg en suivant sa progression ; annulable via PROCS."""
    with open(log_path, "w", encoding="utf-8", errors="replace") as log:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log, text=True)
        PROCS[job["id"]] = proc
        if job["_cancel"]:
            proc.kill()
        for line in proc.stdout:
            key, _, value = line.strip().partition("=")
            if total and key in ("out_time_us", "out_time_ms") and value.isdigit():
                job["progress"] = round(min(99.0, int(value) / 1e6 / total * 100), 1)
        returncode = proc.wait()
        PROCS.pop(job["id"], None)

    if job["_cancel"]:
        raise JobCancelled()
    if returncode != 0:
        detail = log_path.read_text("utf-8", errors="replace").strip().splitlines()
        raise RuntimeError(f"{failure} : " + (detail[-1] if detail else f"code {returncode}"))
    log_path.unlink(missing_ok=True)


@app.post("/api/download")
async def start_download(payload: DownloadRequest):
    url = await _expand_link(await _safe_url(payload.url))
    _check_format(payload.mode, payload.container, payload.quality, payload.audio_quality)
    if _source_site(url) and payload.mode == "video":
        raise HTTPException(status_code=400, detail="Ce lien ne donne que du son : choisis « Audio ».")

    data = payload.model_dump()
    data["url"] = url
    job = _new_job("download", payload.title or url, payload.thumbnail, data)
    job_dir = ITEMS_DIR / job["id"]
    job_dir.mkdir(parents=True)
    _write_meta(job_dir, {
        "status": "queued", "kind": "download", "url": url, "title": payload.title,
        "thumbnail": payload.thumbnail, "created": job["created"],
    })
    await QUEUE.put(job["id"])
    return {"job_id": job["id"]}


# ---------------------------------------------------------------------------
# Sources avec abonnement (version PC) : streamrip (Qobuz, Deezer) et Votify (Spotify)
# ---------------------------------------------------------------------------
# Un lien de morceau Qobuz ou Deezer est confié à streamrip (FLAC), un lien de morceau Spotify à
# Votify (OGG Vorbis jusqu'à 320 kb/s, le fichier d'origine de Spotify, avec un compte Premium), si
# l'outil est installé et ses identifiants dans les Réglages. Sinon, ou en cas d'échec, yt-dlp reste
# le moteur. SoundCloud : yt-dlp. Albums et playlists : un zip (_links_sync). Ces options peuvent aller contre les conditions
# des sites : la page demande un accord explicite (accept_risks) avant chaque activation.
# Les identifiants restent dans `streamrip.json` à côté de l'historique, jamais renvoyés à la page.
STREAMRIP_FILE = STATE_DIR / "streamrip.json"
STREAMRIP_CONFIG = STATE_DIR / "streamrip" / "config.toml"
TOOL_TIMEOUT = 20 * 60
_TRACK_LINKS = {
    "qobuz": (re.compile(r"(^|\.)qobuz\.com$"), re.compile(r"/track/")),
    "deezer": (re.compile(r"(^|\.)deezer\.com$"), re.compile(r"/track/\d+")),
    "spotify": (re.compile(r"^open\.spotify\.com$"), re.compile(r"/track/[a-z0-9]+")),
}


def _tool_bin(name: str) -> Optional[str]:
    """Commande rip / votify : installée par mediavior.py (venv, ou uv dans l'appli installée)."""
    # Environnement propre à l'outil (installé par mediavior.py --outils et à chaque mise à jour),
    # sinon celui de l'appli, sinon pipx : streamrip et Votify ne tiennent pas ensemble
    here = Path(sys.executable).parent
    own = STATE_DIR / "outils" / name
    for exe in (name, f"{name}.exe"):
        for folder in (STATE_DIR / "outils" / "bin", own / "bin", own / "Scripts", here, here / "Scripts",
                       Path.home() / ".local" / "bin"):
            if (folder / exe).is_file():
                return str(folder / exe)
    return shutil.which(name)


def _streamrip_creds() -> dict:
    try:
        data = json.loads(STREAMRIP_FILE.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _private_write(path: Path, text: str) -> None:
    """Fichier avec des identifiants : lisible par la seule personne."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, "utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(path)


def _streamrip_save(creds: dict) -> None:
    _private_write(STREAMRIP_FILE, json.dumps(creds))


def _streamrip_state() -> Optional[dict]:
    """None : ni streamrip ni Votify n'est installé ici (le réglage n'apparaît pas)."""
    if not LOCAL_MODE:
        return None
    rip, votify = bool(_tool_bin("rip")), bool(_tool_bin("votify"))
    if not (rip or votify):
        return None
    c = _streamrip_creds()
    return {"streamrip": rip, "votify": votify,
            "qobuz": c.get("qobuz_email") if rip and c.get("qobuz_password") else None,
            "deezer": rip and bool(c.get("deezer_arl")),
            "spotify": votify and bool(c.get("spotify_sp_dc"))}


def _streamrip_service(url: str) -> Optional[str]:
    """qobuz / deezer / spotify si c'est un morceau et que l'outil est prêt, sinon None (→ yt-dlp)."""
    state = _streamrip_state()
    if not state:
        return None
    parts = urlparse(url)
    host, path = (parts.hostname or "").lower(), parts.path.lower()
    for service, (host_re, path_re) in _TRACK_LINKS.items():
        # Spotify : Votify, ou le même morceau retrouvé sur Deezer (FLAC)
        ready = state[service] or (service == "spotify" and state["deezer"])
        if host_re.search(host) and path_re.search(path) and ready:
            return service
    return None


_STREAMRIP_EDIT = """
import json, sys, tomlkit
path, values = sys.argv[1], json.loads(sys.argv[2])
conf = tomlkit.parse(open(path, encoding="utf-8").read())
for section, items in values.items():
    conf[section].update(items)
open(path, "w", encoding="utf-8").write(tomlkit.dumps(conf))
"""


_SITE_NAMES = {"qobuz": "Qobuz", "deezer": "Deezer", "spotify": "Spotify"}
# Liens de partage courts : on suit la redirection pour trouver le vrai lien du morceau
_SHORT_LINK_HOSTS = {"link.deezer.com", "deezer.page.link", "spotify.link", "spoti.fi"}


def _expand_link_sync(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if host not in _SHORT_LINK_HOSTS:
        return url
    from urllib.request import Request as UrlRequest
    try:
        with urlopen(UrlRequest(url, headers={"User-Agent": BROWSER_UA}), timeout=12) as r:
            return r.geturl() or url
    except Exception:
        return url


async def _expand_link(url: str) -> str:
    """Lien court Deezer / Spotify → lien complet (vérifié à nouveau par _safe_url)."""
    final = await asyncio.get_running_loop().run_in_executor(None, _expand_link_sync, url)
    return url if final == url else await _safe_url(final)


def _source_site(url: str) -> Optional[str]:
    """qobuz / deezer / spotify si le lien vient d'un de ces sites (morceau ou non)."""
    host = (urlparse(url).hostname or "").lower()
    for service, (host_re, _) in _TRACK_LINKS.items():
        if host_re.search(host) or (service == "spotify" and host.endswith(".spotify.com")):
            return service
    return None


def _source_problem(service: str, url: str) -> str:
    """Pourquoi ce lien Qobuz / Deezer / Spotify ne peut pas être téléchargé ici (yt-dlp n'y arrive pas : DRM)."""
    name = _SITE_NAMES[service]
    if not LOCAL_MODE:
        return (f"Lien {name} : protégé par DRM. Seule la version PC de MediaVior peut le télécharger, "
                "avec ton abonnement (Réglages, Sources avec abonnement).")
    if not _TRACK_LINKS[service][1].search(urlparse(url).path.lower()) and not _collection_kind(service, url):
        return f"Lien {name} : seuls les liens de morceaux, d'albums et de playlists marchent."
    state = _streamrip_state() or {}
    if not state.get("votify" if service == "spotify" else "streamrip"):
        return (f"Lien {name} : l'outil qui le télécharge n'est pas encore installé. Il s'installe tout seul "
                "en arrière-plan : réessaie dans quelques minutes, ou relance MediaVior.")
    return f"Lien {name} : règle d'abord ton compte dans les Réglages (Sources avec abonnement)."


def _find_entity(data, depth: int = 0) -> Optional[dict]:
    """Dans le JSON de la page d'intégration Spotify : l'objet du morceau (nom, artistes, durée)."""
    if depth > 12:
        return None
    if isinstance(data, dict):
        if data.get("type") == "track" and isinstance(data.get("artists"), list) and data.get("name"):
            return data
        items = data.values()
    elif isinstance(data, list):
        items = data
    else:
        return None
    for value in items:
        found = _find_entity(value, depth + 1)
        if found:
            return found
    return None


def _spotify_meta(url: str) -> dict:
    """Titre, artiste, durée et pochette d'un morceau Spotify, sans clé d'API : page d'intégration
    (JSON de la page), sinon oEmbed (titre seul)."""
    from urllib.parse import quote
    from urllib.request import Request as UrlRequest
    info = {"title": None, "artist": None, "duration": None, "thumbnail": None}
    if url in _SPOTIFY_META:  # déjà lu dans la liste d'une playlist
        return dict(_SPOTIFY_META[url])
    match = re.search(r"/track/([A-Za-z0-9]+)", urlparse(url).path)
    if match:
        try:
            req = UrlRequest(f"https://open.spotify.com/embed/track/{match.group(1)}",
                             headers={"User-Agent": BROWSER_UA, "Accept-Language": "en"})
            with urlopen(req, timeout=12) as r:
                page = r.read(3 * 1024 * 1024).decode("utf-8", "replace")
            raw = re.search(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
            entity = _find_entity(json.loads(raw.group(1))) if raw else None
            if entity:
                artists = [a.get("name") for a in entity["artists"] if isinstance(a, dict) and a.get("name")]
                ms = entity.get("duration")
                images = [i for i in ((entity.get("visualIdentity") or {}).get("image") or [])
                          if isinstance(i, dict) and i.get("url")]
                info.update(title=entity.get("name"), artist=artists[0] if artists else None,
                            duration=ms / 1000 if isinstance(ms, (int, float)) and ms > 1000 else None,
                            thumbnail=max(images, key=lambda i: i.get("maxWidth") or 0)["url"] if images else None)
        except Exception:
            pass
    if not info["title"]:
        try:
            with urlopen(UrlRequest(f"https://open.spotify.com/oembed?url={quote(url, safe='')}",
                                    headers={"User-Agent": BROWSER_UA}), timeout=12) as r:
                d = json.load(r)
            info.update(title=d.get("title"), thumbnail=info["thumbnail"] or d.get("thumbnail_url"))
        except Exception:
            pass
    return info


def _deezer_match(artist: str, title: str, duration: Optional[float]) -> Optional[dict]:
    """Le même morceau sur Deezer, seulement si c'est sûr : même artiste, même titre, et durée à
    3 s près (sans durée connue : titre identique exigé). Sinon None."""
    if not (artist and title):
        return None
    try:
        results = _deezer_search(artist, title, limit=10)
    except Exception:
        return None
    na, nt = _norm(artist), _norm(title)
    best, best_gap = None, None
    for r in results:
        ra, rt = _norm(r["artist"]), _norm(r["title"])
        if not r.get("link") or not ra or not rt or not (na in ra or ra in na):
            continue
        if duration and r.get("duration"):
            gap = abs(r["duration"] - duration)
            if gap > 3 or not (rt == nt or nt in rt or rt in nt):
                continue
        elif rt != nt:
            continue
        else:
            gap = 99
        if best_gap is None or gap < best_gap:
            best, best_gap = r, gap
    return best


_SPOTIFY_DEEZER: Dict[str, Optional[dict]] = {}  # lien Spotify → morceau Deezer trouvé (ou None)


def _spotify_on_deezer(url: str) -> Optional[dict]:
    """Lien Spotify → même morceau sur Deezer (comme le plugin Spotify de deemix), gardé en mémoire."""
    if url not in _SPOTIFY_DEEZER:
        meta = _spotify_meta(url)
        found = _deezer_match(meta["artist"] or "", meta["title"] or "", meta["duration"])
        if len(_SPOTIFY_DEEZER) > 500:
            _SPOTIFY_DEEZER.clear()
        _SPOTIFY_DEEZER[url] = {**found, "spotify": meta} if found else None
    return _SPOTIFY_DEEZER[url]


_COLLECTION_LINKS = {
    "qobuz": re.compile(r"/(album|playlist)/"),
    "deezer": re.compile(r"/(album|playlist)/\d+"),
    "spotify": re.compile(r"/(album|playlist)/[a-z0-9]+"),
}
_SPOTIFY_META: Dict[str, dict] = {}  # morceaux lus dans une playlist Spotify : pas besoin de relire leur page
COLLECTION_MAX = 500


def _collection_kind(service: str, url: str) -> Optional[str]:
    """album / playlist si le lien Qobuz, Deezer ou Spotify en est un, sinon None."""
    m = _COLLECTION_LINKS[service].search(urlparse(url).path.lower())
    return m.group(1) if m else None


def _collection_ready(service: str) -> bool:
    state = _streamrip_state() or {}
    return bool(state.get(service) or (service == "spotify" and state.get("deezer")))


def _page_meta(url: str) -> dict:
    """og:title et og:image d'une page (titre d'un album Qobuz)."""
    from urllib.request import Request as UrlRequest
    from html import unescape
    try:
        with urlopen(UrlRequest(url, headers={"User-Agent": BROWSER_UA}), timeout=12) as r:
            page = r.read(2 * 1024 * 1024).decode("utf-8", "replace")
    except Exception:
        return {}
    meta = {}
    for key in ("title", "image"):
        m = re.search(rf'<meta[^>]+property="og:{key}"[^>]+content="([^"]+)"', page)
        if m:
            meta[key] = unescape(m.group(1))
    return meta


def _collection_analysis(service: str, url: str) -> dict:
    """Album ou playlist Qobuz / Deezer / Spotify : nom, pochette et liste des morceaux, pour un zip."""
    from urllib.request import Request as UrlRequest
    kind = _collection_kind(service, url)
    name, thumb, tracks = None, None, []  # tracks : (lien, « Artiste - Titre »)
    if service == "deezer":
        cid = re.search(r"/(?:album|playlist)/(\d+)", urlparse(url).path).group(1)
        d = _http_json(f"https://api.deezer.com/{kind}/{cid}")
        if d.get("error"):
            raise RuntimeError("Deezer ne trouve pas cet album." if kind == "album" else "Deezer ne trouve pas cette playlist.")
        name = d.get("title")
        if kind == "album" and (d.get("artist") or {}).get("name"):
            name = f"{d['artist']['name']} - {name}"
        thumb = d.get("cover_xl") or d.get("picture_xl")
        page = d.get("tracks") or {}
        while True:
            for t in page.get("data") or []:
                if t.get("id"):
                    tracks.append((f"https://www.deezer.com/track/{t['id']}",
                                   f"{(t.get('artist') or {}).get('name', '')} - {t.get('title', '')}".strip(" -")))
            nxt = page.get("next")
            if not nxt or len(tracks) >= COLLECTION_MAX or not str(nxt).startswith("https://api.deezer.com/"):
                break
            page = _http_json(nxt)
    elif service == "spotify":
        cid = re.search(r"/(?:album|playlist)/([A-Za-z0-9]+)", urlparse(url).path).group(1)
        req = UrlRequest(f"https://open.spotify.com/embed/{kind}/{cid}",
                         headers={"User-Agent": BROWSER_UA, "Accept-Language": "en"})
        with urlopen(req, timeout=12) as r:
            page = r.read(4 * 1024 * 1024).decode("utf-8", "replace")
        raw = re.search(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
        entity = _find_list(json.loads(raw.group(1))) if raw else None
        if not entity:
            raise RuntimeError("Spotify n'a pas donné la liste des morceaux de ce lien.")
        name = entity.get("name") or entity.get("title")
        if entity.get("subtitle") and kind == "album":
            name = f"{entity['subtitle']} - {name}"
        images = [i for i in ((entity.get("visualIdentity") or {}).get("image") or []) if isinstance(i, dict) and i.get("url")]
        thumb = max(images, key=lambda i: i.get("maxWidth") or 0)["url"] if images else None
        for t in entity.get("trackList") or []:
            m = re.match(r"spotify:track:([A-Za-z0-9]+)$", str(t.get("uri") or ""))
            if not m:
                continue
            link = f"https://open.spotify.com/track/{m.group(1)}"
            artist = (t.get("subtitle") or "").split(",")[0].strip()
            ms = t.get("duration")
            _SPOTIFY_META[link] = {"title": t.get("title"), "artist": artist or None, "thumbnail": thumb,
                                   "duration": ms / 1000 if isinstance(ms, (int, float)) and ms > 1000 else None}
            tracks.append((link, f"{artist} - {t.get('title') or ''}".strip(" -")))
    else:  # Qobuz : streamrip prend l'album entier
        meta = _page_meta(url)
        name, thumb = meta.get("title"), meta.get("image")
        if not name:
            slug = [s for s in urlparse(url).path.split("/") if s]
            name = slug[-2].replace("-", " ").title() if len(slug) >= 2 else None
    label = "Album" if kind == "album" else "Playlist"
    return {
        "url": url, "collection": kind, "title": name or f"{label} {_SITE_NAMES[service]}",
        "thumbnail": thumb, "source": _SITE_NAMES[service], "audio_only": True,
        "urls": [t[0] for t in tracks[:COLLECTION_MAX]] or [url],
        "titles": [t[1] for t in tracks[:COLLECTION_MAX]] or None,
        "count": len(tracks[:COLLECTION_MAX]) or None,
        "video_formats": [], "audio_size": None, "duration": None, "login": False, "search": None,
        "audio_best": {"codec": "FLAC" if service != "spotify" else "", "kbps": None,
                       "lossless": service != "spotify", "note": None},
    }


def _find_list(data, depth: int = 0) -> Optional[dict]:
    """Dans le JSON de la page d'intégration Spotify : l'objet de l'album / la playlist (trackList)."""
    if depth > 12:
        return None
    if isinstance(data, dict):
        if isinstance(data.get("trackList"), list):
            return data
        items = data.values()
    elif isinstance(data, list):
        items = data
    else:
        return None
    for value in items:
        found = _find_list(value, depth + 1)
        if found:
            return found
    return None


def _ytdlp_collection(info: dict, url: str) -> dict:
    """Playlist YouTube, album Bandcamp, liste SoundCloud… : la liste de ses médias, pour un zip."""
    urls, titles = [], []
    for e in info.get("entries") or []:
        if not isinstance(e, dict):
            continue
        link = e.get("webpage_url") or e.get("url")
        if not isinstance(link, str) or not link.startswith("http"):
            continue
        urls.append(link)
        titles.append(e.get("title") or link)
        if len(urls) >= COLLECTION_MAX:
            break
    if not urls:
        raise RuntimeError("Cette playlist est vide, ou ses médias sont privés.")
    thumbs = info.get("thumbnails") or []
    thumb = info.get("thumbnail") or (thumbs[-1].get("url") if thumbs and isinstance(thumbs[-1], dict) else None)
    return {
        "url": url, "collection": "playlist", "title": info.get("title") or "Playlist",
        "thumbnail": thumb, "source": info.get("extractor_key") or info.get("extractor"),
        "urls": urls, "titles": titles, "count": len(urls),
        "video_formats": [], "audio_size": None, "duration": None, "login": False, "search": None,
        "audio_best": None, "audio_only": False,
    }


def _source_analysis(service: str, url: str) -> dict:
    """Infos affichées avant le téléchargement, sans yt-dlp : API publique de Deezer, page d'intégration de
    Spotify. Lien Spotify avec un compte Deezer réglé : le même morceau est cherché sur Deezer (FLAC)."""
    from urllib.request import Request as UrlRequest
    info = {"title": None, "thumbnail": None, "duration": None, "artist": None}
    try:
        if service == "deezer":
            track_id = re.search(r"/track/(\d+)", urlparse(url).path).group(1)
            with urlopen(UrlRequest(f"https://api.deezer.com/track/{track_id}",
                                    headers={"User-Agent": BROWSER_UA}), timeout=12) as r:
                d = json.load(r)
            info.update(title=d.get("title"), duration=d.get("duration"),
                        artist=(d.get("artist") or {}).get("name"),
                        thumbnail=(d.get("album") or {}).get("cover_xl"))
    except Exception:
        pass  # infos absentes : le téléchargement marche quand même
    via_deezer = None
    if service == "spotify":
        state = _streamrip_state() or {}
        via_deezer = _spotify_on_deezer(url) if state.get("deezer") else None
        info.update({k: v for k, v in (via_deezer["spotify"] if via_deezer else _spotify_meta(url)).items() if v})
    title = info["title"] or f"Morceau {_SITE_NAMES[service]}"
    if info["artist"]:
        title = f"{info['artist']} - {title}"
    lossless = service != "spotify" or bool(via_deezer)
    return {
        "url": url, "title": title, "thumbnail": info["thumbnail"], "duration": info["duration"],
        "source": "Spotify → Deezer" if via_deezer else _SITE_NAMES[service],
        "video_formats": [], "audio_size": None,
        "audio_best": {"codec": "FLAC" if lossless else "Vorbis", "kbps": None if lossless else 320,
                       "lossless": lossless, "note": None},
        # Spotify compresse : chercher un fichier sans perte ailleurs garde un sens
        "login": False, "search": title if info["title"] and not lossless else None, "audio_only": True,
    }


def _streamrip_write_config(folder: Path, deezer_quality: int = 2) -> Path:
    """Écrit la config de streamrip (dossier du travail, identifiants, qualité Deezer : 2 = FLAC, 1 = MP3 320). tomlkit vient avec streamrip :
    c'est le Python de streamrip (son propre environnement) qui modifie le fichier."""
    rip = Path(_tool_bin("rip"))
    STREAMRIP_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    if not STREAMRIP_CONFIG.is_file():
        subprocess.run([str(rip), "--config-path", str(STREAMRIP_CONFIG), "config", "reset", "-y"],
                       capture_output=True, timeout=60, check=False)
    c = _streamrip_creds()
    values = {
        "downloads": {"folder": str(folder), "source_subdirectories": False},
        "qobuz": {"quality": 4, "use_auth_token": False, "email_or_userid": c.get("qobuz_email", ""),
                  "password_or_token": c.get("qobuz_password", ""), "download_booklets": False},
        "deezer": {"quality": deezer_quality, "arl": c.get("deezer_arl", "")},
        "artwork": {"embed": True, "save_artwork": False},
        # « Artiste - Titre », comme le reste du coffre (pas de « 01. » ni de « (Explicit) »)
        "filepaths": {"add_singles_to_folder": False, "track_format": "{artist} - {title}"},
        "conversion": {"enabled": False},
        "misc": {"check_for_updates": False},
        "cli": {"progress_bars": False, "text_output": False},
    }
    # Python de streamrip : à côté de rip (venv), ou dans l'environnement créé par uv (appli installée)
    uv_env = STATE_DIR / "outils" / "uv" / "streamrip"
    candidates = [rip.resolve().parent / "python.exe", rip.resolve().parent / "python",
                  uv_env / "Scripts" / "python.exe", uv_env / "bin" / "python"]
    python = next((p for p in candidates if p.is_file()), Path(sys.executable))
    result = subprocess.run([str(python), "-c", _STREAMRIP_EDIT, str(STREAMRIP_CONFIG), json.dumps(values)],
                            capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        if python != Path(sys.executable) and _tool_broken(result.stderr):
            raise RuntimeError(TOOLS_BROKEN_MSG)
        raise RuntimeError(f"Config de streamrip impossible : {result.stderr.strip()[-200:]}")
    try:
        STREAMRIP_CONFIG.chmod(0o600)  # contient les identifiants
    except OSError:
        pass
    return STREAMRIP_CONFIG


_TOOL_CODECS = {
    ".flac": ["-map", "0", "-c:a", "flac", "-c:v", "copy"],
    ".mp3": ["-map", "0", "-c:a", "libmp3lame", "-q:a", "0", "-c:v", "copy", "-id3v2_version", "3"],
    ".wav": ["-vn", "-c:a", "pcm_s16le"],
    ".aiff": ["-map", "0", "-c:a", "pcm_s16be", "-c:v", "copy", "-write_id3v2", "1", "-id3v2_version", "3"],
}


def _tool_convert(job_dir: Path, container: str) -> None:
    """Fichier de streamrip / Votify gardé tel quel en « original », sinon converti par ffmpeg
    (titre et pochette gardés si le format les accepte)."""
    src = _media_file(job_dir)
    target = f".{container}"
    if not src or container == "original" or src.suffix.lower() == target:
        return
    out = src.with_suffix(target)
    args = _TOOL_CODECS[target]
    run = lambda a: subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-y", "-i", str(src), *a, str(out)],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
    result = run(args)
    if result.returncode != 0 and "-vn" not in args:  # pochette refusée : le son sans pochette
        result = run(["-vn"] + [x for x in args if x not in ("-map", "0", "-c:v", "copy")])
    if result.returncode != 0:
        out.unlink(missing_ok=True)
        raise RuntimeError(f"La conversion a échoué : {result.stderr.strip()[-300:]}")
    src.unlink(missing_ok=True)


def _tool_command(service: str, url: str, work: Path, quality: int = 2) -> list:
    if service == "spotify":
        cookies = work / ".cookies.txt"  # le cookie sp_dc du compte, au format attendu par Votify
        _private_write(cookies, "# Netscape HTTP Cookie File\n.spotify.com\tTRUE\t/\tTRUE\t0\tsp_dc\t"
                       + _streamrip_creds().get("spotify_sp_dc", "") + "\n")
        return [_tool_bin("votify"), "--no-config-file", "-c", str(cookies), "-o", str(work),
                "--temp", str(work / ".tmp"), "--ffmpeg-path", FFMPEG, "--session-type", "librespot",
                "--audio-quality", "vorbis-high,vorbis-medium", "--no-synced-lyrics-file",
                "--log-level", "ERROR", url]
    config = _streamrip_write_config(work, quality)
    return [_tool_bin("rip"), "--config-path", str(config), "--no-db", "--no-progress", "url", url]


DEEZER_MP3_NOTE = "FLAC indisponible, MP3 320 à la place."
SPOTIFY_DEEZER_NOTE = "Trouvé sur Deezer : FLAC au lieu de l'OGG de Spotify."
# Ce que streamrip écrit dans son journal quand Deezer refuse un morceau → message clair
_DEEZER_REASONS = [
    (r"AuthenticationError|MissingCredentials|invalid arl",
     "Deezer refuse ton ARL : il a sans doute expiré. Mets-en un nouveau dans les Réglages (Sources avec abonnement)."),
    (r"country|location|geolocation",
     "Ce morceau Deezer n'est pas disponible dans ton pays."),
    (r"Missing download info|not available for stream|NonStreamable",
     "Deezer ne propose pas ce morceau en téléchargement (retiré, ou réservé à certains pays)."),
]


def _run_source_tool(job: dict, cmd: list, work: Path, log_path: Path, started: float,
                     timeout: float = TOOL_TIMEOUT) -> tuple:
    """Lance streamrip ou Votify, attend la fin. Renvoie (fichiers audio produits, journal)."""
    with log_path.open("wb") as log:
        # Lignes longues : le journal de streamrip (rich) n'est pas coupé, les messages restent lisibles
        env = {**os.environ, "COLUMNS": "1000"}
        proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=str(work),
                                env=env, **({"creationflags": 0x08000000} if sys.platform.startswith("win") else {}))
        while proc.poll() is None:
            if job["_cancel"] or time.time() - started > timeout:
                proc.kill()
                proc.wait()
                if job["_cancel"]:
                    raise JobCancelled()
                raise RuntimeError("Le téléchargement met trop de temps.")
            time.sleep(0.5)
    files = sorted((f for f in work.rglob("*") if f.is_file() and f.suffix.lower() in AUDIO_EXTS
                    and ".tmp" not in f.parts),
                   key=lambda f: f.stat().st_size, reverse=True)
    try:
        text = re.sub(r"\s+", " ", log_path.read_text("utf-8", errors="replace"))
    except OSError:
        text = ""
    return files, text


def _deezer_reason(log_text: str) -> str:
    for pattern, message in _DEEZER_REASONS:
        if re.search(pattern, log_text, re.IGNORECASE):
            return message
    return "Deezer n'a pas fourni ce morceau, ni en FLAC ni en MP3 320."


def _clean_track_name(name: str, numbered: bool = False) -> str:
    """« 01. Artiste - Titre (Explicit) » → « Artiste - Titre » (noms de streamrip / Votify).
    numbered : nom de fichier, qui commence peut-être par le numéro de piste (pas un titre lu
    dans les tags : « 112 - Cupid » est un vrai nom d'artiste)."""
    if numbered:
        name = re.sub(r"^\s*\d{1,3}(\s*[.\-_]\s*|\s+)", "", name)
    name = re.sub(r"\s*[(\[]\s*explicit\s*[)\]]", "", name, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", name).strip() or name


def _fetch_streamrip(job: dict, p: dict, url: str, job_dir: Path, index: int, count: int, service: str,
                     flac_only: bool = False) -> dict:
    """Télécharge un morceau avec streamrip ou Votify. Lève une erreur si rien n'est produit
    (l'appelant retombe alors sur yt-dlp, sauf pour Deezer : yt-dlp n'y arrive jamais, DRM).
    Deezer : FLAC d'abord ; s'il est refusé (abonnement non HiFi), nouvel essai en MP3 320."""
    work = job_dir / ".source"
    log_path = job_dir / ".source.log"
    job.update(status="downloading", speed=None, eta=None)
    started = time.time()
    mp3_fallback = False
    try:
        # flac_only : Spotify retrouvé sur Deezer, Votify en secours (un MP3 n'y gagnerait rien)
        for quality in ((2, 1) if service == "deezer" and not flac_only else (2,)):
            shutil.rmtree(work, ignore_errors=True)
            work.mkdir(parents=True)
            files, log_text = _run_source_tool(job, _tool_command(service, url, work, quality), work, log_path, started)
            if files:
                break
            if service == "deezer" and quality == 2:
                if re.search(r"AuthenticationError|MissingCredentials", log_text):
                    break  # ARL refusé : inutile de réessayer en MP3
                continue
        if not files:
            if service == "deezer":
                raise RuntimeError(_deezer_reason(log_text))
            raise RuntimeError("Aucun fichier n'a été produit.")
        # MP3 : abonnement sans FLAC (2e essai), ou morceau sans version FLAC (streamrip choisit seul)
        mp3_fallback = service == "deezer" and files[0].suffix.lower() == ".mp3"
        if mp3_fallback and flac_only:
            raise RuntimeError("Pas de FLAC sur Deezer pour ce morceau.")
        final = job_dir / files[0].name
        shutil.move(str(files[0]), str(final))
    finally:
        shutil.rmtree(work, ignore_errors=True)
        log_path.unlink(missing_ok=True)
    if mp3_fallback:
        job["note"] = DEEZER_MP3_NOTE
    final, info = _name_from_tags(final, service)
    if count == 1 and job["title"] == url:
        job["title"] = info["title"]
    job["progress"] = round((index + 1) / count * 100, 1)
    # MP3 de secours gardé tel quel : le convertir en FLAC / WAV / AIFF grossirait le fichier sans
    # rien gagner en qualité
    keep_mp3 = mp3_fallback and p["container"] in ("flac", "wav", "aiff")
    if p["container"] != "original" and not keep_mp3:
        job.update(status="converting", speed=None, eta=None)
        _tool_convert(job_dir, p["container"])
    _auto_album(_media_file(job_dir), info.get("duration"))
    return info


def _name_from_tags(final: Path, service: str) -> tuple:
    """Titre lu dans les tags, et fichier renommé « Artiste - Titre.ext », comme le reste du coffre."""
    info: dict = {"extractor_key": "Votify" if service == "spotify" else "streamrip", "title": final.stem}
    try:
        import mutagen
        tags = mutagen.File(final, easy=True)
        if tags is not None:
            info["duration"] = getattr(tags.info, "length", None)
            title = (tags.get("title") or [None])[0]
            artist = (tags.get("artist") or [None])[0]
            info["title"] = f"{artist} - {title}" if artist and title else title or final.stem
    except Exception:
        pass
    info["title"] = _clean_track_name(info["title"], numbered=info["title"] == final.stem)
    # Nom du fichier « Artiste - Titre.ext », comme le reste du coffre
    name = _safe_filename(info["title"])
    if name and name != final.stem:
        renamed = final.with_name(name + final.suffix)
        try:
            final.rename(renamed)
            final = renamed
        except OSError:
            pass
    return final, info


def _fetch_qobuz_collection(job: dict, p: dict, url: str, work_root: Path) -> tuple:
    """Album ou playlist Qobuz : streamrip télécharge tout d'un coup (pas de liste publique des
    morceaux sans clé d'API). Renvoie (fichiers, morceaux ratés lus dans le journal)."""
    work = work_root / ".source"
    log_path = work_root / ".source.log"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    job.update(status="downloading", step="Qobuz", speed=None, eta=None)
    try:
        files, log_text = _run_source_tool(job, _tool_command("qobuz", url, work), work, log_path,
                                           time.time(), timeout=3 * 3600)  # un album entier : 3 h
        failed = list(dict.fromkeys(
            re.findall(r"(?:Persistent error downloading track|Error downloading track) '([^']+)'", log_text)
            + [f"Morceau Qobuz {t}" for t in re.findall(r"Track (\S+) not available", log_text)]))
        if not files:
            raise RuntimeError("Qobuz n'a fourni aucun morceau : vérifie ton compte dans les Réglages.")
        out = []
        for i, f in enumerate(sorted(files)):
            folder = work_root / f"q{i:03d}"
            folder.mkdir(exist_ok=True)
            final = folder / f.name
            shutil.move(str(f), str(final))
            final, info = _name_from_tags(final, "qobuz")
            if p["container"] != "original":
                job.update(status="converting", step=f"{i + 1}/{len(files)}")
                try:
                    _tool_convert(folder, p["container"])
                except Exception:
                    failed.append(info["title"])
                    continue
            media = _media_file(folder)
            if media:
                out.append(media)
        return out, failed
    finally:
        shutil.rmtree(work, ignore_errors=True)
        log_path.unlink(missing_ok=True)


def _fetch_media(job: dict, p: dict, url: str, job_dir: Path, index: int = 0, count: int = 1) -> dict:
    """Télécharge un média dans job_dir avec les options p. index/count : place dans un lot de liens."""
    service = _streamrip_service(url) if p["mode"] == "audio" else None
    if service == "spotify":
        state = _streamrip_state() or {}
        via = _spotify_on_deezer(url) if state.get("deezer") else None
        if via:
            try:
                info = _fetch_streamrip(job, p, via["link"], job_dir, index, count, "deezer",
                                        flac_only=bool(state.get("spotify")))
                if not job.get("note"):
                    job["note"] = SPOTIFY_DEEZER_NOTE
                if count == 1 and job["title"] == url:
                    job["title"] = info["title"]
                return info
            except JobCancelled:
                raise
            except Exception:
                if job["_cancel"]:
                    raise JobCancelled()
                if not state.get("spotify"):  # pas de Votify en secours
                    raise
                for leftover in job_dir.iterdir():
                    if leftover.is_file() and leftover.suffix.lower() in AUDIO_EXTS:
                        leftover.unlink(missing_ok=True)
        elif not state.get("spotify"):
            raise RuntimeError("Morceau introuvable sur Deezer avec certitude. Pour les liens Spotify qui "
                               "n'y sont pas, règle aussi ton compte Spotify dans les Réglages.")
    if service:
        try:
            return _fetch_streamrip(job, p, url, job_dir, index, count, service)
        except JobCancelled:
            raise
        except Exception:
            if job["_cancel"]:
                raise JobCancelled()
            if service == "deezer":  # yt-dlp échoue toujours sur Deezer (DRM) : la vraie raison
                raise
            for leftover in job_dir.iterdir():  # reste d'un essai raté : yt-dlp repart à neuf
                if leftover.is_file() and leftover.suffix.lower() in AUDIO_EXTS:
                    leftover.unlink(missing_ok=True)
    outtmpl = str(job_dir / "%(title).150s.%(ext)s")
    parts_done = 0
    single = count == 1

    def progress_hook(d: dict) -> None:
        nonlocal parts_done
        if job["_cancel"]:
            raise JobCancelled()
        info = d.get("info_dict") or {}
        if single and job["title"] == url and info.get("title"):
            job["title"] = info["title"]
            job["thumbnail"] = job["thumbnail"] or info.get("thumbnail")
        # Vidéo + audio séparés = deux fichiers téléchargés à la suite : une seule barre pour les deux
        parts = len(info.get("requested_formats") or []) or 1
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            fraction = (d.get("downloaded_bytes") or 0) / total if total else 0
            done = (parts_done + fraction) / parts
            job["progress"] = round(min(100, (index + done) / count * 100), 1)
            job.update(status="downloading", speed=d.get("speed"), eta=d.get("eta") if single else None)
        elif d["status"] == "finished":
            parts_done += 1
            if single and parts_done >= parts:
                job.update(status="converting", speed=None, eta=None)

    def postprocessor_hook(d: dict) -> None:
        if job["_cancel"]:
            raise JobCancelled()
        if single and d["status"] == "started":
            job.update(status="converting", speed=None, eta=None)

    ydl_opts = {
        "outtmpl": outtmpl,
        "progress_hooks": [progress_hook],
        "postprocessor_hooks": [postprocessor_hook],
        "noplaylist": True,
        "quiet": True,
        "noprogress": True,
        "no_warnings": True,
    }
    container = p["container"]
    postprocessors = []
    # Pochette téléchargée (sauf WAV, qui n'en accepte pas), puis intégrée au fichier
    if container != "wav":
        ydl_opts["writethumbnail"] = True
        postprocessors.append({"key": "FFmpegThumbnailsConvertor", "format": "jpg", "when": "before_dl"})

    if p["mode"] == "audio":
        ydl_opts["format"] = AUDIO_FORMAT
        postprocessors.insert(0, {
            "key": "FFmpegExtractAudio",
            # "best" garde le codec de la source : simple changement de conteneur, aucune perte
            # AIFF : WAV d'abord, converti juste après (_wav_to_aiff)
            "preferredcodec": "best" if container == "original" else "wav" if container == "aiff" else container,
            "preferredquality": p["audio_quality"] or "320",
        })
    else:
        quality = p["quality"]
        if quality:
            ydl_opts["format"] = f"bv*[height<={quality}]+ba/b[height<={quality}]/bv*+ba/b"
        else:
            ydl_opts["format"] = "bv*+ba/b"
        if container == "original":
            # Meilleure qualité (souvent VP9/AV1 + Opus) : conteneur choisi selon les codecs, sans réencodage
            ydl_opts["merge_output_format"] = "webm/mp4/mkv"
        else:
            # À résolution égale, préférer ce qui se lit partout (H.264/AAC, SDR) : évite souvent la conversion
            ydl_opts["format_sort"] = ["res", "fps", "+hdr", "vcodec:h264", "acodec:aac"]
            ydl_opts["merge_output_format"] = "mkv"  # étape intermédiaire, accepte tous les codecs
    # Titre, artiste, album, année, genre… écrits dans le fichier
    _tag_options(ydl_opts, postprocessors, container if p["mode"] == "audio" else None)
    ydl_opts["postprocessors"] = postprocessors
    # En vidéo convertie, la pochette est ajoutée après la conversion en MP4/MOV
    converted = p["mode"] == "video" and container != "original"

    def run(ydl):
        ydl.add_post_processor(_FileTags(ydl, music=p["mode"] == "audio"), when="pre_process")
        if ydl_opts.get("writethumbnail") and not converted:
            ydl.add_post_processor(_CoverArt(ydl), when="post_process")
        return ydl.extract_info(url, download=True) or {}

    info = _run_ytdlp(ydl_opts, run, clean=job_dir)

    if job["_cancel"]:
        raise JobCancelled()
    if converted:
        source = _media_file(job_dir)
        if not source:
            raise RuntimeError("Aucun fichier n'a été produit.")
        _make_compatible(job, source, container, info.get("duration"))
        media = _media_file(job_dir)
        cover = next((f for f in job_dir.iterdir() if f.suffix.lower() in IMAGE_EXTS), None)
        if media and cover:
            try:
                _embed_cover_mp4(media, cover)
            except Exception:
                pass  # une pochette manquante ne vaut pas un échec
    if p["mode"] == "audio" and container == "aiff":
        job.update(status="converting", speed=None, eta=None)
        _wav_to_aiff(job_dir)
    if p["mode"] == "audio":  # album, année d'origine… quand la recherche est sûre
        _auto_album(_media_file(job_dir), info.get("duration"))
    for leftover in job_dir.iterdir():  # pochettes non intégrées
        if leftover.suffix.lower() in IMAGE_EXTS:
            leftover.unlink(missing_ok=True)
    return info


def _download_sync(job: dict) -> None:
    p = job["_payload"]
    job_dir = ITEMS_DIR / job["id"]
    info = _fetch_media(job, p, p["url"], job_dir)
    result_file = _media_file(job_dir)
    if not result_file:
        raise RuntimeError("Aucun fichier n'a été produit.")

    job["title"] = info.get("title") or job["title"]
    job["filename"] = result_file.name
    _write_meta(job_dir, {
        "status": "done",
        "kind": "download",
        "url": p["url"],
        "title": job["title"],
        "thumbnail": info.get("thumbnail") or job["thumbnail"],
        "duration": info.get("duration"),
        "source": info.get("extractor_key") or info.get("extractor"),
        "created": job["created"],
    })


def _check_format(mode: str, container: str, quality: Optional[str], audio_quality: Optional[str]) -> None:
    if container not in (VIDEO_CONTAINERS if mode == "video" else AUDIO_CONTAINERS):
        raise HTTPException(status_code=400, detail="Format incompatible avec le type de média.")
    if quality and not quality.isdigit():
        raise HTTPException(status_code=400, detail="Qualité invalide.")
    if audio_quality not in (None, "0", "320", "192", "128"):
        raise HTTPException(status_code=400, detail="Qualité audio invalide.")


@app.post("/api/links")
async def start_links(payload: LinksRequest):
    _check_format(payload.mode, payload.container, payload.quality, payload.audio_quality)
    urls, titles, seen = [], [], set()
    given = payload.titles or []
    for i, raw in enumerate(u.strip() for u in payload.urls):
        if not raw or raw in seen:
            continue
        seen.add(raw)
        try:
            urls.append(await _expand_link(await _safe_url(raw)))
        except HTTPException as exc:
            raise HTTPException(status_code=400, detail=f"{raw} : {exc.detail}")
        titles.append(str(given[i])[:200] if i < len(given) and given[i] else urls[-1])
    if not urls:
        raise HTTPException(status_code=400, detail="Aucun lien.")
    n = len(urls)
    name = _safe_filename(payload.name or "")
    title = f"{name} · {n} lien{'s' if n > 1 else ''}" if name else f"Plusieurs liens · {n} lien{'s' if n > 1 else ''}"
    data = {**payload.model_dump(), "urls": urls, "titles": titles, "name": name or None}
    job = _new_job("links", title, None, data)
    job.update(step=None, found=0, missing=0)
    job_dir = ITEMS_DIR / job["id"]
    job_dir.mkdir(parents=True)
    _write_meta(job_dir, {"status": "queued", "kind": "links", "title": title, "created": job["created"]})
    await QUEUE.put(job["id"])
    return {"job_id": job["id"]}


FAILED_LIST = "Morceaux ratés.txt"


def _links_sync(job: dict) -> None:
    """Télécharge chaque lien dans son sous-dossier, puis range tout dans un zip."""
    p = job["_payload"]
    job_dir = ITEMS_DIR / job["id"]
    work = job_dir / ".pistes"
    work.mkdir(exist_ok=True)
    urls = p["urls"]
    names = p.get("titles") or urls
    total = len(urls)
    found: List[Path] = []
    errors: List[str] = []
    failed_lines: List[str] = []  # « Artiste - Titre : raison », écrit dans le zip
    retry: List[str] = []  # titres (ou liens) ratés : la page propose de les chercher ailleurs
    mp3_count = 0

    for index, url in enumerate(urls):
        if job["_cancel"]:
            raise JobCancelled()
        job.update(status="downloading", step=f"{index + 1}/{total}", speed=None, eta=None,
                   encoding=False, progress=round(index / total * 100, 1))
        target = work / f"{index:03d}"
        target.mkdir(exist_ok=True)
        label = names[index] if index < len(names) else url
        job["note"] = None
        try:
            site = _source_site(url)
            if site == "qobuz" and _collection_kind(site, url):  # album Qobuz : streamrip prend tout
                files, missed = _fetch_qobuz_collection(job, p, url, target)
                found += files
                errors += missed
                failed_lines += [f"{m} : pas fourni par Qobuz" for m in missed]
                retry += missed
            else:
                _fetch_media(job, p, url, target, index, total)
                media = _media_file(target)
                if media:
                    found.append(media)
                    mp3_count += job.get("note") == DEEZER_MP3_NOTE
                else:
                    errors.append(url)
                    failed_lines.append(f"{label} : aucun fichier produit")
                    retry.append(label)
        except JobCancelled:
            raise
        except Exception as exc:
            if job["_cancel"]:
                raise JobCancelled()
            errors.append(url)
            failed_lines.append(f"{label} : {_humanize_error(exc)}")
            retry.append(label)
        job.update(found=len(found), missing=len(errors), retry=retry or None)

    if job["_cancel"]:
        raise JobCancelled()
    if not found:
        detail = f" ({failed_lines[0]})" if len(failed_lines) == 1 else ""
        raise RuntimeError(f"Aucun des liens n'a pu être téléchargé.{detail}")
    notes = []
    if mp3_count:
        notes.append(f"FLAC indisponible pour {mp3_count} morceau{'x' if mp3_count > 1 else ''} : MP3 320 à la place.")
    if failed_lines:
        notes.append(f"{len(failed_lines)} raté{'s' if len(failed_lines) > 1 else ''} : la liste est dans le zip "
                     f"({FAILED_LIST}).")
    job["note"] = notes or None  # liste : chaque phrase est traduite à part par la page

    job.update(status="converting", step=None, speed=None, encoding=False)
    stamp = time.strftime("%Y-%m-%d %Hh%M", time.localtime(job["created"]))
    zip_path = job_dir / (f"{p['name']}.zip" if p.get("name") else f"{APP_NAME} {stamp}.zip")
    used = set()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
        for media in found:
            name, n = media.name, 2
            while name.casefold() in used:
                name = f"{media.stem} ({n}){media.suffix}"
                n += 1
            used.add(name.casefold())
            zf.write(media, name)
        if failed_lines:  # morceaux ratés et pourquoi, à côté des fichiers
            zf.writestr(FAILED_LIST, "\r\n".join(failed_lines) + "\r\n")
    shutil.rmtree(work, ignore_errors=True)

    count = len(found)
    prefix = p.get("name") or "Plusieurs liens"
    job["title"] = f"{prefix} · {count} fichier{'s' if count > 1 else ''}"
    if errors:
        job["title"] += f" ({len(errors)} raté{'s' if len(errors) > 1 else ''})"
    job["filename"] = zip_path.name
    _write_meta(job_dir, {
        "status": "done",
        "kind": "links",
        "title": job["title"],
        "count": count,
        "failed": failed_lines,
        "created": job["created"],
    })


# ---------------------------------------------------------------------------
# Éditeur
# ---------------------------------------------------------------------------

AUDIO_CODECS = {
    "mp4": ["-c:a", "aac", "-b:a", "192k"],
    "mov": ["-c:a", "aac", "-b:a", "192k"],
    "mp3": ["-c:a", "libmp3lame", "-q:a", "0"],
    "wav": ["-c:a", "pcm_s16le"],
}


def _build_edit_cmd(p: dict, src: Path, out: Path) -> list:
    start, end = p["start"], p["end"]
    dur = end - start
    cmd = [FFMPEG, "-v", "error", "-nostdin", "-y", "-progress", "pipe:1", "-nostats",
           "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{dur:.3f}"]

    if p["fast"]:
        cmd += ["-c", "copy", "-avoid_negative_ts", "make_zero"]
        if p["mute"]:
            cmd += ["-an"]
        return cmd + [str(out)]

    fmt, fi, fo = p["format"], p["fade_in"], p["fade_out"]

    if p["has_video"] and fmt in ("mp4", "mov"):
        vf = []
        if fi:
            vf.append(f"fade=t=in:st=0:d={fi:.3f}")
        if fo:
            vf.append(f"fade=t=out:st={dur - fo:.3f}:d={fo:.3f}")
        if vf:
            cmd += ["-vf", ",".join(vf)]
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]
    else:
        cmd += ["-vn"]

    if p["has_audio"] and not p["mute"]:
        # Normalisation et volume d'abord, pour que les fondus restent exacts
        af = []
        if p["normalize"]:
            af.append("loudnorm=I=-16:TP=-1.5:LRA=11")
        if p["gain"]:
            af.append(f"volume={p['gain']:.1f}dB")
        if fi:
            af.append(f"afade=t=in:st=0:d={fi:.3f}")
        if fo:
            af.append(f"afade=t=out:st={dur - fo:.3f}:d={fo:.3f}")
        if af:
            cmd += ["-af", ",".join(af)]
        cmd += AUDIO_CODECS[fmt]
        if p["normalize"]:
            cmd += ["-ar", "48000"]  # loudnorm suréchantillonne à 192 kHz sinon
    else:
        cmd += ["-an"]

    if fmt in ("mp4", "mov"):
        cmd += ["-movflags", "+faststart"]
    return cmd + [str(out)]


@app.post("/api/library/{item_id}/edit")
async def start_edit(item_id: str, payload: EditRequest):
    item = _item_or_404(item_id)
    src = _media_file(_item_dir(item_id))
    try:
        probe = await asyncio.get_running_loop().run_in_executor(None, _probe, src)
    except Exception:
        raise HTTPException(status_code=500, detail="Impossible de lire ce fichier (ffprobe).")

    def bad(msg: str):
        raise HTTPException(status_code=400, detail=msg)

    start, end = payload.start, payload.end
    if start < 0 or end <= start or (probe["duration"] and end > probe["duration"] + 0.5):
        bad("Début et fin invalides.")
    dur = end - start
    if dur < 0.1:
        bad("La sélection est trop courte.")
    if payload.fade_in < 0 or payload.fade_out < 0 or payload.fade_in + payload.fade_out > dur:
        bad("Les fondus sont plus longs que la sélection.")
    if not -20 <= payload.gain <= 20:
        bad("Le volume doit rester entre -20 et +20 dB.")

    src_ext = src.suffix.lstrip(".").lower()
    if payload.fast:
        if payload.fade_in or payload.fade_out or payload.gain or payload.normalize:
            bad("La coupe rapide ne permet ni fondus ni réglage du volume.")
        if payload.format and payload.format != src_ext:
            bad("La coupe rapide garde le format d'origine.")
        fmt = src_ext
    else:
        fmt = payload.format or src_ext
        allowed = {"mp3", "wav"} if probe["has_audio"] else set()
        if probe["has_video"]:
            allowed |= {"mp4", "mov"}
        if fmt not in allowed:
            bad("Ce format de sortie n'est pas possible pour ce fichier.")
        if fmt in ("mp3", "wav") and payload.mute:
            bad("Impossible de supprimer le son d'un fichier audio.")

    title = f"{item['title']} (édité)"
    data = {**payload.model_dump(), "format": fmt, "src": str(src), "parent_id": item_id,
            "filename": f"{src.stem[:150]} (édité).{fmt}", **probe}
    job = _new_job("edit", title, item.get("thumbnail"), data)
    job_dir = ITEMS_DIR / job["id"]
    job_dir.mkdir(parents=True)
    _write_meta(job_dir, {"status": "queued", "kind": "edit", "parent": item_id, "title": title,
                          "created": job["created"]})
    await QUEUE.put(job["id"])
    return {"job_id": job["id"]}


def _edit_sync(job: dict) -> None:
    p = job["_payload"]
    job_dir = ITEMS_DIR / job["id"]
    out = job_dir / p["filename"]
    log_path = job_dir / ".ffmpeg.log"
    total = p["end"] - p["start"]
    job["status"] = "processing"

    _run_ffmpeg(job, _build_edit_cmd(p, Path(p["src"]), out), total, log_path, "Le montage a échoué")
    if not out.exists():
        raise RuntimeError("Le montage a échoué : aucun fichier produit.")

    job["filename"] = out.name
    parent = _read_meta(ITEMS_DIR / p["parent_id"])
    _write_meta(job_dir, {
        "status": "done",
        "kind": "edit",
        "parent": p["parent_id"],
        "title": job["title"],
        "thumbnail": job["thumbnail"],
        "duration": round(total, 2),
        "source": parent.get("source"),
        "created": job["created"],
    })


# ---------------------------------------------------------------------------
# Liste de sons : titres écrits ou lus sur des captures, cherchés puis rendus en zip
# ---------------------------------------------------------------------------

def _load_sons() -> list:
    try:
        data = json.loads(SONS_FILE.read_text("utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save_sons(sons: list) -> None:
    tmp = SONS_FILE.with_name(".liste-sons.tmp")
    tmp.write_text(json.dumps(sons, ensure_ascii=False), "utf-8")
    tmp.replace(SONS_FILE)


def _clean_query(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()[:200]


def _add_sons(queries: list) -> list:
    with SONS_LOCK:
        sons = _load_sons()
        known = {s["query"].casefold() for s in sons}
        for raw in queries:
            query = _clean_query(raw)
            if query and query.casefold() not in known:
                known.add(query.casefold())
                sons.append({"id": uuid.uuid4().hex, "query": query, "note": None})
        _save_sons(sons)
        return sons


@app.get("/api/sons")
async def list_sons():
    return _load_sons()


@app.post("/api/sons")
async def add_sons(payload: SonsAddRequest):
    return _add_sons(payload.queries)


@app.patch("/api/sons/{son_id}")
async def update_son(son_id: str, payload: SonUpdateRequest):
    query = _clean_query(payload.query)
    if not query:
        raise HTTPException(status_code=400, detail="Le titre ne peut pas être vide.")
    with SONS_LOCK:
        sons = _load_sons()
        for son in sons:
            if son["id"] == son_id:
                son.update(query=query, note=None, pick=None)
        _save_sons(sons)
        return sons


@app.put("/api/sons/{son_id}/pick")
async def pick_son(son_id: str, payload: SonPickRequest):
    """Vidéo YouTube (ou morceau Deezer / Qobuz) choisi à la main pour ce titre : téléchargé tel quel."""
    ok = (re.fullmatch(r"[A-Za-z0-9_-]{11}", payload.video_id) if payload.source == "youtube"
          else re.fullmatch(r"\d{1,20}", payload.video_id))
    if not ok:
        raise HTTPException(status_code=400, detail="Choix invalide.")
    pick = {"id": payload.video_id, "title": _clean_query(payload.title) or payload.video_id, "source": payload.source}
    with SONS_LOCK:
        sons = _load_sons()
        for son in sons:
            if son["id"] == son_id:
                son.update(pick=pick, note=None)
        _save_sons(sons)
        return sons


@app.delete("/api/sons/{son_id}/pick")
async def unpick_son(son_id: str):
    with SONS_LOCK:
        sons = _load_sons()
        for son in sons:
            if son["id"] == son_id:
                son["pick"] = None
        _save_sons(sons)
        return sons


@app.get("/api/sons/search")
async def search_youtube(q: str, source: Literal["youtube", "deezer", "qobuz"] = "youtube"):
    """Résultats YouTube (ou Deezer / Qobuz, compte réglé) pour la fenêtre de choix d'un son."""
    query = _clean_query(q)
    if not query:
        return []
    if source != "youtube" and not (_streamrip_state() or {}).get(source):
        raise HTTPException(status_code=400, detail=_source_problem(source, f"https://{source}.com/track/1"))
    search = {"youtube": _youtube_results, "deezer": _deezer_results, "qobuz": _qobuz_results}[source]
    try:
        return await asyncio.get_running_loop().run_in_executor(None, search, query)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=_humanize_error(exc))


@app.delete("/api/sons/{son_id}")
async def delete_son(son_id: str):
    with SONS_LOCK:
        sons = [s for s in _load_sons() if s["id"] != son_id]
        _save_sons(sons)
        return sons


@app.delete("/api/sons")
async def clear_sons():
    with SONS_LOCK:
        _save_sons([])
    return []


# Lignes d'interface des applis musicales (Spotify, Deezer, Apple Music, YouTube Music…)
OCR_NOISE = re.compile(
    r"^(lecture( aléatoire)?|aléatoire|shuffle|play|pause|playlist|album|single|ep|titres?|songs?|"
    r"morceaux|tracks?|télécharger|download(ed)?|accueil|home|rechercher|search|bibliothèque|"
    r"your library|library|premium|créer|create|ajouter|add|suivre|follow|abonné|partager|share|"
    r"radio|explicit|e|recommandés|recommended|voir tout|see all|modifier|edit|trier|sort|"
    r"à suivre|up next|en cours de lecture|now playing|paroles|lyrics|mix|spotify|deezer|"
    r"apple music|youtube music|soundcloud|tidal|.*\d+ ?(titres|songs|morceaux|likes?|j'aime|min)\b.*|"
    r"\d+ ?(h|min|s)( \d+ ?(min|s))*)$",
    re.IGNORECASE,
)


def _strip_accents(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


# Tesseract perd souvent les accents : on compare aussi sans
OCR_NOISE_PLAIN = re.compile(_strip_accents(OCR_NOISE.pattern), re.IGNORECASE)


def _is_ocr_noise(text: str) -> bool:
    return bool(OCR_NOISE.match(text) or OCR_NOISE_PLAIN.match(_strip_accents(text)))


def _clean_ocr_line(text: str) -> Optional[str]:
    if _is_ocr_noise(text.strip()):
        return None
    text = re.sub(r"[|•·●‧◦»«©®™]+", " ", text)
    text = re.sub(r"^\s*(\d{1,3}[.)]?|[^\w(]+)\s+", "", text)  # numéro de piste, puce
    text = re.sub(r"\s+\d{1,2}[:.]\d{2}(:\d{2})?\s*$", "", text)  # durée en fin de ligne
    text = re.sub(r"^E\s+(?=\S)", "", text)  # badge « explicite » devant l'artiste
    text = re.sub(r"\s+(\.{3}|…|:)\s*$", "", text)
    text = _clean_query(text.strip(" -–—_.,;:'\"*~=+<>/\\"))
    letters = sum(c.isalpha() for c in text)
    if letters < 2 or letters < len(text) * 0.45 or _is_ocr_noise(text):
        return None
    if re.fullmatch(r"[\d\s:%.,]+.*", text) and letters < 4:  # heure, batterie…
        return None
    return text


def _ocr_lines(image: Path) -> list:
    """Lit une capture avec Tesseract et regroupe titre + artiste quand ils sont empilés."""
    with tempfile.TemporaryDirectory() as tmp:
        # Agrandie et en niveaux de gris : Tesseract lit mieux les petits textes d'écran
        prepared = Path(tmp) / "screen.png"
        subprocess.run(
            [FFMPEG, "-v", "error", "-nostdin", "-y", "-i", str(image),
             "-vf", "scale=iw*2:ih*2:flags=lanczos,format=gray", "-frames:v", "1", str(prepared)],
            capture_output=True, timeout=60, check=True,
        )
        out = subprocess.run(
            [TESSERACT, str(prepared), "stdout", "-l", "fra+eng", "--psm", "11", "tsv"],
            capture_output=True, text=True, timeout=120,
        )
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "Tesseract a échoué.")

    # Mots → lignes (block, paragraphe, ligne), avec leur position
    lines: Dict[tuple, dict] = {}
    for row in out.stdout.splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12 or cols[0] != "5" or not cols[11].strip():
            continue
        if float(cols[10]) < 30:
            continue
        key = (int(cols[2]), int(cols[3]), int(cols[4]))
        left, top, width, height = (int(c) for c in cols[6:10])
        line = lines.setdefault(key, {"words": [], "left": left, "top": top, "right": 0, "bottom": 0})
        line["words"].append(cols[11])
        line["left"] = min(line["left"], left)
        line["top"] = min(line["top"], top)
        line["right"] = max(line["right"], left + width)
        line["bottom"] = max(line["bottom"], top + height)

    # Le mode « texte épars » coupe parfois une ligne en morceaux : on recolle ceux qui se suivent
    merged: list = []
    for line in sorted(lines.values(), key=lambda l: (l["top"], l["left"])):
        prev = merged[-1] if merged else None
        h = line["bottom"] - line["top"]
        if prev and abs(prev["top"] - line["top"]) < h * 0.5 and 0 <= line["left"] - prev["right"] < h * 2:
            prev["words"] += line["words"]
            prev["right"] = max(prev["right"], line["right"])
            prev["bottom"] = max(prev["bottom"], line["bottom"])
        else:
            merged.append(dict(line))

    entries = []
    for line in merged:
        text = _clean_ocr_line(" ".join(line["words"]))
        if text:
            entries.append({**line, "text": text, "height": line["bottom"] - line["top"]})

    # Titre puis artiste juste en dessous, alignés à gauche : on les réunit en « Titre - Artiste »
    results, i = [], 0
    while i < len(entries):
        cur = entries[i]
        nxt = entries[i + 1] if i + 1 < len(entries) else None
        if nxt:
            h = min(cur["height"], nxt["height"])
            gap = nxt["top"] - cur["bottom"]
            if -h * 0.2 <= gap < h * 1.25 and abs(nxt["left"] - cur["left"]) < h * 1.5:
                results.append(f"{cur['text']} - {nxt['text']}")
                i += 2
                continue
        results.append(cur["text"])
        i += 1
    return results


@app.post("/api/sons/ocr")
async def sons_from_screen(request: Request):
    """Reçoit une capture (corps brut de la requête), y lit les titres et les ajoute à la liste."""
    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="Image vide.")
    if len(data) > MAX_SCREEN_BYTES:
        raise HTTPException(status_code=413, detail="Capture trop lourde (20 Mo maximum).")
    # Dossier temporaire plutôt que NamedTemporaryFile : sous Windows, un fichier temporaire encore
    # ouvert ne peut pas être lu par ffmpeg, et toute capture finissait en « Impossible de lire ».
    with tempfile.TemporaryDirectory() as tmp:
        image = Path(tmp) / "capture.img"
        image.write_bytes(data)
        try:
            found = await asyncio.get_running_loop().run_in_executor(None, _ocr_lines, image)
        except FileNotFoundError:
            raise HTTPException(status_code=500, detail="Tesseract (lecture des captures) est introuvable sur le serveur.")
        except Exception:
            raise HTTPException(status_code=400, detail="Impossible de lire cette image.")
    before = {s["id"] for s in _load_sons()}
    sons = _add_sons(found)
    added = [s for s in sons if s["id"] not in before]
    return {"sons": sons, "added": len(added), "read": len(found)}


@app.post("/api/sons/fetch")
async def fetch_sons(payload: SonsFetchRequest):
    if any(j["kind"] == "sons" and j["status"] in ACTIVE_STATUSES for j in JOBS.values()):
        raise HTTPException(status_code=409, detail="Une recherche de la liste est déjà en cours.")
    sons = _load_sons()
    if not sons:
        raise HTTPException(status_code=400, detail="La liste est vide.")
    if payload.source != "youtube" and not (_streamrip_state() or {}).get(payload.source):
        raise HTTPException(status_code=400, detail=_source_problem(payload.source, f"https://{payload.source}.com/track/1"))
    entries = [{"id": s["id"], "query": s["query"], "video_id": (s.get("pick") or {}).get("id"),
                "pick_source": (s.get("pick") or {}).get("source") or "youtube"} for s in sons]
    return await queue_sons(entries, payload)


async def queue_sons(entries: list, payload: SonsFetchRequest) -> dict:
    """Lance la recherche de ces titres sur YouTube. Aussi utilisé par le téléphone (jumelage.py)."""
    n = len(entries)
    title = f"Liste de sons · {n} titre{'s' if n > 1 else ''}"
    data = {"sons": entries, **payload.model_dump()}
    job = _new_job("sons", title, None, data)
    job.update(step=None, found=0, missing=0)
    job_dir = ITEMS_DIR / job["id"]
    job_dir.mkdir(parents=True)
    _write_meta(job_dir, {"status": "queued", "kind": "sons", "title": title, "created": job["created"]})
    await QUEUE.put(job["id"])
    return {"job_id": job["id"]}


def _youtube_results(query: str, count: int = 12) -> list:
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch{count}:{query}", download=False) or {}
    results = []
    for e in info.get("entries") or []:
        video_id = (e or {}).get("id")
        if not video_id or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            continue  # chaînes ou playlists
        results.append({
            "id": video_id,
            "title": e.get("title") or video_id,
            "channel": e.get("channel") or e.get("uploader"),
            "duration": e.get("duration"),
            "thumbnail": f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg",
        })
    return results


def _deezer_results(query: str, count: int = 12) -> list:
    """Recherche Deezer (API publique) pour la fenêtre de choix : extrait de 30 s pour écouter."""
    results = []
    for r in _deezer_search("", query, limit=count):
        track_id = (re.search(r"/track/(\d+)", r.get("link") or "") or [None, None])[1]
        if not track_id:
            continue
        results.append({"id": track_id, "title": f"{r['artist']} - {r['title']}".strip(" -"),
                        "channel": r.get("album") or "Deezer", "duration": r.get("duration"),
                        "thumbnail": r.get("cover"), "preview": r.get("preview"), "link": r["link"],
                        "source": "deezer"})
    return results


def _qobuz_results(query: str, count: int = 10) -> list:
    """Recherche Qobuz : faite par streamrip (connecté au compte), résultats écrits dans un fichier."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "resultats.json"
        config = _streamrip_write_config(Path(tmp))
        subprocess.run([_tool_bin("rip"), "--config-path", str(config), "--no-db", "search", "-o", str(out),
                        "-n", str(count), "qobuz", "track", query],
                       capture_output=True, timeout=90, stdin=subprocess.DEVNULL,
                       **({"creationflags": 0x08000000} if sys.platform.startswith("win") else {}))
        try:
            items = json.loads(out.read_text("utf-8"))
        except (OSError, ValueError):
            return []
    results = []
    for it in items if isinstance(items, list) else []:
        track_id = str(it.get("id") or "")
        if not track_id.isdigit():
            continue
        # « Titre by Artiste » (streamrip) → « Artiste - Titre »
        desc = str(it.get("desc") or "")
        title, _, artist = desc.rpartition(" by ")
        results.append({"id": track_id, "title": f"{artist} - {title}" if title else desc, "channel": "Qobuz",
                        "duration": None, "thumbnail": None, "preview": None,
                        "link": f"https://open.qobuz.com/track/{track_id}", "source": "qobuz"})
    return results


def _source_track_url(source: str, query: str) -> Optional[str]:
    """Premier morceau trouvé sur Deezer / Qobuz pour « Artiste - Titre » (pas de mix ni d'album entier)."""
    try:
        if source == "deezer":
            artist, sep, title = query.partition(" - ")
            found = _deezer_search(artist.strip(), title.strip()) if sep else _deezer_search("", query)
            for r in found:
                if r.get("link") and (not r.get("duration") or r["duration"] <= MAX_SON_DURATION):
                    return r["link"]
        elif source == "qobuz":
            found = _qobuz_results(query, count=3)
            return found[0]["link"] if found else None
    except Exception:
        return None
    return None


def _plain(text: Optional[str]) -> str:
    """Minuscules sans accents ni ponctuation, mots séparés par une espace."""
    text = unicodedata.normalize("NFKD", (text or "").lower()).encode("ascii", "ignore").decode()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


# Mots qui trahissent autre chose que la version studio (sauf s'ils sont dans la recherche)
_NOT_STUDIO = ("clip", "official video", "music video", "video officielle", "visualizer", "live", "concert",
               "en direct", "session", "sessions", "cover", "remix", "mix", "karaoke", "instrumental", "sped up",
               "speed up", "speedup", "slowed", "reverb", "nightcore", "8d", "bass boosted", "reaction", "tutorial",
               "piano", "acoustic", "acapella", "a cappella", "extended", "mashup", "tiktok", "hour", "hours",
               "heures", "loop", "lyrics", "paroles", "letra", "choreography", "teaser", "trailer", "making of",
               "fan footage", "fan made", "fanmade", "interview")


def _studio_score(entry: dict, query: str, rank: int) -> Optional[float]:
    """Note d'un résultat YouTube pour la version studio ; None s'il ne correspond pas au titre cherché."""
    title, words_q = _plain(entry.get("title")), _plain(query)
    channel = _plain(entry.get("channel") or entry.get("uploader"))
    desc = _plain(entry.get("description"))
    artist, sep, song = query.partition(" - ")
    words = _plain(song if sep else query).split()
    has = lambda w, text: f" {w} " in f" {text} "
    if words and sum(has(w, title) for w in words) < max(1, round(len(words) * 0.6)):
        return None
    artist = _plain(artist) if sep else ""
    glued = artist.replace(" ", "")
    if artist and not (artist in title or artist in channel or artist in desc or glued in channel.replace(" ", "")):
        return None
    score = -0.2 * rank  # à égalité, le plus recherché d'abord
    # Son mis en ligne par la maison de disques (« Artiste - Topic »), le plus propre
    if channel.endswith(" topic") or desc.startswith("provided to youtube by"):
        score += 6
    if has("audio", title) or has("audio officiel", title):
        score += 3
    score -= 5 * sum(1 for w in _NOT_STUDIO if has(w, title) and not has(w, words_q))
    if glued and glued in channel.replace(" ", ""):
        score += 1  # chaîne officielle de l'artiste
    return score


def _search_studio(query: str) -> list:
    """Version studio : les sons de la maison de disques (recherche « topic ») puis les résultats habituels,
    triés pour écarter clips, live, remix, paroles…"""
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": True}
    entries, seen = [], set()
    with yt_dlp.YoutubeDL(opts) as ydl:
        for search in (f"ytsearch8:{query} topic", f"ytsearch8:{query}"):
            for e in (ydl.extract_info(search, download=False) or {}).get("entries") or []:
                if e and e.get("id") and e["id"] not in seen:
                    seen.add(e["id"])
                    entries.append(e)
    scored = []
    for rank, e in enumerate(entries):
        if e.get("duration") and e["duration"] > MAX_SON_DURATION:
            continue
        score = _studio_score(e, query, rank)
        if score is not None:
            scored.append((score, rank, e))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [e.get("url") or f"https://www.youtube.com/watch?v={e['id']}" for _, _, e in scored[:2]]


def _search_son(query: str, studio: bool = False) -> list:
    """Quelques résultats YouTube pour la recherche, en écartant les mix et albums entiers."""
    if studio:
        try:
            urls = _search_studio(query)
        except Exception:
            urls = []
        if urls:
            return urls  # rien de sûr : la recherche habituelle prend le relais
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch5:{query}", download=False) or {}
    entries = [e for e in info.get("entries") or [] if e and (e.get("url") or e.get("id"))]
    ok = [e for e in entries if not e.get("duration") or e["duration"] <= MAX_SON_DURATION]
    return [e.get("url") or f"https://www.youtube.com/watch?v={e['id']}" for e in ok[:2]]


def _sons_sync(job: dict) -> None:
    p = job["_payload"]
    job_dir = ITEMS_DIR / job["id"]
    work = job_dir / ".pistes"
    work.mkdir(exist_ok=True)
    sons = p["sons"]
    total = len(sons)
    found: Dict[str, Path] = {}
    missing: Dict[str, str] = {}

    keywords = " ".join((p.get("keywords") or "").split())

    for index, son in enumerate(sons):
        if job["_cancel"]:
            raise JobCancelled()
        # Mots-clés en plus : seulement pour un titre cherché par son nom (pas un morceau choisi)
        query = f"{son['query']} {keywords}".strip() if keywords and not son.get("video_id") else son["query"]
        job.update(status="downloading", step=f"{index + 1}/{total} · {son['query']}", speed=None, eta=None,
                   progress=round(index / total * 100, 1))

        def progress_hook(d: dict, index=index) -> None:
            if job["_cancel"]:
                raise JobCancelled()
            if d["status"] == "downloading":
                done_bytes = d.get("downloaded_bytes") or 0
                size = d.get("total_bytes") or d.get("total_bytes_estimate")
                fraction = min(1.0, done_bytes / size) if size else 0
                job.update(progress=round((index + fraction) / total * 100, 1),
                           speed=d.get("speed"), eta=None)

        target = work / f"{index:03d}"
        target.mkdir(exist_ok=True)
        opts = {
            "outtmpl": str(target / "%(title).150s.%(ext)s"),
            "progress_hooks": [progress_hook],
            "noplaylist": True,
            "quiet": True,
            "noprogress": True,
            "no_warnings": True,
            "format": AUDIO_FORMAT,
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "wav" if p["container"] == "aiff" else p["container"],
                "preferredquality": p["audio_quality"] or "0",
            }],
        }
        if p["container"] != "wav":
            opts["writethumbnail"] = True
            opts["postprocessors"].append({"key": "FFmpegThumbnailsConvertor", "format": "jpg", "when": "before_dl"})
        _tag_options(opts, opts["postprocessors"], p["container"])
        reason = "aucun résultat sur YouTube"
        pick_source = son.get("pick_source") or "youtube"
        # Deezer / Qobuz (compte réglé) : le morceau choisi, sinon le premier trouvé par son nom.
        # Pas trouvé ou refusé : YouTube prend le relais (sauf si un morceau précis a été choisi).
        rip_source = pick_source if son.get("video_id") and pick_source != "youtube" else (
            p.get("source") if not son.get("video_id") and p.get("source") in ("deezer", "qobuz") else None)
        if rip_source:
            if son.get("video_id"):
                rip_url = (f"https://www.deezer.com/track/{son['video_id']}" if rip_source == "deezer"
                           else f"https://open.qobuz.com/track/{son['video_id']}")
            else:
                job.update(step=f"{index + 1}/{total} · {son['query']} · {_SITE_NAMES[rip_source]}")
                rip_url = _source_track_url(rip_source, query)
            if rip_url:
                try:
                    _fetch_streamrip(job, {"container": p["container"], "mode": "audio"}, rip_url, target,
                                     index, total, rip_source)
                    media = _media_file(target)
                    if media:
                        found[son["id"]] = media
                except JobCancelled:
                    raise
                except Exception as exc:
                    if job["_cancel"]:
                        raise JobCancelled()
                    reason = _humanize_error(exc)
                    if _SITE_NAMES[rip_source] not in reason:
                        reason = f"{_SITE_NAMES[rip_source]} : {reason}"
                    for leftover in target.iterdir():
                        if leftover.is_file():
                            leftover.unlink(missing_ok=True)
            elif son.get("video_id"):
                reason = f"{_SITE_NAMES[rip_source]} : morceau introuvable"
        if son["id"] in found or (rip_source and son.get("video_id")):
            if son["id"] not in found:
                missing[son["id"]] = f"le morceau choisi n'a pas pu être téléchargé ({reason})"
            job.update(found=len(found), missing=len(missing))
            continue
        try:
            urls = ([f"https://www.youtube.com/watch?v={son['video_id']}"] if son.get("video_id")
                    else _search_son(query, studio=p.get("studio", True)))
            for url in urls:
                try:
                    def run(ydl, url=url):
                        ydl.add_post_processor(_FileTags(ydl, music=True), when="pre_process")
                        if opts.get("writethumbnail"):
                            ydl.add_post_processor(_CoverArt(ydl), when="post_process")
                        ydl.extract_info(url, download=True)

                    _run_ytdlp(opts, run, clean=target)
                    if p["container"] == "aiff":
                        _wav_to_aiff(target)
                    media = _media_file(target)
                    _auto_album(media, None)
                    if media:
                        found[son["id"]] = media
                        break
                except Exception as exc:
                    if job["_cancel"]:
                        raise JobCancelled()
                    reason = _humanize_error(exc)
                    for leftover in target.iterdir():
                        leftover.unlink(missing_ok=True)
        except JobCancelled:
            raise
        except Exception as exc:
            if job["_cancel"]:
                raise JobCancelled()
            reason = _humanize_error(exc)
        if son["id"] not in found:
            # Vidéo choisie à la main qui échoue : on le dit, sinon on croirait le choix ignoré
            missing[son["id"]] = (f"la vidéo choisie n'a pas pu être téléchargée ({reason})"
                                  if son.get("video_id") else reason)
        job.update(found=len(found), missing=len(missing))

    if job["_cancel"]:
        raise JobCancelled()

    # Les sons trouvés quittent la liste (ils sont dans le zip) : il ne reste que ceux à revoir, avec la
    # raison. Un son retouché pendant la recherche (autre choix, autre titre) reste, sans vieille raison.
    used = {s["id"]: (s.get("video_id"), s["query"]) for s in sons}
    with SONS_LOCK:
        kept = []
        for son in _load_sons():
            if used.get(son["id"]) == ((son.get("pick") or {}).get("id"), son["query"]):
                if son["id"] in found:
                    continue
                if son["id"] in missing:
                    son["note"] = missing[son["id"]]
            kept.append(son)
        _save_sons(kept)

    if not found:
        raise RuntimeError("Aucun son trouvé.")

    job.update(status="converting", step=None, speed=None)
    stamp = time.strftime("%Y-%m-%d %Hh%M", time.localtime(job["created"]))
    zip_path = job_dir / f"Liste de sons {stamp}.zip"
    used = set()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED) as zf:  # MP3 déjà compressé
        for media in found.values():
            name, n = media.name, 2
            while name.casefold() in used:
                name = f"{media.stem} ({n}){media.suffix}"
                n += 1
            used.add(name.casefold())
            zf.write(media, name)
    shutil.rmtree(work, ignore_errors=True)

    count = len(found)
    job["title"] = f"Liste de sons · {count} titre{'s' if count > 1 else ''}"
    job["filename"] = zip_path.name
    job["step"] = None
    _write_meta(job_dir, {
        "status": "done",
        "kind": "sons",
        "title": job["title"],
        "count": count,
        "created": job["created"],
    })
