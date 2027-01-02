"""Implementation PR evidence and comments for one Task."""
import json
import re
import time

from loop_manager_internal.execution.validation_feedback import redact_secrets
from loop_manager_internal.storage.state import Store,packed


METADATA = re.compile(r'<!-- loop-manager:metadata (\{[^\n]+\}) -->')


def metadata(requirement_id,task_id,validated_head):
    data = dict(requirement_id=requirement_id,task_id=task_id,validated_head=validated_head)
    return '<!-- loop-manager:metadata '+packed(data)+' -->'


def classify(pull,repo,base,owners):
    head = pull.get('head')
    target = pull.get('base')
    if (not isinstance(head,dict) or not isinstance(target,dict) or not target.get('ref')
            or not head.get('ref') or not head.get('sha') or pull.get('state') not in ('open','closed')
            or (pull.get('merged_at') and pull['state']!='closed')):
        raise ValueError('불완전한 PR 상태')
    if target['ref']!=base or head.get('repo') is None:
        return None
    origin = head['repo']
    if not isinstance(origin,dict) or not isinstance(origin.get('full_name'),str):
        raise ValueError('불완전한 PR 저장소')
    if origin['full_name'].casefold()!=repo.casefold():
        return None
    matches = METADATA.findall(pull.get('body') or '')
    if len(matches)!=1:
        return None
    try:
        info = json.loads(matches[0])
    except ValueError:
        return None
    if not isinstance(info,dict):
        return None
    task = info.get('task_id')
    if (not isinstance(task,str) or not task.startswith('T-') or task not in owners or head['ref']!='loop-manager/'+task
            or owners[task]!=info.get('requirement_id')):
        return None
    if (type(pull.get('number')) is not int or not pull.get('html_url') or not target.get('sha')
            or 'merged_at' not in pull):
        raise ValueError('불완전한 구현 PR 근거')
    return task


def check_publication(pull,repo,base,owner,task,head):
    if (classify(pull,repo,base,{task:owner})!=task or pull['state']!='open' or pull['draft']
            or pull['head']['sha']!=head or json.loads(METADATA.search(pull['body'])[1]).get('validated_head')!=head):
        raise ValueError('구현 PR 게시 결과 불일치')


def record_pull(db,repo,pull,task):
    head = pull['head']['sha']
    validated = json.loads(METADATA.search(pull['body'])[1]).get('validated_head')
    state = 'MERGED' if pull.get('merged_at') else pull['state'].upper()
    previous = db.execute("SELECT task_id FROM managed_prs WHERE repo=? AND pr_number=?",
                          (repo,pull['number'])).fetchone()
    if previous and previous[0]!=task:
        raise ValueError('PR 소속 변경')
    db.execute("""INSERT INTO managed_prs(repo,pr_number,task_id,branch,url,head_sha,base_sha,state,draft,
                  mergeability,validated_head) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                  ON CONFLICT(repo,pr_number) DO UPDATE SET head_sha=excluded.head_sha,base_sha=excluded.base_sha,
                  state=excluded.state,draft=excluded.draft,mergeability=excluded.mergeability,
                  validated_head=excluded.validated_head,url=excluded.url""",
               (repo,pull['number'],task,pull['head']['ref'],pull['html_url'],head,pull['base']['sha'],
                state,int(pull.get('draft',False)),{True:'CLEAN',False:'CONFLICT',None:'UNKNOWN'}[pull.get('mergeable')],
                head if validated==head else None))
    if state=='MERGED':
        cancelled=db.execute("SELECT 1 FROM task_tombstones WHERE repo=? AND task_id=?",(repo,task)).fetchone()
        changed=db.execute("UPDATE tasks SET status='MERGED',pr_url=?,block_reason=NULL,wait_reason=NULL WHERE repo=? AND task_id=? "
                           "AND status!='MERGED'",(pull['html_url'],repo,task))
        if changed.rowcount:
            db.execute("UPDATE task_runs SET merged_head_sha=?,generation=generation+1 WHERE repo=? AND task_id=?",
                       (head,repo,task))
            if cancelled:
                Store.notify(db,f'merged:{repo}:{task}',repo,task,f'{task} 취소와 병합이 겹쳤습니다. {head}')
            db.execute("UPDATE projects SET merged_at=? WHERE repo=?",(time.time(),repo))
    elif state=='CLOSED':
        changed=db.execute("UPDATE tasks SET status='BLOCKED',block_reason='미병합 PR 닫힘',wait_reason=NULL,pr_url=? "
                           "WHERE repo=? AND task_id=? AND (pr_url=? OR pr_url IS NULL) AND status NOT IN ('MERGED','CANCELLED','BLOCKED')",
                           (pull['html_url'],repo,task,pull['html_url']))
        if changed.rowcount:
            Store.notify(db,f'closed:{repo}:{pull["number"]}:{head}',repo,task,f'{task} 미병합 PR 닫힘. Reopen 또는 취소하세요.')
            db.execute("UPDATE task_runs SET generation=generation+1,input_fingerprint=NULL WHERE repo=? AND task_id=?",(repo,task))
    elif state=='OPEN':
        db.execute("UPDATE tasks SET status='PR_OPEN',block_reason=NULL WHERE repo=? AND task_id=? "
                   "AND status='BLOCKED' AND block_reason='미병합 PR 닫힘'",(repo,task))
        db.execute("UPDATE tasks SET pr_url=?,status='PR_OPEN' WHERE repo=? AND task_id=? "
                   "AND status='READY' AND pr_url IS NULL",(pull['html_url'],repo,task))


MARKER=re.compile(r'^<!-- loop-manager:note ([a-f0-9]{32}) (\S+) (CORRECTION|SUGGESTION|USER_DECISION) -->\n')


def comments(github,number):
    page=1
    while True:
        batch=github.api(f'repos/{github.repo}/issues/{number}/comments?per_page=100&page={page}')
        if not isinstance(batch,list):
            raise ValueError('PR 댓글 목록 응답을 확인할 수 없습니다.')
        for item in batch:
            if item.get('author_association') not in ('OWNER','MEMBER','COLLABORATOR'):
                continue
            body=item.get('body') or ''
            match=MARKER.match(body)
            if match:
                yield (*match.groups(),body[match.end():][:1000])
        if len(batch)<100:
            return
        page+=1


def receive(store,github,pull,scope):
    """수신 표식, 사용자 판단 보류, 알림을 같은 트랜잭션에 기록한다."""
    number,head=pull['number'],pull['head']['sha']
    if pull.get('comments')==0:
        return
    version=(head,pull.get('updated_at'),pull.get('comments'))
    if version[1] and github.comment_versions.get(number)==version:
        return
    try:
        notes=list(comments(github,number))
    except (RuntimeError,OSError,ValueError):
        return
    question=None
    repo=github.repo
    with store.transaction() as db:
        for token,revision,kind,text in notes:
            if revision!=head:
                continue
            key=f'note:{repo}:{number}:{token}'
            text=redact_secrets(text)
            decision=kind=='USER_DECISION'
            inserted=db.execute("INSERT INTO external_jobs(job_key,repo,kind,target,expected_input,remote_result,state) "
                                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(job_key) DO UPDATE SET kind='decision',state='OBSERVED',remote_result=NULL "
                                "WHERE external_jobs.kind IN ('note','correction') AND excluded.kind='decision'",
                                (key,repo,{'USER_DECISION':'decision','CORRECTION':'correction','SUGGESTION':'note'}[kind],scope,head,None if decision else text,
                                 'OBSERVED' if decision else 'PENDING'))
            if kind=='CORRECTION' and inserted.rowcount and not question:
                row=db.execute('SELECT status,block_reason FROM tasks WHERE repo=? AND task_id=?',(repo,scope)).fetchone()
                if (row and row[0] in ('PR_OPEN','BLOCKED','READY','VERIFYING','REVIEWING')
                        and '사용자 판단 필요' not in (row[1] or '') and 'USER_DECISION' not in (row[1] or '')):
                    store.restart(db,repo,scope,'READY','PR 변경 요청')
            if not decision or not inserted.rowcount:
                continue
            reason=f'{scope} PR #{number} 사용자 판단 필요: {text}'
            changed=db.execute("UPDATE tasks SET status='BLOCKED',block_reason=? WHERE repo=? AND task_id=? "
                               "AND status NOT IN ('MERGED','CANCELLED')",(reason,repo,scope))
            if not changed.rowcount:
                continue
            db.execute('UPDATE task_runs SET generation=generation+1 WHERE repo=? AND task_id=?',
                       (repo,scope))
            store.notify(db,key,repo,scope,reason)
            question=key,reason
    if version[1]:
        github.comment_versions[number]=version
    return question


def usage_body(store,repo,scope):
    rows = store.rows('SELECT role,provider,model,COUNT(*) AS calls,'
                      'CASE WHEN COUNT(input_tokens)=COUNT(*) THEN SUM(input_tokens) END AS input_tokens,'
                      'CASE WHEN COUNT(cache_read_tokens)=COUNT(*) THEN SUM(cache_read_tokens) END AS cache_read_tokens,'
                      'CASE WHEN COUNT(cache_write_tokens)=COUNT(*) THEN SUM(cache_write_tokens) END AS cache_write_tokens,'
                      'CASE WHEN COUNT(output_tokens)=COUNT(*) THEN SUM(output_tokens) END AS output_tokens '
                      'FROM agent_calls WHERE repo=? AND scope=? GROUP BY role,provider,model',(repo,scope))
    lines = ['| 역할 | Provider | 모델 | 호출 | 입력 | 캐시 읽기 | 캐시 쓰기 | 출력 |',
             '|---|---|---|---:|---:|---:|---:|---:|']
    for row in rows:
        values = [str(row[key]) if row[key] is not None else '확인 불가' for key in
                  ('role','provider','model','calls','input_tokens','cache_read_tokens','cache_write_tokens','output_tokens')]
        lines.append('| '+' | '.join(values)+' |')
    if not rows:
        lines.append('| 확인 불가 | | | | | | | |')
    return '<!-- loop-manager:usage -->\n'+'\n'.join(lines)+'\n\n입력·캐시 토큰은 Provider의 정의를 유지하며 중복 합산하지 않습니다.\n<!-- loop-manager:usage-end -->'
