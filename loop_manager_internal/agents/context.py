"""문서별 입력을 구성하고 동일 세션이 이미 받은 내용은 지문으로 구분한다."""
import hashlib
from pathlib import Path
import re

from loop_manager_internal.git.repository import GitError


def _current_file(worktree,doc):
    path=Path(worktree)/doc.path
    try:
        return (path.resolve().is_relative_to(Path(worktree).resolve()) and path.is_file()
                and path.read_text(encoding='utf-8')==doc.text)
    except (OSError,UnicodeError,RuntimeError):
        return False


def _headings(lines):
    fence=None
    comment=False
    for number,line in enumerate(lines,1):
        if fence:
            closing=line.strip(' \t')
            if not line.startswith('    ') and closing.startswith(fence) and not closing.strip(fence[0]):
                fence=None
            continue
        if comment or line.lstrip().startswith('<!--'):
            comment='-->' not in line
            continue
        marker=re.match(r' {0,3}(`{3,}|~{3,})',line)
        if marker:
            fence=marker[1]
            continue
        heading=re.match(r' {0,3}(#{1,6})(?:[ \t]+(.*)|[ \t]*)$',line)
        if heading:
            title=re.sub(r'[ \t]+#+[ \t]*$','',heading[2] or '').strip()
            yield number,heading[1],title


def _design_summary(doc,lines):
    title=''
    start=None
    end=len(lines)
    for number,level,name in _headings(lines):
        if level=='#' and not title:
            title=name
        if start is not None and len(level)<=2:
            end=number-1
            break
        if level=='##' and name=='Summary':
            start=number
    summary='\n'.join(lines[start:end]).strip() if start is not None else ''
    return f'{title or "제목 누락"} (base Domain 문서, blob {doc.oid})\n{summary or "Summary 누락 — 목차와 필요한 본문 확인"}'


def _outline(doc):
    lines=doc.text.removeprefix('\ufeff').splitlines()
    if doc.path.startswith('docs/design/'):
        return _design_summary(doc,lines)
    if not lines:
        return f'빈 문서 (blob {doc.oid})'
    headings=[(number,level+' '+title) for number,level,title in _headings(lines)]
    if not headings or headings[0][0]>1:
        headings.insert(0,(1,'문서 시작'))
    # 본문만 바뀌어도 세션의 기존 목차와 검토 기준을 무효화한다.
    index=[f'base 목차 (줄 범위, blob {doc.oid})']
    for i,(start,title) in enumerate(headings):
        end=headings[i+1][0]-1 if i+1<len(headings) else len(lines)
        index.append(f'{start}-{end} {title}')
    return '\n'.join(index)


def documents(snapshot,plan=None,*,worktree):
    texts={}
    for path in sorted(snapshot.specifications,key=lambda path:path.startswith('docs/design/')):
        doc=snapshot.specifications[path]
        if _current_file(worktree,doc):
            texts[path]=_outline(doc)
        else:
            texts[path]='작업 폴더에서 최신 원문을 확인할 수 없어 base 전문을 제공합니다.\n'+doc.text
    if plan:
        document=plan['document']
        texts[document.path]=document.text
    for key,item in sorted(snapshot.requirements.items(),key=lambda pair:int(pair[0][2:]),reverse=True):
        doc=item['document']
        text=doc.text
        if plan and doc.path not in plan['sources']:
            # 브랜치에서 최신 전문을 직접 확인할 수 있을 때만 요약한다.
            summary=re.match(r'\A# [^\n]+\n\s*## Summary[ \t]*\n(.*?)(?=^##? |\Z)',text,re.S|re.M)
            if summary and summary[1].strip() and _current_file(worktree,doc):
                text=f'[{key}] {item["title"]} {doc.oid} (요약, 관련성·충돌이 있거나 불명확하면 파일 전문 확인)\n{summary[1].strip()}'
        texts[doc.path]=text
    return texts


def context_input(texts,previous,review,worktree):
    hashes={path:hashlib.sha256(text.encode()).hexdigest() for path,text in texts.items()}
    current={'documents':hashes}
    before=previous.get('documents',{})
    parts=['현재 base 문서와 브랜치 편집을 대조하세요.']
    if before:
        parts.append('변경 없는 문서만 재사용하세요. 변경·제외된 문서에 근거한 판단은 폐기하고 관련 본문을 다시 확인하세요.')
    for path in sorted(before.keys()-hashes.keys()):
        parts.append(f'현재 기준에서 제외: {path}')
    for path,text in texts.items():
        if hashes[path]!=before.get(path):
            parts.append(f'{path}\n{text}')
    if review:
        repository,base,head=review
        current.update(base=base,head=head)
        prior=previous.get('head')
        if prior and previous.get('base')==base and hashes==before and re.fullmatch('[0-9a-f]{40,64}',prior):
            try:
                diff=repository.git('diff',prior,'HEAD',cwd=worktree)
                label=f'이전 검토 후보 {prior} 이후 diff'
            except (GitError,UnicodeError):
                prior=None
        else:
            prior=None
        if not prior:
            diff=repository.git('diff',f'origin/{repository.base}...HEAD',cwd=worktree)
            label='현재 후보 diff'
        if len(diff)>60000:
            current.pop('head')
        parts.append(f'{label} (길면 앞부분, 필요한 파일은 직접 읽고 현재 후보 전체를 판단하세요)\n{diff[:60000]}')
    return '\n\n'.join(parts),current
