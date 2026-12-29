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
from loop_manager_internal.agents.runner import AgentSuccess,Recheck
from loop_manager_internal.catalog.observer import catalog,synchronize
from loop_manager_internal.config.settings import Settings
from loop_manager_internal.storage.state import Store,StateError
from tests.support.rewrite_fixtures import requirement,plan


class ClusterTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        config=self.root/'test.ini'
        config.write_text('[loop]\nmax_workers=1\nverify_timeout_seconds=30\n[owner/repo]\ntools=java\n')
        self.settings=Settings(config)
        self.store=Store(self.root/'master.db')
        self.store.initialize()
        self.repo='owner/repo'
        self.store.register(self.repo,self.root,'https://github.com/owner/repo.git','main','codex')
        self.snapshot=catalog('base',[requirement(),plan(),plan('G-002')])
        synchronize(self.store,self.repo,self.snapshot)
        with self.store.transaction() as db:
            db.execute("UPDATE requirement_states SET last_planned_source_oid=source_oid")
        self.m=Master(self.store,self.root,self.root,self.settings,'test')
        self.m.ready.add(self.repo)
        self.m.c.catalogs[self.repo]=self.snapshot
        self.service=Service(self.m,'secret','test')
        self.cap=dict(roles=['worker','reviewer','verify'],slots=1,tools=['java'],os='linux',providers=['codex'])
        self.key=(self.repo,'G-001')

    def register(self,name,**cap):
        token=self.m.admin(argparse.Namespace(command='nodes',action='register',name=name))['token']
        data=dict(name=name,protocol=1,runtime='test',capabilities=dict(self.cap,**cap))
        self.service.request('heartbeat',token,data)
        return token,data

    def test_http_auth_pin_and_repeat(self):
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
            server.service=self.service
            thread=Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                token,data=self.register('agent')
                request=remote('http://127.0.0.1:'+str(server.server_port),token)
                with self.assertRaises(HTTPError):
                    request('admin',dict(command='list'))
                task=request('pull',dict(data,request='first'))
                self.assertEqual(task['role'],'worker')
                self.assertIsNone(request('pull',dict(data,request='second')))
                report=dict(data,key=execution_key(task),result=dict(worker=['CANDIDATE','ok','abc'],head='abc'))
                self.assertFalse(request('report',dict(report,key=[*self.key,task['generation'],'obsolete'])))
                self.assertTrue(request('report',report))
                self.assertFalse(request('report',report))
            finally:
                server.shutdown()
                thread.join()

    def test_resources_and_generation(self):
        self.register('a')
        self.register('b',tools=[])
        self.assertIsNone(self.m.pull('b'))
        task=self.m.pull('a')
        args=argparse.Namespace(command='assign',repository=self.repo,plan_id='G-001',name='b',confirmed_stopped=False)
        with self.assertRaises(StateError):
            self.m.admin(args)
        args.confirmed_stopped=True
        self.m.admin(args)
        status=self.m.admin(argparse.Namespace(command='status',repository=self.repo))
        self.assertIn('조건 불일치',status['assignments'][0]['wait_reason'])
        self.assertFalse(self.m.report('a',execution_key(task),{}))
        self.assertEqual(self.m.pull('a')['scope'],'G-002')

    def test_manual_remote_verify_review_and_publish(self):
        args=argparse.Namespace(command='manual',repository=self.repo,plan_id='G-001',manual_command='start')
        self.assertEqual(self.m.admin(args)['branch'],'loop-manager/G-001')
        self.assertIsNone(self.store.plan(*self.key)['worktree'])
        args.manual_command='complete'
        self.m.admin(args)
        repo=Mock(repo=self.repo,base='main')
        repo.remote_head.return_value='abc'
        repo.head.return_value='abc'
        repo.dirty.return_value=False
        repo.needs_base.return_value=False
        repo.refresh.return_value='base'
        repo.snapshot.return_value=self.snapshot
        self.m.c.repositories[self.repo]=repo
        self.m.c.requests(self.repo)
        repo.prepare.assert_not_called()
        self.register('a')
        path=self.root/'work'
        doc=plan()
        (path/doc.path).parent.mkdir(parents=True)
        (path/doc.path).write_text(doc.text,encoding='utf8')
        repo.prepare.return_value=path
        repo.git.return_value=''
        with patch.object(node,'Repository',return_value=repo),patch.object(node.Coordinator,'candidate',return_value=(None,'fp')), \
             patch.object(node.Coordinator,'verify',return_value=(True,'tested')), \
             patch.object(node.Coordinator,'reviewer',return_value=AgentSuccess(decision=dict(result='PASS',evidence='reviewed'))):
            for role in ('verify','reviewer'):
                task=self.m.pull('a')
                self.assertEqual(task['role'],role)
                result=node.execute(task,self.root,self.root,self.settings,lambda:True)
                self.assertNotIn('error',result)
                self.assertTrue(self.m.report('a',execution_key(task),dict(result,runtime='test')))
                job=self.store.rows('SELECT * FROM assignments')[0]
                self.m.finish(job,self.snapshot)
                with self.store.transaction() as db:
                    db.execute('UPDATE assignments SET role=NULL,result=NULL')
        self.assertEqual(self.m.pull('a')['scope'],'G-002')
        github=self.m.c.github[self.repo]=Mock()
        pull={'number':1,'head':{'sha':'abc','ref':'loop-manager/G-001'},'base':{'sha':'base'},'html_url':'url',
              'state':'open','draft':False,'mergeable':True}
        github.pull.return_value=github.ensure_pull.return_value=pull
        self.m.c.latest_inputs=Mock(return_value=self.snapshot)
        self.m.maintain(self.repo,self.snapshot)
        self.assertEqual(self.store.plan(*self.key)['status'],'PR_OPEN')
        github.ensure_pull.assert_called_once()
        repo.publish.assert_not_called()
        self.m.admin(argparse.Namespace(command='nodes',action='drain',name='a'))
        self.m.maintain(self.repo,self.snapshot)
        repo.archive_only.return_value=False
        self.m.maintain(self.repo,catalog('next',[requirement(),plan()]))
        self.assertEqual(self.store.plan(*self.key)['status'],'VERIFYING')

    def test_git_worker_recheck_push_and_handoff(self):
        from loop_manager_internal.git.repository import Repository,command
        from loop_manager_internal.agents.runner import Agent
        source=self.root/'source'
        origin=self.root/'origin.git'
        command(['git','init','--initial-branch=main',str(source)])
        for doc in (requirement(),plan(),plan('G-002')):
            path=source/doc.path
            path.parent.mkdir(exist_ok=True,parents=True)
            path.write_text(doc.text,encoding='utf8')
        command(['git','add','.'],cwd=source)
        command(['git','-c','user.name=Test','-c','user.email=test@example.com','commit','-m','base'],cwd=source)
        command(['git','clone','--bare',str(source),str(origin)])
        with self.store.transaction() as db:
            db.execute("UPDATE projects SET remote_url=?",(str(origin),))
        project=self.store.rows('SELECT * FROM projects')[0]
        repository=Repository(project,self.root,self.store)
        snapshot=repository.snapshot(repository.refresh())
        self.m.c.repositories[self.repo]=repository
        self.m.c.catalogs[self.repo]=snapshot
        synchronize(self.store,self.repo,snapshot)
        self.register('a')
        self.register('b')
        def worker(project,scope,role,path,prompt,**kwargs):
            (Path(path)/'result').write_text('done')
            return AgentSuccess(decision=dict(result='CANDIDATE',tests='ok',evidence='done'),
                               worker_call=Recheck('call','medium'))
        with patch.object(node,'github_repository',return_value=self.repo),patch.object(Agent,'call',side_effect=worker):
            for expected in ('RECHECK','CANDIDATE'):
                task=self.m.pull('a')
                self.assertEqual(task['role'],'worker')
                result=node.execute(task,self.root/'a',self.root,self.settings,lambda:True)
                self.assertNotIn('error',result)
                self.assertEqual(result['worker'][0],expected)
                if expected=='RECHECK':
                    self.m.admin(argparse.Namespace(command='nodes',action='drain',name='a'))
                self.m.report('a',execution_key(task),result)
                self.m.finish(self.store.rows('SELECT * FROM assignments')[0],snapshot)
                with self.store.transaction() as db:
                    db.execute('UPDATE assignments SET role=NULL,result=NULL')
                if expected=='RECHECK':
                    self.m.maintain(self.repo,snapshot)
                    self.assertEqual(self.store.rows('SELECT node FROM assignments')[0]['node'],'a')
        sha=repository.remote_head('loop-manager/G-001')
        self.assertTrue(sha)
        self.assertEqual(self.store.plan(*self.key)['candidate_sha'],sha)
        self.assertTrue(self.store.plan(*self.key)['published'])
        self.m.maintain(self.repo,snapshot)
        task=self.m.pull('b')
        self.assertEqual(task['role'],'verify')
        self.assertEqual(task['scope'],'G-001')
        self.assertFalse((source/'result').exists())

        # A merged document must reach the remote base before Master drops the archive request.
        from loop_manager_internal.application.completion import complete
        with self.store.transaction() as db:
            db.execute("UPDATE exec_plans SET status='MERGED' WHERE plan_id='G-002'")
        jobs=self.m.archives[self.repo]=[]
        self.assertEqual(complete(self.store,repository,Mock(),snapshot,archives=jobs),[])
        self.assertEqual(jobs,[('G-002','archive',None)])
        self.register('archiver',roles=['archive'])
        archive_task=self.m.pull('archiver')
        self.assertEqual(archive_task['role'],'archive')
        with patch.object(node,'github_repository',return_value=self.repo):
            result=node.execute(archive_task,self.root/'archiver',self.root,self.settings,lambda:True)
        self.assertNotIn('error',result)
        self.assertIn('G-002',repository.snapshot(repository.refresh()).archived_plans)
        self.assertTrue((source/plan('G-002').path).exists())

    def test_restore_revokes_all_old_grants(self):
        from loop_manager_internal.application.cluster import copy_database
        self.register('a')
        task=self.m.pull('a','pull-id')
        self.assertEqual(self.m.pull('a','pull-id'),task)
        backup=self.root/'backup.db'
        copy_database(self.store,backup,False)
        restored=Store(self.root/'fresh'/'master.db')
        copy_database(restored,backup,True)
        self.assertTrue(restored.paused(self.repo))
        self.assertFalse(restored.rows('SELECT * FROM nodes'))
        self.assertGreater(restored.plan(*self.key)['generation'],task['generation'])
        with self.assertRaises(FileExistsError):
            copy_database(restored,backup,True)

    def test_account_shared_between_planner_and_worker(self):
        with self.store.transaction() as db:
            db.execute('UPDATE requirement_states SET last_planned_source_oid=NULL')
        self.register('p',roles=['planner'])
        self.register('a')
        task=self.m.pull('p')
        self.assertEqual(task['role'],'planner')
        self.assertIsNone(self.m.pull('a'))
        self.m.report('p',execution_key(task),dict(proposal=dict(result='UNRESOLVED',evidence='question')))
        self.m.c.repositories[self.repo]=Mock()
        self.m.c.github[self.repo]=Mock()
        self.m.finish(self.store.rows('SELECT * FROM assignments')[0],self.snapshot)
        self.assertEqual(self.store.rows('SELECT judgment FROM requirement_states')[0]['judgment'],'UNRESOLVED')

    def test_old_generation_does_not_accept_new_permission(self):
        token,data=self.register('a')
        task=self.m.pull('a')
        self.store.cancel(*self.key,'sha','withdrawn')
        self.assertEqual(self.service.request('heartbeat',token,data),[])
        self.assertTrue(self.m.report('a',execution_key(task),dict(head='stale')))
        self.m.finish(self.store.rows('SELECT * FROM assignments')[0],self.snapshot)
        self.assertEqual(self.store.plan(*self.key)['status'],'CANCELLED')

    def test_resident_cycle_retries_planning_and_keeps_independent_results(self):
        with self.store.transaction() as db:
            db.execute("UPDATE requirement_states SET last_planned_source_oid=NULL")
        self.register('p',roles=['planner'])
        repo=Mock(repo=self.repo,project={'revision':1})
        self.m.c.repositories[self.repo]=repo
        self.m.c.github[self.repo]=Mock()
        self.m.c.observe=Mock(return_value=self.snapshot)
        task=self.m.pull('p')
        self.m.report('p',execution_key(task),{'error':'temporary'})
        with patch('loop_manager_internal.application.master.complete',return_value=[]) as complete:
            self.m.cycle()
            complete.assert_called_once()
            self.assertIsNone(self.m.pull('p'))
            with self.store.transaction() as db:
                db.execute('UPDATE assignments SET retry=0')
            self.assertGreater(self.m.pull('p')['generation'],task['generation'])

    def test_runtime_mismatch_and_node_rotation(self):
        token,data=self.register('a')
        with self.assertRaises(StateError):
            self.service.request('heartbeat',token,dict(data,runtime='different'))
        self.assertIsNone(self.m.pull('a'))
        self.m.admin(argparse.Namespace(command='nodes',action='remove',name='a'))
        self.register('a')
        with self.assertRaises(PermissionError):
            self.service.request('heartbeat',token,data)

    def test_correction_reaches_worker_after_failed_validation(self):
        self.register('a')
        with self.store.transaction() as db:
            db.execute("UPDATE exec_plans SET status='WORKING' WHERE plan_id='G-001'")
            db.execute("UPDATE exec_plan_runs SET last_error='failure',input_fingerprint='verify-fp' WHERE plan_id='G-001'")
        task=self.m.pull('a')
        run=next(r for r in task['inputs']['exec_plan_runs'] if r['plan_id']=='G-001')
        self.assertEqual(run['last_error'],'failure')
        self.assertIsNone(self.store.plan(*self.key)['last_error'])
        self.assertEqual(self.m.pull('a',task['request']),task)

    def test_old_review_cannot_publish_after_new_verify(self):
        self.register('a')
        self.m.pull('a')
        repo=self.m.c.repositories[self.repo]=Mock()
        repo.remote_head.return_value='abc'
        with self.store.transaction() as db:
            db.execute("UPDATE assignments SET role=NULL,generation=3")
            db.execute("UPDATE exec_plans SET status='REVIEWING' WHERE plan_id='G-001'")
            db.execute("UPDATE exec_plan_runs SET generation=3,input_fingerprint='fp',candidate_sha='abc' WHERE plan_id='G-001'")
            for stage,generation in [('review',2),('verify',3)]:
                db.execute("INSERT INTO validation_receipts VALUES(?,?,?,'fp',?,1,'passed')",(*self.key,stage,generation))
        self.m.c.publish=Mock()
        self.m.maintain(self.repo,self.snapshot)
        self.m.c.publish.assert_not_called()
        task=self.m.pull('a')
        self.assertEqual(task['role'],'reviewer')
        self.m.report('a',execution_key(task),dict(runtime='old',head='abc',fingerprint='fp',
            reviewer=dict(kind='SUCCESS',message='',decision=dict(result='PASS',evidence='old review'))))
        self.m.finish(self.store.rows('SELECT * FROM assignments')[0],self.snapshot)
        self.assertEqual(self.store.plan(*self.key)['status'],'VERIFYING')

    def test_drain_does_not_release_previous_checkpoint_after_push_error(self):
        self.register('a')
        self.m.pull('a')
        repo=self.m.c.repositories[self.repo]=Mock()
        repo.remote_head.return_value='old'
        with self.store.transaction() as db:
            db.execute("UPDATE exec_plan_runs SET candidate_sha='old',published=1 WHERE plan_id='G-001'")
            db.execute('UPDATE assignments SET role=NULL')
        self.m.admin(argparse.Namespace(command='nodes',action='drain',name='a'))
        self.m.maintain(self.repo,self.snapshot)
        self.assertEqual(self.store.rows('SELECT node FROM assignments')[0]['node'],'a')
        self.assertIsNone(self.m.pull('a'))

    def test_bad_verify_report_does_not_change_candidate(self):
        self.register('a')
        with self.store.transaction() as db:
            db.execute("UPDATE exec_plans SET status='VERIFYING' WHERE plan_id='G-001'")
            db.execute("UPDATE exec_plan_runs SET candidate_sha='old' WHERE plan_id='G-001'")
        task=self.m.pull('a')
        repo=self.m.c.repositories[self.repo]=Mock()
        repo.remote_head.return_value='new'
        before=self.store.plan(*self.key)
        self.m.report('a',execution_key(task),dict(head='new',fingerprint='new',verify=['true','invalid'],runtime='test'))
        with self.assertRaises(ValueError):
            self.m.finish(self.store.rows('SELECT * FROM assignments')[0],self.snapshot)
        self.assertEqual(before,self.store.plan(*self.key))

    def test_planning_pull_rejects_unreported_files(self):
        repo=self.m.c.repositories[self.repo]=Mock()
        github=self.m.c.github[self.repo]=Mock()
        repo.snapshot.return_value=self.snapshot
        repo.remote_head.return_value='head'
        repo.git.return_value=plan().path+'\0src/code.py\0'
        oid=self.snapshot.requirements['R-001']['document'].oid
        outcome=dict(result='PLANNED',evidence='ok',head='head',branch='loop-manager/plans/r-001-'+oid[:10],
                     plan_ids=['G-001'],source_links=[])
        with self.assertRaisesRegex(StateError,'변경 범위'):
            self.m.finish_plan(dict(repo=self.repo,scope='R-001'),outcome,self.snapshot)
        github.ensure_pull.assert_not_called()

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
        for relative in ('docs/PLANS.md','skills/product-design/references/quality.md'):
            (source/relative).parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(root/relative,source/relative)
        # Exit the real child after the first successful Pull instead of serving forever.
        (source/'loop_manager.py').write_text("""REWRITE_RUNTIME_VERSION = 1
from loop_manager_internal.application import cluster
from loop_manager_internal.application.entrypoint import main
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
        (source/'docs/PLANS.md').write_text('release')
        command(['git','-c','user.name=Test','-c','user.email=test@example.com','commit','-am','release'],cwd=source)
        command(['git','checkout','main'],cwd=source)
        (installed/'docs/PLANS.md').write_text('local edits')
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
        self.assertEqual((installed/'docs/PLANS.md').read_text(),'local edits')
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
        self.assertEqual((installed/'docs/PLANS.md').read_text(),'local edits')

    def test_update_waits_for_running_node_and_preserves_pending_report(self):
        from threading import Event
        from loop_manager_internal.application import cluster
        done=Event()
        change=Event()
        stop=Mock()
        stop.is_set.return_value=False
        task=dict(repo=self.repo,scope='G-001',generation=1,request='first')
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
        task=dict(repo=self.repo,scope='G-001',generation=1,request='first')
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
        self.assertEqual(code,revision_runtime.HANDOFF_EXIT)
        self.assertEqual(cycle.call_count,2)
        self.assertEqual(check.call_count,2)
        check.assert_called_with(self.root,directory,'develop','a'*40)
        self.assertEqual(revision_runtime.consume_handoff(directory/'handoff-launch.json','launch','a'*40),target.name)
