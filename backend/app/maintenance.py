"""Private file lifecycle, consistent backups, and conservative offline recovery."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager, closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import tempfile
import uuid
import zipfile

from fastapi import Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

LOG = logging.getLogger('campus-print.maintenance')
DEFAULT_POLICY = {'automatic_enabled': True, 'unattached_hours': 24, 'terminal_days': 7, 'min_free_mb': 128}
TERMINAL = {'simulated', 'completed', 'failed', 'cancelled', 'expired'}
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_EXPANDED_BYTES = 1024 * 1024 * 1024
MAX_MEMBERS = 10000
FORMAT = 'campus-print-backup-v1'
VERSION = (Path(__file__).resolve().parents[2]/'VERSION').read_text(encoding='utf-8').strip()


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


@contextmanager
def connection(database):
    conn = sqlite3.connect(database, timeout=20, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout=20000')
    try:
        yield conn
    finally:
        conn.close()


class ServerDataLock:
    """A server owns a data directory for its complete lifespan."""
    def __init__(self, storage):
        self.storage = Path(storage).resolve()
        self.file = None

    def acquire(self):
        self.storage.mkdir(parents=True, exist_ok=True)
        self.file = (self.storage / 'server.lock').open('a+b')
        self.file.seek(0, 2)
        if not self.file.tell():
            self.file.write(b'0')
            self.file.flush()
        self.file.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.close()
            raise RuntimeError('此候选版的数据目录已有服务运行，请勿重复启动。') from None
        return self

    def close(self):
        if self.file:
            self.file.close()
            self.file = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_):
        self.close()


def initialise(storage, database):
    with connection(database) as conn:
        conn.executescript('''
            CREATE TABLE IF NOT EXISTS maintenance_settings (
                id INTEGER PRIMARY KEY CHECK(id=1), policy TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS maintenance_audit (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, message TEXT NOT NULL, created_at TEXT NOT NULL);
        ''')
        conn.execute('INSERT OR IGNORE INTO maintenance_settings VALUES(1,?,?)', (json.dumps(DEFAULT_POLICY), now()))
        columns = {r['name'] for r in conn.execute('PRAGMA table_info(files)')}
        if columns and 'deleted_at' not in columns:
            conn.execute('ALTER TABLE files ADD COLUMN deleted_at TEXT')
    (Path(storage) / 'documents').mkdir(parents=True, exist_ok=True)


def policy_for(database):
    with connection(database) as conn:
        try:
            row = conn.execute('SELECT policy FROM maintenance_settings WHERE id=1').fetchone()
        except sqlite3.OperationalError:
            return dict(DEFAULT_POLICY)
    return {**DEFAULT_POLICY, **json.loads(row['policy'])} if row else dict(DEFAULT_POLICY)


def ensure_free_space(storage, expected_bytes=0):
    storage = Path(storage)
    policy = policy_for(storage / 'print.sqlite3')
    if shutil.disk_usage(storage).free < expected_bytes + policy['min_free_mb'] * 1024 * 1024:
        raise HTTPException(507, '可用磁盘空间不足，已停止接收新的文件；请联系管理人员处理。')


def document_path(storage, relative):
    documents = (Path(storage) / 'documents').resolve()
    if Path(relative).name != relative or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}\.pdf', relative):
        raise ValueError('文件记录中的路径无效，维护操作已停止。')
    target = (documents / relative).resolve()
    if target.parent != documents:
        raise ValueError('文件路径超出文档目录。')
    return target


def audit(conn, kind, message):
    identity, timestamp = uuid.uuid4().hex, now()
    conn.execute('INSERT INTO maintenance_audit VALUES(?,?,?,?)', (identity, kind, message, timestamp))
    # The ordinary admin event stream also records maintenance decisions.
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone():
        conn.execute('INSERT INTO events(id,order_id,type,message,actor,created_at,metadata) VALUES(?,NULL,?,?,?,?,?)',
                     (uuid.uuid4().hex, kind, message, 'maintenance', timestamp, '{}'))


def _cleanup_candidates(conn, storage, policy):
    rows = conn.execute('SELECT * FROM files WHERE deleted_at IS NULL').fetchall()
    protected = set()
    # A successful automatic handoff has no required follow-up. Keep uncertain and
    # manually reviewed handoffs protected until their execution is resolved.
    for row in conn.execute('''SELECT q.source_id,q.final_file_id,o.print_status,
                              o.print_status='submitted' AND EXISTS (
                                  SELECT 1 FROM events e WHERE e.order_id=o.id AND e.type='trial_auto_approved'
                              ) AS automatic_handoff
                              FROM orders o JOIN quotes q ON q.id=o.quote_id'''):
        if row['print_status'] not in TERMINAL and not row['automatic_handoff']:
            protected.update([row['source_id'], row['final_file_id']])
    for row in conn.execute('SELECT source_id,final_file_id FROM quotes WHERE expires_at>=?', (now(),)):
        protected.update([row['source_id'], row['final_file_id']])
    attached = set()
    for row in conn.execute('SELECT q.source_id,q.final_file_id FROM quotes q JOIN orders o ON o.quote_id=q.id'):
        attached.update([row['source_id'], row['final_file_id']])
    clock = datetime.now(timezone.utc)
    selected, tracked = [], set()
    for row in rows:
        tracked.add(row['path'])
        if row['id'] in protected:
            continue
        age_limit = clock - (timedelta(days=policy['terminal_days']) if row['id'] in attached
                             else timedelta(hours=policy['unattached_hours']))
        # Retention starts at the last related order update, not the upload time.
        latest = conn.execute('''SELECT MAX(o.updated_at) FROM orders o JOIN quotes q ON q.id=o.quote_id
                                WHERE q.source_id=? OR q.final_file_id=?''', (row['id'], row['id'])).fetchone()[0]
        stamp = max(row['created_at'], latest or row['created_at'])
        try:
            expired = datetime.fromisoformat(stamp) < age_limit
        except (ValueError, TypeError):
            continue  # An ambiguous timestamp is never permission to delete.
        if expired:
            path = document_path(storage, row['path'])
            selected.append({'id': row['id'], 'path': path, 'size': path.stat().st_size if path.is_file() else 0})
    # Failed transactions may leave an unreferenced UUID PDF. Age it conservatively.
    for path in (Path(storage) / 'documents').glob('*.pdf'):
        if path.name in tracked or not path.is_file() or path.is_symlink():
            continue
        if datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) < clock-timedelta(hours=policy['unattached_hours']):
            selected.append({'id': None, 'path': document_path(storage, path.name), 'size': path.stat().st_size})
    return selected, len(protected)


def cleanup(storage, database, *, dry_run=True, reason='自动清理候选默认保留期内的过期文件'):
    with connection(database) as conn:
        conn.execute('BEGIN IMMEDIATE')
        try:
            policy = json.loads(conn.execute('SELECT policy FROM maintenance_settings WHERE id=1').fetchone()[0])
            selected, protected = _cleanup_candidates(conn, storage, {**DEFAULT_POLICY, **policy})
            deleted_count = deleted_bytes = errors = 0
            if not dry_run:
                for item in selected:
                    try:
                        item['path'].unlink(missing_ok=True)
                        if item['id']:
                            conn.execute('UPDATE files SET deleted_at=? WHERE id=?', (now(), item['id']))
                        deleted_count += 1
                        deleted_bytes += item['size']
                    except OSError:
                        errors += 1
                audit(conn, 'file_cleanup', f'{reason}；已清理{deleted_count}个文件，保留{protected}个受保护引用，失败{errors}个。')
            conn.execute('COMMIT')
        except BaseException:
            conn.execute('ROLLBACK')
            raise
    return {'dry_run': dry_run, 'eligible_count': len(selected), 'eligible_bytes': sum(x['size'] for x in selected),
            'protected_count': protected, 'deleted_count': deleted_count, 'deleted_bytes': deleted_bytes,
            'error_count': errors, 'message': '仅预览，未删除文件。' if dry_run else '清理完成；订单和执行记录继续保留。'}


def backups_list(storage):
    directory = Path(storage) / 'backups'
    result = []
    if directory.exists():
        for meta in directory.glob('*.json'):
            try:
                row = json.loads(meta.read_text(encoding='utf-8'))
                if re.fullmatch(r'[a-f0-9]{32}', row['id']) and (directory / (row['id']+'.zip')).is_file():
                    result.append(row)
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return sorted(result, key=lambda x: x['created_at'], reverse=True)


def create_backup(storage, database, reason='管理员手动备份'):
    storage = Path(storage)
    directory = storage / 'backups'
    directory.mkdir(exist_ok=True)
    backup_id, timestamp = uuid.uuid4().hex, now()
    partial, target = directory/(backup_id+'.part'), directory/(backup_id+'.zip')
    with tempfile.TemporaryDirectory(prefix='backup-', dir=storage) as temporary:
        snapshot = Path(temporary) / 'print.sqlite3'
        with connection(database) as guard:
            guard.execute('BEGIN IMMEDIATE')
            try:
                # A separate read connection sees committed rows while the guard
                # prevents cleanup or new commits during this consistent snapshot.
                with connection(database) as source, closing(sqlite3.connect(snapshot)) as destination:
                    source.backup(destination)
                rows = guard.execute('SELECT * FROM files WHERE deleted_at IS NULL').fetchall()
                files = [(snapshot, 'print.sqlite3')]
                missing_files = []
                for row in rows:
                    path = document_path(storage, row['path'])
                    if path.is_file():
                        files.append((path, 'documents/'+path.name))
                    else:
                        missing_files.append(row['id'])
                size = sum(path.stat().st_size for path, _ in files)
                if size > MAX_ARCHIVE_BYTES:
                    raise ValueError('本地备份超过512MB上限，请先核对保留策略或由维护人员安排离线归档。')
                ensure_free_space(storage, size+snapshot.stat().st_size)
                manifest = {'format': FORMAT, 'application_version': VERSION, 'created_at': timestamp,
                            'files': [], 'missing_file_ids': missing_files}
                with zipfile.ZipFile(partial, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
                    for path, name in files:
                        digest, length = hashlib.sha256(), 0
                        with path.open('rb') as src, archive.open(name, 'w') as dst:
                            while chunk := src.read(1024*1024):
                                dst.write(chunk)
                                digest.update(chunk)
                                length += len(chunk)
                        manifest['files'].append({'path': name, 'size': length, 'sha256': digest.hexdigest()})
                    archive.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False))
                partial.replace(target)
                metadata = {'id': backup_id, 'filename': 'campus-print-backup-'+timestamp[:10]+'-'+backup_id[:8]+'.zip',
                            'created_at': timestamp, 'size_bytes': target.stat().st_size}
                (directory/(backup_id+'.json')).write_text(json.dumps(metadata), encoding='utf-8')
                audit(guard, 'backup_created', f'{reason}；备份{len(files)-1}个PDF，未包含密钥、日志或代理状态。')
                guard.execute('COMMIT')
            except BaseException:
                guard.execute('ROLLBACK')
                partial.unlink(missing_ok=True)
                raise
    return metadata


def _unpack_archive(archive_path, temporary):
    archive_path, temporary = Path(archive_path), Path(temporary)
    if archive_path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ValueError('备份文件超过512MB上限。')
    with zipfile.ZipFile(archive_path) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        if len(entries) > MAX_MEMBERS or len(set(names)) != len(names):
            raise ValueError('备份包含过多或重复条目。')
        if sum(e.file_size for e in entries) > MAX_EXPANDED_BYTES:
            raise ValueError('备份解压后的大小超出限制。')
        if 'manifest.json' not in names or archive.getinfo('manifest.json').file_size > 2*1024*1024:
            raise ValueError('缺少有效的备份清单。')
        for entry in entries:
            name = entry.filename
            valid = name in ('manifest.json', 'print.sqlite3') or bool(re.fullmatch(r'documents/[A-Za-z0-9_-]{1,100}\.pdf', name))
            if not valid or '\\' in name or entry.flag_bits & 1 or (entry.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError('备份含不允许的路径或文件类型。')
        manifest = json.loads(archive.read('manifest.json'))
        if manifest.get('format') != FORMAT or not isinstance(manifest.get('files'), list):
            raise ValueError('不是此候选版支持的备份格式。')
        if manifest.get('application_version') not in {'1.0.0-rc.1', '1.0.0-rc.2', VERSION}:
            raise ValueError('备份应用版本与当前候选版不匹配，请先确认迁移方式。')
        try:
            stamp = datetime.fromisoformat(manifest['created_at'])
            if stamp.tzinfo is None:
                raise ValueError('missing timezone')
        except (KeyError,TypeError,ValueError) as exc:
            raise ValueError('备份缺少有效的创建时间。') from exc
        rows = {row['path']: row for row in manifest['files']}
        if len(rows) != len(manifest['files']) or set(rows) != set(names)-{'manifest.json'} or 'print.sqlite3' not in rows:
            raise ValueError('备份清单与文件不一致。')
        for name, row in rows.items():
            target = (temporary/PurePosixPath(name)).resolve()
            if not target.is_relative_to(temporary.resolve()):
                raise ValueError('备份路径越界。')
            target.parent.mkdir(parents=True, exist_ok=True)
            digest, size = hashlib.sha256(), 0
            with archive.open(name) as src, target.open('wb') as dst:
                while chunk := src.read(1024*1024):
                    size += len(chunk)
                    if size > row['size'] or size > MAX_EXPANDED_BYTES:
                        raise ValueError('备份条目大小不符。')
                    digest.update(chunk)
                    dst.write(chunk)
            if size != row['size'] or digest.hexdigest() != row['sha256']:
                raise ValueError('备份校验失败，文件可能损坏。')
    with closing(sqlite3.connect(temporary/'print.sqlite3')) as conn:
        if conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('备份数据库完整性检查失败。')
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'files','quotes','orders','executions','devices','events','pricing'}.issubset(tables):
            raise ValueError('备份数据库缺少业务表。')
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view') LIMIT 1").fetchone():
            raise ValueError('备份数据库含非预期的触发器或视图。')
        conn.row_factory = sqlite3.Row
        for row in conn.execute('SELECT path FROM files'):
            document_path(temporary,row['path'])
        order_count = conn.execute('SELECT COUNT(*) FROM orders').fetchone()[0]
    return {**manifest, 'order_count': order_count, 'file_count': len(rows)-1,
            'size_bytes': archive_path.stat().st_size}


def validate_backup(archive_path):
    with tempfile.TemporaryDirectory(prefix='campus-backup-check-') as temporary:
        info = _unpack_archive(archive_path, Path(temporary))
    return {'valid': True, 'created_at': info['created_at'], 'file_count': info['file_count'],
            'size_bytes': info['size_bytes'], 'order_count': info['order_count'], 'restore_mode': 'offline',
            'recovery_note': '只恢复至新的空数据目录；恢复后设备暂停，未完成订单须人工核实，禁止自动重印。'}


def restore_backup(archive_path, storage):
    """Recover into a new empty directory. Never overwrite the original data."""
    storage = Path(storage)
    if storage.is_symlink():
        raise ValueError('恢复目标不能是符号链接。')
    storage = storage.resolve()
    if storage.exists() and any(p.name != 'server.lock' for p in storage.iterdir()):
        raise ValueError('恢复目标必须是新的空目录；现有数据不会被覆盖。请选择其他目录。')
    storage.mkdir(parents=True, exist_ok=True)
    with ServerDataLock(storage), tempfile.TemporaryDirectory(prefix='restore-', dir=storage) as temporary:
        temp = Path(temporary)
        info = _unpack_archive(archive_path, temp)
        with closing(sqlite3.connect(temp/'print.sqlite3')) as conn:
            conn.row_factory = sqlite3.Row
            order_columns = {r['name'] for r in conn.execute('PRAGMA table_info(orders)')}
            if 'payment_provider' in order_columns:
                cancelled_trials = conn.execute("""SELECT id FROM orders WHERE payment_provider='trial'
                    AND print_status IN ('awaiting_trial_approval','queued')""").fetchall()
                for row in cancelled_trials:
                    conn.execute("UPDATE orders SET print_status='cancelled',expires_at=NULL,updated_at=? WHERE id=?", (now(), row['id']))
                    conn.execute('INSERT INTO events(id,order_id,type,message,actor,created_at,metadata) VALUES(?,?,?,?,?,?,?)',
                                 (uuid.uuid4().hex,row['id'],'restore_trial_cancelled','备份恢复：待审批和未领取的试印已取消。','maintenance',now(),'{}'))
            changed = conn.execute("""UPDATE orders SET print_status='needs_confirmation',updated_at=?
                WHERE print_status NOT IN ('awaiting_payment','simulated','completed','failed','cancelled','expired')""", (now(),)).rowcount
            conn.execute("UPDATE executions SET status='needs_confirmation',updated_at=? WHERE status IN ('leased','running','submitted')", (now(),))
            conn.execute("UPDATE devices SET agent_id=NULL,last_seen=NULL,paused=1,status='offline'")
            if 'physical_ready' in {r['name'] for r in conn.execute('PRAGMA table_info(devices)')}:
                conn.execute('UPDATE devices SET physical_ready=0')
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='checkout_sessions'").fetchone():
                conn.execute('UPDATE checkout_sessions SET revoked_at=? WHERE revoked_at IS NULL', (now(),))
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mini_local_upload_tickets'").fetchone():
                conn.execute('DELETE FROM mini_local_upload_tickets')
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mock_cashier_orders'").fetchone():
                conn.execute("""UPDATE orders SET print_status='expired',payment_status='closed',updated_at=?
                    WHERE print_status='awaiting_payment' AND payment_status='unpaid' AND id IN
                    (SELECT order_id FROM mock_cashier_orders WHERE status='pending' AND paid_at IS NULL)""", (now(),))
                conn.execute("""UPDATE mock_cashier_orders SET status=CASE WHEN paid_at IS NULL THEN 'expired'
                    ELSE 'review' END WHERE status='pending'""")
            from .native_checkout import hold_native_payments_after_restore
            hold_native_payments_after_restore(conn)
            columns = {r['name'] for r in conn.execute('PRAGMA table_info(files)')}
            if 'deleted_at' not in columns:
                conn.execute('ALTER TABLE files ADD COLUMN deleted_at TEXT')
            for row in conn.execute('SELECT id,path FROM files WHERE deleted_at IS NULL').fetchall():
                # Historical records may describe files already absent at backup time.
                if not document_path(temp, row['path']).is_file():
                    conn.execute('UPDATE files SET deleted_at=? WHERE id=?', (now(), row['id']))
            for row in conn.execute("SELECT id FROM orders WHERE print_status='needs_confirmation'").fetchall():
                conn.execute('INSERT INTO events(id,order_id,type,message,actor,created_at,metadata) VALUES(?,?,?,?,?,?,?)',
                             (uuid.uuid4().hex,row['id'],'restore_review','备份恢复：执行结果须人工核实，未自动重新派发。','maintenance',now(),'{}'))
            conn.commit()
        (temp/'print.sqlite3').replace(storage/'print.sqlite3')
        if (temp/'documents').exists():
            (temp/'documents').rename(storage/'documents')
        else:
            (storage/'documents').mkdir()
        (storage/'restore-info.json').write_text(json.dumps({'restored_at':now(),'backup_created_at':info['created_at'],
                    'requires_review':changed},ensure_ascii=False),encoding='utf-8')
    return {'restored': True, 'order_count': info['order_count'], 'requires_review': changed,
            'message': '已恢复至新目录。请停服后修改PRINT_DATA_DIR，再启动并核实订单、重新注册及恢复设备接单。'}


class PolicyInput(BaseModel):
    automatic_enabled: bool = True
    unattached_hours: int = Field(default=24, ge=1, le=720)
    terminal_days: int = Field(default=7, ge=1, le=365)
    min_free_mb: int = Field(default=128, ge=16, le=8192)
    reason: str = Field(min_length=3, max_length=300)


class ReasonInput(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


class CleanupInput(ReasonInput):
    dry_run: bool = True


def install_maintenance(app, storage, database, require_admin, upload_policy=None):
    storage, database = Path(storage), Path(database)
    initialise(storage, database)
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        with ServerDataLock(storage):
            async with previous(application):
                stop = asyncio.Event()

                async def scheduled_cleanup():
                    delay = 60
                    while not stop.is_set():
                        try:
                            await asyncio.wait_for(stop.wait(), timeout=delay)
                        except asyncio.TimeoutError:
                            try:
                                if policy_for(database)['automatic_enabled']:
                                    await asyncio.to_thread(cleanup, storage, database, dry_run=False)
                            except Exception:
                                LOG.exception('自动文件维护失败，业务数据未被重置。')
                            delay = 3600
                worker = asyncio.create_task(scheduled_cleanup())
                try:
                    yield
                finally:
                    stop.set()
                    await worker
    app.router.lifespan_context = lifespan
    dependencies = [Depends(require_admin)]

    @app.get('/api/file-policy')
    def public_policy():
        policy = policy_for(database)
        return {'unattached_hours':policy['unattached_hours'],'terminal_days':policy['terminal_days'],
                'candidate_defaults':True, **(upload_policy() if upload_policy else {})}

    @app.get('/api/admin/maintenance', dependencies=dependencies)
    def overview():
        with connection(database) as conn:
            stats = dict(conn.execute('''SELECT COUNT(*) AS document_count,COALESCE(SUM(size_bytes),0) AS document_bytes
                FROM files WHERE deleted_at IS NULL''').fetchone())
            stats['deleted_count'] = conn.execute('SELECT COUNT(*) FROM files WHERE deleted_at IS NOT NULL').fetchone()[0]
            actions = [dict(row) for row in conn.execute('SELECT * FROM maintenance_audit ORDER BY created_at DESC,rowid DESC LIMIT 30')]
        disk = shutil.disk_usage(storage)
        return {'policy':policy_for(database), 'storage':{**stats,'free_bytes':disk.free,'total_bytes':disk.total},
                'cleanup_preview':cleanup(storage,database,dry_run=True), 'backups':backups_list(storage),
                'recent_actions':actions, 'restore':{'mode':'offline',
                    'command':'.venv/Scripts/python.exe scripts/restore_backup.py --backup <ZIP路径> --data-dir backend/restored-data --confirm'}}

    @app.put('/api/admin/maintenance/policy', dependencies=dependencies)
    def update_policy(body: PolicyInput):
        policy = body.model_dump(exclude={'reason'})
        with connection(database) as conn:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute('UPDATE maintenance_settings SET policy=?,updated_at=? WHERE id=1',(json.dumps(policy),now()))
            audit(conn,'retention_policy_updated',body.reason+'；更新候选保留策略。')
            conn.execute('COMMIT')
        return policy

    @app.post('/api/admin/maintenance/cleanup', dependencies=dependencies)
    def cleanup_route(body: CleanupInput):
        return cleanup(storage,database,dry_run=body.dry_run,reason=body.reason)

    @app.post('/api/admin/maintenance/backups', dependencies=dependencies)
    def backup_route(body: ReasonInput):
        try:
            backup = create_backup(storage,database,body.reason)
        except (ValueError,OSError,sqlite3.Error) as exc:
            raise HTTPException(409,'备份未完成：'+str(exc)) from exc
        return {'backup':backup,'download_url':f"/api/admin/maintenance/backups/{backup['id']}/download"}

    @app.get('/api/admin/maintenance/backups/{backup_id}/download', dependencies=dependencies)
    def download_backup(backup_id: str):
        if not re.fullmatch('[a-f0-9]{32}',backup_id):
            raise HTTPException(404,'备份不存在。')
        found = next((row for row in backups_list(storage) if row['id']==backup_id),None)
        if not found:
            raise HTTPException(404,'备份不存在。')
        return FileResponse(storage/'backups'/(backup_id+'.zip'),media_type='application/zip',filename=found['filename'])

    @app.post('/api/admin/maintenance/backups/validate', dependencies=dependencies)
    async def validate_route(file: UploadFile = File(...)):
        try:
            with tempfile.TemporaryDirectory(prefix='backup-upload-') as temporary:
                target = Path(temporary)/'upload.zip'
                size = 0
                with target.open('wb') as output:
                    while chunk := await file.read(1024*1024):
                        size += len(chunk)
                        if size > MAX_ARCHIVE_BYTES:
                            raise HTTPException(413,'备份文件最大512MB。')
                        output.write(chunk)
                try:
                    return await asyncio.to_thread(validate_backup,target)
                except (ValueError,KeyError,TypeError,OSError,sqlite3.Error,zipfile.BadZipFile) as exc:
                    raise HTTPException(400,'备份检查失败，文件损坏或格式不受支持。') from exc
        finally:
            await file.close()
