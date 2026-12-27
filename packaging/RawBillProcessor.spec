# PyInstaller specification for the Windows GUI program: a folder holding RawBillProcessor.exe and its
# libraries (dist/RawBillProcessor/), which the MSI installs. A single-file exe would unpack ~280 MB into a
# temporary folder on every launch, which is what made the window slow to open.
# Build with: poetry run pyinstaller --clean --noconfirm packaging/RawBillProcessor.spec
import fnmatch
import os

block_cipher = None

datas: list[tuple[str, str]] = [("../LICENSE", ".")]
binaries: list[tuple[str, str]] = []
hiddenimports: list[str] = []

# PyInstaller bundles everything the program can reach by import, including optional and test-only imports,
# so the default bundle carries development tools and Qt parts the app never uses. Anything excluded here must
# really be unused: `RawBillProcessor.exe --selftest` (run by scripts/build_gui.ps1) fails the build if not.
EXCLUDED_MODULES = [
    "pandas.io.formats.style",
    "pandas.io.formats.style_render",
    # development tools, reached through optional imports. (pandas._testing must stay: `import pandas`
    # itself imports pandas.testing, which imports it.)
    "pytest", "_pytest", "mypy", "mypyc", "setuptools", "pkg_resources",
    "numpy.testing", "numpy.f2py",
    # Qt modules for QML, PDF viewing, OpenGL, SVG and networking: the app is Qt Widgets only
    "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtQuickWidgets", "PySide6.QtPdf", "PySide6.QtPdfWidgets",
    "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets", "PySide6.QtSvg", "PySide6.QtSvgWidgets", "PySide6.QtNetwork",
]

# Files the app never loads, matched (lower case, "/" separators) on their path inside the bundle.
UNUSED_FILES = [
    # PySide6: the software OpenGL renderer; the Qt libraries and plugins for the modules excluded above and
    # for the on-screen keyboard; Qt's own translations (the app has its own texts and installs no translator).
    # The image-format plugins for jpeg, tiff, webp and the like are kept: the review screen previews them.
    "pyside6/opengl32sw.dll",
    "pyside6/translations/*",
    "pyside6/qt6quick*", "pyside6/qt6qml*", "pyside6/qt6pdf*", "pyside6/qt6opengl*", "pyside6/qt6svg*",
    "pyside6/qt6network*", "pyside6/qt6virtualkeyboard*", "pyside6/qml/*",
    "pyside6/plugins/imageformats/qpdf*", "pyside6/plugins/imageformats/qsvg*",
    "pyside6/plugins/iconengines/*", "pyside6/plugins/networkinformation/*", "pyside6/plugins/tls/*",
    "pyside6/plugins/platforminputcontexts/*virtualkeyboard*",
    # pymupdf: layout-analysis models and C++ development files. The app only reads page text and renders pages.
    "pymupdf/layout/resources/*", "pymupdf/mupdf-devel/*",
]

analysis = Analysis(
    ["../src/gst_auto/gui.py"],
    pathex=["../src"],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDED_MODULES,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)


def _is_unused(entry: tuple[str, str, str]) -> bool:
    name = entry[0].replace("\\", "/").lower()
    return any(fnmatch.fnmatch(name, pattern) for pattern in UNUSED_FILES)


_left_out = [entry for entry in [*analysis.binaries, *analysis.datas] if _is_unused(entry)]
analysis.binaries = [entry for entry in analysis.binaries if not _is_unused(entry)]
analysis.datas = [entry for entry in analysis.datas if not _is_unused(entry)]
_left_out_mb = sum(os.path.getsize(entry[1]) for entry in _left_out if os.path.exists(entry[1])) / 1048576
print(f"[spec] left out {len(_left_out)} unused files ({_left_out_mb:.1f} MB unpacked)")

pyz = PYZ(analysis.pure, analysis.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,  # the libraries go beside the exe (see COLLECT), not inside it
    name="RawBillProcessor",
    version="version_info.txt",
    icon="DhuruvahApps.ico",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_tracebacks=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name="RawBillProcessor",
)
