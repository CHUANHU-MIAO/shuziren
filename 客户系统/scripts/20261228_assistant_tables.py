"""编制助手 N1 迁移：新增 4 张助手表 + 给报告版本/章节版本表添加可空扩展列。

新增表（只新增）：
- assistant_conversation / assistant_message / assistant_change_set / assistant_change_item
新增可空列（不修改已有数据、不删除、不改类型）：
- report_section_version: content_hash VARCHAR(64), source_change_item_id INTEGER
- report_snapshot: parent_snapshot_id INTEGER, source_type VARCHAR(30), source_ref_id INTEGER, changed_sections TEXT

脚本默认预览；--apply 时先备份 SQLite 文件再执行。可在已有生产库上重复运行（幂等）。

用法：
    python 客户系统/scripts/20261228_assistant_tables.py
    python 客户系统/scripts/20261228_assistant_tables.py --apply
    python 客户系统/scripts/20261228_assistant_tables.py --db <路径> --apply
"""

import argparse
import datetime
import shutil
import sys
from pathlib import Path

from sqlalchemy import create_engine, inspect, text

CLIENT_ROOT = Path(__file__).resolve().parents[1]
if str(CLIENT_ROOT) not in sys.path:
    sys.path.insert(0, str(CLIENT_ROOT))

from web import assistant_models, report_models  # noqa: E402
from web.extensions import db  # noqa: E402
from web.models import Project, User  # noqa: E402,F401 - 外键目标
from web.ai_models import AiTask  # noqa: E402,F401 - 外键目标（如有）

ASSISTANT_TABLES = [
    assistant_models.AssistantConversation.__table__,
    assistant_models.AssistantMessage.__table__,
    assistant_models.AssistantChangeSet.__table__,
    assistant_models.AssistantChangeItem.__table__,
]

NEW_COLUMNS = {
    'report_section_version': [
        ('content_hash', 'VARCHAR(64)'),
        ('source_change_item_id', 'INTEGER'),
    ],
    'report_snapshot': [
        ('parent_snapshot_id', 'INTEGER'),
        ('source_type', 'VARCHAR(30)'),
        ('source_ref_id', 'INTEGER'),
        ('changed_sections', 'TEXT'),
    ],
}


def default_db_path():
    return CLIENT_ROOT / 'instance' / 'system.db'


def main():
    parser = argparse.ArgumentParser(description='编制助手 N1 表结构迁移（新增表 + 可空列）')
    parser.add_argument('--db', help='SQLite 数据库路径；缺省为客户系统/instance/system.db')
    parser.add_argument('--apply', action='store_true', help='备份后执行迁移；缺省只预览')
    args = parser.parse_args()
    db_path = Path(args.db).resolve() if args.db else default_db_path()
    if not db_path.is_file():
        print('数据库不存在：%s' % db_path)
        return 2
    engine = create_engine('sqlite:///%s' % db_path.as_posix())
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    missing_tables = [t.name for t in ASSISTANT_TABLES if t.name not in existing_tables]
    column_plan = {}
    for table_name, cols in NEW_COLUMNS.items():
        if table_name not in existing_tables:
            print('注意：源表不存在，跳过加列：%s' % table_name)
            continue
        existing_cols = {c['name'] for c in inspector.get_columns(table_name)}
        missing = [(name, ddl) for name, ddl in cols if name not in existing_cols]
        if missing:
            column_plan[table_name] = missing

    print('数据库：%s' % db_path)
    print('缺少新表：%s' % (', '.join(missing_tables) if missing_tables else '无'))
    print('需要加列：%s' % (
        '；'.join('%s(%s)' % (t, ','.join(n for n, _ in cols)) for t, cols in column_plan.items())
        if column_plan else '无'))
    if not args.apply:
        print('预览模式，未修改数据库。确认后追加 --apply 执行。')
        return 0
    if not missing_tables and not column_plan:
        print('已是最新结构，无需迁移。')
        return 0

    backup_dir = db_path.parent / 'backups'
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    backup_path = backup_dir / ('%s-before-assistant-n1-%s.db' % (db_path.stem, stamp))
    shutil.copy2(db_path, backup_path)
    print('已备份到：%s' % backup_path)

    with engine.begin() as conn:
        for table_name, cols in column_plan.items():
            for name, ddl in cols:
                conn.execute(text('ALTER TABLE %s ADD COLUMN %s %s' % (table_name, name, ddl)))
                print('已加列：%s.%s' % (table_name, name))
        if missing_tables:
            db.metadata.create_all(bind=conn, tables=ASSISTANT_TABLES, checkfirst=True)
            for t in ASSISTANT_TABLES:
                if t.name in missing_tables:
                    print('已创建表：%s' % t.name)
    print('迁移完成。回滚请用备份覆盖：Copy-Item -LiteralPath "%s" -Destination "%s" -Force' % (
        backup_path, db_path))
    return 0


if __name__ == '__main__':
    sys.exit(main())
