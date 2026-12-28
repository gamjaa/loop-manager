"""호출별 인증 정보와 공통 환경 허용 목록."""
import os
from pathlib import Path
import shutil
import tempfile

from loop_manager_internal.agents import provider_home


def reuse_auth(source,auth):
    if not source.is_file() or auth.exists() or auth.is_symlink() or source.resolve()==auth.resolve():
        return
    try:
        auth.symlink_to(source.resolve())
    except FileExistsError:
        return
    except OSError:
        # Windows에서 링크 권한이 없으면 비공개 홈 안에 인증 파일만 원자적으로 복사한다.
        temporary=None
        try:
            with tempfile.NamedTemporaryFile(dir=auth.parent,delete=False) as target:
                temporary=Path(target.name)
                with source.open('rb') as stream:
                    shutil.copyfileobj(stream,target)
            try:
                os.link(temporary,auth)
            except FileExistsError:
                pass
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)


def agent_environment(home, variable, folder, auth_name, credentials):
    home.mkdir(mode=0o700,parents=True,exist_ok=True)
    provider_home._owned_directory(home)
    source = Path(os.environ.get(variable,str(Path.home()/folder)))
    reuse_auth(source/auth_name,home/auth_name)
    allowed = {
        "APPDATA",
        "COMSPEC",
        "HOME",
        "LANG",
        "LC_ALL",
        "LOCALAPPDATA",
        "PATH",
        "PATHEXT",
        "PYTHONDONTWRITEBYTECODE",
        "PYTHONPYCACHEPREFIX",
        "SSH_AUTH_SOCK",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "WINDIR",
    }
    allowed.update(credentials)
    environment = {key:value for key,value in os.environ.items() if key.upper() in allowed}
    environment[variable] = str(home.resolve())
    return environment
