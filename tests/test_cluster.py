import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from loop_manager_internal.application import node
from loop_manager_internal.application.cluster import Service,Handler,ThreadingHTTPServer,remote
from loop_manager_internal.application.master import Master,execution_key
from loop_manager_internal.storage.state import packed
from loop_manager_internal.config.settings import Settings
from loop_manager_internal.storage.state import Store,StateError


class ClusterTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        config=self.root/'test.ini'
        config.write_text('[loop]\nmax_ai_calls=1\nverify_timeout_seconds=30\n')
        self.settings=Settings(config)
        self.store=Store(self.root/'master.db')
        self.store.initialize()
        self.repo='owner/repo'
        self.store.register(self.repo,self.root,'https://github.com/owner/repo.git','main','codex')
        with self.store.transaction() as db:
            db.execute("INSERT INTO requirements(repo,requirement_id,source_path,source_oid) VALUES(?,'R-001','path','oid')",(self.repo,))
            db.execute("INSERT INTO tasks(repo,task_id,requirement_id,source_path,source_oid,title,depends_on,"
                       "complexity,risk,priority,branch,ready_at) VALUES(?,'T-001','R-001','path','oid','task','[]','low','low','normal','branch',1)",(self.repo,))
            db.execute("INSERT INTO task_runs(repo,task_id) VALUES(?,'T-001')",(self.repo,))
        self.m=Master(self.store,self.root,self.root,self.settings,'test')
        self.m.ready.add(self.repo)
        self.service=Service(self.m,'secret','test')
        self.cap=dict(roles=['worker','reviewer','verify'],slots=1,tools=['java'],os='linux',providers=['codex'])
        self.key=(self.repo,'T-001')

    def register(self,name,**cap):
        token=self.m.admin(argparse.Namespace(command='nodes',action='register',name=name))['token']
        data=dict(name=name,protocol=2,runtime='test',capabilities=dict(self.cap,**cap))
        self.service.request('heartbeat',token,data)
        return token,data

    def test_http_auth_protocol_authority_and_retry(self):
        token,data=self.register('agent')
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
            server.service=self.service
            thread=Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                url='http://127.0.0.1:'+str(server.server_port)
                with self.assertRaises(HTTPError):
                    remote(url,'wrong')('pull',dict(data,request='first'))
                send=remote(url,token)
                with self.assertRaisesRegex(StateError,'protocol'):
                    send('heartbeat',dict(data,protocol=1))
                task=send('pull',dict(data,request='first'))
                self.assertEqual(send('pull',dict(data,request='first')),task)
                key=list(execution_key(task))
                self.assertEqual(send('heartbeat',data),[key])
                report=dict(data,key=key,result=dict(runtime='test',outcome='pass',candidate_sha='a'*40,evidence='ok'))
                self.assertEqual(send('report',dict(report,key=key[:-1]+['wrong'])),'stale')
                self.assertEqual(send('report',report),'accepted')
                self.assertEqual(send('report',report),'duplicate')
                self.assertEqual(send('report',dict(report,result={})), 'conflict')
                self.assertEqual(send('pull',dict(data,request='second'))['stage'],'verify')
                self.assertEqual(send('report',report),'stale')
            finally:
                server.shutdown()
                thread.join()

    def test_invalid_report_is_atomic_and_node_bound(self):
        self.register('agent')
        key=execution_key(self.m.pull('agent','first'))
        valid=dict(runtime='test',outcome='pass',evidence='ok',candidate_sha='a'*40)
        self.assertEqual(self.m.report('other',key,valid),'stale')
        for index in (3,4,5):
            changed=list(key)
            changed[index]='wrong'
            self.assertEqual(self.m.report('agent',changed,valid),'stale')
        with self.assertRaises(ValueError):
            self.m.report('agent',key,dict(valid,candidate_sha='bad'))
        self.assertEqual(self.m.active('agent'),[list(key)])
        self.assertEqual(self.m.report('agent',key,valid),'accepted')
        new=execution_key(self.m.pull('agent','second'))
        with self.assertRaises(ValueError):
            self.m.report('agent',new,dict(valid,candidate_sha='b'*40))
        self.assertEqual(self.store.task(*self.key)['candidate_sha'],'a'*40)

    def test_local_and_wire(self):
        outcomes=[]
        for name in ('local','agent'):
            with self.store.transaction() as db:
                db.execute("DELETE FROM assignments")
                db.execute("DELETE FROM validation_receipts")
                db.execute("UPDATE tasks SET status='READY',block_reason=NULL")
                db.execute("UPDATE task_runs SET generation=0,candidate_sha=NULL")
            if name=='local':
                with self.store.transaction() as db:
                    db.execute("INSERT INTO nodes(name,seen,capabilities) VALUES('local',1e12,?)",(packed(self.cap),))
            else:
                token,data=self.register(name)
            results=[]
            for i,outcome in enumerate((dict(outcome='pass',candidate_sha='a'*40,evidence='ok'),
                                        dict(outcome='blocked',evidence='verify failed'))):
                calls=[]
                if name=='local':
                    def execute(task,state,root,settings,current):
                        self.assertTrue(current())
                        calls.append(task)
                        return outcome
                    accepted=self.m.local(execute)
                    task=calls[0]
                    def report():
                        return self.m.report(name,key,result)
                else:
                    task=self.service.request('pull',token,dict(data,request=str(i)))
                    def report():
                        return self.service.request('report',token,dict(data,key=list(key),result=result))
                if i:
                    results.append(report())
                key=execution_key(task)
                result=dict(outcome,runtime='test')
                results.extend([accepted if name=='local' else report(),report(),key[:-1]])
                results.append(self.store.rows('SELECT status,block_reason,wait_reason FROM tasks'))
            self.assertEqual(results[4],'stale')
            self.assertEqual(results[-1][0]['block_reason'],'verify failed')
            self.assertEqual(len(self.store.rows('SELECT * FROM validation_receipts')),2)
            outcomes.append(results)
        self.assertEqual(*outcomes)

    def test_capability_generation_and_restore(self):
        token,data=self.register('agent',providers=['agy'])
        self.assertIsNone(self.m.pull('agent','1'))
        self.service.request('heartbeat',token,dict(data,capabilities=self.cap))
        key=execution_key(self.m.pull('agent','2'))
        from loop_manager_internal.application.cluster import copy_database
        backup=self.root/'backup.db'
        copy_database(self.store,backup,False)
        restored=Store(self.root/'restore.db')
        copy_database(restored,backup,True)
        self.assertTrue(restored.paused('*'))
        self.assertIsNone(restored.rows('SELECT secret FROM nodes')[0]['secret'])
        self.assertEqual(Master(restored,self.root,self.root,self.settings,'test').report('agent',key,{}),'stale')
        with self.store.transaction() as db:
            db.execute('UPDATE task_runs SET generation=generation+1')
        self.assertFalse(self.m.active('agent'))
        self.assertIsNone(self.m.pull('agent','2'))
        self.assertEqual(self.m.report('agent',key,{}),'stale')

    def test_upgrade_revokes_outstanding_authority_and_acknowledges_old_pending_report(self):
        token,data=self.register('agent')
        key=list(execution_key(self.m.pull('agent','first')))
        updated=Master(self.store,self.root,self.root,self.settings,'next')
        service=Service(updated,'secret','next')
        payload=dict(data,runtime='next')
        self.assertEqual(service.request('heartbeat',token,payload),[])
        result=dict(runtime='test',outcome='pass',candidate_sha='a'*40,evidence='old')
        self.assertEqual(service.request('report',token,dict(payload,key=key,result=result)),'stale')
        task=self.store.task(*self.key)
        self.assertEqual(task['status'],'BLOCKED')
        self.assertIsNone(task['candidate_sha'])
        self.assertFalse(self.store.rows('SELECT 1 FROM assignments WHERE result IS NULL'))

    def test_parser_version_and_child_exit_signals(self):
        import os
        from loop_manager_internal.application import cluster
        from loop_manager_internal.runtime import revision_runtime
        parser='skills/product-design/scripts/requirement_documents.py'
        for name in (parser,'loop_manager.py','skills/product-design/references/quality.md'):
            file=self.root/name
            file.parent.mkdir(parents=True,exist_ok=True)
            file.write_text('one')
        before=cluster.version(self.root)
        (self.root/parser).write_text('two')
        self.assertNotEqual(cluster.version(self.root),before)
        self.assertTrue(revision_runtime.execution_input(parser))
        self.assertFalse(revision_runtime.execution_input('docs/PLANS.md'))
        for command in ('node','master'):
            for code in (0,1,75):
                args=argparse.Namespace(command=command,name='agent',runtime_child=False,update_branch='main',
                                        listen='127.0.0.1',port=0,no_local=True)
                target=self.root/('a'*40)
                env=dict(LOOP_MASTER_TOKEN='a'*32,LOOP_NODE_TOKEN='secret',LOOP_MASTER_URL='http://localhost')
                with patch.dict(os.environ,env),patch.object(cluster,'command'),patch.object(cluster,'master_revision'), \
                     patch.object(cluster,'master_update',return_value=target),patch.object(cluster,'listen',return_value=target), \
                     patch.object(cluster.subprocess,'run',return_value=Mock(returncode=code)) as child:
                    self.assertEqual(cluster.dispatch(args,self.store,self.root,self.root,self.settings.path),code)
                    child.assert_called_once()

    def test_git_master_tracks_selected_branch_and_node_restarts_from_own_origin(self):
        import os
        import shutil
        from loop_manager_internal.application import cluster
        from loop_manager_internal.git.repository import command
        root=Path(__file__).resolve().parents[1]
        source=self.root/'source'
        installed=self.root/'installed'
        command(['git','init','--initial-branch=main',str(source)])
        shutil.copytree(root/'loop_manager_internal',source/'loop_manager_internal',
                        ignore=shutil.ignore_patterns('__pycache__'))
        for relative in ('skills/product-design/scripts/requirement_documents.py','skills/product-design/references/quality.md'):
            (source/relative).parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(root/relative,source/relative)
        # Exit the real child after the first successful Pull instead of serving forever.
        (source/'loop_manager.py').write_text("""REWRITE_RUNTIME_VERSION = 2
from loop_manager_internal.application import cluster
from loop_manager_internal.application.entrypoint import main
from loop_manager_internal.catalog.workflow import rules
from pathlib import Path
assert Path(rules.__file__).resolve()==Path(__file__).resolve().parent/'skills/product-design/scripts/requirement_documents.py'
original=cluster.remote
def once(url,token):
    request=original(url,token)
    def send(route,data):
        result=request(route,data)
        if route=='pull':
            raise SystemExit(0)
        return result
    return send
cluster.remote=once
def finish_cycle(self):
    raise KeyboardInterrupt
cluster.Master.cycle=finish_cycle
raise SystemExit(main())
""",encoding='utf8')
        command(['git','add','.'],cwd=source)
        command(['git','-c','user.name=Test','-c','user.email=test@example.com','commit','-m','runtime'],cwd=source)
        command(['git','clone',str(source),str(installed)])
        command(['git','checkout','-b','release/test'],cwd=source)
        parser=source/'skills/product-design/scripts/requirement_documents.py'
        parser.write_text(parser.read_text(encoding='utf8')+'\nRELEASE = True\n',encoding='utf8')
        command(['git','-c','user.name=Test','-c','user.email=test@example.com','commit','-am','release'],cwd=source)
        command(['git','checkout','main'],cwd=source)
        (installed/'skills/product-design/scripts/requirement_documents.py').write_text('# local edits')
        token,_=self.register('build')
        revision=command(['git','rev-parse','release/test'],cwd=source).stdout.strip()
        state=self.root/'master state'
        args=argparse.Namespace(command='master',port=0,listen='127.0.0.1',no_local=True,
                                update_branch='release/test',runtime_child=False)
        with patch.dict(os.environ,LOOP_MASTER_TOKEN='a'*32):
            self.assertEqual(cluster.dispatch(args,None,state,installed,self.settings.path),0)
        self.assertTrue(Store(state/'loop-manager.db').rows("SELECT 1 FROM sqlite_master WHERE name='nodes'"))
        release=state/'master-runtime'/'runtimes'/revision
        self.assertEqual(cluster.master_revision(release),revision)
        self.assertIsNone(cluster.master_update(release,state/'master-runtime','release/test',revision))
        self.assertTrue((state/'master-runtime'/f'runtime-{revision}.lock').exists())
        runtime=cluster.version(release)
        self.m.ready.clear()
        state=self.root/'node state'
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
            server.service=Service(self.m,'secret',runtime,revision)
            thread=Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                args=argparse.Namespace(command='node',name='build',runtime_child=False)
                env=dict(LOOP_MASTER_URL='http://127.0.0.1:'+str(server.server_port),LOOP_NODE_TOKEN=token)
                run=cluster.subprocess.run
                with patch.dict(os.environ,env),patch.object(cluster.subprocess,'run',
                        side_effect=lambda *a,**kw:run(*a,**dict({'timeout':15},**kw))):
                    self.assertEqual(cluster.dispatch(args,None,state,installed,self.settings.path),0)
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual((installed/'skills/product-design/scripts/requirement_documents.py').read_text(),'# local edits')
        directory=state/'nodes'/cluster.digest('build')
        self.assertEqual(cluster.version(directory/'runtimes'/revision),runtime)
        self.assertIsNone(self.store.rows("SELECT error FROM nodes WHERE name='build'")[0]['error'])
        with self.assertRaisesRegex(StateError,'지문'):
            cluster.prepare_update(installed,directory,dict(revision=revision,runtime='unpublished'))
        # Even when local HEAD matches origin, the running copy must exclude local edits.
        main=cluster.master_revision(installed)
        args=argparse.Namespace(command='master',port=0,listen='127.0.0.1',no_local=True,
                                update_branch='main',runtime_child=False)
        state=self.root/'master state'
        with patch.dict(os.environ,LOOP_MASTER_TOKEN='a'*32):
            self.assertEqual(cluster.dispatch(args,None,state,installed,self.settings.path),0)
        self.assertFalse(release.exists())
        self.assertEqual(cluster.version(state/'master-runtime'/'runtimes'/main),cluster.version(source))
        self.assertEqual((installed/'skills/product-design/scripts/requirement_documents.py').read_text(),'# local edits')

    def test_update_waits_for_running_node_and_preserves_pending_report(self):
        from threading import Event
        from loop_manager_internal.application import cluster
        done=Event()
        change=Event()
        stop=Mock()
        stop.is_set.return_value=False
        task=dict(repo=self.repo,target_id='T-001',generation=1,stage='worker',input_fingerprint='input',authority='grant')
        def request(route,data):
            if route=='pull':
                self.assertFalse(change.is_set())
                return task
            self.assertEqual(route,'heartbeat')
            if data['active'] or change.is_set():
                change.set()
                return dict(revision='a'*40,runtime='new')
            return []
        def execute(*args):
            self.assertTrue(change.wait(3))
            done.set()
            return dict(head='saved')
        def update(*args):
            self.assertTrue(done.is_set())
            self.assertEqual(len(list((self.root/'reports').glob('*.json'))),1)
            return self.root/'updated'
        stop.wait.side_effect=lambda _:done.wait(0.01)
        with patch.object(node,'execute',side_effect=execute),patch.object(cluster,'prepare_update',side_effect=update):
            self.assertEqual(cluster.listen('build',request,self.root,self.root,self.settings,'old',stop),self.root/'updated')

    def test_bad_runtime_keeps_master_running_and_node_waiting(self):
        from loop_manager_internal.application import cluster
        revision='a'*40
        remote=Mock(stdout=revision+'\trefs/heads/main\n')
        with patch.object(cluster,'command',return_value=remote), \
             patch.object(cluster.revision_runtime,'prepare',side_effect=SyntaxError('invalid')), \
             patch('sys.stderr') as errors:
            self.assertIsNone(cluster.master_update(self.root,self.root,'main','b'*40))
            self.assertTrue(errors.write.called)
            with self.assertRaisesRegex(StateError,'구문 오류'):
                cluster.prepare_update(self.root,self.root,dict(revision=revision,runtime='new'))

    def test_local_update_renews_running_job_and_stops_new_pulls(self):
        from threading import Event
        from loop_manager_internal.application import cluster
        token,data=self.register('build')
        self.service.stopping.set()
        self.assertTrue(self.service.request('pull',token,dict(data,request='req'))['busy'])
        stop,renewed=Event(),Event()
        task=dict(repo=self.repo,target_id='T-001',generation=1,stage='worker',input_fingerprint='input',authority='grant')
        key=execution_key(task)
        reports=[]
        def request(route,payload):
            if route=='heartbeat':
                if payload['active']:
                    renewed.set()
                return [key]
            if route=='report':
                reports.append(payload['result'])
                return True
            self.assertFalse(stop.is_set())
            stop.set()
            return task
        def execute(task,state,root,settings,authorized):
            self.assertTrue(renewed.wait(3))
            return dict(authorized=authorized())
        with patch.object(cluster.node,'execute',side_effect=execute):
            cluster.listen('local',request,self.root,self.root,self.settings,'old',stop)
        self.assertEqual(reports,[dict(authorized=True,runtime='old')])

    def test_resident_master_retries_and_hands_off_next_revision(self):
        import os
        from loop_manager_internal.application import cluster
        from loop_manager_internal.runtime import revision_runtime
        directory=self.root/'master-runtime'
        target=directory/'runtimes'/('b'*40)
        target.mkdir(parents=True)
        args=argparse.Namespace(command='master',listen='127.0.0.1',port=0,no_local=True,
                                update_branch='develop',runtime_child=True,runtime_token='launch')
        with patch.dict(os.environ,LOOP_MASTER_TOKEN='a'*32), \
             patch.object(cluster,'version',return_value='test'),patch.object(cluster,'command'), \
             patch.object(cluster,'master_revision',return_value='a'*40), \
             patch.object(cluster,'Service',return_value=self.service),patch.object(self.service.wake,'wait'), \
             patch.object(cluster.Master,'cycle') as cycle,patch.object(cluster,'time') as clock, \
             patch.object(cluster,'master_update',side_effect=[None,target]) as check:
            clock.monotonic.side_effect=[0,10,61,62,123]
            code=cluster.dispatch(args,self.store,self.root,self.root,self.settings.path)
        self.assertEqual(code,0)
        self.assertEqual(cycle.call_count,2)
        self.assertEqual(check.call_count,2)
        check.assert_called_with(self.root,directory,'develop','a'*40)
        self.assertEqual(revision_runtime.consume_handoff(directory/'handoff-launch.json','launch','a'*40),target.name)
