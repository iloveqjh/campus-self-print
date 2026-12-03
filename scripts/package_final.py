"""Build the Windows school distribution with its offline dependencies."""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
from pathlib import Path
import re
import zipfile

from package_candidate import ROOT, ROOT_FILES, SKIP_DIRS, allowed
from update_school import OLEFILE_WHEEL, OLEFILE_WHEEL_HASH


FOLDER = "campus-print-1.0.0-school"
ARCHIVE = "校园自助打印_1.0.0_学校现场成品.zip"
UPGRADE = "学校现场扫码打印_安卓选文件与配色更新包.zip"
UPGRADE_HASH = "95eff60fd15f479562d3c761960f8bb9c2f34e4c48dd9de709f5841f80ce02cc"
SUMATRA_HASH = "719f689b34f47be8ca105ce8484948474dafde0e106bab599e4a89326070c3d0"
LIBREOFFICE_HASH = "0e6918c273eabbdbbd800ee0dacbbf130a14c13c2e4cec861b06dd59e015bf94"
PYTHON_INSTALLER = "Python-3.14.10-amd64.exe"
OFFICE_INSTALLER = "LibreOffice_26.8.3_Win_x86-64.msi"

INSTALL_LAUNCHER = r"""@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto use_existing
where py >nul 2>nul
if not errorlevel 1 (
  for %%V in (3.14 3.13 3.12) do (
    py -%%V -c "import platform,sys; sys.exit(platform.machine().lower() != 'amd64')" >nul 2>nul
    if not errorlevel 1 (
      set "CAMPUS_PY_VERSION=%%V"
      goto use_launcher
    )
  )
)
where python >nul 2>nul
if not errorlevel 1 (
  python -c "import platform,sys; sys.exit(not ((3,12) <= sys.version_info[:2] <= (3,14) and platform.machine().lower() == 'amd64'))" >nul 2>nul
  if not errorlevel 1 goto use_python
)
echo 请先打开 dependencies 文件夹，运行 Python-3.14.10-amd64.exe。
echo 安装时勾选 Add python.exe to PATH，完成后重新双击此文件。
pause
exit /b 1

:use_existing
".venv\Scripts\python.exe" -X utf8 "scripts\setup_demo.py" %*
goto finished
:use_launcher
py -%CAMPUS_PY_VERSION% -X utf8 "scripts\setup_demo.py" %*
goto finished
:use_python
python -X utf8 "scripts\setup_demo.py" %*
:finished
set "CAMPUS_SETUP_EXIT=%ERRORLEVEL%"
pause
exit /b %CAMPUS_SETUP_EXIT%
"""

THIRD_PARTY = """Bundled Windows components
Python 3.14.10 — Python Software Foundation License
Release, source and license: https://www.python.org/downloads/release/python-31410/
License text: https://docs.python.org/3.14/license.html

LibreOffice 26.8.3 (The Document Foundation) — MPL 2.0 and bundled component licenses
Source and binaries: https://www.libreoffice.org/download-other/
Exact source tag: https://github.com/LibreOffice/core/tree/libreoffice-26.8.3.1
Terms and acknowledgments: https://www.libreoffice.org/licenses/
See the installed product's LICENSE files for its included components.

SumatraPDF 3.6.1 — GNU GPL v3
Source release and original license: https://github.com/sumatrapdfreader/sumatrapdf/releases/tag/3.6.1rel
Source download instructions: https://www.sumatrapdfreader.org/docs/Source-code-downloads

Python runtime wheels are the original PyPI distributions. Each wheel includes
its license information; the installed versions are listed in offline-requirements.txt.
The Windows printer driver is supplied separately by the school or device vendor.
"""


def sha256(data: Path | bytes) -> str:
    if isinstance(data, bytes):
        return hashlib.sha256(data).hexdigest()
    with data.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_input(file: Path, expected: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", expected) or sha256(file) != expected:
        raise ValueError(f"安装介质校验失败：{file.name}")


def source_entries() -> dict[str, Path]:
    entries = {name: ROOT / name for name in ROOT_FILES}
    for directory in ("backend", "agent", "frontend", "scripts", "docs", "samples"):
        for file in (ROOT / directory).rglob("*"):
            relative = file.relative_to(ROOT)
            if not file.is_file() or file.is_symlink() or any(part in SKIP_DIRS for part in relative.parts):
                continue
            if not allowed(relative) or file.name in {".env", ".local.env"}:
                continue
            if file.suffix not in {".pyc", ".pyo", ".log", ".sqlite3", ".db", ".tsbuildinfo"}:
                entries[relative.as_posix()] = file
    for required in ("frontend/dist/index.html", "frontend/src/ThemePicker.vue", "backend/app/uploads.py", "docs/final-school-start.txt"):
        if required not in entries:
            raise ValueError(f"请先准备最后一版文件：{required}")
    return entries


def verify_private_values(entries: dict[str, Path]) -> None:
    local_config = ROOT / ".local.env"
    if not local_config.is_file():
        return
    secrets = []
    secret_names = {"ADMIN_TOKEN", "AGENT_TOKEN", "PRINT_TRIAL_AGENT_TOKEN", "PRINT_HOST_BRIDGE_TOKEN", "PRINT_MINI_WECHAT_APP_SECRET"}
    for line in local_config.read_text(encoding="utf-8-sig").splitlines():
        name, _, value = line.partition("=")
        if name.strip() in secret_names and len(value.strip()) >= 16:
            secrets.append(value.strip().encode())
    if secrets:
        for file in entries.values():
            payload = file.read_bytes()
            if any(secret in payload for secret in secrets):
                raise ValueError("交付文件包含本地私有配置值。")


def offline_wheels(directories: list[Path]) -> tuple[dict[str, Path], bytes]:
    entries: dict[str, Path] = {}
    locks: dict[tuple[str, str], set[str]] = defaultdict(set)
    for directory in directories:
        for wheel in directory.glob("*.whl"):
            previous = entries.get(wheel.name)
            digest = sha256(wheel)
            if previous is not None and sha256(previous) != digest:
                raise ValueError(f"组件内容不一致：{wheel.name}")
            package, version, _ = wheel.name.split("-", 2)
            locks[(package, version)].add(digest)
            entries[wheel.name] = wheel
    for component in ("pillow", "pydantic_core", "cffi"):
        for python in ("312", "313", "314"):
            if not any(name.casefold().startswith(component + "-") and f"-cp{python}-cp{python}-win_amd64.whl" in name for name in entries):
                raise ValueError(f"缺少 {component} 的 Windows x64 Python {python} 组件。")
    if OLEFILE_WHEEL not in entries or sha256(entries[OLEFILE_WHEEL]) != OLEFILE_WHEEL_HASH:
        raise ValueError("缺少经校验的旧版 Word 离线组件。")
    if len({package for package, _ in locks}) != len(locks):
        raise ValueError("离线组件存在多套版本。")
    locked = "".join(
        f"{package}=={version} " + " ".join(f"--hash=sha256:{digest}" for digest in sorted(digests)) + "\n"
        for (package, version), digests in sorted(locks.items())
    )
    return {f"dependencies/wheels/{name}": wheel for name, wheel in entries.items()}, locked.encode()


def crlf(content: str) -> bytes:
    return content.replace("\r\n", "\n").replace("\n", "\r\n").encode()


def build(args) -> Path:
    upgrade = ROOT.parent / "实机联调" / UPGRADE
    verify_input(upgrade, UPGRADE_HASH)
    verify_input(args.python, args.python_sha256)
    verify_input(args.libreoffice, LIBREOFFICE_HASH)
    verify_input(args.sumatra, SUMATRA_HASH)
    entries = source_entries()
    verify_private_values(entries)
    wheels, offline_lock = offline_wheels(args.wheel_dir)
    launcher = (ROOT / "启动学校试印.cmd").read_text(encoding="utf-8")
    launch_command = "--launch --school-trial --open %*"
    if launch_command not in launcher:
        raise ValueError("未识别到学校打印启动命令。")
    old_notices = (ROOT / "THIRD_PARTY_NOTICES.txt").read_text(encoding="utf-8")
    old_notices = old_notices.split("\n", 3)[3]
    payload: dict[str, Path | bytes] = {
        **entries,
        **wheels,
        "00_先读我.txt": ROOT / "docs" / "final-school-start.txt",
        "SCHOOL_RELEASE": b"1.0.0\n",
        "首次安装.cmd": crlf(INSTALL_LAUNCHER),
        "启动学校现场打印.cmd": crlf(launcher.replace(launch_command, "--launch --school-trial --open --port 8011 %*")),
        "THIRD_PARTY_NOTICES.txt": (THIRD_PARTY + "\n" + old_notices).encode(),
        "dependencies/offline-requirements.txt": offline_lock,
        f"dependencies/{PYTHON_INSTALLER}": args.python,
        f"dependencies/{OFFICE_INSTALLER}": args.libreoffice,
        "tools/SumatraPDF.exe": args.sumatra,
        f"现有学校电脑升级/{UPGRADE}": upgrade,
    }
    for name in ("LibreOffice-LICENSE.html", "LibreOffice-license.txt", "LibreOffice-NOTICE", "Python-LICENSE.txt",
                 "SumatraPDF-AUTHORS.txt", "SumatraPDF-COPYING.BSD.txt", "SumatraPDF-COPYING.txt"):
        notice = args.licenses / name
        if not notice.is_file() or not notice.stat().st_size:
            raise ValueError(f"缺少第三方许可文件：{name}")
        payload[f"dependencies/licenses/{name}"] = notice
    names = {name: sha256(value) for name, value in payload.items()}
    payload["SHA256SUMS.txt"] = "".join(f"{digest}  {name}\n" for name, digest in sorted(names.items())).encode()

    args.output.mkdir(exist_ok=True, parents=True)
    archive = args.output / ARCHIVE
    staging = archive.with_suffix(".zip.part")
    with zipfile.ZipFile(staging, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as package:
        for name, source in sorted(payload.items()):
            target = f"{FOLDER}/{name}"
            if isinstance(source, bytes):
                package.writestr(target, source)
            else:
                compress = zipfile.ZIP_STORED if source.suffix.lower() in {".msi", ".whl", ".zip"} else zipfile.ZIP_DEFLATED
                package.write(source, target, compress_type=compress)
    with zipfile.ZipFile(staging) as package:
        if len(package.namelist()) != len(payload) or package.testzip() is not None:
            raise ValueError("成品 ZIP 校验失败。")
    staging.replace(archive)
    (args.output / "SHA256SUMS.txt").write_text(f"{sha256(archive)}  {archive.name}\n", encoding="utf-8")
    print(f"已生成 {len(payload)} 项交付内容，压缩包 {archive.stat().st_size:,} 字节。")
    print(archive)
    return archive


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", required=True, type=Path)
    parser.add_argument("--python-sha256", required=True)
    parser.add_argument("--libreoffice", required=True, type=Path)
    parser.add_argument("--sumatra", required=True, type=Path)
    parser.add_argument("--licenses", required=True, type=Path)
    parser.add_argument("--wheel-dir", action="append", required=True, type=Path)
    parser.add_argument("--output", type=Path, default=ROOT.parent / "成品交付")
    build(parser.parse_args())


if __name__ == "__main__":
    main()
