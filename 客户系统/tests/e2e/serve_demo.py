# -*- coding: utf-8 -*-
"""离线 E2E 冒烟测试的本地合成服务（dev-only）。

只绑定 127.0.0.1，使用与 `seed_demo.py` 相同的隔离 Config（默认
`tests/e2e/.runtime/data/e2e.db`，可通过 `E2E_DATA_DIR` 指向已有隔离数据目录）。
默认端口 8899（可用环境变量 `E2E_PORT` 覆盖）。

安全边界：
    - 不读取 `.env`/生产密钥，不连接远程服务；
    - 启动前要求隔离数据库已经由 seed_demo.py 创建，不会自动往非隔离目录写入种子；
    - debug=False、use_reloader=False。

通常由 `run_e2e.py` 自动拉起；也可在种子已生成后手工运行：
    python tests/e2e/serve_demo.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

E2E_DIR = Path(__file__).resolve().parent
if str(E2E_DIR) not in sys.path:
    sys.path.insert(0, str(E2E_DIR))

from seed_demo import DB_FILENAME, apply_config, resolve_data_dir  # noqa: E402

DEFAULT_PORT = 8899
HOST = '127.0.0.1'


def _read_port() -> int:
    raw = os.environ.get('E2E_PORT', str(DEFAULT_PORT)).strip()
    try:
        port = int(raw)
    except ValueError:
        raise SystemExit('E2E_PORT 必须是 1-65535 的整数。')
    if not 1 <= port <= 65535:
        raise SystemExit('E2E_PORT 必须是 1-65535 的整数。')
    return port


def main() -> int:
    port = _read_port()
    data_dir = resolve_data_dir(for_write=False)
    if not (data_dir / DB_FILENAME).is_file():
        print(
            '未找到隔离 E2E 数据库：%s\n请先运行 python tests/e2e/seed_demo.py（或直接运行 run_e2e.py）。'
            % (data_dir / DB_FILENAME),
            file=sys.stderr,
        )
        return 1

    apply_config(data_dir)
    from web.app import create_app

    app = create_app()
    app.run(host=HOST, port=port, debug=False, use_reloader=False, threaded=True)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:  # 不打印配置/密钥，仅输出异常类型与消息。
        print('SERVE_FAILED: %s: %s' % (type(exc).__name__, exc), file=sys.stderr)
        sys.exit(1)
