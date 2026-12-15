"""阶段 2：为既有 SQLite 数据库补齐文件解析、资料索引与项目事实表。

只新增 file_parse_task、project_document_index、project_fact 三张表，
不修改现有业务表；执行前会备份数据库。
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

from web import ai_models, document_models  # noqa: E402,F401 - 注册外键目标
from web.extensions import db  # noqa: E402
from web.models import Attachment, Project, User  # noqa: E402,F401


DOC_TABLES = [
    document_models.FileParseTask.__table__,
    document_models.ProjectDocumentIndex.__table__,
    document_models.ProjectFact.__table__,
]


def default_db_path():
    return CLIENT_ROOT / 'instance' / 'system.db'


def main():
    parser = argparse.ArgumentParser(description='补齐阶段2 项目资料处理数据表')
    parser.add_argument('--db', help='SQLite 数据库路径；缺省为客户系统/instance/system.db')
    parser.add_argument('--apply', action='store_true', help='备份数据库后创建缺失表；缺省只预览')
    args = parser.parse_args()

    db_path = Path(args.db).resolve() if args.db else default_db_path()
    if not db_path.is_file():
        print(f'数据库不存在：{db_path}')
        return 2
    engine = create_engine(f'sqlite:///{db_path.as_posix()}')
    existing = set(inspect(engine).get_table_names())
    missing = [table.name for table in DOC_TABLES if table.name not in existing]
    print(f'数据库：{db_path}')
    print(f'缺少表：{", ".join(missing) if missing else "无"}')
    if not args.apply:
        print('当前为预览模式，未修改数据库。确认后追加 --apply 执行。')
        return 0
    if not missing:
        print('资料处理表已齐备，无需迁移。')
        return 0

    backup_dir = db_path.parent / 'backups'
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    backup_path = backup_dir / f'{db_path.stem}-before-stage2-doc-tables-{stamp}.db'
    shutil.copy2(db_path, backup_path)
    db.metadata.create_all(bind=engine, tables=DOC_TABLES, checkfirst=True)
    print(f'已备份到：{backup_path}')
    print(f'已创建表：{", ".join(missing)}')
    print('回滚命令（任选当前操作系统的一条）：')
    print(f'  Windows: Copy-Item -LiteralPath "{backup_path}" -Destination "{db_path}" -Force')
    print(f'  POSIX:   cp "{backup_path}" "{db_path}"')
    return 0


if __name__ == '__main__':
    sys.exit(main())
