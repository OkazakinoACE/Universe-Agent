#!/usr/bin/env python3
# ua-tool-license: PolyForm-Noncommercial-1.2.0
# Copyright (c) 2026 Jimmy Yang。本工具由 Jimmy Yang 編寫，納入 Universe Agent。授權：PolyForm Noncommercial 1.2.0。
"""Local Phase 2 acceptance, without pytest, model calls or dependency installs."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys


def main():
    if sys.version_info < (3, 11):
        print('BLOCKED: Phase 2 acceptance needs Python 3.11+.')
        return 2
    if importlib.util.find_spec('yaml') is None:
        print('BLOCKED: PyYAML is missing; use the existing Hermes runtime/development Python.')
        return 2
    root=Path(__file__).resolve().parents[1]
    env={key:value for key,value in os.environ.items() if key in
         {'PATH','HOME','SYSTEMROOT','WINDIR','TEMP','TMP','TMPDIR','VIRTUAL_ENV'}}
    env.update(TZ='UTC',LANG='C.UTF-8',PYTHONHASHSEED='0',PYTHONDONTWRITEBYTECODE='1')
    result=subprocess.run([sys.executable,'-m','unittest','tests.ar.test_v031_reliability','tests.ar.test_v032_recovery','-v'],
                          cwd=root,env=env,check=False)
    print('PASS: Phase 2 local acceptance' if result.returncode==0 else 'FAIL: Phase 2 local acceptance',flush=True)
    return result.returncode


if __name__=='__main__':
    raise SystemExit(main())
