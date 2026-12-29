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
from loop_manager_internal.agents.runner import AgentResult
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
        self.m=Master(self.store,self.root,self.root,self.settings)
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
             patch.object(node.Coordinator,'reviewer',return_value=AgentResult('SUCCESS','',decision=dict(result='PASS',evidence='reviewed'))):
            for role in ('verify','reviewer'):
                task=self.m.pull('a')
                self.assertEqual(task['role'],role)
                result=node.execute(task,self.root,self.root,self.settings,lambda:True)
                self.assertNotIn('error',result)
                self.assertTrue(self.m.report('a',execution_key(task),result))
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
            return AgentResult('SUCCESS','',decision=dict(result='CANDIDATE',tests='ok',evidence='done'),
                               worker_call={'invocation_id':'call','effort':'medium'})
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
        self.assertEqual(self.m.pull('a')['role'],'reviewer')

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
        self.m.report('a',execution_key(task),dict(head='new',fingerprint='new',verify=['true','invalid']))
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
