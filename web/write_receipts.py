"""Single-database write receipts and audit outbox committed with business data."""
from contextlib import contextmanager, closing
from contextvars import ContextVar
import json
import logging
import sqlite3
import time
import threading
import hashlib
import uuid
import weakref

from .errors import APIError
from .audit import _local_now, result_summary

LOG = logging.getLogger(__name__)
_current = ContextVar('web_write_operation', default=None)
TABLE = 'rtdb_web_commits'
_publish_guard = threading.Lock()
_publish_locks: weakref.WeakValueDictionary = weakref.WeakValueDictionary()


class _PublishLock:
    """支持弱引用的单库发布互斥锁，随发布结束自动回收，防止锁字典长期泄漏。"""
    __slots__ = ('_lock', '__weakref__')

    def __init__(self):
        self._lock = threading.Lock()

    def __enter__(self):
        self._lock.acquire()
        return self

    def __exit__(self, exc_type, exc, tb):
        self._lock.release()
        return False


def _publish_lock_for(path):
    key = str(path)
    with _publish_guard:
        lock = _publish_locks.get(key)
        if lock is None:
            lock = _PublishLock()
            _publish_locks[key] = lock
        return lock


@contextmanager
def operation(manager, method, parts, query, payload, descriptor):
    from .tasks import current_task
    from .task_store import request_fingerprint
    task = current_task()
    category, title, table = descriptor
    context = dict(manager=manager, id=task['id'] if task else uuid.uuid4().hex,
                   fingerprint=task['fingerprint'] if task else request_fingerprint(manager.database_file,method,parts,query,payload),
                   committed=False, started=time.perf_counter(), category=category, operation=title,
                   enabled=method!='GET' and len(parts)==3 and parts[0]=='tables' and parts[2] in ('rows','cell-edits','clear','import','sql','schema'),
                   parts=parts,
                   method=method, path='/api/manage/'+'/'.join(parts), table=table)
    token = _current.set(context)
    try:
        yield context
    finally:
        _current.reset(token)


def write(table, callback):
    started=time.perf_counter()
    result=table._write(lambda connection: in_transaction(connection,callback))
    from .tasks import record_timing
    record_timing('transaction_ms',started)
    mark_committed(result)
    return result


def mark_committed(result):
    context = _current.get()
    if context and context['enabled'] and context['manager'].database_file:
        context.update(committed=True,result=result)


def committed_result():
    context=_current.get()
    return context.get('result') if context and context['committed'] else None


def in_transaction(connection, callback):
    """Caller owns BEGIN/COMMIT, including all DDL and the durable receipt."""
    context=_current.get()
    if not context or not context['enabled'] or not context['manager'].database_file:return callback(connection)
    connection.execute(f'CREATE TABLE IF NOT EXISTS {TABLE} (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result TEXT NOT NULL, event TEXT NOT NULL, delivered INTEGER NOT NULL DEFAULT 0)')
    connection.execute(f'CREATE INDEX IF NOT EXISTS rtdb_web_pending ON {TABLE}(delivered) WHERE delivered=0')
    existing=connection.execute(f'SELECT fingerprint,result FROM {TABLE} WHERE id=?',(context['id'],)).fetchone()
    if existing:
        if existing[0]!=context['fingerprint']:raise APIError(409,'请求编号已用于不同的写入内容')
        from .receipt_maintenance import decode_result
        return decode_result(connection,context['id'],existing[1])
    result=callback(connection)
    started=time.perf_counter()
    event=dict(id=context['id'],request_id=context['id'],timestamp=_local_now().isoformat(timespec='milliseconds'),
               database=context['manager'].database_file,category=context['category'],operation=context['operation'],
               status='success',http_status=200,method=context['method'],path=context['path'],table=context['table'],
               duration_ms=round((time.perf_counter()-context['started'])*1000,2),result=result_summary(result),error=None)
    connection.execute(f'INSERT INTO {TABLE}(id,fingerprint,result,event) VALUES(?,?,?,?)',
                       (context['id'],context['fingerprint'],json.dumps(result,ensure_ascii=False,allow_nan=False),json.dumps(event,ensure_ascii=False,allow_nan=False)))
    from .tasks import record_timing
    record_timing('receipt_ms',started)
    return result


def record_step(connection, name, result):
    context=_current.get()
    if not context or not context['manager'].database_file or context['parts'] not in (['definition-import'],['restore']):return
    connection.execute('CREATE TABLE IF NOT EXISTS rtdb_web_steps (request_id TEXT NOT NULL, name TEXT NOT NULL, fingerprint TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(request_id,name))')
    connection.execute('INSERT INTO rtdb_web_steps VALUES(?,?,?,?)',
                       (context['id'],name,context['fingerprint'],json.dumps(result,ensure_ascii=False,allow_nan=False)))
    child={**context,'id':hashlib.sha256((context['id']+':'+name).encode()).hexdigest()[:32],
           'enabled':True,'table':name,'operation':context['operation']+'：提交表 '+name}
    token=_current.set(child)
    try:in_transaction(connection,lambda _:result)
    finally:_current.reset(token)
    context['steps_written']=True


def steps(manager, ident, signature):
    with manager.read_scope(), closing(sqlite3.connect((manager.data_dir/manager.database_file).as_uri()+'?mode=ro',uri=True,timeout=5)) as connection:
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE name='rtdb_web_steps' AND type='table'").fetchone():return []
        return [json.loads(row[0]) for row in connection.execute('SELECT result FROM rtdb_web_steps WHERE request_id=? AND fingerprint=? ORDER BY rowid',(ident,signature))]


def receipt(manager, ident, signature):
    with manager.read_scope(), closing(sqlite3.connect((manager.data_dir/manager.database_file).as_uri()+'?mode=ro',uri=True,timeout=5)) as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(TABLE,)).fetchone():
            return None
        row = c.execute(f'SELECT fingerprint,result FROM {TABLE} WHERE id=?',(ident,)).fetchone()
        if not row: return None
        if row[0] != signature: raise APIError(409,'数据库回执与任务请求不一致，请核查')
        from .receipt_maintenance import decode_result
        return decode_result(c,ident,row[1])


def publish(manager, ident=None, *, recovery=False, batch_size=200, max_bytes=2*1024*1024, return_more=False):
    """Never turn a committed operation into a reported failure of the data write."""
    try:
        if manager.read_only or not manager.database_file:
            return (True, False) if return_more else True
        db_path = manager.data_dir / manager.database_file
        if not db_path.is_file():
            return (True, False) if return_more else True
        # 空库或无待同步回执时先走无写锁只读快探查，避免刷盘与 WAL 写锁争用。
        if ident is None:
            with manager.read_scope(), closing(sqlite3.connect(db_path.as_uri()+'?mode=ro',uri=True,timeout=5)) as ro:
                if not ro.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone():
                    return (True, False) if return_more else True
                if not ro.execute(f'SELECT 1 FROM {TABLE} WHERE delivered=0 LIMIT 1').fetchone():
                    return (True, False) if return_more else True
        with _publish_lock_for(db_path), manager.read_scope(), closing(sqlite3.connect(db_path.as_uri()+'?mode=rw',uri=True,timeout=5)) as c:
            if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(TABLE,)).fetchone():
                return (True, False) if return_more else True
            cursor=c.execute(f'SELECT id,event FROM {TABLE} WHERE delivered=0'+(' AND id=?' if ident else '')+' ORDER BY rowid LIMIT ?', ((ident,batch_size) if ident else (batch_size,)))
            rows=[];size=0
            for row in cursor:
                count=len(row[1].encode('utf-8'))
                if rows and size+count>max_bytes:break
                rows.append(row);size+=count
            cursor.close()
            if not rows:
                return (True, False) if return_more else True
            if len(rows)==1:
                logged=manager.audit_log.write_event(json.loads(rows[0][1]), recovery=recovery) is not None
            else:
                logged=manager.audit_log.write_events([json.loads(encoded) for _,encoded in rows], recovery=recovery)
            if not logged: return (False, False) if return_more else False
            with c:
                c.executemany(f'UPDATE {TABLE} SET delivered=1 WHERE id=?', [(ident,) for ident,_ in rows])
            more = bool(c.execute(f'SELECT 1 FROM {TABLE} WHERE delivered=0 LIMIT 1').fetchone()) if return_more else False
        return (True, more) if return_more else True
    except Exception as error:
        LOG.warning('同步审计回执失败 (%s): %s', getattr(manager, 'database_file', None), error)
        return (False, False) if return_more else False


def pending(manager):
    if manager.read_only:
        return False
    with manager.read_scope(),closing(sqlite3.connect((manager.data_dir/manager.database_file).as_uri()+'?mode=ro',uri=True,timeout=5)) as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name=?",(TABLE,)).fetchone():return False
        return bool(c.execute(f'SELECT 1 FROM {TABLE} WHERE delivered=0 LIMIT 1').fetchone())


def _receipt_databases(manager):
    from .sqlite_service import is_listed_database
    for path in manager.data_dir.iterdir():
        if path.resolve() == path and is_listed_database(path):
            yield path.name


def recover_pending(manager):
    for filename in _receipt_databases(manager):
        try:
            scoped=manager.for_database(filename)
            while True:
                ok, more = publish(scoped, recovery=True, return_more=True)
                if not ok or not more:
                    break
        except Exception as exc:
            rlog = getattr(manager, 'runtime_log', None)
            if rlog is not None:
                rlog.log_throttled(f'receipts_recover:{filename}', 'WARNING', 'receipts', 'recover_failed', f'启动恢复审计回执失败：{filename}', cooldown_sec=60.0, exc=exc)


class AuditDelivery:
    """Bounded, coalescing notification queue. The durable queue lives in SQLite."""
    def __init__(self, manager):
        self.manager=manager; self.condition=threading.Condition(); self.pending={}
        self.active=None; self.stopping=False; self.error=None
        self.retry_at={};self.errors={};self.archive_queue={};self.archive_active=None;self.archive_due={};self.archive_errors={}
        self.pending={filename:True for filename in _receipt_databases(manager)}
        self.thread=threading.Thread(target=self._run,name='rtdb-audit-delivery',daemon=True)
        self.thread.start()

    def enqueue(self, filename, recovery=False):
        with self.condition:
            self.pending[filename]=self.pending.get(filename,False) or recovery
            self.condition.notify_all()

    def request_archive(self,filename):
        with self.condition:
            self.archive_queue[filename]=True;self.condition.notify_all()

    def status(self):
        with self.condition:
            return dict(pending_databases=sorted(set(self.pending)|({self.active} if self.active else set())),
                        error='；'.join(f'{name}：{error}' for name,error in self.errors.items()) or None,
                        archive_databases=sorted(set(self.archive_queue)|({self.archive_active} if self.archive_active else set())),
                        archive_errors=dict(self.archive_errors),batch_limit=200,batch_bytes=2*1024*1024)

    def _has_ready_work(self, now, database_file=None):
        """仅检查当前就绪（未处于失败退避期）或正在投递的任务，防止出错无关库阻塞 drain。"""
        if database_file is not None:
            if self.active == database_file:
                return True
            return database_file in self.pending and self.retry_at.get(database_file, 0) <= now
        if self.active is not None:
            return True
        return any(self.retry_at.get(name, 0) <= now for name in self.pending)

    def drain(self, timeout=5, database_file=None):
        deadline=time.monotonic()+timeout
        with self.condition:
            self.condition.notify_all()
            while self._has_ready_work(time.monotonic(), database_file):
                remaining=deadline-time.monotonic()
                if remaining<=0:return False
                self.condition.wait(remaining)
            return True

    def _run(self):
        while True:
            with self.condition:
                while True:
                    if self.stopping:return
                    now=time.monotonic()
                    for name,due in self.archive_due.items():
                        if due<=now:self.archive_queue.setdefault(name,True)
                    filename=next((name for name in self.pending if self.retry_at.get(name,0)<=now),None)
                    archival=filename is None
                    if archival:filename=next(iter(self.archive_queue),None)
                    if filename is not None:break
                    self.condition.wait(1 if self.pending else 60)
                if archival:
                    self.archive_queue.pop(filename);self.archive_active=filename
                else:
                    self.condition.wait(.05)
                    if self.stopping:return
                    recovery=self.pending.pop(filename);self.active=filename
            more=False;archive_warning=None;gone=False
            try:
                scoped=self.manager.for_database(filename)
                if not (scoped.data_dir / scoped.database_file).is_file():
                    gone=True;ok=True
                elif archival:
                    from .receipt_maintenance import archive_batch
                    result=archive_batch(scoped);ok=True;more=result['more']
                    if result['archived'] and not scoped.record_operation(category='system',operation='压缩历史回执',status='success',
                            http_status=200,method='SYSTEM',path='/receipt-maintenance',result=result):
                        archive_warning='回执压缩已完成，维护日志写入失败'
                else:
                    ok, more = publish(scoped, recovery=recovery, return_more=True)
            except APIError as error:
                if error.status==404:
                    gone=True;ok=True
                else:
                    ok=False
                    rlog = getattr(self.manager, 'runtime_log', None)
                    if rlog is not None:
                        rlog.log_throttled(f'receipts_api:{archival}:{filename}', 'WARNING', 'receipts', 'archive_failed' if archival else 'delivery_failed', f'审计回执{"归档" if archival else "投递"}失败 ({filename})', cooldown_sec=60.0, exc=error)
                    if archival:
                        archive_warning=f'回执压缩失败，将自动重试：{error}'
                        try:self.manager.record_operation(category='system',operation='压缩历史回执',status='failure',http_status=500,
                            method='SYSTEM',path='/receipt-maintenance',result={'database':filename},error=error)
                        except Exception:pass
            except Exception as error:
                ok=False
                rlog = getattr(self.manager, 'runtime_log', None)
                if rlog is not None:
                    rlog.log_throttled(f'receipts_err:{archival}:{filename}', 'ERROR', 'receipts', 'archive_error' if archival else 'delivery_error', f'审计回执{"归档" if archival else "投递"}异常 ({filename})', cooldown_sec=60.0, exc=error)
                if archival:
                    archive_warning=f'回执压缩失败，将自动重试：{error}'
                    try:self.manager.record_operation(category='system',operation='压缩历史回执',status='failure',http_status=500,
                        method='SYSTEM',path='/receipt-maintenance',result={'database':filename},error=error)
                    except Exception:pass
            with self.condition:
                if gone:
                    # 数据库文件已删除，清理对应投递与归档队列，避免无限重试阻塞 drain/close。
                    if archival:
                        self.archive_active=None
                    else:
                        self.active=None
                    self.pending.pop(filename,None);self.errors.pop(filename,None);self.retry_at.pop(filename,None)
                    self.archive_queue.pop(filename,None);self.archive_due.pop(filename,None);self.archive_errors.pop(filename,None)
                elif archival:
                    self.archive_active=None;self.archive_due[filename]=time.monotonic()+3600
                    if ok:
                        self.archive_errors.pop(filename,None)
                        if more:self.archive_queue.setdefault(filename,True)
                    else:self.archive_errors[filename]='回执压缩失败，将自动重试'
                    if archive_warning:self.archive_errors[filename]=archive_warning
                else:
                    self.active=None
                    if not ok:
                        self.pending[filename]=True;self.retry_at[filename]=time.monotonic()+2
                        self.errors[filename]='日志同步失败，审计事件保留，将自动重试'
                    else:
                        self.errors.pop(filename,None);self.retry_at.pop(filename,None)
                        if more:self.pending[filename]=self.pending.get(filename,False) or recovery
                        if filename not in self.archive_due:self.archive_due[filename]=0
                self.condition.notify_all()

    def close(self):
        self.drain(3)
        with self.condition:self.stopping=True;self.condition.notify_all()
        self.thread.join(10)
