"""Build or apply the in-place update for the installed rc.3 school pilot."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import sysconfig
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.0.0-rc.3"
RELEASE_DIR = f"campus-print-{VERSION}"
SCHOOL_RELEASE_DIR = "campus-print-1.0.0-school"
UPDATE_DIR = "campus-print-school-update"
REQUIREMENTS_PATH = "backend/requirements.txt"
LAUNCH_FILES = {
    "scripts/check_delivery.py", "scripts/start.py", "scripts/stop_demo.py",
    "scripts/school_printer.py", "scripts/diagnose.py", "scripts/setup_demo.py",
    "手机扫码演示.cmd", "停止候选版.cmd", "启动学校试印.cmd",
}
PILLOW_VERSION = "13.0.0"
PILLOW_WHEEL_HASHES = {
    f"pillow-{PILLOW_VERSION}-cp312-cp312-win_amd64.whl": "ff3fe9eb621fbb9db4c4be33ab946f6bac5f98ab50ca8d3260503653656c961b",
    f"pillow-{PILLOW_VERSION}-cp313-cp313-win_amd64.whl": "9dda0788a9932776a75d8bcc020076edc308ce2508b51f6739a45e3158b3fc42",
    f"pillow-{PILLOW_VERSION}-cp314-cp314-win_amd64.whl": "f7cbb7a64e7ec664775195e4f81923bc8a93d9451b963f844e59118f63147a7a",
}
OLEFILE_VERSION = "0.47"
OLEFILE_WHEEL = f"olefile-{OLEFILE_VERSION}-py2.py3-none-any.whl"
OLEFILE_WHEEL_HASH = "543c7da2a7adadf21214938bb79c83ea12b473a4b6ee4ad4bf854e7715e13d1f"
LAUNCHER = f'''@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
set "SCHOOL_ROOT=%USERPROFILE%\\Desktop\\{SCHOOL_RELEASE_DIR}"
if not exist "!SCHOOL_ROOT!\\.venv\\Scripts\\python.exe" set "SCHOOL_ROOT=%USERPROFILE%\\Desktop\\{RELEASE_DIR}"
if not exist "!SCHOOL_ROOT!\\.venv\\Scripts\\python.exe" (
    echo 未在桌面找到现有学校试印版。
    set /p "SCHOOL_ROOT=请输入现有安装文件夹的完整路径，不加引号: "
)
if not exist "!SCHOOL_ROOT!\\.venv\\Scripts\\python.exe" (
    echo 未找到现有安装目录，请核对路径后重试。
    pause
    exit /b 1
)
"!SCHOOL_ROOT!\\.venv\\Scripts\\python.exe" -I -X utf8 "%~dp0update_school.py" apply "!SCHOOL_ROOT!"
set "UPDATE_RESULT=%ERRORLEVEL%"
pause
exit /b %UPDATE_RESULT%
'''


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def payload_path(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if name in LAUNCH_FILES:
        return path
    filename_pattern = r"[A-Za-z0-9_-][A-Za-z0-9_.-]*"
    clean_parts = all(re.fullmatch(filename_pattern, part) for part in path.parts)
    backend_file = path.parts[:2] == ("backend", "app") and len(path.parts) == 3 and path.suffix == ".py"
    frontend_file = path.parts[:2] == ("frontend", "dist") and len(path.parts) >= 3
    if name != path.as_posix() or not clean_parts or not (backend_file or frontend_file or name == REQUIREMENTS_PATH):
        raise ValueError(f"更新包中有不受支持的路径：{name}")
    return path


def installed_hash(original: zipfile.ZipFile, release_dir: str, name: str) -> str | None:
    try:
        return sha256(original.read(f"{release_dir}/{name}"))
    except KeyError:
        return None


def before_hashes(value: str | None | list[str | None]) -> list[str | None]:
    return value if isinstance(value, list) else [value]


def verified_previous_hashes(previous_updates: list[Path], original: zipfile.ZipFile, release_dir: str) -> dict[str, list[str]]:
    verified = {}
    manifest_pattern = re.compile(rf"{re.escape(UPDATE_DIR)}(?:-[a-z0-9-]+)?/manifest\.json")
    for previous in previous_updates:
        with zipfile.ZipFile(previous) as archive:
            manifests = [name for name in archive.namelist() if manifest_pattern.fullmatch(name)]
            if len(manifests) != 1 or archive.testzip() is not None:
                raise ValueError(f"历史更新包校验失败：{previous.name}")
            manifest_name = manifests[0]
            prefix = manifest_name.rsplit("/", 1)[0] + "/"
            manifest = json.loads(archive.read(manifest_name))
            if not isinstance(manifest, dict) or "frontend/dist/index.html" not in manifest:
                raise ValueError(f"历史更新包内容不完整：{previous.name}")
            for name, entry in manifest.items():
                relative = payload_path(name).as_posix()
                declared = before_hashes(entry["before"])
                permitted = [installed_hash(original, release_dir, relative), *verified.get(relative, [])]
                if not declared or any(digest not in permitted for digest in declared):
                    raise ValueError(f"历史更新包与原安装包或更早的更新不匹配：{relative}")
                digest = sha256(archive.read(prefix + "payload/" + relative))
                if entry["after"] != digest:
                    raise ValueError(f"历史更新包文件损坏：{relative}")
                if digest not in permitted:
                    verified.setdefault(relative, []).append(digest)
    return verified


def checked_wheel(path: Path) -> bytes:
    data = path.read_bytes()
    expected = OLEFILE_WHEEL_HASH if path.name == OLEFILE_WHEEL else PILLOW_WHEEL_HASHES.get(path.name)
    if sha256(data) != expected:
        raise ValueError(f"离线组件校验失败：{path.name}")
    return data


def build(
    baseline: Path, output: Path, backend_names: list[str] | None, previous_updates: list[Path],
    pillow_wheels: list[Path], olefile_wheel: Path | None = None, launch_files: list[str] | None = None,
    instructions: Path | None = None,
) -> None:
    if output.resolve() in [path.resolve() for path in (baseline, *previous_updates)]:
        raise ValueError("请为新更新包选择不同于安装包和历史更新包的路径。")
    backend = ROOT / "backend" / "app"
    files = [backend / name for name in backend_names] if backend_names else list(backend.glob("*.py"))
    for name in launch_files or ():
        if name not in LAUNCH_FILES:
            raise ValueError(f"不支持此启动文件：{name}")
        files.append(ROOT.joinpath(*PurePosixPath(name).parts))
    files.extend(path for path in (ROOT / "frontend" / "dist").rglob("*") if path.is_file())
    if ROOT / "frontend" / "dist" / "index.html" not in files:
        raise ValueError("请先构建前端，再打包现场更新。")
    wheels = {path.name: checked_wheel(path) for path in pillow_wheels}
    if olefile_wheel is not None:
        if olefile_wheel.name != OLEFILE_WHEEL:
            raise ValueError(f"请选择 {OLEFILE_WHEEL}。")
        wheels[olefile_wheel.name] = checked_wheel(olefile_wheel)
    if wheels:
        requirements = ROOT / REQUIREMENTS_PATH
        pins = requirements.read_text(encoding="utf-8").lower().splitlines()
        if pillow_wheels and f"pillow=={PILLOW_VERSION}" not in pins:
            raise ValueError("图片转换组件与后端依赖版本不一致。")
        if olefile_wheel is not None and f"olefile=={OLEFILE_VERSION}" not in pins:
            raise ValueError("Word 转换组件与后端依赖版本不一致。")
        files.append(requirements)
    hashes = {}
    payload = {}
    with zipfile.ZipFile(baseline) as original:
        roots = [name for name in (RELEASE_DIR, SCHOOL_RELEASE_DIR) if f"{name}/VERSION" in original.namelist()]
        if len(roots) != 1 or original.read(roots[0] + "/VERSION").decode("utf-8-sig").strip() != VERSION:
            raise ValueError("原始安装包版本不符合此次更新。")
        release_dir = roots[0]
        previous_hashes = verified_previous_hashes(previous_updates, original, release_dir)
        for file in sorted(set(files)):
            name = payload_path(file.relative_to(ROOT).as_posix()).as_posix()
            updated = file.read_bytes()
            stock_hash = installed_hash(original, release_dir, name)
            current_hash = sha256(updated)
            known_hashes = [stock_hash, *previous_hashes.get(name, [])]
            if any(current_hash != digest for digest in known_hashes):
                hashes[name] = {"before": known_hashes if len(known_hashes) > 1 else stock_hash, "after": current_hash}
                payload[name] = updated
    if not hashes or "frontend/dist/index.html" not in hashes:
        raise ValueError("更新未包含新的前端入口，请确认构建使用了此次变更。")

    output.parent.mkdir(parents=True, exist_ok=True)
    bundle_dir = f"{UPDATE_DIR}-{len(previous_updates) + 1}" if previous_updates else UPDATE_DIR
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        archive.writestr(f"{bundle_dir}/更新现场扫码打印.cmd", LAUNCHER.replace("\n", "\r\n"))
        archive.writestr(f"{bundle_dir}/update_school.py", Path(__file__).read_bytes())
        archive.writestr(f"{bundle_dir}/manifest.json", json.dumps(hashes, indent=2, sort_keys=True))
        if instructions or launch_files:
            archive.write(instructions or ROOT / "docs" / "final-school-start.txt", f"{bundle_dir}/先读我.txt")
        if "backend/app/mini_admin.py" in payload:
            archive.write(ROOT / "docs" / "学校小程序接入.md", f"{bundle_dir}/学校小程序接入.md")
        for name, data in payload.items():
            archive.writestr(f"{bundle_dir}/payload/{name}", data)
        for name, data in sorted(wheels.items()):
            archive.writestr(f"{bundle_dir}/wheels/{name}", data, compress_type=zipfile.ZIP_STORED)
    with zipfile.ZipFile(output) as archive:
        if archive.testzip() is not None:
            raise ValueError("生成的更新包校验失败。")
    print(f"已生成 {len(payload)} 个更新文件：{output.resolve()}")
    print(f"SHA256 {sha256(output.read_bytes())}")


@contextmanager
def stopped_installation(root: Path):
    # Match the one-byte lock held by the school launcher while it is running.
    import msvcrt

    with (root / "runtime" / "launcher.lock").open("r+b") as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ValueError("学校试印仍在运行。请在启动窗口按 Ctrl+C，停止后再更新。") from None
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def safe_target(root: Path, name: PurePosixPath) -> Path:
    target = root.joinpath(*name.parts)
    if target.resolve() != target:
        raise ValueError(f"更新目标经过了重定向：{name}")
    return target


def require_trial_installation(original: bytes) -> None:
    values = {}
    for line in original.decode("utf-8-sig").splitlines():
        key, separator, value = line.partition("=")
        if separator and not key.lstrip().startswith("#"):
            values[key.strip()] = value.strip()
    if values.get("WECHAT_PAY_LIVE_ENABLED") == "1":
        raise ValueError("此目录已开启真实收费，请使用经学校批准的收费版更新。")


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".school-update-", delete=False)
    staged = Path(temporary.name)
    try:
        with temporary:
            temporary.write(data)
            temporary.flush()
            os.fsync(temporary.fileno())
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def install_component(root: Path, wheel: Path, module: str, version: str) -> None:
    python = root / ".venv" / "Scripts" / "python.exe"
    if not python.samefile(sys.executable):
        raise ValueError("请使用「更新现场扫码打印.cmd」运行更新，确保使用原安装环境。")
    import_check = [str(python), "-I", "-c",
                    f"import {module}; raise SystemExit({module}.__version__ != {version!r})"]
    if subprocess.run(import_check, capture_output=True, timeout=15).returncode == 0:
        return

    if module == "PIL.Image" and (wheel.name not in PILLOW_WHEEL_HASHES or sysconfig.get_config_var("Py_GIL_DISABLED")):
        raise ValueError("此更新包的图片转换组件适用于 Windows x64 的 Python 3.12、3.13 或 3.14。")
    checked_wheel(wheel)
    result = subprocess.run([
        str(python), "-I", "-X", "utf8", "-m", "pip", "--isolated", "--disable-pip-version-check",
        "install", "--no-index", "--no-deps", "--no-input", str(wheel),
    ], timeout=120)
    if result.returncode != 0 or subprocess.run(import_check, capture_output=True, timeout=15).returncode != 0:
        raise ValueError(f"离线组件安装失败：{wheel.name}。请检查更新包是否完整。")


def apply(target: Path, bundle: Path) -> None:
    root = target.resolve(strict=True)
    if (root / "VERSION").read_text(encoding="utf-8-sig").strip() != VERSION:
        raise ValueError(f"请选择原有的学校试印版 {VERSION} 安装目录。")
    env_file = safe_target(root, PurePosixPath(".local.env"))
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or "frontend/dist/index.html" not in manifest:
        raise ValueError("更新包内容不完整，请重新完整解压。")

    with stopped_installation(root):
        changes = []
        for name, hashes in manifest.items():
            relative = payload_path(name)
            path = safe_target(root, relative)
            updated = (bundle / "payload").joinpath(*relative.parts).read_bytes()
            if sha256(updated) != hashes["after"]:
                raise ValueError(f"更新包文件损坏：{relative}")
            current = path.read_bytes() if path.exists() else None
            if current == updated:
                continue
            current_hash = sha256(current) if current is not None else None
            if current_hash not in before_hashes(hashes["before"]):
                raise ValueError(f"原安装文件与更新包不匹配：{relative}")
            changes.append((path, current, updated))
        require_trial_installation(env_file.read_bytes())

        if REQUIREMENTS_PATH in manifest:
            tag = f"cp{sys.version_info.major}{sys.version_info.minor}"
            platform = sysconfig.get_platform().replace("-", "_")
            wheels = bundle / "wheels"
            pillow = wheels / f"pillow-{PILLOW_VERSION}-{tag}-{tag}-{platform}.whl"
            install_component(root, pillow, "PIL.Image", PILLOW_VERSION)
            updated_pins = (bundle / "payload" / REQUIREMENTS_PATH).read_text(encoding="utf-8").lower().splitlines()
            if f"olefile=={OLEFILE_VERSION}" in updated_pins:
                install_component(root, wheels / OLEFILE_WHEEL, "olefile", OLEFILE_VERSION)
        applied = []
        try:
            for path, previous, updated in changes:
                applied.append((path, previous))
                atomic_write(path, updated)
        except BaseException:
            for path, previous in reversed(applied):
                if previous is None:
                    path.unlink(missing_ok=True)
                elif path.read_bytes() != previous:
                    atomic_write(path, previous)
            raise

    print("学校现场扫码打印更新完成。")
    print("请打开原来的学校打印启动入口，按提示核对打印机和扫码地址。")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    builder = commands.add_parser("build")
    builder.add_argument("baseline", type=Path)
    builder.add_argument("output", type=Path)
    builder.add_argument("--backend", nargs="+", help="仅构建指定后端文件。默认比较所有后端模块，包含本次新增的依赖。")
    builder.add_argument("--previous-update", type=Path, action="append", default=[], help="较早的已交付更新包，按时间顺序重复提供。")
    builder.add_argument("--pillow-wheel", type=Path, action="append", default=[], help="已校验的 Windows Pillow 离线组件。")
    builder.add_argument("--olefile-wheel", type=Path, help="已校验的旧版 Word 文档读取组件。")
    builder.add_argument("--launch-file", action="append", default=[], help="需要更新的已知启动文件路径。")
    builder.add_argument("--instructions", type=Path, help="本次更新包内的安装说明。")
    installer = commands.add_parser("apply")
    installer.add_argument("target", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "build":
            build(args.baseline, args.output, args.backend, args.previous_update, args.pillow_wheel,
                  args.olefile_wheel, args.launch_file, args.instructions)
        else:
            apply(args.target, Path(__file__).resolve().parent)
    except (OSError, KeyError, ValueError, subprocess.TimeoutExpired, zipfile.BadZipFile) as error:
        print(f"更新无法完成：{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
