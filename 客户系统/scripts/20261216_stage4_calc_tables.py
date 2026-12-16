"""阶段 4：创建计算公式版本与计算结果记录表（DATA-001 附录 A）。

只新增 calc_formula_version、calculation_record 两张表，不修改任何现有业务表。
脚本执行前会备份数据库；预览模式默认，加 --apply 才执行。
执行后幂等写入投资估算公式口径版本种子（investment-hb2018-2026.1）。

用法：
    python 客户系统/scripts/20261216_stage4_calc_tables.py            # 预览
    python 客户系统/scripts/20261216_stage4_calc_tables.py --apply    # 备份后执行
    python 客户系统/scripts/20261216_stage4_calc_tables.py --db <路径> --apply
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

from web import calc_models  # noqa: E402
from web.extensions import db  # noqa: E402
from web.models import Project, User  # noqa: E402,F401 - 确保外键目标已注册
from web.ai_models import AiTask, AiTaskStep  # noqa: E402,F401 - 外键目标

CALC_TABLES = [
    calc_models.CalcFormulaVersion.__table__,
    calc_models.CalculationRecord.__table__,
]


def default_db_path():
    return CLIENT_ROOT / 'instance' / 'system.db'


def main():
    parser = argparse.ArgumentParser(description='创建阶段4 计算记录数据表')
    parser.add_argument('--db', help='SQLite 数据库路径；缺省为客户系统/instance/system.db')
    parser.add_argument('--apply', action='store_true', help='备份数据库后创建缺失表；缺省只预览')
    args = parser.parse_args()

    db_path = Path(args.db).resolve() if args.db else default_db_path()
    if not db_path.is_file():
        print(f'数据库不存在：{db_path}')
        return 2

    engine = create_engine(f'sqlite:///{db_path.as_posix()}')
    existing = set(inspect(engine).get_table_names())
    missing = [table.name for table in CALC_TABLES if table.name not in existing]
    print(f'数据库：{db_path}')
    print(f'缺少表：{", ".join(missing) if missing else "无"}')
    if not args.apply:
        print('当前为预览模式，未修改数据库。确认后追加 --apply 执行。')
        return 0
    if not missing:
        print('计算记录表已齐备，无需迁移（种子写入见下方输出）。')
    else:
        backup_dir = db_path.parent / 'backups'
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
        backup_path = backup_dir / f'{db_path.stem}-before-stage4-calc-tables-{stamp}.db'
        shutil.copy2(db_path, backup_path)
        db.metadata.create_all(bind=engine, tables=CALC_TABLES, checkfirst=True)
        print(f'已备份到：{backup_path}')
        print(f'已创建表：{", ".join(missing)}')
        print('回滚命令（任选当前操作系统的一条）：')
        print(f'  Windows: Copy-Item -LiteralPath "{backup_path}" -Destination "{db_path}" -Force')
        print(f'  POSIX:   cp "{backup_path}" "{db_path}"')

    # 在应用上下文中写入公式版本种子（幂等）
    app = _make_app_for_db(db_path)
    with app.app_context():
        seeded = calc_models_seed()
        print(f'公式版本种子：{"已写入 " + seeded if seeded else "已存在，跳过"}')
    return 0


def _make_app_for_db(db_path):
    """构造最小 Flask 应用指向指定数据库，用于种子写入。"""
    from flask import Flask
    from web.config import Config

    app = Flask(__name__)
    app.config.from_object(Config)
    app.config['SQLALCHEMY_DATABASE_URI'] = f'sqlite:///{db_path.as_posix()}'
    db.init_app(app)
    return app


def calc_models_seed():
    """幂等写入公式版本种子，返回版本号或 None（已存在）。"""
    from web.services.investment_calc_service import seed_formula_version
    seeded = seed_formula_version()
    return FORMULA_VERSION_LABEL if seeded else None


FORMULA_VERSION_LABEL = 'investment-hb2018-2026.1'


if __name__ == '__main__':
    sys.exit(main())
