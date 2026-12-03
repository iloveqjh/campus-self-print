"""Stop the current launch in this installation."""

import argparse
import re
import sys
import time

from start import ROOT, launcher_running, service_state


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mini-demo', action='store_true', help='Stop the isolated local WeChat demo.')
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    runtime = ROOT / 'runtime' / 'mini-demo' if args.mini_demo else ROOT / 'runtime'
    try:
        if not launcher_running(runtime):
            print('本目录的打印服务已停止。')
            return 0
        current = service_state(runtime)
        if current.get('status') == 'stopped':
            print('本目录的打印服务已停止。')
            return 0
        if args.mini_demo and (current.get('listen_host') != '127.0.0.1' or current.get('physical_trial') is not False):
            print('无法确认这是本机小程序联调服务，请在原启动窗口按 Ctrl+C 停止。')
            return 1
        launch = current.get('launch_id')
        if not isinstance(launch, str) or not re.fullmatch(r'[0-9a-f]{32}', launch):
            print('暂时无法确认启动窗口。可在原启动窗口按 Ctrl+C 停止，或稍后再试。')
            return 1
        (runtime / 'stop.request').write_text(launch, encoding='ascii')
        print('正在停止本目录的打印服务…', flush=True)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            current = service_state(runtime)
            if current.get('launch_id') and current['launch_id'] != launch:
                print('原打印服务已停止。本目录随后启动了新的服务。')
                return 0
            if not launcher_running(runtime):
                print('本目录的打印服务已停止。')
                return 0
            time.sleep(0.2)
    except OSError:
        print('无法访问启动记录，请在原启动窗口按 Ctrl+C 停止。')
        return 1
    print('停止请求已发出，服务仍在关闭。请等待原启动窗口退出。')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
