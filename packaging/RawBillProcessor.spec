# PyInstaller specification for a single-file Windows GUI executable.
# Build with: poetry run pyinstaller --clean --noconfirm packaging/RawBillProcessor.spec
block_cipher = None

datas: list[tuple[str, str]] = [("../LICENSE", ".")]
binaries: list[tuple[str, str]] = []
hiddenimports: list[str] = []

analysis = Analysis(
    ["../src/gst_auto/gui.py"],
    pathex=["../src"],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pandas.io.formats.style",
        "pandas.io.formats.style_render",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(analysis.pure, analysis.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    analysis.scripts,
    analysis.binaries,
    analysis.datas,
    [],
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
