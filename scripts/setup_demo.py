"""Prepare the packaged Windows demo; the prebuilt interface needs no Node.js."""
from __future__ import annotations

import os
from pathlib import Path
import platform
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    final_school = (ROOT / "SCHOOL_RELEASE").is_file()
    if final_school and (os.name != "nt" or platform.machine().lower() != "amd64" or not (3, 12) <= sys.version_info[:2] <= (3, 14)):
        print("学校现场成品需要 Windows x64 的 Python 3.12、3.13 或 3.14。请安装 dependencies 里的 Python 后重试。")
        return 1
    if sys.version_info < (3, 12):
        print("需要 Python 3.12 或更新版本。请先从 https://www.python.org/downloads/windows/ 安装官方 Python。")
        print("安装时选择 Add python.exe to PATH，然后重新双击“首次安装.cmd”。")
        return 1
    required = ("backend/requirements.txt", "backend/app/main.py", "agent/main.py",
                "frontend/dist/index.html", "scripts/start.py", "scripts/check_delivery.py")
    missing = [name for name in required if not (ROOT / name).is_file()]
    if missing:
        print("演示包文件不完整，请先把整个压缩包解压到普通文件夹，再安装。缺少：")
        print("\n".join(missing))
        return 1
    if final_school:
        print("正在离线安装校园自助打印。")
    else:
        print("正在准备校园自助打印演示。首次安装需要联网下载组件。")
    print("页面已经构建完成，无需安装 Node.js 或 VS Code。")
    python = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    try:
        if not python.exists():
            print("1/3 创建此演示专用的 Python 环境……", flush=True)
            subprocess.run([sys.executable, "-m", "venv", str(ROOT / ".venv")], cwd=ROOT, env=env, check=True)
        else:
            print("1/3 使用此文件夹已有的专用环境（保留订单和文件）。", flush=True)
        print("2/3 安装并检查演示组件……", flush=True)
        requirements = ROOT / "backend" / "requirements.txt"
        pip = [str(python), "-m", "pip", "--disable-pip-version-check", "install"]
        if final_school:
            dependencies = ROOT / "dependencies"
            requirements = dependencies / "offline-requirements.txt"
            pip += ["--no-index", "--no-cache-dir", "--require-hashes", "--find-links", str(dependencies / "wheels")]
        subprocess.run([*pip, "-r", str(requirements)], cwd=ROOT, env=env, check=True)
        print("3/3 检查交付文件与组件……", flush=True)
        subprocess.run([str(python), str(ROOT / "scripts" / "check_delivery.py"), "--check"],
                       cwd=ROOT, env=env, check=True)
    except (OSError, subprocess.CalledProcessError):
        cause = "压缩包已完整解压且文件夹允许写入" if final_school else "网络正常且文件夹允许写入"
        print(f"\n安装没有完成。请确认{cause}，然后再次双击“首次安装.cmd”。")
        print("若仍失败，请把此窗口最后几行信息发给项目负责人。现有订单和文件不会被清除。")
        return 1
    if final_school:
        print("\n安装完成。连接好打印机后，双击“启动学校现场打印.cmd”。")
    else:
        print("\n安装完成。请双击“启动演示.cmd”，等待浏览器自动打开。")
        print("演示仅在本机运行；支付与打印均为模拟，不收款、不出纸。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
