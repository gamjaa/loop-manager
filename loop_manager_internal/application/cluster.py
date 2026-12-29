"""Authenticated HTTP transport and resident Master / Node processes."""
import argparse
import hashlib
import hmac
import json
import os
import platform
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request,build_opener,ProxyHandler,HTTPRedirectHandler

from loop_manager_internal.application import direct_commands,node
from loop_manager_internal.application.master import Master,TTL,digest,execution_key
from loop_manager_internal.config.settings import Settings
from loop_manager_internal.execution.validation_feedback import redact_secrets
from loop_manager_internal.runtime.process_lock import process_lock
from loop_manager_internal.storage.state import StateError,Store,packed

PROTOCOL=1
MAX_BODY=16*1024*1024


def version(root):
    h=hashlib.sha256()
    files=list((root/'loop_manager_internal').rglob('*.py'))+list((root/'docs').glob('AGENTS.*.md'))
    files.extend([root/'loop_manager.py',root/'docs/PLANS.md',root/'skills/product-design/references/quality.md'])
    for path in sorted(files,key=lambda item:item.relative_to(root).as_posix()):
        h.update(path.relative_to(root).as_posix().encode())
        h.update(path.read_text(encoding='utf8').encode())
    return h.hexdigest()


class Service:
    def __init__(self,master,token,runtime):
        self.master=master
        self.token=token
        self.runtime=runtime
        self.lock=threading.Lock()
        self.wake=threading.Event()

    def request(self,route,token,data):
        m=self.master
        if route=='admin':
            if not token.isascii() or not hmac.compare_digest(token,self.token):
                raise PermissionError()
            args=argparse.Namespace(**data)
            if args.command in ('list','logs','status','usage','pause','resume') or (args.command=='nodes' and args.action=='list'):
                return m.admin(args)
            if not self.lock.acquire(timeout=2):
                raise StateError('Master 관측 중입니다. 명령을 다시 요청하세요.')
            try:
                value=m.admin(args)
            finally:
                self.lock.release()
            self.wake.set()
            return value
        name=data['name']
        if not m.store.rows('SELECT 1 FROM nodes WHERE name=? AND secret=?',(name,digest(token))):
            raise PermissionError()
        if data['protocol']!=PROTOCOL or data['runtime']!=self.runtime:
            with m.store.transaction() as db:
                db.execute("UPDATE nodes SET error='runtime/protocol mismatch',seen=0 WHERE name=?",(name,))
            raise StateError('runtime/protocol mismatch')
        if route=='heartbeat':
            cap=data['capabilities']
            if (type(cap['slots'])!=int or not 1<=cap['slots']<=128 or not isinstance(cap['os'],str)
                    or any(not isinstance(cap[k],list) or not all(isinstance(x,str) for x in cap[k])
                           for k in ('roles','tools','providers'))):
                raise ValueError('잘못된 실행 환경')
            with m.store.transaction() as db:
                db.execute("UPDATE nodes SET seen=?,capabilities=?,error=CASE WHEN error='runtime/protocol mismatch' THEN NULL ELSE error END WHERE name=?",
                           (time.time(),packed(cap),name))
                return [list(r) for r in db.execute('SELECT a.repo,a.scope,a.generation,a.request FROM assignments a JOIN projects p USING(repo) '
                    'LEFT JOIN exec_plan_runs e ON e.repo=a.repo AND e.plan_id=a.scope WHERE a.node=? AND a.role IS NOT NULL '
                    'AND a.result IS NULL AND p.enabled=1 AND (a.role IN (\'planner\',\'archive\') OR e.generation=a.generation)',(name,))]
        if route=='report':
            key=data['key']
            if (not isinstance(key,list) or len(key)!=4 or type(key[2])!=int
                    or not all(isinstance(key[i],str) and key[i] for i in (0,1,3))):
                raise ValueError('실행 식별 오류')
            value=m.report(name,key,data['result'])
            self.wake.set()
            return value
        if route=='pull':
            if not isinstance(data.get('request'),str) or not 1<=len(data['request'])<=64:
                raise ValueError('Pull 요청 식별 오류')
            if not self.lock.acquire(blocking=False):
                return {'busy':True}
            try:
                return m.pull(name,data['request'])
            finally:
                self.lock.release()
        raise ValueError('지원하지 않는 요청')


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_POST(self):
        self.connection.settimeout(15)
        try:
            auth=self.headers.get('Authorization','')
            if not auth.startswith('Bearer '):
                raise PermissionError()
            length=int(self.headers.get('Content-Length',0))
            if not 0<length<=MAX_BODY:
                raise ValueError('잘못된 요청 크기')
            result=self.server.service.request(self.path.lstrip('/'),auth[7:],json.loads(self.rfile.read(length)))
            body=packed(result).encode()
            status=200
        except PermissionError:
            status,body=403,b'{}'
        except (ValueError,TypeError,KeyError,AttributeError,IndexError,RuntimeError,OSError,sqlite3.Error) as exc:
            status,body=400,packed({'error':redact_secrets(str(exc))}).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def remote(url,token):
    if not url.startswith(('http://','https://')) or not token:
        raise ValueError('LOOP_MASTER_URL과 인증 토큰이 필요합니다.')
    opener=build_opener(ProxyHandler({}),NoRedirect())
    def request(route,data):
        req=Request(url.rstrip('/')+'/'+route,data=packed(data).encode(),headers={'Authorization':'Bearer '+token})
        try:
            with opener.open(req,timeout=20) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code==400:
                raise StateError(json.load(exc).get('error','요청 오류')) from exc
            raise
    return request


def listen(name,request,state,root,settings,runtime,stop):
    section='node:'+name
    def values(key,default):
        return settings.values.get(section,key,fallback=default).replace(',',' ').split()
    cap=dict(os=platform.system().lower(),tools=values('tools',''),providers=values('providers','codex claude'),
             roles=values('roles','planner worker reviewer verify archive'),slots=settings.max_ai)
    def send(route,**data):
        return request(route,dict(name=name,protocol=PROTOCOL,runtime=runtime,**data))
    pending=state/'reports'
    pending.mkdir(parents=True,exist_ok=True)
    active={}
    request_id=os.urandom(16).hex()
    expires={}
    def run(task,key):
        try:
            result=node.execute(task,state,root,settings,lambda:time.monotonic()<expires.get(key,0))
        except Exception as exc:
            result=dict(error=redact_secrets(str(exc)),uncertain=True)
        path=pending/(digest(packed(key))+'.json')
        temp=path.with_suffix('.tmp')
        temp.write_text(packed(dict(key=key,result=result)),encoding='utf8')
        temp.replace(path)
    with process_lock(state), ThreadPoolExecutor(max_workers=cap['slots']+1) as pool:
        while not stop.is_set():
            try:
                now=time.monotonic()
                keys=send('heartbeat',capabilities=cap,active=list(active))
                expires={tuple(key):now+TTL for key in keys}
                for key,future in list(active.items()):
                    if future.done():
                        future.result()
                        del active[key]
                for path in pending.glob('*.json'):
                    send('report',**json.loads(path.read_text(encoding='utf8')))
                    path.unlink()
                if len(active)<cap['slots']+1:
                    task=send('pull',request=request_id)
                    if task and task.get('busy'):
                        stop.wait(2)
                        continue
                    request_id=os.urandom(16).hex()
                    if task:
                        key=execution_key(task)
                        expires[key]=now+TTL
                        active[key]=pool.submit(run,task,key)
                        continue
            except (OSError,HTTPException,RuntimeError,ValueError,sqlite3.Error) as exc:
                print(redact_secrets(str(exc)),file=sys.stderr)
            stop.wait(3)


def copy_database(store,path,restore):
    from contextlib import closing
    source,target=(Store(path),store) if restore else (store,Store(path))
    with process_lock(store.path.parent,name='loop-manager.lock' if restore else 'backup.lock'):
        with source.connect() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='assignments'").fetchone():
                raise StateError('Master DB가 아닙니다.')
            target.path.parent.mkdir(parents=True,exist_ok=True)
            from tempfile import TemporaryDirectory
            if target.path.exists():
                raise FileExistsError(target.path)
            with TemporaryDirectory(dir=target.path.parent) as directory:
                temporary=os.path.join(directory,'copy.db')
                fd=os.open(temporary,os.O_CREAT|os.O_WRONLY|os.O_EXCL,0o600)
                os.close(fd)
                with closing(sqlite3.connect(temporary)) as dest:
                    db.backup(dest)
                    if dest.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                        raise StateError('백업 무결성 오류')
                    if restore:
                        with dest:
                            dest.execute("DELETE FROM nodes")
                            dest.execute("DELETE FROM external_jobs WHERE kind='late_usage'")
                            dest.execute("UPDATE assignments SET generation=generation+1,node=NULL,role=NULL,result=NULL,request=NULL")
                            dest.execute("UPDATE exec_plan_runs SET generation=generation+1,input_fingerprint=NULL")
                            dest.execute("UPDATE exec_plans SET status='VERIFYING' WHERE status='REVIEWING'")
                            dest.execute("DELETE FROM validation_receipts WHERE EXISTS (SELECT 1 FROM exec_plans p WHERE "
                                         "p.repo=validation_receipts.repo AND p.plan_id=validation_receipts.plan_id AND p.status='VERIFYING')")
                            dest.execute("INSERT OR REPLACE INTO pause_scopes(repo,paused,sequence) VALUES('*',1,1)")
                # Publish only a fully checked, closed copy, without replacing a concurrent writer.
                if os.name=='nt':
                    os.rename(temporary,target.path)
                else:
                    os.link(temporary,target.path)


def dispatch(args,store,state,root,configuration):
    url=os.environ.get('LOOP_MASTER_URL','')
    admin=os.environ.pop('LOOP_MASTER_TOKEN','')
    token=os.environ.pop('LOOP_NODE_TOKEN','')
    if args.command not in ('master','node'):
        direct_commands.output(remote(url,admin)('admin',vars(args)))
        return 0
    settings=Settings(configuration)
    runtime=version(root)
    stop=threading.Event()
    if args.command=='node':
        listen(args.name,remote(url,token),state/'nodes'/digest(args.name),root,settings,runtime,stop)
        return 0
    if settings.mode!='all':
        raise ValueError('Master는 mode=all을 사용하세요.')
    if len(admin)<32 or not admin.isascii():
        raise ValueError('LOOP_MASTER_TOKEN에 32자 이상의 난수를 설정하세요.')
    with process_lock(state), ThreadingHTTPServer((args.listen,args.port),Handler) as server:
        store.initialize()
        master=Master(store,state,root,settings)
        service=server.service=Service(master,admin,runtime)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        local=None
        if not args.no_local:
            token=os.urandom(32).hex()
            with store.transaction() as db:
                db.execute("INSERT INTO nodes(name,secret) VALUES('local',?) ON CONFLICT(name) DO UPDATE SET secret=excluded.secret",(digest(token),))
            local=threading.Thread(target=listen,args=('local',lambda route,data:service.request(route,token,data),
                state/'local',root,settings,runtime,stop),daemon=True)
            local.start()
        try:
            while True:
                service.wake.clear()
                try:
                    with service.lock:
                        master.cycle()
                except (ValueError,OSError,RuntimeError,sqlite3.Error) as exc:
                    print(redact_secrets(str(exc)),file=sys.stderr)
                service.wake.wait(15)
        except KeyboardInterrupt:
            stop.set()
        finally:
            server.shutdown()
            if local:
                local.join()
    return 0
