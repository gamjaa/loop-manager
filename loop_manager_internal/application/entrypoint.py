"""즉시 CLI와 설치본 실행의 조립 경계."""
import argparse
import os
import re
import configparser
from pathlib import Path
import sqlite3
import sys

from loop_manager_internal.application import direct_commands
from loop_manager_internal.config import execution_path
from loop_manager_internal.execution.validation_feedback import redact_secrets
from loop_manager_internal.runtime.process_lock import state_directory
from loop_manager_internal.storage.state import Store,StateError


def main(argv=None, *, root=None):
    root=Path(root or Path(__file__).resolve().parents[2]).resolve()
    parser=direct_commands.build_parser()
    parser.add_argument('--runtime-token',help=argparse.SUPPRESS)
    parser.add_argument('--runtime-child',action='store_true',help=argparse.SUPPRESS)
    args=parser.parse_args(argv)
    state=state_directory(args.state_dir)
    store=Store(state/'loop-manager.db')
    configuration=Path(args.config).expanduser().resolve() if args.config else root/'config/config.ini'
    try:
        if args.runtime_child and (args.command not in ('master','node')
                                   or not re.fullmatch('[a-f0-9]{32}',args.runtime_token or '')):
            raise StateError('잘못된 서비스 갱신 요청입니다.')
        if args.command in ('backup','restore'):
            from loop_manager_internal.application.cluster import copy_database
            copy_database(store,args.database,args.command=='restore')
            return 0
        if args.command in ('master','node','nodes','assign') or os.environ.get('LOOP_MASTER_URL'):
            if args.command in ('master','node'):
                execution_path.apply_execution_path(root)
            from loop_manager_internal.application.cluster import dispatch
            return dispatch(args,store,state,root,configuration)
        if args.command=='run':
            from loop_manager_internal.application.coordinator import run
            execution_path.apply_execution_path(root)
            return run(args,store,state,root,configuration)
        if args.command in ('add','owners','takeover'):
            execution_path.apply_execution_path(root)
        direct_commands.output(direct_commands.execute(args,store,state),store)
        return 0
    except (OSError,RuntimeError,ValueError,sqlite3.DatabaseError,configparser.Error) as error:
        print('오류: '+redact_secrets(str(error)),file=sys.stderr)
        return 1


if __name__=='__main__':
    raise SystemExit(main())
