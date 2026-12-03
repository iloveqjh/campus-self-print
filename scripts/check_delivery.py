"""Check and launch campus printing, or reopen this installation's service."""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import urllib.error
import urllib.request
import webbrowser

from school_printer import choose_printer
from start import ROOT, VERSION, launcher_running, local_settings, main as supervise, service_state


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, _request, _file, _code, _message, _headers, _url):
        # Never forward the local administrator credential to another address.
        return None


def existing_admin_token() -> str:
    """Read this folder's existing identity without creating or changing it."""
    try:
        return local_settings().get("ADMIN_TOKEN", "")
    except (OSError, UnicodeError):
        pass
    return ""


def is_this_demo(base: str) -> bool:
    # Local probing must never go through a system HTTP proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(base + "/api/health", timeout=1.5) as response:
            health = json.loads(response.read(8192))
        if health.get("status") != "ok" or health.get("version") != VERSION:
            return False
        with opener.open(base + "/openapi.json", timeout=1.5) as response:
            info = json.loads(response.read(1024 * 1024)).get("info", {})
        if info.get("title") != "校园自助打印 · V1.0 候选版" or info.get("version") != VERSION:
            return False
        token = existing_admin_token()
        if not token:
            return False
        admin_request = urllib.request.Request(base + "/api/admin/settings",
                                               headers={"Authorization": "Bearer " + token})
        with opener.open(admin_request, timeout=1.5) as response:
            return response.status == 200
    except (OSError, urllib.error.URLError, ValueError):
        return False


def check_files_and_environment() -> bool:
    required = ("backend/requirements.txt", "backend/app/main.py", "agent/main.py",
                "frontend/dist/index.html", "scripts/start.py")
    missing = [name for name in required if not (ROOT / name).is_file()]
    if missing:
        print("安装包文件不完整，请重新完整解压。缺少：" + "、".join(missing))
        return False
    python = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        print("还未完成首次安装。请先双击“首次安装.cmd”。")
        return False
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    try:
        result = subprocess.run([str(python), "-c",
            "import sys; assert sys.version_info >= (3,12); import fastapi,uvicorn,pypdf,multipart,cryptography,olefile; from PIL import Image; import agent.main"],
            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        result = None
    if result is None or result.returncode != 0:
        print("运行组件不完整。请双击“首次安装.cmd”完成安装，再启动。")
        return False
    return True


def reopen_running(args, current: dict) -> int:
    if current.get("status") in ("starting", "recovering"):
        print("本目录的打印服务正在启动或恢复，请稍后再打开。")
        return 0
    if current.get("status") != "running" or current.get("version") != VERSION or not is_this_demo(current["base_url"]):
        print("本目录已有启动窗口。请查看原窗口，或双击“停止候选版.cmd”后再启动。")
        return 1
    if bool(current.get("physical_trial")) != args.school_trial:
        print("本目录正在以另一种打印模式运行。请先双击“停止候选版.cmd”，再启动所需模式。")
        return 1
    if args.lan is not None and current.get("network_mode") != ("lan" if args.lan else "local"):
        print("请求的访问方式与当前服务不同。请先双击“停止候选版.cmd”，再重新启动。")
        return 1
    base = current["base_url"]
    page = base + ("/admin" if args.school_trial else "/")
    print(f"本目录的打印服务已在运行。页面：{page}")
    if args.open:
        webbrowser.open(page)
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Only verify packaged files and installed dependencies.")
    parser.add_argument("--launch", action="store_true", help="Run the existing local supervisor if the port is free.")
    parser.add_argument("--open", action="store_true", help="Open the interface in the default browser.")
    parser.add_argument("--no-open", action="store_true", help="Keep browser opening disabled for verification.")
    parser.add_argument("--port", type=int)
    parser.add_argument("--without-agent", action="store_true")
    network = parser.add_mutually_exclusive_group()
    network.add_argument("--lan", action="store_true", help="允许校内手机访问")
    network.add_argument("--local", dest="lan", action="store_false", help="仅在本机使用")
    parser.set_defaults(lan=None)
    parser.add_argument("--school-trial", action="store_true")
    args = parser.parse_args()
    if args.no_open:
        args.open = False
    port = args.port if args.port is not None else (8011 if args.school_trial else 8010)
    if not 1 <= port <= 65535:
        print("端口应在 1 到 65535 之间。")
        return 1
    if args.check or not args.launch:
        if not check_files_and_environment():
            return 1
        print("安装检查通过：组件和页面均已就绪。")
        return 0
    runtime = ROOT / "runtime"
    try:
        if launcher_running(runtime):
            return reopen_running(args, service_state(runtime))
    except OSError:
        print("无法读取本目录的启动状态。请检查文件夹访问权限。")
        return 1
    if not check_files_and_environment():
        return 1
    if args.school_trial and args.without_agent:
        print("学校现场打印需要启动打印代理。")
        return 1
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            print(f"端口 {port} 正被其他程序使用。可在本目录的启动命令后添加 --port 选择空闲端口，例如 --port 8012。")
            return 1
    printer_choice = None
    if args.school_trial:
        try:
            recorded = service_state(runtime)
            has_school_record = recorded.get("physical_trial") is True
            saved_sumatra = recorded.get("sumatra_path")
            printer_choice = choose_printer(local_settings().get("PRINT_TRIAL_PRINTER_NAME", ""),
                                            saved_sumatra if has_school_record and isinstance(saved_sumatra, str) else "")
            if args.lan is None:
                last_mode = recorded.get("network_mode")
                if has_school_record and last_mode in ("lan", "local"):
                    args.lan = last_mode == "lan"
                else:
                    args.lan = input("允许校内手机扫码访问？输入 Y 启用，直接回车仅本机 > ").strip().casefold() == "y"
        except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt, EOFError) as exc:
            print(str(exc) or "学校打印未启动。")
            return 1
    print("正在启动校园打印，请保留此窗口。", flush=True)
    if not args.school_trial:
        print("当前为模拟演示。", flush=True)
    if os.name == "nt" and hasattr(signal, "SIGBREAK"):
        def stop_on_break(_signum, _frame):
            raise KeyboardInterrupt
        signal.signal(signal.SIGBREAK, stop_on_break)
    # Reuse the existing supervisor in this process so normal Ctrl+C still
    # reaches its finally block and stops the backend and simulator children.
    command = ["--port", str(port)]
    if args.open:
        command.append("--open")
    if args.without_agent:
        command.append("--without-agent")
    if args.lan:
        command.append("--lan")
    if args.school_trial:
        command.append("--school-trial")
    return supervise(command, school_choice=printer_choice)


if __name__ == "__main__":
    raise SystemExit(main())
