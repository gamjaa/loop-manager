#!/usr/bin/env python3
"""변경 문서와 실행 단계를 조율하는 Loop Manager CLI."""
from loop_manager_internal.application.entrypoint import main

REWRITE_RUNTIME_VERSION = 2

if __name__ == "__main__":
    raise SystemExit(main())
