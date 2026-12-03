"""Exercise the candidate over HTTP, with a real simulator and offline recovery."""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid

import httpx

from process_control import stop_owned_process

ROOT=Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        return sock.getsockname()[1]


def main():
    with tempfile.TemporaryDirectory(prefix='campus-candidate-flow-') as directory:
        scratch=Path(directory)
        env=os.environ.copy()
        env.update(PRINT_DATA_DIR=str(scratch/'data'),PRINT_AGENT_STATE_DIR=str(scratch/'agent'),
                   PRINT_AGENT_ID='candidate-integration',PRINT_AGENT_MODE='simulator',
                   PRINT_SIMULATION_SECONDS='0',ADMIN_TOKEN=secrets.token_urlsafe(32),
                   AGENT_TOKEN=secrets.token_urlsafe(32),PYTHONUTF8='1')
        logs=(scratch/'server.log').open('w+',encoding='utf-8')
        flags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0
        server=None
        clients=[]

        def start(data_dir):
            nonlocal server
            env['PRINT_DATA_DIR']=str(data_dir)
            env['PRINT_API_URL']=f'http://127.0.0.1:{free_port()}'
            server=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app.main:app','--host','127.0.0.1',
                '--port',env['PRINT_API_URL'].rsplit(':',1)[1],'--no-access-log'],cwd=ROOT,env=env,
                stdout=logs,stderr=logs,creationflags=flags)
            for _ in range(100):
                try:
                    if httpx.get(env['PRINT_API_URL']+'/api/health',timeout=1,trust_env=False).status_code==200:
                        return
                except (httpx.ConnectError, httpx.TimeoutException):
                    time.sleep(.1)
                if server.poll() is not None:
                    raise AssertionError('Server exited while starting.')
            raise AssertionError('Server did not become ready.')

        def stop():
            stop_owned_process(server)

        def client(token=None):
            c=httpx.Client(base_url=env['PRINT_API_URL'],timeout=30,trust_env=False,
                headers={'X-Session-Token':token or str(uuid.uuid4())})
            clients.append(c)
            return c

        def checked(response,code=200):
            assert response.status_code==code,(response.status_code,response.text[:350])
            return response.json()

        def agent_once():
            result=subprocess.run([sys.executable,'-m','agent.main','--once'],cwd=ROOT,env=env,
                                  capture_output=True,timeout=30,creationflags=flags)
            assert result.returncode==0,result.stderr.decode('utf-8',errors='replace')

        try:
            start(scratch/'data')
            a,b,c=client(),client(),client()
            admin={'Authorization':'Bearer '+env['ADMIN_TOKEN']}
            guest=checked(a.post('/api/guest/session'))
            recovery=guest['recovery_code']
            payload=(ROOT/'samples/demo-3-pages.pdf').read_bytes()
            upload=checked(a.post('/api/files',files={'file':('demo.pdf',payload,'application/pdf')}),201)

            def order(http,*,release='immediate',pay=True):
                q=checked(http.post('/api/quotes',json={'file_id':upload['id'],'pages':'all','copies':2,'duplex':True}),201)
                o=checked(http.post('/api/orders',json={'quote_id':q['id'],'device_id':'sim-hp-01',
                          'mode':'remote','release_mode':release}),201)
                if pay:
                    o=checked(http.post('/api/orders/'+o['id']+'/pay-simulated'))
                return o,q

            original,quote=order(a)
            assert (quote['faces'],quote['sheets'],quote['amount_cents'])==(6,4,90)
            assert b.get('/api/orders/'+original['id']).status_code==404
            checked(b.post('/api/guest/recover',json={'recovery_code':recovery}))
            assert checked(b.get('/api/orders/'+original['id']))['id']==original['id']
            rotated=checked(a.post('/api/guest/recovery/rotate'))['recovery_code']
            assert c.post('/api/guest/recover',json={'recovery_code':recovery}).status_code in (400,401,403)
            checked(c.post('/api/guest/recover',json={'recovery_code':rotated}))
            agent_once()
            original=checked(a.get('/api/orders/'+original['id']))
            assert original['print_status']=='simulated'
            print('PASS: visitor recovery, rotation, isolation, final quote and independent simulator.')

            body={'reason':'集成验证授权补打','idempotency_key':str(uuid.uuid4())}
            replacement=checked(a.post('/api/admin/orders/'+original['id']+'/reprint',headers=admin,json=body),201)
            repeated=checked(a.post('/api/admin/orders/'+original['id']+'/reprint',headers=admin,json=body),201)
            assert repeated['id']==replacement['id'] and replacement['id']!=original['id']
            assert replacement['parent_order_id']==original['id'] and replacement['charged_amount_cents']==0
            agent_once()
            assert checked(a.get('/api/orders/'+replacement['id']))['print_status']=='simulated'
            ticket=checked(b.post('/api/orders/'+original['id']+'/tickets',json={
                'category':'printing','description':'集成验证：请求核对模拟任务。'}),201)
            checked(a.post('/api/admin/tickets/'+ticket['id']+'/resolve',headers=admin,
                           json={'status':'resolved','resolution':'已核对并保留授权补打记录。'}))
            assert checked(b.get('/api/tickets'))['tickets'][0]['status']=='resolved'
            checked(a.put('/api/admin/pricing',headers=admin,json={'simplex_cents':30,'duplex_cents':25}))
            assert checked(a.get('/api/orders/'+original['id']))['amount_cents']==90
            checked(a.put('/api/admin/devices/sim-hp-01',headers=admin,
                           json={'name':'候选验收打印点','location':'隔离测试位置','paused':False}))
            agent_once()
            assert checked(a.get('/api/devices'))['devices'][0]['name']=='候选验收打印点'
            print('PASS: zero-charge linked replacement, idempotency, feedback resolution and price/device settings.')

            for _ in range(3):
                order(a,pay=False)
            held,_=order(a,release='on_arrival')
            with closing(sqlite3.connect(scratch/'data/print.sqlite3')) as db:
                db.execute("UPDATE orders SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?",(held['id'],))
                db.commit()
            expired=checked(a.get('/api/orders/'+held['id']))
            assert expired['print_status']=='expired' and expired['payment_status']=='simulated_refunded'
            page=checked(a.get('/api/admin/orders?page_size=1',headers=admin))
            assert len(page['orders'])==1 and page['total']>=6 and page['stats']['order_count']==page['total']
            export=a.get('/api/admin/orders/export.csv',headers=admin)
            assert export.status_code==200 and export.content.startswith(b'\xef\xbb\xbf')
            pending,_=order(a)
            backup=checked(a.post('/api/admin/maintenance/backups',headers=admin,json={'reason':'验证一致性备份'}))
            archived=a.get(backup['download_url'],headers=admin)
            assert archived.status_code==200
            archive=scratch/'backup.zip'
            archive.write_bytes(archived.content)
            info=checked(a.post('/api/admin/maintenance/backups/validate',headers=admin,
                files={'file':('backup.zip',archived.content,'application/zip')}))
            assert info['valid'] and info['order_count']>=7
            assert a.get(backup['download_url']).status_code==401
            print('PASS: expiration/refund, paginated full statistics, CSV and authenticated complete backup.')

            stop()
            restored=scratch/'restored-data'
            result=subprocess.run([sys.executable,'scripts/restore_backup.py','--backup',str(archive),
                '--data-dir',str(restored),'--confirm'],cwd=ROOT,env=env,capture_output=True,timeout=30,creationflags=flags)
            assert result.returncode==0,result.stderr.decode('utf-8',errors='replace')
            start(restored)
            restored_client=client()
            checked(restored_client.post('/api/guest/recover',json={'recovery_code':rotated}))
            review=checked(restored_client.get('/api/orders/'+pending['id']))
            assert review['print_status']=='needs_confirmation'
            assert checked(restored_client.get('/api/devices'))['devices'][0]['paused']
            assert checked(restored_client.get('/api/orders/'+original['id']))['print_status']=='simulated'
            agent_once()
            assert checked(restored_client.get('/api/orders/'+pending['id']))['print_status']=='needs_confirmation'
            preview=checked(restored_client.post('/api/admin/maintenance/cleanup',headers=admin,
                json={'dry_run':True,'reason':'验证未完成订单文件保护'}))
            assert preview['protected_count']>0 and preview['deleted_count']==0
            assert restored_client.get(review['preview_url']).status_code==200
            print('PASS: offline restore to a new directory, recoverable guest, paused device and no replay of pending tasks.')
        except BaseException:
            logs.flush()
            logs.seek(0)
            print(logs.read()[-3000:],file=sys.stderr)
            raise
        finally:
            stop()
            for c in clients:
                c.close()
            logs.close()


if __name__=='__main__':
    main()
