"""Locate the installed Windows print queue and PDF executor for field trials."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess


DOWNLOAD_URL = 'https://www.sumatrapdfreader.org/download-free-pdf-viewer'
ROOT = Path(__file__).resolve().parents[1]


def installed_queues() -> list[str]:
    if os.name != 'nt':
        raise ValueError('实机试印需要连接打印机的 Windows 电脑。')
    powershell = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    command = """$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
Get-Printer | Select-Object Name, DriverName, PortName | ConvertTo-Json -Compress
"""
    result = subprocess.run([str(powershell), '-NoProfile', '-NonInteractive', '-Command', command],
                            capture_output=True, encoding='utf-8', timeout=15)
    if result.returncode:
        raise ValueError('无法读取 Windows 打印队列。请先打开打印机和扫描仪，确认 HP 已安装。')
    queues = json.loads(result.stdout or '[]') or []
    if isinstance(queues, dict):
        queues = [queues]
    physical = []
    for item in queues:
        name = item['Name']
        driver = item.get('DriverName') or ''
        port = (item.get('PortName') or '').upper()
        if not name or port in {'FILE:', 'PORTPROMPT:', 'NUL:'}:
            continue
        if re.search(r'\b(?:PDF|OneNote|XPS|Fax|virtual)\b|虚拟|传真', f'{name} {driver}', re.I):
            continue
        physical.append(name)
    return sorted(set(physical), key=str.casefold)


def valid_sumatra(path: str | Path | None) -> Path | None:
    if not path:
        return None
    candidate = Path(path).expanduser().resolve()
    if re.fullmatch(r'SumatraPDF(?:-[A-Za-z0-9.-]+)?\.exe', candidate.name, re.I) and candidate.is_file():
        return candidate
    return None


def find_sumatra() -> Path | None:
    candidates = [ROOT / 'tools' / 'SumatraPDF.exe', shutil.which('SumatraPDF.exe')]
    for key in ('LOCALAPPDATA', 'ProgramFiles', 'ProgramFiles(x86)'):
        if os.environ.get(key):
            directory = Path(os.environ[key]) / 'SumatraPDF'
            candidates.append(directory / 'SumatraPDF.exe')
    return next((resolved for path in candidates if (resolved := valid_sumatra(path))), None)


def choose_printer(saved_printer: str = '', saved_sumatra: str = '') -> tuple[str, Path]:
    queues = installed_queues()
    if not queues:
        raise ValueError('没有找到实体打印队列。请在这台电脑添加 HP，并用 Windows 打印测试页确认出纸。')
    if saved_printer:
        if saved_printer not in queues:
            raise ValueError(f'找不到已绑定的打印队列「{saved_printer}」。请在 Windows 中恢复这个队列或联系管理员核对绑定。')
        printer = saved_printer
    else:
        print('\n请选择此安装使用的 Windows 打印机。')
        for number, name in enumerate(queues, 1):
            print(f'  {number}. {name}')
        choice = input('打印机序号（按回车退出）> ').strip()
        if not choice.isdecimal() or not 1 <= int(choice) <= len(queues):
            raise ValueError('未选择有效的打印机。')
        printer = queues[int(choice) - 1]
    sumatra = valid_sumatra(saved_sumatra) or find_sumatra()
    if sumatra is None:
        print(f'请安装或解压 SumatraPDF，然后重试。官网下载：{DOWNLOAD_URL}')
        manual = input('若已经解压便携版，可粘贴 SumatraPDF 的 exe 路径（按回车退出）> ').strip().strip('"')
        sumatra = valid_sumatra(manual)
    if sumatra is None:
        raise ValueError('未找到 SumatraPDF。')
    print(f'使用打印机「{printer}」。', flush=True)
    return printer, sumatra
