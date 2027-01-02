"""외부 API는 mock으로, 실제 Git은 보존 효과를 확인하는 대표 경로만 쓴다."""
from pathlib import Path
import py_compile
import tempfile
import unittest
from unittest.mock import Mock, patch

from loop_manager_internal.git.repository import (GitHub, GitError, MergeConflict, Repository, RemoteDeleted,
                                                  command, github_repository, managed_body)
from loop_manager_internal.runtime.revision_runtime import prepare as prepare_runtime,prune
from loop_manager_internal.catalog.workflow import observe
from tests.support import document_workflow as example
from tests.support.rewrite_fixtures import requirement,plan
from loop_manager_internal.storage.state import Store


class GitBoundaryTests(unittest.TestCase):
    def test_only_unrelated_guides_outside_verify_inputs_can_skip_integration(self):
        with tempfile.TemporaryDirectory() as directory:
            repo=Repository({'repo':'owner/repo','remote_url':'remote','base_branch':'main'},directory,Mock())
            manifest=Path(directory)/'scripts/verify.json'
            manifest.parent.mkdir()
            repo.archive_only=Mock(return_value=False)
            for inputs,name,local,needed in [('src','README.md','',False),('README.md','README.md','',True),
                    ('src','README.md','README.md',True),('src','src/lib.py','',True),('**/*','README.md','',True)]:
                manifest.write_text('{"version":2,"inputs":["'+inputs+'"]}',encoding='utf-8')
                repo.git=Mock(side_effect=['base','old',name+'\0',local])
                self.assertEqual(repo.needs_base(directory,'base'),needed)

    def test_snapshot_reads_direct_design_blobs_and_rejects_invalid_entries(self):
        repo=Repository({'repo':'owner/repo','remote_url':'remote','base_branch':'main'},'.',Mock())
        path='docs/design/payment.md'
        repo.git=Mock(return_value=f'100644 blob a\t{path}\0'+'100644 blob b\tdocs/design/sub/extra.md\0')
        with patch('loop_manager_internal.git.repository.command',return_value=Mock(stdout=b'a blob 6\n# Pay\n\n')):
            result=repo.snapshot('base')
        self.assertIn('docs/design',repo.git.call_args.args)
        self.assertEqual(list(result.specifications),[path])
        self.assertEqual(result.specifications[path].text,'# Pay\n')
        repo.git.return_value=f'120000 blob b\t{path}\0'
        with self.assertRaises(GitError):
            repo.snapshot('broken')
        self.assertIn(path,repo.snapshot('base').specifications)
        repo.git.return_value=''
        self.assertFalse(repo.snapshot('removed').specifications)

    def test_committed_design_change_cannot_be_published_by_managed_branch(self):
        repo=Repository({'repo':'owner/repo','remote_url':'remote','base_branch':'main'},'.',Mock())
        repo.validate_workspace=Mock()
        repo.dirty=Mock(return_value=False)
        repo.head=Mock(return_value='candidate')
        repo.git=Mock(return_value='docs/design/payment.md')
        with self.assertRaisesRegex(GitError,'확정 설계'):
            repo.publish('work','loop-manager/G-001')
        self.assertIn(':(glob)docs/design/*.md',repo.git.call_args.args)
        self.assertIn('origin/main...candidate',repo.git.call_args.args)
        repo.store.transaction.assert_not_called()

    def test_snapshot_batches_archived_pairs_and_isolates_observation_errors(self):
        repo=Repository({'repo':'owner/repo','remote_url':'remote','base_branch':'main'},'.',Mock())
        tree=[]
        batch=bytearray()
        for i in range(1,101):
            source=requirement(f'R-{i:03}')
            for doc in (source,plan(f'G-{i:03}')):
                path=doc.path.replace('/[','/archive/[')
                oid=f'{len(tree)+1:040x}'
                data=doc.text.replace(requirement().path,source.path).replace('\n','\r\n').encode('utf-8')
                tree.append(f'100644 blob {oid}\t{path}\0')
                batch.extend(f'{oid} blob {len(data)}\n'.encode()+data+b'\n')
        with patch('loop_manager_internal.git.repository.command') as run:
            run.side_effect=[Mock(stdout=''.join(tree)),Mock(stdout=bytes(batch))]
            snapshot=repo.snapshot('base')
            self.assertEqual(len(snapshot.source_history),100)
            self.assertEqual(snapshot.archived_requirements['R-001']['document'].text,requirement().text)
            snapshot.errors['temporary']='local error'
            self.assertFalse(repo.snapshot('base').errors)
            self.assertEqual(run.call_count,2)
            self.assertEqual(run.call_args.args[0],['git','cat-file','--batch'])
            run.side_effect=[Mock(stdout=''.join(tree)),Mock(stdout=bytes(batch[:-1]))]
            with self.assertRaises(GitError):
                repo.snapshot('next')
            self.assertEqual(repo.snapshot('base').revision,'base')

    def test_final_usage_changes_only_usage_inside_manager_region(self):
        api=GitHub('owner/repo')
        old='<!-- loop-manager:usage -->\n이전 집계\n<!-- loop-manager:usage-end -->'
        new='<!-- loop-manager:usage -->\n최종 집계\n<!-- loop-manager:usage-end -->'
        current={'body':managed_body('사용자 머리','검증 근거\n'+old)+'\n사용자 꼬리'}
        api.pull=Mock(return_value=current)
        api.api=Mock()
        api.update_usage(1,new)
        written=api.api.call_args.kwargs['payload']['body']
        self.assertIn('검증 근거',written)
        self.assertTrue(written.startswith('사용자 머리'))
        self.assertTrue(written.endswith('사용자 꼬리'))
        self.assertIn('최종 집계',written)
        self.assertNotIn('이전 집계',written)
        current['body']=written
        api.update_usage(1,new)
        self.assertEqual(api.api.call_count,1)

    def test_github_url_and_managed_body_preserve_user_content(self):
        self.assertEqual(github_repository('git@github.com:owner/repo.git'),'owner/repo')
        self.assertEqual(github_repository('https://github.com/owner/repo'),'owner/repo')
        with self.assertRaises(ValueError):
            github_repository('https://token@github.com/owner/repo')
        old = '사용자 머리\n\n'+managed_body('','이전 집계')+'\n사용자 꼬리'
        updated = managed_body(old,'새 집계')
        self.assertTrue(updated.startswith('사용자 머리\n\n'))
        self.assertTrue(updated.endswith('\n사용자 꼬리'))
        self.assertNotIn('이전 집계',updated)

    def test_existing_closed_pr_is_not_recreated(self):
        api = GitHub('owner/repo')
        api.pulls = Mock(return_value=[{'head':{'ref':'work','repo':{'full_name':'owner/repo'}},'state':'closed'}])
        api.api = Mock()
        with self.assertRaises(GitError):
            api.ensure_pull('work','main','제목','내용')
        api.api.assert_not_called()

    def test_manager_pr_region_redacts_secrets_and_preserves_user_region(self):
        api=GitHub('owner/repo')
        current={'number':1,'draft':False,'body':'사용자 password=그대로',
                 'head':{'ref':'work','repo':{'full_name':'Owner/Repo'}},'state':'open'}
        api.pulls=Mock(return_value=[current])
        api.pull=Mock(return_value=current)
        api.api=Mock(return_value=current)
        api.ensure_pull('work','main','제목','password=민감값')
        body=api.api.call_args.kwargs['payload']['body']
        self.assertIn('사용자 password=그대로',body)
        self.assertNotIn('민감값',body)
        self.assertIn('<REDACTED>',body)

    def test_close_rechecks_user_head_and_preserves_branch(self):
        api = GitHub('owner/repo')
        api.pull = Mock(return_value={'number':2,'head':{'sha':'new'},'state':'open','merged_at':None})
        api.api = Mock()
        with self.assertRaises(GitError):
            api.close({'number':2},'old')
        api.api.assert_not_called()

    def test_deleted_published_branch_never_creates_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = Repository({'repo':'owner/repo','remote_url':'remote','base_branch':'main'},directory,Mock())
            repository.remote_head = Mock(return_value=None)
            with patch('loop_manager_internal.git.repository.command') as execute:
                with self.assertRaises(RemoteDeleted):
                    repository.prepare('loop-manager/G-001',published=True)
                execute.assert_not_called()


class GitPreservationTests(unittest.TestCase):
    def test_independent_owners_takeover_and_concurrent_archive(self):
        from loop_manager_internal.git.ownership import Ownership
        from loop_manager_internal.application.completion import archive
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            source=root/'pc'
            command(['git','init','--initial-branch=main',str(source)])
            def commit(message):
                command(['git','add','.'],cwd=source)
                command(['git','-c','user.name=PC','-c','user.email=pc@example.com','commit','-m',message],cwd=source)
            for doc in (requirement(),plan()):
                path=source/doc.path
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text(doc.text,encoding='utf-8')
            commit('base')
            remote=root/'remote.git'
            command(['git','clone','--bare',str(source),str(remote)])
            project=dict(repo='owner/repo',remote_url=str(remote),base_branch='main')
            def environment(name):
                store=Store(root/name/'loop-manager.db')
                store.initialize()
                store.register('owner/repo',source,str(remote),'main','codex')
                repo=Repository(project,root/name,store)
                repo.refresh()
                return repo
            planner,executor=environment('planner'),environment('executor')
            planner.register_roles('planner')
            old=planner.ownership.revision
            executor.register_roles('executor')
            other=environment('other')
            with self.assertRaises(GitError):
                other.register_roles('all')
            replacement=Ownership(other,'planner')
            with self.assertRaises(GitError):
                replacement.check(takeover=old)
            planner.check_owner()
            original=planner.refresh()
            work=executor.prepare('loop-manager/G-002')
            (source/'personal.py').write_text('x=1\n',encoding='utf-8')
            commit('independent change')
            command(['git','push',str(remote),'main'],cwd=source)
            revision=planner.refresh()
            self.assertTrue(executor.needs_base(work,revision))
            executor.merge(work,'loop-manager/G-002',revision)
            self.assertTrue(executor.empty_candidate(work,revision))
            self.assertFalse(planner.archive_only(original,revision))
            docs=planner.snapshot(revision)
            def finish_plan(*args,**kwargs):
                archive(executor.store,executor,'plan','G-001',docs.plans['G-001']['document'])
                return publish(*args,**kwargs)
            publish=planner.publish
            with patch.object(planner,'publish',side_effect=finish_plan), self.assertRaisesRegex(GitError,'전진'):
                archive(planner.store,planner,'requirement','R-001',docs.requirements['R-001']['document'],revision)
            self.assertFalse(executor.needs_base(work,planner.refresh()))
            archive(planner.store,planner,'requirement','R-001',docs.requirements['R-001']['document'],revision)
            latest=planner.refresh()
            snapshot=planner.snapshot(latest)
            self.assertIn('R-001',snapshot.archived_requirements)
            self.assertIn('G-001',snapshot.archived_plans)
            self.assertEqual(planner.git('show',latest+':personal.py'),'x=1')
            replacement.check(takeover=planner.ownership.revision)
            with self.assertRaises(GitError):
                planner.check_owner()
            executor.check_owner()

    def test_isolated_merge_checkpoint_restart_and_unpublished_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source,remote,state = root/'사용자 checkout',root/'원격.git',root/'state'
            command(['git','init','--initial-branch=main',str(source)])
            for key,value in (('user.name','Test'),('user.email','test@example.com')):
                command(['git','config',key,value],cwd=source)
            (source/'.gitignore').write_text('cache/\n__pycache__/\n',encoding='utf-8')
            (source/'base.txt').write_bytes(b'base\r\n')
            (source/'loop_manager.py').write_text('REWRITE_RUNTIME_VERSION = 2\n',encoding='utf-8')
            for relative,text in example.snapshot('merged').items():
                target=source/relative
                target.parent.mkdir(parents=True,exist_ok=True)
                target.write_text(text,encoding='utf-8')
            parser=Path('skills/product-design/scripts/requirement_documents.py')
            (source/parser).parent.mkdir(parents=True)
            (source/parser).write_bytes((Path(__file__).resolve().parents[1]/parser).read_bytes())
            command(['git','add','.'],cwd=source)
            command(['git','commit','-m','initial'],cwd=source)
            command(['git','clone','--bare',str(source),str(remote)])
            command(['git','remote','add','origin',str(remote)],cwd=source)
            original = command(['git','rev-parse','HEAD'],cwd=source).stdout
            (source/'base.txt').write_bytes('사용자 수정\r\n'.encode('utf-8'))
            store = Store(state/'loop-manager.db')
            store.initialize()
            project = {'repo':'owner/repo','remote_url':str(remote),'base_branch':'main'}
            store.register('owner/repo',source,str(remote),'main','codex')
            repository = Repository(project,state,store)
            repository.refresh()
            runtime=prepare_runtime(repository,state,original.strip())
            self.assertEqual(repository.head(runtime),original.strip())
            self.assertEqual((runtime/'loop_manager.py').read_text(encoding='utf-8'),'REWRITE_RUNTIME_VERSION = 2\n')
            branch = 'loop-manager/G-001'
            work = repository.prepare(branch)
            (work/'cache').mkdir()
            (work/'cache'/'ignored.txt').write_bytes(b'cache\r\n')
            (work/'docs/design/assets').mkdir(parents=True)
            (work/'docs/design/assets/example.md').write_text('예시',encoding='utf-8')
            (work/'docs/design/chart.svg').write_text('<svg/>',encoding='utf-8')
            (work/'worker.txt').write_text('구현',encoding='utf-8')
            candidate = repository.commit(work,branch,'구현')
            repository.publish(work,branch)
            self.assertFalse(store.rows('SELECT * FROM external_jobs'))
            self.assertEqual(repository.publish(work,branch,published=True),candidate)
            self.assertEqual(repository.prepare(branch,saved_path=work,published=True),work)
            peer = root/'peer'
            command(['git','clone','--branch',branch,str(remote),str(peer)])
            command(['git','config','user.name','User'],cwd=peer)
            command(['git','config','user.email','user@example.com'],cwd=peer)
            self.assertTrue((peer/'docs/design/assets/example.md').is_file())
            self.assertTrue((peer/'docs/design/chart.svg').is_file())
            (peer/'remote-user.txt').write_text('원격 사용자',encoding='utf-8')
            command(['git','add','.'],cwd=peer)
            command(['git','commit','-m','user'],cwd=peer)
            command(['git','push','origin',branch],cwd=peer)
            (work/'next.txt').write_text('후속 구현',encoding='utf-8')
            repository.commit(work,branch,'후속')
            with self.assertRaisesRegex(GitError,'다시 검증'):
                repository.publish(work,branch,published=True)
            self.assertEqual((work/'remote-user.txt').read_text(encoding='utf-8'),'원격 사용자')
            repository.publish(work,branch,published=True)
            command(['git','fetch','origin'],cwd=peer)
            command(['git','merge','--no-edit',f'origin/{branch}'],cwd=peer)
            (peer/'worker.txt').write_text('원격 교정',encoding='utf-8')
            command(['git','commit','-am','원격 충돌 변경'],cwd=peer)
            command(['git','push','origin',branch],cwd=peer)
            (work/'worker.txt').write_text('로컬 교정',encoding='utf-8')
            repository.commit(work,branch,'로컬 충돌 변경')
            with self.assertRaises(MergeConflict):
                repository.publish(work,branch,published=True)
            self.assertIn('원격 교정',(work/'worker.txt').read_text(encoding='utf-8'))
            self.assertIn('로컬 교정',(work/'worker.txt').read_text(encoding='utf-8'))
            (work/'worker.txt').write_text('원격 교정과 로컬 교정 보존',encoding='utf-8')
            repository.commit(work,branch,'충돌 해결')
            repository.publish(work,branch,published=True)
            self.assertFalse(repository.cleanup(work,branch),'미게시 ignored 파일을 보존해야 합니다.')
            command(['git','fetch','origin'],cwd=peer)
            command(['git','merge','--no-edit',f'origin/{branch}'],cwd=peer)
            (peer/'cache').mkdir(exist_ok=True)
            (peer/'cache/ignored.txt').write_text('원격에서 추적한 파일',encoding='utf-8')
            command(['git','add','-f','cache/ignored.txt'],cwd=peer)
            command(['git','commit','-m','추적 경로 추가'],cwd=peer)
            command(['git','push','origin',branch],cwd=peer)
            with self.assertRaises(GitError):
                repository.synchronize_head(work,branch)
            self.assertEqual((work/'cache/ignored.txt').read_bytes(),b'cache\r\n')
            (work/'unpublished.txt').write_text('미게시 보존',encoding='utf-8')
            self.assertFalse(repository.cleanup(work,branch))
            self.assertTrue((work/'unpublished.txt').exists())
            self.assertEqual((source/'base.txt').read_bytes(),'사용자 수정\r\n'.encode('utf-8'))
            self.assertEqual(command(['git','rev-parse','HEAD'],cwd=source).stdout,original)
            self.assertEqual((work/'cache'/'ignored.txt').read_bytes(),b'cache\r\n')
            command(['git','checkout','main'],cwd=peer)
            github=Mock()
            github.pulls.return_value=[]
            observed=observe(store,repository,github)
            self.assertEqual(observed['graph']['T-004'],['T-002'])
            old=peer/example.EXPORT
            renamed=old.with_name('[R-001] 새 이름')
            old.rename(renamed)
            file=renamed/'requirement.md'
            file.write_text(file.read_text(encoding='utf8').replace('내보내기','새 이름'),encoding='utf8')
            command(['git','add','--all'],cwd=peer)
            command(['git','commit','-m','Requirement 경로 변경'],cwd=peer)
            command(['git','push','origin','main'],cwd=peer)
            observe(store,repository,github)
            self.assertEqual(store.task('owner/repo','T-001')['requirement_id'],'R-001')
            command(['git','rm','-r','--',':(literal)'+renamed.relative_to(peer).as_posix()],cwd=peer)
            command(['git','commit','-m','Requirement 실제 철회'],cwd=peer)
            command(['git','push','origin','main'],cwd=peer)
            observe(store,repository,github)
            self.assertEqual(store.task('owner/repo','T-001')['status'],'CANCELLED')

            # Squash Merge 후 원격 작업 브랜치가 사라진 경우에도 새 로컬 변경은 보존한다.
            clean=repository.prepare('loop-manager/G-002')
            item={'branch':'loop-manager/G-002','worktree':str(clean)}
            (clean/'source.txt').write_text('new',encoding='utf-8')
            head=repository.commit(clean,item['branch'],'후보')
            cache=clean/'cache'/'build.bin'
            with repository.track_generated(item):
                cache.parent.mkdir()
                cache.write_bytes(b'build')
            self.assertFalse(repository.cleanup(clean,item['branch'],merged_head='other'))
            self.assertTrue(repository.generated_only(clean,item['branch']))
            cache.write_bytes(b'user change')
            self.assertFalse(repository.cleanup(clean,item['branch'],merged_head=head))
            self.assertEqual(cache.read_bytes(),b'user change')
            cache.unlink()
            with repository.track_generated(item):
                cache.write_bytes(b'new build')
            self.assertTrue(repository.cleanup(clean,item['branch'],merged_head=head))
            self.assertFalse(clean.exists())

            (state/f'runtime-{runtime.name}.lock').touch()
            marker=state/f'using-{runtime.name}-manual'
            marker.touch()
            prune(repository,state,'new')
            self.assertTrue(runtime.is_dir())
            marker.unlink()
            prune(repository,state,runtime.name)
            self.assertTrue(runtime.is_dir())
            py_compile.compile(str(runtime/'loop_manager.py'),doraise=True)
            (runtime/'cache').mkdir()
            private=runtime/'cache'/'private.txt'
            private.write_text('private',encoding='utf-8')
            prune(repository,state,'new')
            self.assertTrue(private.exists())
            private.unlink()
            prune(repository,state,'new')
            self.assertFalse(runtime.exists())
