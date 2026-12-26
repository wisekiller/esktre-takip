"""Windows x64 derlemesi. Depo kökünde python -B app/windows/build.py çalıştırılır."""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile

SRC = Path(__file__).resolve().parent
ROOT = SRC.parents[1]
BUILD = ROOT / ".venv/win120"
PY = "python-3.14.11-embed-amd64.zip"
MODEL = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/"
CSC = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
EXE = BUILD / "Ekstre-Takip-Kurulum.exe"
REQUIREMENTS = ROOT / "app/requirements.txt"
WEASYPRINT = "70.0"
WINDOWS_PINS = ("tesserocr==2.13.0", "colorama==0.4.6", "tzlocal==5.4.5")


def windows_requirements():
    # Gömülü çalışma ortamı PDFium ve tesserocr ile birlikte dağıtılır.
    common = [
        line
        for line in REQUIREMENTS.read_text(encoding="utf8").splitlines()
        if line.partition("==")[0].strip().lower() not in {"pdf2image", "pytesseract"}
    ]
    return "\n".join([*common, *WINDOWS_PINS, ""]).encode()


def include_pango(out, archive):
    # Resmi onedir dağıtımından yalnızca yerel dizgi kitaplıklarını al.
    prefix = "onedir/weasyprint/_internal/"
    with ZipFile(archive) as bundle:
        out.writestr("runtime/pango/LICENSE", bundle.read("LICENSE"))
        for name in bundle.namelist():
            if not name.startswith(prefix) or name.endswith("/"):
                continue
            rel = name[len(prefix) :]
            if rel.startswith(("libssl-", "libcrypto-")):
                continue
            if (
                rel.startswith("etc/fonts/")
                or rel == "zlib1.dll"
                or (rel.startswith("lib") and rel.endswith(".dll") and "/" not in rel)
            ):
                out.writestr("runtime/pango/" + rel, bundle.read(name))


def fetch(name, url, digest):
    path = BUILD / name
    if not path.is_file():
        with urlopen(url + name, timeout=90) as r:
            data = r.read(32 * 1024**2)
        if hashlib.sha256(data).hexdigest() != digest:
            raise RuntimeError("İndirme doğrulanamadı: " + name)
        path.write_bytes(data)
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise RuntimeError("Özet eşleşmedi: " + name)
    return path


def compile_app(source, output, icon, metadata, *extras):
    subprocess.run(
        [
            str(CSC),
            "/nologo",
            "/optimize+",
            "/platform:x64",
            "/codepage:65001",
            "/win32icon:" + str(icon),
            "/out:" + str(output),
            *extras,
            str(metadata),
            str(SRC / source),
        ],
        check=True,
        cwd=BUILD,
    )


def _include_application(out, pins):
    tracked = (
        subprocess.check_output(["git", "ls-files", "-z", "app"], cwd=ROOT).decode().split("\0")
    )
    # Sürümlü vendor klasörleri Git dizinine eklenmeden de yerel paketi doğrula.
    files = {
        ROOT / name for name in tracked if name and not name.startswith("app/ui/vendor/bootstrap")
    } | set(SRC.glob("*.py"))
    vendor = ROOT / "app/ui/vendor"
    files.update(
        vendor / "bootstrap-5.3.9" / name
        for name in (
            "bootstrap.min.css",
            "bootstrap.bundle.min.js",
            "LICENSE",
            "LICENSE.popper",
        )
    )
    files.update(
        vendor / "bootstrap-icons-1.13.2" / name
        for name in (
            "bootstrap-icons.min.css",
            "fonts/bootstrap-icons.woff",
            "fonts/bootstrap-icons.woff2",
            "LICENSE",
        )
    )
    files.discard(REQUIREMENTS)
    out.writestr("app/requirements.txt", pins)
    files.update({ROOT / "app/mail/render.py", ROOT / "app/core/console_style.py"})
    files.update(
        {
            ROOT / "app/ui/partials/card_history.html",
            ROOT / "app/ui/js/dashboard/card_history.js",
            ROOT / "app/ui/js/money.js",
            ROOT / "app/ui/js/toast.js",
        }
    )
    files.update(
        {
            ROOT / "app/core/defaults.py",
            ROOT / "app/core/log_store.py",
            ROOT / "app/core/log_diagnostics.py",
            ROOT / "app/core/system_log.py",
            ROOT / "app/persistence/log_maintenance.py",
            ROOT / "app/persistence/account_deletion.py",
            ROOT / "app/ui/js/dashboard/managed_users.js",
            ROOT / "app/ui/js/dashboard/modals.js",
            ROOT / "app/persistence/activity_events.py",
            ROOT / "app/web/routes/logs.py",
            ROOT / "app/ui/partials/logs.html",
            ROOT / "app/ui/partials/filter_menu.html",
            ROOT / "app/ui/js/dashboard/filter_menu.js",
            ROOT / "app/ui/css/logs.css",
            ROOT / "app/ui/js/dashboard/logs.js",
            ROOT / "app/defaults/settings.json",
            ROOT / "app/web/application.py",
            ROOT / "app/web/unavailable.py",
            ROOT / "app/ui/missing_defaults.html",
        }
    )
    files.update(
        ROOT / "app/persistence/seeds" / name for name in ("banks.sql", "shared_card_brands.sql")
    )
    out.write(ROOT / "LICENSE", "app/LICENSE")
    for path in sorted(files):
        if path.suffix == ".cs" or path == Path(__file__).resolve():
            continue
        if (
            path.is_symlink()
            or path.name.startswith(".env")
            or path.suffix.lower() in (".pdf", ".db", ".sqlite")
        ):
            raise RuntimeError("Geçersiz uygulama girdisi")
        out.write(path, path.relative_to(ROOT).as_posix())
    out.write(ROOT / ".env.example", ".env.example")


def main():
    if subprocess.run(
        [sys.executable, "-I", "-B", ROOT / "app/core/defaults.py"], check=False
    ).returncode:
        sys.exit(1)
    BUILD.mkdir(parents=True, exist_ok=True)
    runtime = fetch(
        PY,
        "https://www.python.org/ftp/python/3.14.11/",
        "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964",
    )
    model = fetch(
        "tur.traineddata", MODEL, "7393381111e1152420fc4092cb44eef4237580d21b92bf30d7d221aad192c6b7"
    )
    license_file = fetch(
        "LICENSE", MODEL, "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
    )
    version = re.fullmatch(
        r'VERSION = "(\d+\.\d+\.\d+)"', (ROOT / "app/version.py").read_text().strip()
    )[1]
    if f"weasyprint=={WEASYPRINT}" not in REQUIREMENTS.read_text().splitlines():
        raise RuntimeError("Windows dizgi paketi ile WeasyPrint sürümü eşleşmiyor.")
    pango = fetch(
        "weasyprint-windows-onedir.zip",
        f"https://github.com/Kozea/WeasyPrint/releases/download/v{WEASYPRINT}/",
        "ab1151f210b4e6bb7aa7a79e91a67e8ddb760094c107bfda55241b6aaefe7d53",
    )
    pins = windows_requirements()
    digest = hashlib.sha256(PY.encode() + b"\0" + pins).hexdigest()[:12]
    packages = BUILD / ("packages-" + digest)
    if not packages.exists():
        with tempfile.TemporaryDirectory(dir=BUILD) as temp:
            target = Path(temp) / "packages"
            requirements = Path(temp) / "requirements.txt"
            requirements.write_bytes(pins)
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "--only-binary=:all:",
                    "--platform",
                    "win_amd64",
                    "--implementation",
                    "cp",
                    "--python-version",
                    "3.14",
                    "--abi",
                    "cp314",
                    "--target",
                    str(target),
                    "--no-compile",
                    "-r",
                    str(requirements),
                ],
                check=True,
            )
            target.rename(packages)
    icon = BUILD / "credit.ico"
    with tempfile.TemporaryDirectory(dir=BUILD) as temp:
        with ZipFile(runtime) as py:
            py.extractall(temp)
        (Path(temp) / "python314._pth").write_text(f"python314.zip\n.\n../{packages.name}\n")
        subprocess.run(
            [
                str(Path(temp) / "python.exe"),
                "-B",
                "-c",
                (
                    "import sys,tesserocr,pypdfium2,fastapi,cryptography; from PIL import Image; "
                    "Image.open(sys.argv[1]).convert('RGBA').resize((256,256)).save(sys.argv[2],format='ICO')"
                ),
                str(ROOT / "app/ui/images/credit.png"),
                str(icon),
            ],
            check=True,
        )
    metadata = BUILD / "Version.cs"
    metadata.write_text(
        '[assembly:System.Reflection.AssemblyVersion("' + version + '.0")]\n'
        '[assembly:System.Reflection.AssemblyProduct("Ekstre Takip")]\n',
        encoding="utf8",
    )
    tray = BUILD / "EkstreTakip.exe"
    # Kurulu runtime veya app silinse bile bakım açılabilsin.
    maintenance = BUILD / "maintenance.zip"
    shutil.copyfile(runtime, maintenance)
    with ZipFile(maintenance, "a", ZIP_DEFLATED) as bundle:
        bundle.write(SRC / "manage.py", "manage.py")
        bundle.write(ROOT / "app/core/console_style.py", "console_style.py")
    compile_app(
        "Tray.cs",
        tray,
        icon,
        metadata,
        "/target:winexe",
        "/r:System.Windows.Forms.dll",
        "/r:System.Drawing.dll",
        "/r:Microsoft.CSharp.dll",
        "/r:System.IO.Compression.dll",
        "/r:System.IO.Compression.FileSystem.dll",
        "/resource:" + str(maintenance) + ",maintenance",
    )
    payload = BUILD / "payload.zip"
    with ZipFile(payload, "w", ZIP_DEFLATED, compresslevel=6) as out:
        with ZipFile(runtime) as py:
            for name in py.namelist():
                if not name.endswith("._pth"):
                    out.writestr("runtime/" + name, py.read(name))
        out.writestr("runtime/python314._pth", "python314.zip\n.\npackages\n..\n")
        include_pango(out, pango)
        for path in sorted(packages.rglob("*")):
            if (
                path.is_file()
                and "__pycache__" not in path.parts
                and path.suffix != ".pyc"
                and path.relative_to(packages).parts[0] != "bin"
            ):
                out.write(path, "runtime/packages/" + path.relative_to(packages).as_posix())
        out.write(model, "runtime/tessdata/tur.traineddata")
        out.write(license_file, "runtime/tessdata/LICENSE")
        _include_application(out, pins)
        out.write(tray, tray.name)
    compile_app(
        "Setup.cs",
        EXE,
        icon,
        metadata,
        "/target:exe",
        "/r:System.IO.Compression.dll",
        "/r:System.IO.Compression.FileSystem.dll",
        "/resource:" + str(payload) + ",bundle",
    )
    print(EXE, EXE.stat().st_size, hashlib.sha256(EXE.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
