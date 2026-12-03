"""Read-only local troubleshooting. Never print or export private credentials."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.request

from check_delivery import existing_admin_token, is_this_demo, NoRedirect
from start import launcher_running, service_state

ROOT=Path(__file__).resolve().parents[1]


def main():
    if hasattr(sys.stdout,'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    print('校园自助打印 · 只读运行检查（不会删除数据或修改配置）')
    version=(ROOT/'VERSION').read_text(encoding='utf-8').strip()
    print('程序版本：'+version)
    required=('backend/app/main.py','backend/app/payments_gateway.py','frontend/dist/index.html','scripts/start.py')
    missing=[name for name in required if not (ROOT/name).is_file()]
    print('交付文件：'+('完整' if not missing else '缺少文件，请重新完整解压'))
    python=ROOT/'.venv/Scripts/python.exe'
    if not python.is_file():
        print('运行组件：尚未安装，请双击“首次安装.cmd”。')
        return 1
    result=subprocess.run([str(python),'-c','import fastapi,uvicorn,pypdf,multipart,cryptography,olefile; from PIL import Image; import agent.main'],
                          cwd=ROOT,capture_output=True,timeout=20)
    print('运行组件：'+('就绪' if result.returncode==0 else '不完整，请重新运行“首次安装.cmd”'))
    print(f'磁盘剩余：{shutil.disk_usage(ROOT).free/1024**3:.1f} GB')
    runtime = ROOT / 'runtime'
    state = service_state(runtime)
    try:
        active = launcher_running(runtime)
    except OSError:
        print('无法读取启动状态。请检查本目录访问权限。')
        return 1
    if not active or not state:
        print('本目录没有正在运行的服务。请使用学校打印或演示的启动入口。')
        return 1
    if state.get('status') in ('starting', 'recovering'):
        print('打印服务正在启动或恢复，请稍等后再检查。')
        return 1
    base = state['base_url']
    if not is_this_demo(base):
        print('暂时无法连接本目录的服务。请查看启动窗口和 runtime 里的日志。')
        return 1
    print('本机学生端：'+base+'/')
    print('管理后台：'+base+'/admin')
    print('网络模式：'+('校内网络访问' if state.get('network_mode')=='lan' else '仅供当前电脑访问'))
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    token=existing_admin_token()
    try:
        def get(path):
            request=urllib.request.Request(base+path,headers={'Authorization':'Bearer '+token})
            with opener.open(request,timeout=3) as response:
                return json.loads(response.read(1024*1024))
        points=get('/api/devices')['devices']
        print(f'模拟设备在线：{sum(1 for p in points if p.get("online") and p.get("mode")=="simulator")} 台')
        trial=get('/api/physical-trial')
        print('学校打印：'+trial['reason'])
        files=get('/api/file-policy')
        print('可上传格式：'+'、'.join(files['upload_extensions']))
        deployment=get('/api/admin/deployment')
        print('二维码服务地址：'+(deployment.get('effective_base_url') or '当前页面地址'))
        payment=get('/api/payment-capabilities')
        native_open=any(channel.get('id')=='wechat_native' and channel.get('available') for channel in payment['channels'])
        print('真实收款：'+('微信扫码收款已配置启用，请核对商户联调结果。' if native_open else '未开通，模拟付款可用。'))
    except (OSError,ValueError):
        print('部分服务信息暂不可读取，请稍后重试。')
    print('手机扫码需要网络互通，打印点二维码在管理后台的“打印设备”里。')
    print('本工具不改防火墙、不上传日志或密钥。详细步骤见“00_先读我.txt”和docs/teacher-start.txt。')
    return int(bool(missing) or result.returncode!=0)


if __name__=='__main__':
    raise SystemExit(main())
