from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import zipfile

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
import pytest

from backend.app import maintenance as m


@pytest.fixture
def store(tmp_path):
    db = tmp_path/'print.sqlite3'
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript('''
            CREATE TABLE files(id TEXT PRIMARY KEY,owner TEXT,name TEXT,page_count INTEGER,size_bytes INTEGER,
                sha256 TEXT,path TEXT,kind TEXT,source_id TEXT,created_at TEXT,deleted_at TEXT);
            CREATE TABLE quotes(id TEXT PRIMARY KEY,source_id TEXT,final_file_id TEXT,expires_at TEXT);
            CREATE TABLE orders(id TEXT PRIMARY KEY,quote_id TEXT,print_status TEXT,payment_status TEXT,updated_at TEXT);
            CREATE TABLE executions(id TEXT PRIMARY KEY,task_id TEXT,status TEXT,updated_at TEXT);
            CREATE TABLE devices(id TEXT PRIMARY KEY,agent_id TEXT,last_seen TEXT,paused INTEGER,status TEXT);
            CREATE TABLE events(id TEXT PRIMARY KEY,order_id TEXT,type TEXT,message TEXT,actor TEXT,created_at TEXT,metadata TEXT);
            CREATE TABLE pricing(id INTEGER PRIMARY KEY,simplex_cents INTEGER,duplex_cents INTEGER);
            INSERT INTO pricing VALUES(1,20,15);
            INSERT INTO devices VALUES('sim-hp-01','test-agent','2020-01-01T00:00:00+00:00',0,'ready');
        ''')
    m.initialise(tmp_path,db)
    return tmp_path,db


def seed(store, label, status, *, recent=False, future_quote=False):
    storage,db=store
    stamp = (datetime.now(timezone.utc)-timedelta(days=0 if recent else 10)).isoformat()
    expiry = (datetime.now(timezone.utc)+timedelta(days=1 if future_quote else -9)).isoformat()
    content = b'%PDF-1.7\nPrivate fixture '+label.encode()
    with closing(sqlite3.connect(db)) as conn:
        for kind in ('source','final'):
            identity=label+'-'+kind
            (storage/'documents'/(identity+'.pdf')).write_bytes(content)
            conn.execute('INSERT INTO files VALUES(?,?,?,?,?,?,?,?,?,?,NULL)',
                         (identity,'guest',label+'.pdf',1,len(content),hashlib.sha256(content).hexdigest(),
                          identity+'.pdf',kind,None,'2000-01-01T00:00:00+00:00'))
        conn.execute('INSERT INTO quotes VALUES(?,?,?,?)',(label+'-quote',label+'-source',label+'-final',expiry))
        if status:
            conn.execute('INSERT INTO orders VALUES(?,?,?,?,?)',(label,label+'-quote',status,'simulated_paid',stamp))
            conn.execute('INSERT INTO executions VALUES(?,?,?,?)',(label+'-execution',label,status,stamp))
        conn.commit()


def test_cleanup_only_expired_terminal_files_and_keeps_order_metadata(store):
    seed(store,'done','simulated')
    seed(store,'uncertain','needs_confirmation')
    seed(store,'queued','queued')
    seed(store,'submitted','submitted')
    preview=m.cleanup(*store,dry_run=True)
    assert preview['eligible_count']==2
    assert (store[0]/'documents/done-source.pdf').exists()
    result=m.cleanup(*store,dry_run=False,reason='测试终态清理')
    assert result['deleted_count']==2
    assert not (store[0]/'documents/done-source.pdf').exists()
    assert (store[0]/'documents/uncertain-final.pdf').exists()
    with closing(sqlite3.connect(store[1])) as conn:
        assert conn.execute('SELECT COUNT(*) FROM orders').fetchone()[0]==4
        assert conn.execute('SELECT COUNT(*) FROM files WHERE deleted_at IS NOT NULL').fetchone()[0]==2


def test_unexpired_quote_and_recently_finished_order_keep_old_upload(store):
    seed(store,'quote',None,future_quote=True)
    seed(store,'recent','completed',recent=True)
    assert m.cleanup(*store,dry_run=True)['eligible_count']==0


def test_orphan_file_is_removed_only_after_unattached_retention(store):
    import os
    target=store[0]/'documents/orphan.pdf'
    target.write_bytes(b'old orphan')
    assert m.cleanup(*store,dry_run=True)['eligible_count']==0
    os.utime(target,(1,1))
    assert m.cleanup(*store,dry_run=False)['deleted_count']==1


def test_backup_validates_files_and_excludes_configuration_and_logs(store):
    seed(store,'one','simulated')
    (store[0]/'.local.env').write_text('ADMIN_TOKEN=must-never-be-exported')
    (store[0]/'secret.log').write_text('sensitive log')
    backup=m.create_backup(*store)
    target=store[0]/'backups'/(backup['id']+'.zip')
    info=m.validate_backup(target)
    assert info['valid'] and info['file_count']==2 and info['order_count']==1
    with zipfile.ZipFile(target) as archive:
        assert set(archive.namelist())=={'manifest.json','print.sqlite3','documents/one-source.pdf','documents/one-final.pdf'}
        assert all(b'must-never-be-exported' not in archive.read(n) for n in archive.namelist())


def test_restore_preserves_source_pauses_devices_and_quarantines_unfinished_orders(store,tmp_path):
    seed(store,'done','simulated')
    seed(store,'oldqueued','queued')
    seed(store,'oldsubmitted','submitted')
    backup=m.create_backup(*store)
    digest=hashlib.sha256(store[1].read_bytes()).hexdigest()
    restored=tmp_path/'fresh-restored'
    result=m.restore_backup(store[0]/'backups'/(backup['id']+'.zip'),restored)
    assert result['requires_review']==2
    assert hashlib.sha256(store[1].read_bytes()).hexdigest()==digest
    with closing(sqlite3.connect(restored/'print.sqlite3')) as conn:
        assert conn.execute("SELECT print_status FROM orders WHERE id='done'").fetchone()[0]=='simulated'
        assert conn.execute("SELECT print_status FROM orders WHERE id='oldqueued'").fetchone()[0]=='needs_confirmation'
        assert conn.execute('SELECT paused,agent_id FROM devices').fetchone()==(1,None)
    assert (restored/'documents/done-final.pdf').exists()


def test_restore_refuses_existing_target_without_touching_it(store,tmp_path):
    target=tmp_path/'existing'
    target.mkdir()
    keep=target/'keep.txt'
    keep.write_text('keep')
    with pytest.raises(ValueError,match='空目录'):
        m.restore_backup(tmp_path/'not-even-a-zip',target)
    assert keep.read_text()=='keep'


@pytest.mark.parametrize('name',['../outside','/absolute','documents/../../outside','.local.env'])
def test_backup_rejects_unexpected_paths_before_extraction(tmp_path,name):
    target=tmp_path/'bad.zip'
    with zipfile.ZipFile(target,'w') as archive:
        archive.writestr('manifest.json',json.dumps({'format':m.FORMAT,'files':[]}))
        archive.writestr(name,'secret')
    with pytest.raises(ValueError):
        m.validate_backup(target)


def test_backup_rejects_modified_content(store,tmp_path):
    seed(store,'one','simulated')
    backup=m.create_backup(*store)
    target=tmp_path/'tampered.zip'
    with zipfile.ZipFile(store[0]/'backups'/(backup['id']+'.zip')) as src,zipfile.ZipFile(target,'w') as dst:
        for name in src.namelist():
            dst.writestr(name,b'corrupted' if name.endswith('.pdf') else src.read(name))
    with pytest.raises(ValueError,match='校验失败'):
        m.validate_backup(target)


def test_data_directory_lock_blocks_second_server(store):
    with m.ServerDataLock(store[0]):
        with pytest.raises(RuntimeError,match='已有服务'):
            with m.ServerDataLock(store[0]):
                pass
    with m.ServerDataLock(store[0]):
        pass


def test_backup_rejects_missing_manifest_timestamp_before_restoring(store,tmp_path):
    seed(store,'one','simulated')
    backup=m.create_backup(*store)
    target=tmp_path/'no-time.zip'
    with zipfile.ZipFile(store[0]/'backups'/(backup['id']+'.zip')) as src,zipfile.ZipFile(target,'w') as dst:
        for name in src.namelist():
            value=src.read(name)
            if name=='manifest.json':
                body=json.loads(value)
                body.pop('created_at')
                value=json.dumps(body).encode()
            dst.writestr(name,value)
    restored=tmp_path/'new-data'
    with pytest.raises(ValueError,match='创建时间'):
        m.restore_backup(target,restored)
    assert not (restored/'print.sqlite3').exists()


def test_low_disk_space_is_an_explicit_507(store,monkeypatch):
    monkeypatch.setattr(m.shutil,'disk_usage',lambda _:SimpleNamespace(free=1024,total=2048))
    with pytest.raises(HTTPException) as error:
        m.ensure_free_space(store[0],100)
    assert error.value.status_code==507


def test_maintenance_routes_require_admin_and_validate_downloaded_backup(store):
    seed(store,'one','simulated')
    app=FastAPI()
    def admin(request: Request):
        if request.headers.get('Authorization')!='Bearer test-admin':
            raise HTTPException(401,'unauthorized')
    m.install_maintenance(app,*store,admin)
    with TestClient(app) as client:
        assert client.get('/api/admin/maintenance').status_code==401
        assert client.get('/api/file-policy').json()['candidate_defaults']
        headers={'Authorization':'Bearer test-admin'}
        overview=client.get('/api/admin/maintenance',headers=headers)
        assert overview.status_code==200 and overview.json()['cleanup_preview']['eligible_count']==2
        backup=client.post('/api/admin/maintenance/backups',headers=headers,json={'reason':'测试管理员导出'}).json()
        download=client.get(backup['download_url'],headers=headers)
        assert download.status_code==200
        checked=client.post('/api/admin/maintenance/backups/validate',headers=headers,
                            files={'file':('backup.zip',download.content,'application/zip')})
        assert checked.status_code==200 and checked.json()['valid']
        bad=client.put('/api/admin/maintenance/policy',headers=headers,json={'terminal_days':0,'reason':'测试非法策略'})
        assert bad.status_code==422
