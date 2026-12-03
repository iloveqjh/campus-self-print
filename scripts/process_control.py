"""Stop only a process launched by this caller, including Windows venv children."""
from __future__ import annotations

import os
import subprocess


def stop_owned_process(process: subprocess.Popen | None, timeout: float = 10) -> None:
    if process is None or process.poll() is not None:
        return
    if os.name == 'nt':
        # A Windows venv python.exe can be a redirector whose child owns the
        # server socket. Kill the owned tree while its parent is still alive.
        subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=timeout,
                       check=False)
    else:
        process.terminate()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=timeout)
