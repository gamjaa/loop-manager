"""Authenticated HTTP transport and resident Master / Node processes."""
import argparse
import hashlib
import hmac
import json
import os
import platform
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor,wait
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request,build_opener,ProxyHandler,HTTPRedirectHandler

from loop_manager_internal.application import direct_commands,node
from loop_manager_internal.application.master import Master,TTL,digest,execution_key
from loop_manager_internal.config.settings import Settings
from loop_manager_internal.execution.validation_feedback import redact_secrets
from loop_manager_internal.git.repository import Repository,command
from loop_manager_internal.runtime import revision_runtime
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


def master_revision(root):
    try:
        return command(['git','rev-parse','--verify','HEAD'],cwd=root).stdout.strip()
    except (OSError,RuntimeError):
        return None


def runtime_repository(root,state):
    origin=command(['git','remote','get-url','origin'],cwd=root).stdout.strip()
    return Repository(dict(repo='loop-manager',remote_url=origin,base_branch='HEAD'),state,None)


def prune_previous(root,state):
    # Called by the new child under the service lock, after the old process exited.
    if root.parent!=state/'runtimes':
        return
    try:
        with process_lock(state,name=f'runtime-{root.name}.lock'):
            revision_runtime.prune(runtime_repository(root,state),state,root.name)
    except (OSError,RuntimeError,ValueError) as exc:
        print('이전 runtime 정리 보류: '+redact_secrets(str(exc)),file=sys.stderr)


def checkout(root,state,revision):
    if not isinstance(revision,str) or not revision:
        raise StateError('Master의 Git commit을 확인할 수 없습니다.')
    repository=runtime_repository(root,state)
    try:
        path=revision_runtime.prepare(repository,state,revision)
    except SyntaxError as exc:
        raise StateError(f'갱신할 Python 코드에 구문 오류가 있습니다: {exc}') from exc
    if not repository.git('branch','-r','--contains',revision,cwd=path):
        raise StateError('origin에서 확인할 수 없는 Master commit입니다.')
    return path


def prepare_update(root,state,target):
    path=checkout(root,state,target['revision'])
    if version(path)!=target['runtime']:
        raise StateError('Master의 실행 파일과 게시된 commit의 지문이 다릅니다.')
    return path


def master_update(root,state,branch,current):
    ref='refs/heads/'+branch
    try:
        head=command(['git','ls-remote','--exit-code','--heads','origin',ref],cwd=root,timeout=20).stdout
        revision,actual=head.strip().split()
        if actual!=ref:
            raise StateError('원격 브랜치 확인 실패')
        if revision==current:
            return None
        path=checkout(root,state,revision)
        version(path)
        help_text=command([sys.executable,'-B','-X','utf8',str(path/'loop_manager.py'),'master','--help'],cwd=path).stdout
        if '--update-branch' not in help_text:
            raise StateError('선택한 버전이 Master 자동 갱신을 지원하지 않습니다.')
        return path
    except (OSError,RuntimeError,ValueError) as exc:
        print('Master 갱신 보류: '+redact_secrets(str(exc)),file=sys.stderr)
        return None


class Service:
    def __init__(self,master,token,runtime,revision=None):
        self.master=master
        self.token=token
        self.runtime=runtime
        self.revision=revision
        self.lock=threading.Lock()
        self.wake=threading.Event()
        self.stopping=threading.Event()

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
            if route=='heartbeat' and data.get('auto_update') is True and data['runtime']!=self.runtime:
                return dict(revision=self.revision,runtime=self.runtime)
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
                if self.stopping.is_set():
                    return {'busy':True}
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


def listen(name,request,state,root,settings,runtime,stop,*,child=False):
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
        result['runtime']=runtime
        path=pending/(digest(packed(key))+'.json')
        temp=path.with_suffix('.tmp')
        temp.write_text(packed(dict(key=key,result=result)),encoding='utf8')
        temp.replace(path)
    with process_lock(state), ThreadPoolExecutor(max_workers=cap['slots']+1) as pool:
        if child:
            prune_previous(root,state)
        while not stop.is_set() or active:
            try:
                now=time.monotonic()
                for key,future in list(active.items()):
                    if future.done():
                        del active[key]
                        future.result()
                keys=send('heartbeat',capabilities=cap,active=list(active),auto_update=name!='local')
                if isinstance(keys,dict):
                    expires.clear()
                    if active:
                        stop.wait(3)
                        continue
                    if child:
                        return revision_runtime.HANDOFF_EXIT
                    try:
                        return prepare_update(root,state,keys)
                    except (OSError,RuntimeError,ValueError) as exc:
                        print('Node 갱신 보류: '+redact_secrets(str(exc)),file=sys.stderr)
                        stop.wait(30)
                        continue
                expires={tuple(key):now+TTL for key in keys}
                for path in pending.glob('*.json'):
                    send('report',**json.loads(path.read_text(encoding='utf8')))
                    path.unlink()
                if not stop.is_set() and len(active)<cap['slots']+1:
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
            if stop.is_set() and active:
                wait(active.values(),timeout=3)
            else:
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
    if args.command=='node':
        stop=threading.Event()
        request=remote(url,token)
        directory=state/'nodes'/digest(args.name)
        while True:
            target=listen(args.name,request,directory,root,settings,runtime,stop,child=args.runtime_child)
            if target is None:
                return 0
            if args.runtime_child:
                return target
            # Keep one supervisor even across multiple Master upgrades or rollbacks.
            print(f'Node runtime 전환: {target.name}',file=sys.stderr)
            argv=[sys.executable,'-B','-u',str(target/'loop_manager.py'),'--state-dir',str(state),
                  '--config',str(configuration),'--runtime-child','node',args.name]
            result=subprocess.run(argv,env=dict(os.environ,LOOP_NODE_TOKEN=token),check=False)
            if result.returncode!=revision_runtime.HANDOFF_EXIT:
                return result.returncode
    if settings.mode!='all':
        raise ValueError('Master는 mode=all을 사용하세요.')
    if len(admin)<32 or not admin.isascii():
        raise ValueError('LOOP_MASTER_TOKEN에 32자 이상의 난수를 설정하세요.')
    directory=state/'master-runtime'
    revision=master_revision(root)
    if args.update_branch:
        command(['git','check-ref-format','refs/heads/'+args.update_branch],cwd=root)
    with process_lock(state):
        target=None
        if args.update_branch and not args.runtime_child:
            # Even at the same HEAD, the installation may contain unpublished edits.
            target=master_update(root,directory,args.update_branch,None)
        if target is None:
            target=serve(args,store,state,root,settings,admin,runtime,revision)
        if target is None:
            return 0
        if args.runtime_child:
            receipt=directory/f'handoff-{args.runtime_token}.json'
            revision_runtime.write_handoff(receipt,args.runtime_token,revision,target.name)
            return revision_runtime.HANDOFF_EXIT
    while True:
        token=os.urandom(16).hex()
        receipt=directory/f'handoff-{token}.json'
        print(f'Master runtime 전환: {target.name}',file=sys.stderr)
        argv=[sys.executable,'-B','-u',str(target/'loop_manager.py'),'--state-dir',str(state),
              '--config',str(configuration),'--runtime-child','--runtime-token',token,'master',
              '--listen',args.listen,'--port',str(args.port),'--update-branch',args.update_branch]
        if args.no_local:
            argv.append('--no-local')
        result=subprocess.run(argv,env=dict(os.environ,LOOP_MASTER_TOKEN=admin),check=False)
        if result.returncode!=revision_runtime.HANDOFF_EXIT:
            return result.returncode
        revision=revision_runtime.consume_handoff(receipt,token,target.name)
        target=checkout(root,directory,revision)


def serve(args,store,state,root,settings,admin,runtime,revision):
    with ThreadingHTTPServer((args.listen,args.port),Handler) as server:
        store.initialize()
        master=Master(store,state,root,settings,runtime)
        if args.runtime_child:
            prune_previous(root,state/'master-runtime')
        service=server.service=Service(master,admin,runtime,revision)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        local=None
        if not args.no_local:
            token=os.urandom(32).hex()
            with store.transaction() as db:
                db.execute("INSERT INTO nodes(name,secret) VALUES('local',?) ON CONFLICT(name) DO UPDATE SET secret=excluded.secret",(digest(token),))
            local=threading.Thread(target=listen,args=('local',lambda route,data:service.request(route,token,data),
                state/'local',root,settings,runtime,service.stopping),daemon=True)
            local.start()
        next_check=time.monotonic()+60
        try:
            while True:
                if args.update_branch and time.monotonic()>=next_check:
                    current=revision if args.runtime_child else None
                    target=master_update(root,state/'master-runtime',args.update_branch,current)
                    if target:
                        return target
                    next_check=time.monotonic()+60
                service.wake.clear()
                try:
                    with service.lock:
                        master.cycle()
                except (ValueError,OSError,RuntimeError,sqlite3.Error) as exc:
                    print(redact_secrets(str(exc)),file=sys.stderr)
                service.wake.wait(15)
        except KeyboardInterrupt:
            pass
        finally:
            with service.lock:
                service.stopping.set()
            try:
                if local:
                    local.join()
            finally:
                server.shutdown()
