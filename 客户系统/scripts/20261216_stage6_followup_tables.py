"""阶段 6 第二期：创建报告定时跟进数据表（DEV-001 阶段6 第9~12条、REPORT-001 §10）。

只新增 report_followup 一张表，不修改任何现有业务表。
脚本执行前会备份数据库；预览模式默认，加 --apply 才执行。

用法：
    python 客户系统/scripts/20261216_stage6_followup_tables.py            # 预览
    python 客户系统/scripts/20261216_stage6_followup_tables.py --apply    # 备份后执行
    python 客户系统/scripts/20261216_stage6_followup_tables.py --db <路径> --apply
"""

import argparse
import datetime
import shutil
import sys
from pathlib import Path

from sqlalchemy import create_engine, inspect


CLIENT_ROOT = Path(__file__).resolve().parents[1]
if str(CLIENT_ROOT) not in sys.path:
    sys.path.insert(0, str(CLIENT_ROOT))

from web import followup_models  # noqa: E402
from web.extensions import db  # noqa: E402
from web.models import Project, User  # noqa: E402,F401 - 确保外键目标已注册
from web.report_models import Report, ReportDeliverable  # noqa: E402,F401 - 外键目标

FOLLOWUP_TABLES = [
    followup_models.ReportFollowup.__table__,
]


def default_db_path():
    return CLIENT_ROOT / 'instance' / 'system.db'


def main():
    parser = argparse.ArgumentParser(description='创建阶段6 报告定时跟进数据表')
    parser.add_argument('--db', help='SQLite 数据库路径；缺省为客户系统/instance/system.db')
    parser.add_argument('--apply', action='store_true', help='备份数据库后创建缺失表；缺省只预览')
    args = parser.parse_args()

    db_path = Path(args.db).resolve() if args.db else default_db_path()
    if not db_path.is_file():
        print(f'数据库不存在：{db_path}')
        return 2

    engine = create_engine(f'sqlite:///{db_path.as_posix()}')
    existing = set(inspect(engine).get_table_names())
    missing = [table.name for table in FOLLOWUP_TABLES if table.name not in existing]
    report_missing = [table.name for table in [Report.__table__, ReportDeliverable.__table__]
                      if table.name not in existing]
    print(f'数据库：{db_path}')
    print(f'缺少跟进表：{", ".join(missing) if missing else "无"}')
    if report_missing:
        print(f'警告：阶段5 报告表尚未创建（{", ".join(report_missing)}），'
              f'请先执行 20261216_stage5_report_tables.py（跟进表引用 report/report_deliverable）')

    if not args.apply:
        print('当前为预览模式，未修改数据库。确认后追加 --apply 执行。')
        return 0
    if not missing:
        print('跟进表已齐备，无需迁移。')
    else:
        backup_dir = db_path.parent / 'backups'
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
        backup_path = backup_dir / f'{db_path.stem}-before-stage6-followup-tables-{stamp}.db'
        shutil.copy2(db_path, backup_path)
        db.metadata.create_all(bind=engine, tables=FOLLOWUP_TABLES, checkfirst=True)
        print(f'已备份到：{backup_path}')
        print(f'已创建表：{", ".join(missing)}')
        print('回滚命令（任选当前操作系统的一条）：')
        print(f'  Windows: Copy-Item -LiteralPath "{backup_path}" -Destination "{db_path}" -Force')
        print(f'  POSIX:   cp "{backup_path}" "{db_path}"')
    return 0


if __name__ == '__main__':
    sys.exit(main())
