"""Construit la vitrine statique de MediaVior (dossier site/) pour Cloudflare Pages.

Même page que la vitrine de l'appli (app/templates/vitrine.html) et mêmes mentions
(legal.html), sans serveur. Commande de build Pages :
    pip install jinja2 && python3 packaging/site_statique.py
"""
import shutil
import time
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

RACINE = Path(__file__).resolve().parent.parent
SORTIE = RACINE / "site"
CONTEXTE = {
    "v": str(int(time.time())),
    "github": "https://github.com/chr2l/MediaVior",
    "apercu_url": None,
    "telephone_url": "https://mediavior-tel.elie.place",
    "local": False,
}

shutil.rmtree(SORTIE, ignore_errors=True)
shutil.copytree(RACINE / "app" / "static", SORTIE / "static")
env = Environment(loader=FileSystemLoader(RACINE / "app" / "templates"), autoescape=True)
for gabarit, fichier in (("vitrine.html", "index.html"), ("legal.html", "legal.html")):
    (SORTIE / fichier).write_text(env.get_template(gabarit).render(**CONTEXTE), encoding="utf-8")
print("site/ prêt :", sorted(p.name for p in SORTIE.iterdir()))
