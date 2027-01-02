"""Provider mock과 실제 최소 프로세스 종료를 구분한다."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock,patch
from types import SimpleNamespace

from loop_manager_internal.agents.runner import Agent,decision,instructions,selected_skills
from loop_manager_internal.agents.executors import PROFILES,Capabilities,Profile,Response
from loop_manager_internal.agents.agent_provider_usage import Usage
from loop_manager_internal.verification.guard import check_command
from loop_manager_internal.catalog.workflow import synchronize
from tests.support.document_workflow import snapshot
from loop_manager_internal.agents.context import documents,context_input
from loop_manager_internal.catalog.observer import catalog,Document
from tests.support.rewrite_fixtures import requirement,plan
from loop_manager_internal.storage.state import Store
from loop_manager_internal.execution.processes import run
from loop_manager_internal.execution.validation import verify_command,verify
from loop_manager_internal.config.settings import Settings


class AgentContractTests(unittest.TestCase):
    def test_design_outline_excludes_examples_and_preserves_full_work_scope(self):
        text=('\ufeff# 설계\n도입 본문\n## 정책\n~~~md\n# 예시\n~~~~\n'
              '<!--\n## 주석\n-->\n### 복구\n복구 본문\n````\n```\n# 예시\n````\n## 권한\n끝')
        with tempfile.TemporaryDirectory() as directory:
            docs=[Document(f'docs/{name}.md',name,text) for name in ('PRODUCT','ARCHITECTURE')]
            snapshot=catalog('base',[*docs,requirement(),plan()])
            (Path(directory)/'docs').mkdir()
            for doc in docs:
                (Path(directory)/doc.path).write_bytes(text.replace('\n','\r\n').encode())
            for selected in (None,snapshot.plans['G-001']):
                inputs=documents(snapshot,selected,worktree=directory)
                for doc in docs:
                    index=inputs[doc.path]
                    self.assertEqual(index.splitlines()[1:],['1-2 # 설계','3-9 ## 정책','10-15 ### 복구','16-17 ## 권한'])
                    self.assertNotIn('본문',index)
                self.assertEqual(inputs[requirement().path],requirement().text)
                if selected:
                    self.assertEqual(inputs[plan().path],plan().text)

    def test_design_body_change_resends_index_and_stale_file_falls_back_per_document(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory)/'docs').mkdir()
            product=Document('docs/PRODUCT.md','oid1','# 제품\n## 요금\n무료\n')
            design=Document('docs/ARCHITECTURE.md','arch','# 설계\n## 저장\n상세 구조\n')
            for doc in (product,design):
                (Path(directory)/doc.path).write_text(doc.text,encoding='utf-8')
            def build(doc,previous):
                inputs=documents(catalog('base',[doc,design]),worktree=directory)
                return context_input(inputs,previous,None,directory)
            _,saved=build(product,{})
            unchanged,_=build(product,saved)
            self.assertNotIn(product.path,unchanged)
            changed=Document(product.path,'oid2',product.text.replace('무료','유료'))
            stale,_=build(changed,{})
            self.assertIn('유료',stale)
            self.assertNotIn('무료',stale)
            self.assertNotIn('상세 구조',stale)
            path=Path(directory)/product.path
            path.write_text(changed.text,encoding='utf-8')
            delta,_=build(changed,saved)
            self.assertIn('## 요금',delta)
            self.assertNotIn('유료',delta)
            self.assertNotIn(design.path,delta)
            path.unlink()
            self.assertIn('유료',build(changed,saved)[0])

    def test_detail_summary_delta_removal_and_individual_base_fallback(self):
        path='docs/design/payment.md'
        missing=Document('docs/design/orders.md','o','# Orders\n## Rules\nprivate')
        top=Document('docs/PRODUCT.md','p','# Product')
        text='\ufeff# Payment\n<!--\n## Summary\nwrong\n-->\n## Summary\n취소\n환불\n## Rules\n'
        pay=Document(path,'v1',text+'before')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'docs/design').mkdir(parents=True)
            for doc in (pay,missing,top):
                (root/doc.path).write_bytes(doc.text.replace('\n','\r\n').encode())
            snapshot=catalog('base',[pay,missing,top,requirement(),plan()])
            inputs=documents(snapshot,worktree=root)
            self.assertEqual(next(iter(inputs)),top.path)
            self.assertIn('Payment',inputs[path])
            self.assertIn('취소\n환불',inputs[path])
            for part in ('wrong','Rules','before'):
                self.assertNotIn(part,inputs[path])
            self.assertIn('Summary 누락',inputs[missing.path])
            self.assertNotIn('private',inputs[missing.path])
            self.assertEqual(documents(snapshot,snapshot.plans['G-001'],worktree=root)[path],inputs[path])
            _,saved=context_input(inputs,{},None,root)
            self.assertNotIn(path,context_input(inputs,saved,None,root)[0])
            edited=Document(path,'v2',text+'after')
            snapshot=catalog('new',[edited,top,requirement()])
            stale=documents(snapshot,worktree=root)
            self.assertIn('base 전문',stale[path])
            self.assertIn('after',stale[path])
            self.assertNotIn('base 전문',stale[top.path])
            (root/path).write_text(edited.text,encoding='utf-8')
            delta,_=context_input(documents(snapshot,worktree=root),saved,None,root)
            self.assertIn('제외: '+missing.path,delta)
            self.assertIn('blob v2',delta)
            self.assertNotIn(top.path,delta)
            self.assertNotIn('after',delta)

    def test_unlinked_summary_requires_access_to_current_full_document(self):
        with tempfile.TemporaryDirectory() as directory:
            extra=requirement('R-002')
            text='# [R-002] 기타\n\n## Summary\n요약\n\n## Requirement\n전문만의 조건'
            snapshot=catalog('base',[plan(),requirement(),Document(extra.path,'extra',text)])
            path=Path(directory)/extra.path
            path.parent.mkdir(parents=True)
            selected=snapshot.plans['G-001']
            path.write_text(text,encoding='utf-8')
            short=documents(snapshot,selected,worktree=directory)
            self.assertIn('요약',short[extra.path])
            self.assertNotIn('전문만의 조건',short[extra.path])
            self.assertEqual(short[requirement().path],requirement().text)
            path.write_text('stale',encoding='utf-8')
            self.assertEqual(documents(snapshot,selected,worktree=directory)[extra.path],text)

    def test_review_delta_requires_same_base_and_keeps_removed_documents_visible(self):
        repository=Mock(base='main')
        repository.git.return_value='diff'
        prior='a'*40
        _,saved=context_input({'R':'text'}, {},(repository,'base',prior),'work')
        delta,_=context_input({'R':'text'},saved,(repository,'base','b'*40),'work')
        repository.git.assert_called_with('diff',prior,'HEAD',cwd='work')
        delta,_=context_input({},saved,(repository,'base','b'*40),'work')
        self.assertIn('제외: R',delta)
        repository.git.assert_called_with('diff','origin/main...HEAD',cwd='work')
        context_input({'R':'text'},saved,(repository,'changed','b'*40),'work')
        repository.git.assert_called_with('diff','origin/main...HEAD',cwd='work')

    def test_session_reuses_only_successful_inputs_and_quota_wait_survives_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            store=Store(root/'loop-manager.db')
            store.initialize()
            store.register('owner/repo',root,'remote','main','codex')
            project={'repo':'owner/repo','provider':'codex'}
            settings=SimpleNamespace(profile=lambda *args:('model','high'),fast=lambda *args:False,agent_timeout=30)
            prompts=[]
            def execute(argv,cwd,timeout,**kwargs):
                prompts.append(kwargs['input_text'])
                error={3:'session not found',5:'usage limit'}.get(len(prompts))
                events=[{'type':'thread.started','thread_id':'abc'},
                        {'type':'item.completed','item':{'type':'agent_message',
                         'text':json.dumps({'result':'PASS','evidence':'ok'})}}]
                if error:
                    events.append({'type':'turn.failed','error':{'message':error}})
                Path(kwargs['output_path']).write_text('\n'.join(map(json.dumps,events)),encoding='utf-8')
                return SimpleNamespace(code=int(bool(error)),timed_out=False,output='')
            def call():
                agent=Agent(store,root,Path(__file__).resolve().parents[1],settings)
                return agent.call(project,'G-001','reviewer',root,'검증',documents={'R':'원본 문서 내용 1234','G':str(len(prompts))})
            with patch.dict(os.environ,{'CODEX_HOME':str(root/'absent')}), \
                 patch('loop_manager_internal.agents.provider_home._owned_directory'), \
                 patch('loop_manager_internal.agents.executors.run',side_effect=execute):
                self.assertEqual(call().kind,'SUCCESS')
                self.assertEqual(call().kind,'SUCCESS')
                self.assertIn('원본 문서 내용 1234',prompts[0])
                self.assertNotIn('원본 문서 내용 1234',prompts[1])
                self.assertIn('G\n1',prompts[1])
                self.assertEqual(call().kind,'SESSION_LOST')
                self.assertEqual(call().kind,'SUCCESS')
                self.assertIn('원본 문서 내용 1234',prompts[3])
                self.assertEqual(call().kind,'USAGE_LIMIT')
                self.assertEqual(call().kind,'USAGE_LIMIT')
                self.assertEqual(len(prompts),5)
                self.assertFalse(store.provider_waiting('claude'))
                with patch('time.time',return_value=10**11):
                    self.assertFalse(store.provider_waiting('codex'))

    def test_delta_response_requires_original_session_and_recovers_with_full_input(self):
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            store=Store(Path(directory)/'state.db')
            store.initialize()
            store.register('repo',directory,'remote','main','codex')
            agent=Agent(store,directory,root,Settings(root/'config/config.ini.example'))
            project={'repo':'repo','provider':'codex'}
            def review():
                return agent.call(project,'G-001','reviewer',directory,'review',documents={'R':'전체 입력'})
            responses=[Response('{"result":"PASS","evidence":"ok"}',sid) for sid in ('a','b','c',None)]
            with patch.object(PROFILES['codex'].executor,'execute',side_effect=responses) as execute:
                self.assertEqual(review().kind,'SUCCESS')
                self.assertEqual(review().kind,'SESSION_LOST')
                self.assertNotIn('전체 입력',execute.call_args.args[0].prompt)
                self.assertEqual(review().kind,'SUCCESS')
                self.assertIn('전체 입력',execute.call_args.args[0].prompt)
                self.assertEqual(review().kind,'SESSION_LOST')

    def test_worker_recheck_pins_successful_session_model_and_reuses_documents(self):
        root=Path(__file__).resolve().parents[1]
        settings=Settings(root/'config/config.ini.example')
        for provider in ('codex','claude'):
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as directory:
                store=Store(Path(directory)/'loop-manager.db')
                store.initialize()
                store.register('owner/repo',directory,'remote','main',provider)
                agent=Agent(store,directory,root,settings)
                project={'repo':'owner/repo','provider':provider}
                session='original'
                def execute(argv,cwd,timeout,**kwargs):
                    message=json.dumps({'result':'CANDIDATE','evidence':'ok','tests':'ok'})
                    events=([{'type':'thread.started','thread_id':session},
                             {'type':'item.completed','item':{'type':'agent_message','text':message}}]
                            if provider=='codex' else [{'type':'result','session_id':session,'result':message}])
                    kwargs['output_path'].write_text('\n'.join(map(json.dumps,events)),encoding='utf-8')
                    return SimpleNamespace(code=0,timed_out=False,output='')
                def call(recheck=None,complexity='low'):
                    return agent.call(project,'G-001','worker',directory,'작업',documents={'G':'original plan'},
                                      complexity=complexity,recheck=recheck)
                with patch.dict(os.environ,{'CODEX_HOME':directory,'CLAUDE_CONFIG_DIR':directory}), \
                     patch('loop_manager_internal.agents.provider_home._owned_directory'), \
                     patch('loop_manager_internal.agents.executors.run',side_effect=execute) as run_mock:
                    first=call().worker_call
                    self.assertEqual(call(first,'high').kind,'SESSION_LOST')
                    settings.values[f'{provider}.worker']['level1']='balanced,high'
                    self.assertEqual(call(first).kind,'SUCCESS')
                    self.assertEqual(run_mock.call_count,2)
                    argv=run_mock.call_args.args[0]
                    self.assertNotIn('original plan',run_mock.call_args.kwargs['input_text'])
                    self.assertEqual(argv[argv.index('resume' if provider=='codex' else '--resume')+1],'original')
                    if provider=='codex':
                        self.assertIn('model_reasoning_effort="medium"',argv)
                    else:
                        self.assertEqual(argv[argv.index('--effort')+1],'medium')
                    self.assertEqual(settings.profile(provider,'worker','low','low')[1],'high')
                    session=None
                    self.assertEqual(call(first).kind,'SESSION_LOST')
                    session='original'
                    first=call().worker_call
                    session='unexpected'
                    lost=call(first)
                    self.assertEqual(lost.kind,'SESSION_LOST')
                    self.assertFalse(hasattr(lost,'session_id'))
                    self.assertFalse(hasattr(lost,'decision'))

    def test_quota_depends_only_on_key_and_missing_capabilities_fail_before_launch(self):
        root=Path(__file__).resolve().parents[1]
        for same_harness in (True,False):
            for shared in (True,False):
                with self.subTest(same_harness=same_harness,shared=shared),tempfile.TemporaryDirectory() as directory:
                    store=Store(Path(directory)/'state.db')
                    store.initialize()
                    for provider in ('codex','claude'):
                        store.register(provider,provider,'remote','main',provider)
                    agent=Agent(store,directory,root,Settings(root/'config/config.ini.example'))
                    first=Mock(executable='one')
                    second=first if same_harness else Mock(executable='two')
                    for executor in (first,second):
                        executor.capabilities.return_value=Capabilities(frozenset({'reviewer'}),True,False,True)
                    profiles={'codex':Profile(first,'a','one'),'claude':Profile(second,'b','one' if shared else 'two')}
                    def call(provider):
                        return agent.call({'repo':provider,'provider':provider},'G-001','reviewer',directory,'review')
                    with patch.dict(PROFILES,profiles):
                        first.execute.return_value=Response('quota',error='USAGE_LIMIT')
                        self.assertEqual(call('codex').kind,'USAGE_LIMIT')
                        second.execute.return_value=Response('{"result":"PASS","evidence":"ok"}')
                        self.assertEqual(call('claude').kind,'USAGE_LIMIT' if shared else 'SUCCESS')
                        if not shared:
                            second.capabilities.return_value=Capabilities(frozenset({'reviewer'}),False,False,True)
                            self.assertEqual(call('claude').kind,'CONFIGURATION')
                        self.assertEqual(len(store.rows('SELECT * FROM agent_calls')),1 if shared else 2)
        for profile in PROFILES.values():
            with self.assertRaises(RuntimeError):
                check_command([profile.executor.executable],enabled=True)

    def test_cancelled_result_keeps_usage_but_cannot_set_session_context(self):
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            store=Store(Path(directory)/'state.db')
            store.initialize()
            store.register('repo',directory,'remote','main','codex')
            synchronize(store,'repo','base',snapshot('merged'),[])
            generation=store.claim('repo','T-007','READY','WORKING','input')
            def cancel(*args):
                store.cancel('repo','T-007','rev','철회')
                return Response('{"result":"CANDIDATE","tests":"ok","evidence":"ok"}','late',Usage(input_tokens=12))
            agent=Agent(store,directory,root,Settings(root/'config/config.ini.example'))
            with patch.object(PROFILES['codex'].executor,'execute',side_effect=cancel):
                result=agent.call({'repo':'repo','provider':'codex'},'T-007','worker',directory,'work',
                                  generation=generation,documents={'G':'plan'})
            self.assertEqual(result.kind,'STALE')
            self.assertEqual(store.rows('SELECT input_tokens,result FROM agent_calls'),[{'input_tokens':12,'result':'STALE'}])
            self.assertFalse(store.rows("SELECT * FROM external_jobs WHERE kind='context'"))

    def test_example_models_and_reachable_worker_profiles_are_complete(self):
        root=Path(__file__).resolve().parents[1]
        settings=Settings(root/'config/config.ini.example')
        self.assertFalse(hasattr(settings,'verify_parallelism'))
        for provider in ('codex','claude'):
            self.assertEqual(set(settings.values[f'{provider}.models']),{'fast','balanced','strong','frontier'})
            for complexity in ('low','medium','high'):
                for risk in ('low','critical'):
                    model,effort=settings.profile(provider,'worker',complexity,risk)
                    self.assertTrue(model)
                    self.assertTrue(effort)
            self.assertEqual(settings.profile(provider,'reviewer','low','low')[0],settings.values[f'{provider}.models']['strong'])
            self.assertEqual([PROFILES[provider].executor.recheck_effort(model,e) for e in ('low','medium','high','xhigh','max')],
                             ['medium','high','xhigh','max','max'])

    def test_guidance_shares_runtime_quality_and_limits_ponytail_to_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'docs').mkdir()
            for role in ('common','planner','worker','reviewer','ponytail'):
                (root/f'docs/AGENTS.{role}.md').write_text(f'지침:{role}',encoding='utf-8')
            quality=root/'skills/product-design/references/quality.md'
            quality.parent.mkdir(parents=True)
            quality.write_text('runtime 명세 기준',encoding='utf-8')
            before={}
            for role in ('planner','worker','reviewer'):
                guidance,digest = instructions(root,role)
                before[role]=digest
                selected=list(selected_skills(root,role))
                self.assertEqual([s.id for s,_,_ in selected],
                                 ['common','product-design-quality',role]+(['ponytail'] if role=='worker' else []))
                for _,text,signature in selected:
                    self.assertEqual(signature,hashlib.sha256(text.encode()).hexdigest())
                expected=f'지침:common\n\nruntime 명세 기준\n\n지침:{role}'+('\n\n지침:ponytail' if role=='worker' else '')
                self.assertEqual((guidance,digest),(expected,hashlib.sha256(expected.encode()).hexdigest()))
                self.assertEqual(guidance.count('runtime 명세 기준'),1)
                self.assertEqual(guidance.count('지침:ponytail'),1 if role=='worker' else 0)
                self.assertEqual(len(digest),64)
            (root/'docs/AGENTS.ponytail.md').write_text('변경',encoding='utf-8')
            self.assertEqual([role for role in before if before[role]!=instructions(root,role)[1]],['worker'])
            original = instructions(root,'worker')[1]
            quality.write_text('변경된 기준',encoding='utf-8')
            self.assertNotEqual(instructions(root,'worker')[1],original)
            quality.write_text('',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'quality.md'):
                instructions(root,'worker')

    def test_provider_role_permissions_and_session_arguments(self):
        codex = PROFILES['codex'].executor.arguments('reviewer','model','high','원본 지침',session_id='session')
        self.assertIn('read-only',codex)
        self.assertIn('resume',codex)
        claude = PROFILES['claude'].executor.arguments('worker','model','high','원본 지침')
        self.assertIn('--append-system-prompt',claude)
        self.assertNotIn('--dangerously-skip-permissions',claude)
        reviewer = PROFILES['claude'].executor.arguments('reviewer','model','high','지침')
        self.assertEqual(reviewer[reviewer.index('--tools')+1],'Read,Glob,Grep')

    def test_usage_keeps_provider_cache_meaning_and_missing_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'events.jsonl'
            path.write_text('\n'.join(json.dumps(item) for item in (
                {'type':'thread.started','thread_id':'session'},
                {'type':'item.completed','item':{'type':'agent_message','text':'결과'}},
                {'type':'turn.completed','usage':{'input_tokens':100,'cached_input_tokens':60,'output_tokens':10}})),encoding='utf-8')
            message,session,usage,error = PROFILES['codex'].executor.decode_events(path)
            self.assertEqual((message,session,error),('결과','session',False))
            self.assertEqual((usage.input_tokens,usage.cached_input_tokens),(100,60))
            path.write_text(json.dumps({'type':'result','result':'결과','usage':{'input_tokens':40,
                'cache_read_input_tokens':60,'cache_creation_input_tokens':3}}),encoding='utf-8')
            usage = PROFILES['claude'].executor.decode_events(path)[2]
            self.assertEqual((usage.input_tokens,usage.cached_input_tokens,usage.cache_write_input_tokens),(40,60,3))
            self.assertIsNone(usage.output_tokens)
            for profile,event in [('codex','turn.completed'),('claude','result')]:
                path.write_text(json.dumps({'type':event,'usage':{'input_tokens':2**63,'output_tokens':7}}),encoding='utf-8')
                usage=PROFILES[profile].executor.decode_events(path)[2]
                self.assertEqual((usage.input_tokens,usage.output_tokens,usage.status),(None,7,'invalid'))

    def test_structured_decision_requires_role_and_evidence(self):
        self.assertEqual(decision('{"result":"PASS","evidence":"현재 후보 검토"}','reviewer')['result'],'PASS')
        for message in ('PASS','{"result":"CANDIDATE","evidence":"구현"}','{"result":"PASS","evidence":""}'):
            with self.assertRaises(ValueError):
                decision(message,'reviewer')
        for role,result in [('worker',{'result':'CANDIDATE'}),('worker',{'result':'CHECKPOINT','tests':' '}),
                            ('planner',{'result':'PLANNED','reuses':'G-001'})]:
            with self.assertRaises(ValueError):
                decision(json.dumps(dict(result,evidence='근거')),role)

    def test_agent_invocation_filters_manager_secrets_and_records_unknown_usage(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            store=Store(root/'state/loop-manager.db')
            store.initialize()
            store.register('owner/repo','/project','remote','main','codex')
            settings=SimpleNamespace(profile=lambda *args:('model','high'),fast=lambda *args:False,agent_timeout=30)
            agent=Agent(store,root/'state',Path(__file__).resolve().parents[1],settings)
            def swap(*args):
                agent.settings=SimpleNamespace(fast=lambda *args:True,agent_timeout=90)
                return 'model','high'
            settings.profile=swap
            def execute(argv,cwd,timeout,**kwargs):
                self.assertEqual(timeout,30)
                self.assertIn('service_tier="default"',argv)
                environment=kwargs['environment']
                self.assertNotIn('TELEGRAM_TOKEN',environment)
                self.assertNotIn('LOOP_MANAGER_SECRET',environment)
                self.assertEqual(environment['OPENAI_API_KEY'],'provider-key')
                event={'type':'item.completed','item':{'type':'agent_message',
                       'text':json.dumps({'result':'PASS','evidence':'코드·검증 근거 확인'})}}
                Path(kwargs['output_path']).write_text(json.dumps(event),encoding='utf-8')
                return SimpleNamespace(code=0,timed_out=False,output='')
            with patch.dict(os.environ,{'TELEGRAM_TOKEN':'secret','LOOP_MANAGER_SECRET':'secret',
                             'OPENAI_API_KEY':'provider-key','CODEX_HOME':str(root/'absent-user-home')}), \
                 patch('loop_manager_internal.agents.provider_home._owned_directory'), \
                 patch('loop_manager_internal.agents.executors.run',side_effect=execute):
                result=agent.call({'repo':'owner/repo','provider':'codex'},
                    'G-001','reviewer',root,'현재 후보를 검토하세요.')
            self.assertEqual(result.kind,'SUCCESS')
            call=store.rows('SELECT * FROM agent_calls')[0]
            self.assertIsNone(call['input_tokens'])
            self.assertEqual(call['result'],'SUCCESS')

    def test_project_command_has_no_language_runner_requirement(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'scripts').mkdir()
            (root/'input.txt').write_text('설정',encoding='utf-8')
            (root/'scripts/verify.json').write_text(json.dumps({'version':2,
                'commands':{'windows':['tool','--check'],'posix':['other-tool','test']},
                'inputs':['input.txt'],'environment':{'PROJECT_MODE':'test'}}),encoding='utf-8')
            specification = verify_command(root,30)
            with patch.dict(os.environ,{'LOOP_MANAGER_HANDOFF_PATH':'a new path per launch'}):
                self.assertEqual(specification.fingerprint,verify_command(root,30).fingerprint)
            self.assertTrue(specification.reusable)
            self.assertEqual(specification.environment['PROJECT_MODE'],'test')
            old = specification.fingerprint
            (root/'input.txt').write_text('변경',encoding='utf-8')
            self.assertNotEqual(old,verify_command(root,30).fingerprint)
            with patch('loop_manager_internal.execution.validation.run') as execute:
                execute.return_value.code=0
                execute.return_value.timed_out=False
                execute.return_value.output='검증 완료'
                self.assertTrue(verify(specification)[0])
                self.assertEqual(execute.call_args.args[0],specification.argv)


class NativeProcessTests(unittest.TestCase):
    def test_auth_copy_fallback_keeps_existing_auth_and_user_source(self):
        from loop_manager_internal.agents.agent_profiles import reuse_auth
        with tempfile.TemporaryDirectory() as directory:
            source=Path(directory)/'user-auth.json'
            auth=Path(directory)/'automation-auth.json'
            source.write_text('사용자 인증',encoding='utf-8')
            with patch.object(Path,'symlink_to',side_effect=PermissionError('링크 권한 없음')):
                reuse_auth(source,auth)
            self.assertEqual(auth.read_text(encoding='utf-8'),'사용자 인증')
            auth.write_text('별도 갱신',encoding='utf-8')
            reuse_auth(source,auth)
            self.assertEqual(source.read_text(encoding='utf-8'),'사용자 인증')
            self.assertEqual(auth.read_text(encoding='utf-8'),'별도 갱신')

    def test_private_provider_directory_checks_real_native_permissions(self):
        from loop_manager_internal.agents.provider_home import _owned_directory
        with tempfile.TemporaryDirectory() as directory:
            private=Path(directory)/'provider'
            _owned_directory(private)
            if os.name!='nt':
                private.chmod(0o755)
                with self.assertRaises(RuntimeError):
                    _owned_directory(private)

    def test_stdin_unicode_arguments_and_child_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            normal = run([sys.executable,'-c','import sys; print(sys.stdin.read()+sys.argv[1])',' 인자 공백'],
                         directory,10,input_text='입력')
            self.assertEqual(normal.code,0)
            self.assertFalse(normal.timed_out)
            self.assertIn('입력 인자 공백',normal.output)
            timeout = run([sys.executable,'-c',
                           'import subprocess,sys,time; subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"]); time.sleep(30)'],
                          directory,0.5)
            self.assertTrue(timeout.timed_out)
            self.assertNotEqual(timeout.code,0)
