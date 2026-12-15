"""R3 安全整改的一次性数据迁移脚本。

将现有管理员/项目负责人（role 为 admin 或 engineer）的 last_active_time 置为 NULL，
使新代码在下次登录时强制进入改密页。此脚本不修改表结构。

用法（在仓库根目录或客户系统目录均可）：
    python 客户系统/scripts/20261215_force_password_change.py                 # 只预览
    python 客户系统/scripts/20261215_force_password_change.py --apply         # 备份后执行
    python 客户系统/scripts/20261215_force_password_change.py --db <数据库路径> --apply

脚本执行前会把 SQLite 数据库复制到同目录 backups/ 下；回滚时用备份覆盖原数据库。
"""

import argparse
import datetime
import shutil
import sqlite3
import sys
from pathlib import Path


def default_db_path() -> Path:
    return Path(__file__).resolve().parents[1] / 'instance' / 'system.db'


def main() -> int:
    parser = argparse.ArgumentParser(description='将现有非访客用户标记为下次登录需改密')
    parser.add_argument('--db', help='SQLite 数据库路径；缺省为客户系统/instance/system.db')
    parser.add_argument('--apply', action='store_true', help='备份数据库后执行 UPDATE；缺省只预览')
    args = parser.parse_args()

    db_path = Path(args.db).resolve() if args.db else default_db_path()
    if not db_path.is_file():
        print(f'数据库不存在：{db_path}')
        print('请在部署机器上确认数据库路径后使用 --db 指定。')
        return 2

    conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    try:
        tables = {
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if 'users' not in tables:
            print('未找到 users 表，停止执行。')
            return 2
        columns = {row[1] for row in conn.execute('PRAGMA table_info(users)').fetchall()}
        if 'last_active_time' not in columns or 'role' not in columns:
            print('users 表缺少 role 或 last_active_time 列，停止执行。')
            return 2
        count = conn.execute(
            "SELECT COUNT(*) FROM users WHERE role IN ('admin', 'engineer')"
        ).fetchone()[0]
    finally:
        conn.close()

    print(f'数据库：{db_path}')
    print(f'待处理用户数（admin / engineer）：{count}')
    if not args.apply:
        print('当前为预览模式，未修改数据库。确认后追加 --apply 执行。')
        return 0

    backup_dir = db_path.parent / 'backups'
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    backup_path = backup_dir / f'{db_path.stem}-before-force-password-change-{stamp}.db'
    shutil.copy2(db_path, backup_path)

    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "UPDATE users SET last_active_time = NULL WHERE role IN ('admin', 'engineer')"
        )
        changed = conn.total_changes
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    print(f'已备份到：{backup_path}')
    print(f'已将 {changed} 个用户标记为下次登录需改密。')
    print('回滚命令（任选当前操作系统的一条）：')
    print(f'  Windows: Copy-Item -LiteralPath "{backup_path}" -Destination "{db_path}" -Force')
    print(f'  POSIX:   cp "{backup_path}" "{db_path}"')
    return 0


if __name__ == '__main__':
    sys.exit(main())
