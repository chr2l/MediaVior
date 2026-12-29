# Recette PyInstaller de l'appli prête à installer (Windows, Mac, Linux).
# Lancer depuis la racine du dépôt, après packaging/prepare.py :
#     pyinstaller --noconfirm packaging/mediavior.spec
import json
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent
APP = ROOT / "app"
BUILD = ROOT / "build"
ICONS = APP / "static" / "icons"
IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"

datas = [
    (str(APP / "templates"), "templates"),  # main.py les cherche à côté de lui
    (str(APP / "static"), "static"),
    (str(ROOT / "extension"), "extension"),  # extension de navigateur, copiée par l'appli
    (str(ROOT / "PROMPT.md"), "."),
    (str(ROOT / "PROMPT.en.md"), "."),
    (str(BUILD / "build.json"), "."),
]
datas += collect_data_files("certifi") + collect_data_files("yt_dlp_ejs")
binaries = [(str(p), "bin") for p in sorted((BUILD / "bin").iterdir())]
hiddenimports = (
    ["main", "jumelage", "version_dev", "websockets.asyncio.client"]
    + collect_submodules("uvicorn")
    + collect_submodules("yt_dlp")
    + collect_submodules("yt_dlp_ejs")
    + collect_submodules("aiortc")
)

if IS_WIN:  # fenêtre propre à MediaVior (pywebview + WebView2) : DLL et modules de pywebview
    datas += collect_data_files("webview")
    hiddenimports += collect_submodules("webview.platforms") + ["clr"]
if IS_MAC:  # fenêtre propre à MediaVior (pywebview + WebKit) : vraie appli dans le Dock
    datas += collect_data_files("webview")
    hiddenimports += ["webview.platforms.cocoa", "objc", "AppKit", "Foundation", "WebKit", "Quartz",
                      "Security", "UniformTypeIdentifiers", "PyObjCTools.AppHelper"]
if not IS_WIN and not IS_MAC:  # Linux : fenêtre propre (pywebview + Qt WebEngine, Chromium inclus)
    datas += collect_data_files("webview")
    hiddenimports += ["webview.platforms.qt", "qtpy", "PyQt6.QtCore", "PyQt6.QtGui",
                      "PyQt6.QtWidgets", "PyQt6.QtNetwork", "PyQt6.QtWebChannel",
                      "PyQt6.QtWebEngineCore", "PyQt6.QtWebEngineWidgets"]

a = Analysis(
    [str(ROOT / "mediavior.py")],
    pathex=[str(APP)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    # Une seule version de Qt (PyQt6, Linux) : qtpy cite aussi les autres
    excludes=["tkinter", "matplotlib", "numpy.tests", "PyQt5", "PySide2", "PySide6"],
)
if not IS_WIN and not IS_MAC:
    # Linux : Qt WebEngine entraîne tout Qt Quick (QML, 3D, multimédia…), inutile pour une
    # simple fenêtre : on l'enlève (plusieurs centaines de Mo en moins).
    USELESS = ("/qml/", "Quick3D", "QuickControls2", "QuickDialogs2", "QuickTemplates2",
               "QuickParticles", "QuickTimeline", "QuickVectorImage", "QuickTest", "QuickEffects",
               "QuickLayouts", "QuickShapes", "Multimedia", "SpatialAudio", "Sensors", "SerialPort",
               "RemoteObjects", "TextToSpeech", "StateMachine", "ShaderTools", "Qt6Test",
               "WebEngineQuick", "WebChannelQuick", "PositioningQuick", "WebSockets")

    def useful(entry):
        name = entry[0].replace("\\", "/")
        if "Qt6" not in name:
            return True
        if "/translations/" in name and name.endswith(".qm"):
            return False  # traductions des boutons de Qt (ceux de WebEngine, .pak, restent)
        return not any(word in name for word in USELESS)
    a.binaries = [e for e in a.binaries if useful(e)]
    a.datas = [e for e in a.datas if useful(e)]
pyz = PYZ(a.pure)

# Fiche « Propriétés > Détails » de MediaVior.exe (nom, version, éditeur) : un programme
# sans cette fiche paraît plus suspect aux antivirus.
version_file = None
if IS_WIN:
    v = json.loads((BUILD / "build.json").read_text())["version"]
    nums = tuple((list(int(x) for x in v.split(".") if x.isdigit()) + [0, 0, 0, 0])[:4])
    (BUILD / "version.txt").write_text(f'''VSVersionInfo(
  ffi=FixedFileInfo(filevers={nums}, prodvers={nums}),
  kids=[StringFileInfo([StringTable('040C04B0', [
    StringStruct('CompanyName', 'MediaVior (projet libre)'),
    StringStruct('FileDescription', 'MediaVior'),
    StringStruct('FileVersion', '{v}'),
    StringStruct('InternalName', 'MediaVior'),
    StringStruct('LegalCopyright', 'Licence AGPL-3.0'),
    StringStruct('OriginalFilename', 'MediaVior.exe'),
    StringStruct('ProductName', 'MediaVior'),
    StringStruct('ProductVersion', '{v}')])]),
    VarFileInfo([VarStruct('Translation', [0x040C, 1200])])])
''', encoding="utf-8")
    version_file = str(BUILD / "version.txt")
icon = str(ICONS / ("mediavior.ico" if IS_WIN else "icon-512.png"))
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MediaVior",
    console=False,  # pas de fenêtre noire : l'appli s'ouvre dans le navigateur
    icon=icon,
    version=version_file,
    upx=False,  # fichiers compressés par UPX = souvent pris pour des virus
)
coll = COLLECT(exe, a.binaries, a.datas, upx=False, name="MediaVior")
if IS_MAC:
    app = BUNDLE(
        coll,
        name="MediaVior.app",
        icon=icon,
        bundle_identifier="io.github.chr2l.mediavior",
        info_plist={
            "CFBundleDisplayName": "MediaVior",
            "CFBundleShortVersionString": json.loads((BUILD / "build.json").read_text())["version"],
            "LSMinimumSystemVersion": "11.0",
            "NSHighResolutionCapable": True,
        },
    )
