"""Standalone installation entry, sharing the resident scheduling contract."""
import time

from loop_manager_internal.application import direct_commands,node
from loop_manager_internal.application.cluster import version
from loop_manager_internal.application.master import Master
from loop_manager_internal.config.settings import Settings
from loop_manager_internal.runtime.process_lock import process_lock,ProcessLockBusyError
from loop_manager_internal.storage.state import StateError,packed


def run(args,store,state,root,configuration):
    try:
        with process_lock(state):
            settings=Settings(configuration)
            selected={direct_commands.project(store,key)['repo'] for key in args.repositories} or None
            if store.rows("SELECT 1 FROM assignments WHERE result IS NULL AND node!='local'"):
                raise StateError('원격 배정 종료와 작업물 보존을 확인하세요.')
            engine=Master(store,state,root,settings,version(root),resident=False)
            engine.cycle(selected)
            cap=node.capabilities(settings)
            while True:
                with store.transaction() as db:
                    db.execute("INSERT INTO nodes(name,seen,capabilities) VALUES('local',?,?) "
                               "ON CONFLICT(name) DO UPDATE SET seen=excluded.seen,capabilities=excluded.capabilities",
                               (time.time(),packed(cap)))
                if not engine.local(node.execute):
                    break
            status=direct_commands.query(store,'status')
            for key in ('tasks','projects','requirements'):
                status[key]=[r for r in status[key] if selected is None or r['repo'] in selected]
            if not cap['roles']:
                for task in status['tasks']:
                    if task['status'] in ('READY','VERIFYING','REVIEWING') and not task['wait_reason']:
                        task['wait_reason']='실행 가능한 로컬 Node 역할이 없습니다.'
            direct_commands.output(status)
            return int(any(row['last_error'] for row in status['projects']))
    except ProcessLockBusyError:
        if args.skip_if_running:
            return 0
        raise
