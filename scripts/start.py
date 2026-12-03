"""Supervise this installation's API and print agents."""
from __future__ import annotations

import argparse
from collections import deque
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
import webbrowser

from process_control import stop_owned_process
from school_printer import installed_queues, valid_sumatra

ROOT = Path(__file__).resolve().parents[1]
VERSION = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
PRIVATE_NETWORKS = tuple(ipaddress.IPv4Network(block) for block in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16'))


def lan_addresses():
    try:
        results = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    addresses = {ipaddress.IPv4Address(result[4][0]) for result in results}
    return sorted(address for address in addresses if any(address in block for block in PRIVATE_NETWORKS))


class LauncherLock:
    def __init__(self,directory):
        directory.mkdir(parents=True,exist_ok=True)
        self.file=(directory/'launcher.lock').open('a+b')
        self.file.seek(0,2)
        if not self.file.tell():
            self.file.write(b'0')
            self.file.flush()
        self.file.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise RuntimeError('此候选目录已有启动器运行；请打开已有页面或先停止候选版。') from None

    def close(self):
        self.file.close()


def launcher_running(runtime):
    if not (runtime / 'launcher.lock').is_file():
        return False
    try:
        lock = LauncherLock(runtime)
    except RuntimeError:
        return True
    lock.close()
    return False


def service_state(runtime):
    try:
        record = json.loads((runtime / 'service-state.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(record, dict):
        return {}
    base = record.get('base_url')
    address = re.fullmatch(r'http://127\.0\.0\.1:([0-9]{1,5})', base or '') if isinstance(base, str) else None
    if not address or not 1 <= int(address[1]) <= 65535:
        return {}
    return record


def local_settings():
    path = ROOT / '.local.env'
    values={}
    if path.exists():
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            if line.strip() and not line.lstrip().startswith('#') and '=' in line:
                key,value=line.split('=',1)
                values[key.strip()]=value.strip()
    return values


def environment(physical_trial=False, printer=''):
    path = ROOT / '.local.env'
    values = local_settings()
    changed=False
    for key in ('ADMIN_TOKEN','AGENT_TOKEN'):
        if not values.get(key):
            values[key]=secrets.token_urlsafe(32)
            changed=True
    if physical_trial:
        previous_printer = values.get('PRINT_TRIAL_PRINTER_NAME')
        if previous_printer and previous_printer != printer:
            raise ValueError('本目录绑定了另一打印队列。请确认原队列待处理任务后再由管理员调整绑定。')
        if previous_printer != printer:
            values['PRINT_TRIAL_PRINTER_NAME'] = printer
            changed = True
        if not values.get('PRINT_TRIAL_AGENT_ID'):
            values['PRINT_TRIAL_AGENT_ID'] = 'school-trial-' + uuid.uuid4().hex
            changed = True
        trial_token = values.get('PRINT_TRIAL_AGENT_TOKEN', '')
        if len(trial_token) < 32 or trial_token in {values['AGENT_TOKEN'], values['ADMIN_TOKEN']}:
            values['PRINT_TRIAL_AGENT_TOKEN'] = secrets.token_urlsafe(32)
            changed = True
    if changed:
        temporary = path.with_suffix('.tmp')
        temporary.write_text('# Private local candidate credentials. Never send or commit.\n'+
                             '\n'.join(f'{k}={v}' for k,v in values.items())+'\n',encoding='utf-8')
        try:
            temporary.chmod(0o600)
        except OSError:
            pass
        temporary.replace(path)
    env=os.environ.copy()
    env.update(values)
    env.update(PYTHONUTF8='1',PYTHONUNBUFFERED='1')
    return env


def main(argv=None, *, school_choice=None):
    if hasattr(sys.stdout,'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port',type=int,default=8010)
    parser.add_argument('--without-agent',action='store_true')
    parser.add_argument('--open',action='store_true')
    parser.add_argument('--lan',action='store_true',help='Allow phones on the local network to reach the simulator.')
    parser.add_argument('--school-trial',action='store_true',help='Start a separate school printer agent for approved trials.')
    parser.add_argument('--mini-demo', action='store_true', help='Start the isolated local WeChat development demo.')
    args=parser.parse_args(argv)
    if not 1<=args.port<=65535:
        print('端口必须在1至65535之间。')
        return 1
    python=ROOT/'.venv'/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
    if args.mini_demo and (args.lan or args.school_trial):
        print('小程序本地联调仅使用本机模拟打印点。')
        return 1
    if not python.is_file() or (not args.mini_demo and not (ROOT/'frontend/dist/index.html').is_file()):
        print('请先完整解压，并运行“首次安装.cmd”。')
        return 1
    printer = ''
    sumatra = None
    if args.school_trial:
        try:
            if school_choice is None:
                printer = os.getenv('CAMPUS_TRIAL_PRINTER', '')
                sumatra = valid_sumatra(os.getenv('CAMPUS_TRIAL_SUMATRA'))
                if not sumatra or printer not in installed_queues():
                    raise ValueError('请选择实际打印机和 SumatraPDF，通过学校打印启动入口启动。')
            else:
                printer, sumatra = school_choice
            if args.without_agent:
                raise ValueError('请选择实际打印机和 SumatraPDF，通过“启动学校试印.cmd”启动。')
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            print(str(exc))
            return 1
    runtime=ROOT/'runtime'/'mini-demo' if args.mini_demo else ROOT/'runtime'
    try:
        lock=LauncherLock(runtime)
    except OSError:
        print('无法保存启动记录。请解压到本机可写的文件夹后重试。')
        return 1
    except RuntimeError as exc:
        print(exc)
        return 1
    listen_host='0.0.0.0' if args.lan else '127.0.0.1'
    with socket.socket() as sock:
        try:
            sock.bind((listen_host,args.port))
        except OSError:
            lock.close()
            print(f'端口 {args.port} 已占用，请双击原启动入口或选择其他端口。')
            return 1
    try:
        if args.mini_demo:
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(('WECHAT_PAY_', 'PRINT_TRIAL_', 'PRINT_MINI_WECHAT_'))}
            env.pop('PRINT_HOST_BRIDGE_TOKEN', None)
            env.update(PYTHONUTF8='1', PYTHONUNBUFFERED='1', CAMPUS_PRINT_MINI_DEMO='1', PRINT_MINI_HOST_MODE='0',
                       ADMIN_TOKEN=secrets.token_urlsafe(32), AGENT_TOKEN=secrets.token_urlsafe(32),
                       PRINT_DATA_DIR=str(runtime/'data'), PRINT_AGENT_STATE_DIR=str(runtime/'agent'),
                       PRINT_AGENT_ID='mini-local-simulator')
            if converter := local_settings().get('PRINT_SOFFICE'):
                env.setdefault('PRINT_SOFFICE', converter)
        else:
            env=environment(args.school_trial, printer)
            env.pop('CAMPUS_PRINT_MINI_DEMO', None)
    except (OSError, ValueError) as exc:
        lock.close()
        print(str(exc) if isinstance(exc, ValueError) else '本目录启动配置不可写，请解压到可写的文件夹后再试。')
        return 1
    base=f'http://127.0.0.1:{args.port}'
    addresses = lan_addresses() if args.lan else []
    env.pop('PRINT_LAN_BASE_URL', None)
    if len(addresses) == 1:
        env['PRINT_LAN_BASE_URL'] = f'http://{addresses[0]}:{args.port}'
    env.update(PRINT_API_URL=base,PRINT_AGENT_MODE='simulator',PRINT_REAL_PRINT_ENABLED='0',
               PRINT_PHYSICAL_TRIAL='1' if args.school_trial else '0')
    if not args.school_trial:
        env['WECHAT_PAY_LIVE_ENABLED'] = '0'
    # Keep privileged physical agent and merchant credentials out of simulator environments.
    simulation_env = {key:value for key,value in env.items()
                      if key not in {'ADMIN_TOKEN','CAMPUS_TRIAL_PRINTER','CAMPUS_TRIAL_SUMATRA','PRINT_HOST_BRIDGE_TOKEN'}
                      and not key.startswith(('PRINT_TRIAL_', 'WECHAT_PAY_', 'PRINT_MINI_WECHAT_'))}
    worker_environments = {'backend':env, 'agent':simulation_env}
    if args.school_trial:
        worker_environments['school-printer'] = dict(
            simulation_env, AGENT_TOKEN=env['PRINT_TRIAL_AGENT_TOKEN'],
            PRINT_AGENT_MODE='windows', PRINT_REAL_PRINT_ENABLED='1',
            PRINT_AGENT_ID=env['PRINT_TRIAL_AGENT_ID'], PRINT_AGENT_NAME='学校实体打印机',
            PRINT_PRINTER_NAME=printer, PRINT_SUMATRA_PATH=str(sumatra),
            PRINT_AGENT_STATE_DIR=str(ROOT/'agent/.state-school-trial'))
    stop_request=runtime/'stop.request'
    stop_request.unlink(missing_ok=True)
    state_path=runtime/'service-state.json'
    launch_id = uuid.uuid4().hex
    flags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0
    children={}
    logs={}
    commands={'backend':[str(python),'-m','uvicorn','backend.app.main:app','--host',listen_host,
                          '--port',str(args.port),'--no-access-log']}
    if not args.without_agent:
        commands['agent']=[str(python),'-m','agent.main']
    if args.school_trial:
        commands['school-printer']=[str(python),'-m','agent.main']
    history={name:deque() for name in commands}

    def state(status):
        payload={'version':VERSION,'launcher_pid':os.getpid(),'base_url':base,'listen_host':listen_host,
                 'network_mode':'lan' if args.lan else 'local','status':status,
                 'physical_trial':args.school_trial,
                 'launch_id':launch_id,
                 'components':{name:child.pid for name,child in children.items()}}
        if args.school_trial:
            payload['sumatra_path'] = str(sumatra)
        temporary=state_path.with_suffix('.tmp')
        for attempt in range(10):
            try:
                temporary.write_text(json.dumps(payload),encoding='utf-8')
                temporary.replace(state_path)
                return True
            except PermissionError:
                # Windows may deny atomic replacement while a status reader
                # briefly owns the old file. The service itself is healthy.
                time.sleep(.02*(attempt+1))
            except OSError:
                break
        print('运行记录暂时无法更新，服务保持当前状态；请检查本目录写入权限与磁盘空间。',file=sys.stderr,flush=True)
        return False

    def spawn(name):
        if name not in logs:
            logs[name]=(runtime/(name+'.log')).open('a',encoding='utf-8')
        children[name]=subprocess.Popen(commands[name],cwd=ROOT,env=worker_environments[name],creationflags=flags,
                                        stdout=logs[name],stderr=logs[name])

    def ready():
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for _ in range(100):
            if should_stop() or children['backend'].poll() is not None:
                return False
            try:
                with opener.open(base+'/api/health',timeout=0.5) as response:
                    health = json.loads(response.read(8192))
                    if health.get('status') == 'ok' and health.get('version') == VERSION:
                        return True
            except (OSError,ValueError,urllib.error.URLError):
                time.sleep(0.15)
        return False

    def should_stop():
        try:
            return stop_request.read_text(encoding='ascii').strip() == launch_id
        except (OSError, ValueError):
            return False

    try:
        if not state('starting'):
            raise RuntimeError('无法保存本目录启动记录，已停止本次启动。请检查文件夹写入权限。')
        spawn('backend')
        if not ready():
            if should_stop():
                return 0
            raise RuntimeError('打印服务启动失败，请双击“运行检查.cmd”，或查看 runtime/backend.log。')
        if 'agent' in commands:
            spawn('agent')
        if args.school_trial:
            spawn('school-printer')
        state('running')
        mode_message = (f'打印队列：{printer}' if args.school_trial else '当前为模拟演示。')
        release_label = '1.0.0 学校现场版' if (ROOT / 'SCHOOL_RELEASE').is_file() else VERSION
        if args.mini_demo:
            print(f'小程序本地联调已启动，服务地址 {base}。\n'
                  f'在微信开发者工具中导入 {ROOT / "miniprogram"}。\n'
                  '本次使用模拟打印点。保留此窗口，按 Ctrl+C 结束联调。', flush=True)
        else:
            print(f'\n校园打印已启动 · {release_label}\n本机学生端：{base}/\n管理后台：{base}/admin\n'
                  f'{mode_message}\n可双击“停止候选版.cmd”或按 Ctrl+C 停止。',flush=True)
        if args.lan:
            if len(addresses) == 1:
                print(f'手机入口：http://{addresses[0]}:{args.port}/（手机需与本机网络互通）',flush=True)
            else:
                for address in addresses:
                    print(f'候选手机地址：http://{address}:{args.port}/',flush=True)
                print('请从手机确认可访问的地址，再到后台“价格与规则”填写。',flush=True)
            if args.school_trial:
                print('网页打印码：在管理后台的“打印设备”里打开“网页打印入口码”。',flush=True)
        elif args.school_trial:
            print('当前仅供本机访问。需要开放手机扫码时，先停止服务，再在启动入口后加 --lan。',flush=True)
        if args.open:
            webbrowser.open(base + ('/admin' if args.school_trial else '/'))
        while not should_stop():
            for name,child in list(children.items()):
                if child.poll() is None:
                    continue
                clock=time.monotonic()
                while history[name] and history[name][0]<clock-600:
                    history[name].popleft()
                if len(history[name])>=5:
                    raise RuntimeError(f'{name}在10分钟内多次退出，已停止自动重启；请查看runtime/{name}.log。')
                history[name].append(clock)
                delay=min(16,2**(len(history[name])-1))
                print(f'{name}已退出，{delay}秒后恢复；未完成任务保持持久状态，不会自动重印。',flush=True)
                state('recovering')
                deadline=time.monotonic()+delay
                while time.monotonic()<deadline and not should_stop():
                    time.sleep(0.2)
                if should_stop():
                    break
                spawn(name)
                if name=='backend' and not ready():
                    print('后端暂未就绪，将按恢复限制再次检查。',flush=True)
                if not should_stop():
                    state('running')
            time.sleep(0.4)
        return 0
    except KeyboardInterrupt:
        return 0
    except (RuntimeError,OSError) as exc:
        print(str(exc),file=sys.stderr)
        return 1
    finally:
        for child in reversed(list(children.values())):
            stop_owned_process(child)
        for log in logs.values():
            log.close()
        state('stopped')
        stop_request.unlink(missing_ok=True)
        lock.close()


if __name__=='__main__':
    raise SystemExit(main())
