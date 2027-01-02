import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from loop_manager_internal.application import coordinator,direct_commands,node
from loop_manager_internal.application.master import Master,execution_key,priorities
from loop_manager_internal.agents.executors import Codex,Response
from loop_manager_internal.catalog.workflow import synchronize
from loop_manager_internal.config.settings import Settings
from loop_manager_internal.git.repository import GitError,GitHub,command
from loop_manager_internal.storage.state import Store,packed
from tests.support.document_workflow import snapshot


class TaskTests(TestCase):
    repo='owner/repo'
    target='T-007'
    root=Path(__file__).resolve().parents[1]
    config=root/'config/config.ini.example'

    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state=Path(temp.name)
        self.store=Store(self.state/'loop-manager.db')
        self.store.initialize()
        self.remote=self.state/'remote.git'
        self.store.register(self.repo,None,str(self.remote),'main','codex')
        self.files={p:v for p,v in snapshot('cycle').items() if '/tasks/' not in p or '[T-007]' in p}
        synchronize(self.store,self.repo,'base',self.files,[])
        self.settings=Settings(self.config)
        self.master=Master(self.store,self.state,self.root,self.settings,'runtime')
        self.master.ready.add(self.repo)
        with self.store.transaction() as db:
            db.execute("INSERT INTO nodes(name,seen,capabilities) VALUES('local',1e12,?)",
                       (packed(node.capabilities(self.settings)),))

    def task(self):
        return self.store.task(self.repo,self.target)

    def test_priority_inherits_through_requirement_except_inactive_waiters(self):
        synchronize(self.store,self.repo,'base',snapshot('cycle'),[])
        with self.store.transaction() as db:
            db.execute("UPDATE tasks SET priority='critical' WHERE task_id='T-001'")
            db.execute("UPDATE tasks SET depends_on='[]',ready_at=10,wait_reason=NULL WHERE task_id='T-002'")
            self.assertEqual(priorities(db)[self.repo,'T-002'],0)
            for status in ('BLOCKED','CANCELLED'):
                db.execute("UPDATE tasks SET status=? WHERE task_id='T-001'",(status,))
                self.assertEqual(priorities(db)[self.repo,'T-002'],2)
            db.execute("UPDATE tasks SET status='READY',ready_at=1 WHERE task_id='T-007'")
            db.execute("UPDATE tasks SET status='READY' WHERE task_id='T-001'")
        self.assertEqual(self.master.pull('local','1')['target_id'],'T-002')

    def step(self,stage,outcome='pass',tree='a'):
        job=self.master.pull('local',str(self.task()['generation']))
        self.assertEqual(job['stage'],stage)
        result=dict(runtime='runtime',outcome=outcome,evidence='failed',tree=tree)
        if stage=='worker':
            result['candidate_sha']=tree*40
        for expected in ('accepted','duplicate'):
            self.assertEqual(self.master.report('local',execution_key(job),result),expected)

    def test_correction_limits_and_unblock(self):
        for stage in ('verify','reviewer'):
            for i in 'abc':
                self.step('worker',tree=i)
                if stage=='reviewer':
                    self.step('verify')
                self.step(stage,'fail',i)
            self.assertIn('연속 실패',self.task()['block_reason'])
            self.assertEqual(self.store.rows("SELECT correction_count FROM task_runs WHERE task_id='T-007'")[0]['correction_count'],2)
            self.store.request(self.repo,self.target,'unblock')
            synchronize(self.store,self.repo,'base',self.files,[])
            self.assertEqual(self.task()['status'],'READY')
        self.settings.max_corrections=1
        self.step('worker')
        self.step('verify','fail')
        self.step('worker',tree='b')
        self.step('verify')
        self.step('reviewer','fail')
        self.assertIn('합산 교정',self.task()['block_reason'])

    def test_repeated_evidence(self):
        for _ in range(2):
            self.step('worker')
            self.step('verify','fail')
        self.assertIn('동일 입력',self.task()['block_reason'])

    def test_protected_paths(self):
        for name in ('docs/changes/archive/x','docs/domains/search.md',*node.ENTRY):
            with self.assertRaises(GitError):
                node.permissions({name},{name},'','')
        node.permissions(node.ENTRY,[], ' '.join(node.ENTRY),'')
        node.permissions([],['docs/domains/search.md'],'','docs/domains/search.md 삭제')

    def prepare(self):
        self.source=self.state/'source'
        command(['git','init','--initial-branch=main',str(self.source)])
        self.git('config','user.name','test')
        self.git('config','user.email','test@example.org')
        argv=['{python}','-c','import os; assert os.environ["LOOP_VERIFY_HEAD_SHA"]; print("verified")']
        self.files['scripts/verify.json']=packed(dict(version=2,commands=dict(posix=argv,windows=argv)))
        for name,text in self.files.items():
            path=self.source/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(text,encoding='utf8')
        self.git('add','.')
        self.git('commit','-m','base')
        command(['git','clone','--bare',str(self.source),str(self.remote)])
        self.git('remote','add','origin',str(self.remote))
        self.calls=[]
        self.pulls=[]
        self.comments=[]
        self.drafts=[]
        self.outcome='PASS'
        self.enterContext(patch.object(GitHub,'api',side_effect=self.api))
        self.enterContext(patch.object(Codex,'execute',side_effect=self.agent))
        self.enterContext(patch.object(direct_commands,'output'))

    def git(self,*args):
        return command(['git',*args],cwd=self.source).stdout.strip()

    def agent(self,request,*args):
        self.calls.append(request)
        if request.role=='worker':
            path=request.worktree/'docs/PRODUCT.md'
            if not request.session_id:
                path.write_text(path.read_text(encoding='utf8')+'\n개수 표시\n',encoding='utf8')
            return Response(packed(dict(result='CANDIDATE',evidence='구현',tests='통과')),'session')
        folder=Path(request.prompt.split('검토 자료 ')[1].splitlines()[0])
        self.assertTrue((folder/'0.diff').is_file())
        if 'docs/PRODUCT.md' in (folder/'files.txt').read_text(encoding='utf8'):
            self.assertTrue((folder/'0.before').is_file())
        self.assertTrue((folder/'verify.txt').read_text(encoding='utf8'))
        self.assertIn('Verify',request.prompt if '경량' in request.prompt else request.guidance)
        return Response(packed(dict(result=self.outcome,evidence='AC-04 확인')),'review')

    def api(self,url,method='GET',payload=None):
        if 'comments?' in url:
            return self.comments
        if method=='GET':
            if self.pulls:
                self.pulls[0]['head']['sha']=self.git('ls-remote','origin','loop-manager/T-007').split()[0]
            return self.pulls if '?' in url else self.pulls[0]
        if url=='graphql':
            draft='convertPull' in payload['query']
            self.drafts.append(draft)
            self.pulls[0]['draft']=draft
            return {}
        head=self.git('ls-remote','origin','loop-manager/T-007').split()[0]
        if method=='POST':
            self.assertEqual(payload['title'],'[T-007] 기본 개수')
            self.pulls.append(dict(number=1,node_id='node',html_url='url',state='open',merged_at=None,
                                   base=dict(ref='main',sha=self.git('rev-parse','main')),
                                   head=dict(ref=payload['head'],repo=dict(full_name=self.repo)),draft=False))
        self.pulls[0]['head']['sha']=head
        self.pulls[0]['body']=payload['body']
        return self.pulls[0]

    def standalone(self,status='PR_OPEN'):
        args=argparse.Namespace(repositories=[],skip_if_running=False)
        code=coordinator.run(args,self.store,self.state,self.root,self.config)
        self.assertEqual(code,0,self.store.rows('SELECT last_error FROM projects'))
        self.assertEqual(self.task()['status'],status,self.task())

    def test_isolated_candidate_publish_and_light_review(self):
        self.prepare()
        self.standalone()
        self.assertEqual([r.role for r in self.calls],['worker','worker','reviewer'])
        self.assertEqual(self.calls[1].session_id,'session')
        self.assertEqual(self.calls[1].target.effort,'medium')
        self.assertIn('verified',self.pulls[0]['body'])
        self.assertIn(self.task()['candidate_sha'],self.pulls[0]['body'])
        for path in ('docs/domains/unrelated.md','docs/ARCHITECTURE.md','docs/domains/search.md'):
            (self.source/path).write_text('# 추가\n\n## Summary\n\n추가\n',encoding='utf8')
            self.git('add','.')
            self.git('commit','-m','update')
            self.git('push','origin','main')
            self.standalone()
        self.assertEqual([r.role for r in self.calls[3:]],['reviewer','reviewer'])
        self.assertIn('경량',self.calls[3].prompt)
        self.assertIn('verified',self.calls[4].prompt)
        self.assertEqual(self.drafts,[True,False,True,False])
        self.assertEqual(self.git('status','--porcelain'),'')

    def test_feedback_once_and_domain_scope(self):
        from loop_manager_internal.git.implementation import receive
        from tests.test_rewrite_proposals import pull
        item=pull(self.target,'R-003',False)
        synchronize(self.store,self.repo,'base',self.files,[item])
        original=self.task()['specification_fingerprint']
        self.files['docs/domains/search.md']+='\n수정'
        synchronize(self.store,self.repo,'new',self.files,[item])
        self.assertNotEqual(self.task()['specification_fingerprint'],original)
        self.assertEqual(self.task()['status'],'VERIFYING')
        with self.store.transaction() as db:
            db.execute("UPDATE tasks SET status='PR_OPEN'")
            db.execute("UPDATE task_runs SET correction_count=3")
        api=GitHub(self.repo)
        for token,kind,expected in [('a','SUGGESTION',3),('b','CORRECTION',0),('b','CORRECTION',1)]:
            body=f'<!-- loop-manager:note {token*32} {"a"*40} {kind} -->\nfix'
            with patch.object(api,'api',return_value=[dict(author_association='OWNER',body=body)]):
                receive(self.store,api,item,self.target)
            with self.store.transaction() as db:
                self.assertEqual(db.execute('SELECT correction_count FROM task_runs').fetchone()[0],expected)
                if not expected:
                    db.execute("UPDATE task_runs SET correction_count=1")
        self.assertEqual(self.task()['status'],'READY')

    def test_manual_submission_waits_then_verifies_without_worker(self):
        from tests.test_rewrite_proposals import pull
        self.store.request(self.repo,self.target,'manual_start')
        self.store.request(self.repo,self.target,'manual_complete')
        files=snapshot('merged')
        task=self.task()['source_path']
        files[task]=files[task].replace('depends_on: []','depends_on:\n  - T-002')
        synchronize(self.store,self.repo,'waiting',files,[])
        self.assertIsNone(self.task()['ready_at'])
        synchronize(self.store,self.repo,'merged',files,[pull()])
        job=self.master.pull('local','after-merge')
        self.assertEqual((job['target_id'],job['stage']),(self.target,'verify'))

    def test_manual_submission(self):
        self.prepare()
        args=argparse.Namespace(command='manual',repository=self.repo,task_id=self.target,manual_command='start')
        branch=direct_commands.execute(args,self.store,self.state)['branch']
        self.standalone('READY')
        self.assertIsNone(self.task()['worktree'])
        (self.source/'count.py').write_text('count=len\n',encoding='utf8')
        self.git('add','.')
        self.git('commit','-m','manual')
        self.git('push','origin','HEAD:refs/heads/'+branch)
        args.manual_command='complete'
        direct_commands.execute(args,self.store,self.state)
        self.standalone()
        self.assertEqual([r.role for r in self.calls],['reviewer'])
        self.assertIn('verified',self.pulls[0]['body'])

    def test_unauthorized_verify_never_executes(self):
        self.prepare()
        def change(request,*args):
            (request.worktree/'scripts/verify.json').write_text('{}',encoding='utf8')
            return Response(packed(dict(result='CANDIDATE',evidence='구현',tests='통과')),'session')
        with patch.object(Codex,'execute',side_effect=change),patch.object(node,'verify') as verify:
            self.standalone('BLOCKED')
            verify.assert_not_called()
        self.assertIn('USER_DECISION',self.task()['block_reason'])
        self.assertFalse(self.pulls)

    def test_verify_correction_resumes_worker_without_second_recheck(self):
        self.prepare()
        argv=['{python}','-c','from pathlib import Path; assert Path("fixed").exists(), "missing"']
        manifest=self.source/'scripts/verify.json'
        manifest.write_text(packed(dict(version=2,commands=dict(posix=argv,windows=argv))),encoding='utf8')
        self.git('commit','-am','require fixed')
        self.git('push','origin','main')
        def repair(request,*args):
            if request.role=='worker' and 'AssertionError: missing' in request.prompt:
                self.assertEqual(request.session_id,'session')
                (request.worktree/'fixed').touch()
            return self.agent(request,*args)
        with patch.object(Codex,'execute',side_effect=repair):
            self.standalone()
        self.assertEqual([r.role for r in self.calls],['worker','worker','worker','reviewer'])
        self.assertEqual(self.calls[0].target.effort,self.calls[2].target.effort)

    def test_review_mutation_preserved_without_publication(self):
        self.prepare()
        def mutation(request,*args):
            result=self.agent(request,*args)
            if request.role=='reviewer':
                (request.worktree/'local.txt').write_text('preserve',encoding='utf8')
            return result
        with patch.object(Codex,'execute',side_effect=mutation):
            self.standalone('BLOCKED')
        self.assertTrue((Path(self.task()['worktree'])/'local.txt').is_file())
        self.assertFalse(self.pulls)
        self.assertFalse(self.git('ls-remote','origin','loop-manager/T-007'))

    def test_unchanged_correction_is_blocked(self):
        self.prepare()
        self.outcome='FAIL'
        self.standalone('BLOCKED')
        self.assertIn('변경 없는 교정',self.task()['block_reason'])
        self.assertEqual([r.role for r in self.calls],['worker','worker','reviewer','worker'])
        self.assertFalse(self.pulls)
