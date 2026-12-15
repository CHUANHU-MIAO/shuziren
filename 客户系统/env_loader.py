"""轻量 .env 加载器（仅标准库）。

从仓库根目录和客户系统目录读取 .env；文件不存在时静默跳过。
已存在的进程环境变量优先，不覆盖。.env 已被 .gitignore 忽略，不得提交。
"""

import os
from pathlib import Path


def load_env_file(path=None):
    if path is not None:
        candidates = [Path(path)]
    else:
        client_root = Path(__file__).resolve().parent
        candidates = [client_root.parent / '.env', client_root / '.env']

    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            lines = candidate.read_text(encoding='utf-8-sig').splitlines()
        except OSError:
            continue
        for raw_line in lines:
            line = raw_line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            key = key.strip()
            if key.startswith('export '):
                key = key[7:].strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
            if key and key not in os.environ:
                os.environ[key] = value
