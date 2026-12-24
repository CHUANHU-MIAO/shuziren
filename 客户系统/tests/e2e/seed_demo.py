# -*- coding: utf-8 -*-
"""离线 E2E 冒烟测试的自包含合成种子（仅本地开发/测试，dev-only）。

用途：
    在 `客户系统/tests/e2e/.runtime/data`（或位于 `.runtime` 下的 `E2E_DATA_DIR`）
    创建全新的隔离 SQLite 数据库（`e2e.db`）、临时上传目录，并写入合成用户、
    项目、报告章节/版本、事实、解析任务、项目 1 的 105 条合成操作日志
    （连同既有 1 条种子日志共 106 条）与标准文件记录。所有数据与凭据均为
    本文件内的合成测试值，不对应任何真实客户、生产账号或密钥。

安全边界：
    - 通过 `Path(__file__).resolve()` 定位应用目录，不写死本机绝对路径；
    - 不读取 `.env`、不加载任何生产密钥（导入 `web.config` 前屏蔽 `env_loader`，
      并覆盖全部相关 Config 字段）；
    - 仅清理 `.runtime` 下的隔离数据目录；自定义目录若非空且在 `.runtime`
      之外则拒绝执行，需人工清理；
    - 不发起任何远程请求，不触碰生产数据库。

运行（在 `客户系统/` 或任意目录均可，推荐由 `run_e2e.py` 自动调用）：
    python tests/e2e/seed_demo.py
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import sys
import types
from pathlib import Path

E2E_DIR = Path(__file__).resolve().parent
APP_DIR = Path(__file__).resolve().parents[2]
RUNTIME_DIR = E2E_DIR / '.runtime'
DEFAULT_DATA_DIR = RUNTIME_DIR / 'data'
DB_FILENAME = 'e2e.db'

# 以下全部为本地合成测试凭据/令牌（仅用于 127.0.0.1 隔离实例，禁止用于生产）。
SYNTHETIC_PASSWORD = 'QaDemo-20261223!'
SYNTHETIC_SECRET_KEY = 'e2e-local-synthetic-secret-20261223'
SYNTHETIC_ADMIN_INITIAL_PASSWORD = 'E2eSynthetic-Admin-Init-20261223!'
SYNTHETIC_AI_SERVICE_TOKEN = 'e2e-local-synthetic-token-20261223'
USERNAMES = {
    'owner': 'qa_owner',
    'other': 'qa_other',
    'admin': 'qa_admin',
    'visitor': 'qa_visitor',
}

# 项目 1 合成操作日志约定（与 run_smoke.cjs 中的预期常量保持一致）：
# 在既有 1 条种子日志之外追加 105 条 E2E-Log-001..105（时间严格递增），
# 项目 1 日志总数为 106；页面仅展示最近 100 条（E2E-Log-105..006），
# 更早的 E2E-Log-001..005 与既有种子日志仍保留在库中但不进入最近 100 条。
SYNTHETIC_LOG_COUNT = 105
SYNTHETIC_LOG_PREFIX = 'E2E-Log-'
EXPECTED_PROJECT1_LOG_TOTAL = 106
RECENT_LOG_WINDOW = 100


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def resolve_data_dir(for_write: bool = True) -> Path:
    """返回隔离数据目录；自定义 E2E_DATA_DIR 仅在安全前提下允许。

    for_write=True（种子/清理）时，.runtime 之外的非空自定义目录一律拒绝；
    for_write=False（本地服务只读使用已有库）时允许读取该目录。
    """
    raw = os.environ.get('E2E_DATA_DIR')
    if not raw:
        return DEFAULT_DATA_DIR

    data_dir = Path(raw).expanduser().resolve()
    app_dir = APP_DIR.resolve()
    runtime_dir = RUNTIME_DIR.resolve()

    if data_dir == Path(data_dir.anchor) or len(data_dir.parts) <= 1:
        raise SystemExit('拒绝使用磁盘根目录作为 E2E 数据目录：%s' % data_dir)
    if data_dir == app_dir or data_dir in app_dir.parents:
        raise SystemExit('拒绝使用仓库/应用目录或其上级目录作为 E2E 数据目录：%s' % data_dir)
    if data_dir == runtime_dir:
        raise SystemExit('E2E_DATA_DIR 不能直接指向 .runtime，请使用 .runtime 下的子目录。')
    if data_dir.exists() and not data_dir.is_dir():
        raise SystemExit('E2E 数据目录不是目录：%s' % data_dir)

    if for_write and not _is_relative_to(data_dir, runtime_dir):
        # 自定义路径：仅允许不存在或空目录；非空一律拒绝，避免误删。
        if data_dir.exists() and any(data_dir.iterdir()):
            raise SystemExit(
                '自定义 E2E_DATA_DIR 非空且不在 tests/e2e/.runtime 下，拒绝自动清理：%s\n'
                '请手工清理该目录，或改用 .runtime 下的隔离目录。' % data_dir
            )
    return data_dir


def clean_data_dir(data_dir: Path) -> None:
    """只清理隔离数据目录（调用前已经过 resolve_data_dir 校验）。"""
    data_dir = data_dir.resolve()
    runtime_dir = RUNTIME_DIR.resolve()
    if data_dir.exists():
        if not data_dir.is_dir():
            raise SystemExit('E2E 数据目录不是目录：%s' % data_dir)
        if not _is_relative_to(data_dir, runtime_dir) and any(data_dir.iterdir()):
            raise SystemExit('拒绝清理 .runtime 之外的非空目录：%s' % data_dir)
        shutil.rmtree(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)


def _install_env_isolation() -> None:
    """在导入 web.config 前屏蔽 env_loader，确保不读取任何 .env 文件。"""
    if 'env_loader' not in sys.modules:
        stub = types.ModuleType('env_loader')
        stub.load_env_file = lambda path=None: None  # noqa: ARG005
        sys.modules['env_loader'] = stub


def apply_config(data_dir: Path):
    """把 Flask Config 全部覆盖为隔离本地合成配置，返回 Config 类。"""
    app_dir = str(APP_DIR)
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    _install_env_isolation()

    from web.config import Config

    upload_dir = data_dir / 'uploads'
    Config.BASEDIR = str(data_dir)
    Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + (data_dir / DB_FILENAME).as_posix()
    Config.UPLOAD_FOLDER = str(upload_dir)
    Config.STANDARD_FILES_FOLDER = str(upload_dir / 'standard_files')
    Config.SECRET_KEY = SYNTHETIC_SECRET_KEY
    Config.ADMIN_INITIAL_PASSWORD = SYNTHETIC_ADMIN_INITIAL_PASSWORD
    Config.AI_TASK_SCHEDULER_ENABLED = False
    Config.FOLLOWUP_SCHEDULER_ENABLED = False
    Config.AI_TASK_POLL_INTERVAL_SECONDS = 2
    Config.AI_TASK_MAX_RETRIES = 2
    Config.AI_TASK_RETRY_BACKOFF_SECONDS = 0
    Config.AI_SERVICE_TOKEN = SYNTHETIC_AI_SERVICE_TOKEN
    Config.AI_SERVICE_ID = 'e2e-local-synthetic-ai-service'
    # 清空可能从进程环境继承的 Dify 配置，确保本实例不会调用外部服务。
    Config.DIFY_BASE_URL = None
    Config.DIFY_API_KEY = None
    Config.DIFY_WORKFLOW_API_KEYS = ''
    Config.DIFY_WORKFLOW_CODE = ''
    return Config


def _leaves(nodes, out):
    for node in nodes or []:
        children = node.get('children') or []
        if children:
            _leaves(children, out)
        else:
            out.append(node)
    return out


def seed_database() -> int:
    """清空隔离目录并重建合成数据；返回进程退出码。"""
    data_dir = resolve_data_dir()
    clean_data_dir(data_dir)
    apply_config(data_dir)

    from web.app import create_app
    from web.extensions import db
    from web.ai_models import AiTask
    from web.models import (
        Attachment,
        Log,
        Project,
        StandardFile,
        User,
    )
    from web.document_models import FileParseTask, ProjectDocumentIndex, ProjectFact

    app = create_app()
    app.config['TESTING'] = True
    expected_uri = 'sqlite:///' + (data_dir / DB_FILENAME).as_posix()
    if app.config.get('SQLALCHEMY_DATABASE_URI') != expected_uri:
        raise RuntimeError('隔离数据库 URI 校验失败，已中止种子写入。')

    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    with app.app_context():
        users = {}
        for key, role in (
            ('owner', 'engineer'),
            ('other', 'engineer'),
            ('admin', 'admin'),
            ('visitor', 'visitor'),
        ):
            user = User(
                username=USERNAMES[key],
                role=role,
                created_at=now,
                last_active_time=now,  # 非空 => 不触发首次登录强制改密
            )
            user.set_password(SYNTHETIC_PASSWORD)
            db.session.add(user)
            users[key] = user
        db.session.flush()

        project = Project(
            name='邯郸市某区养老服务能力提升项目',
            user_id=users['owner'].id,
            is_valid=1,
            location='河北省邯郸市',
            owner='邯郸市某区民政局',
            total_investment=12600,
            contract_amount=86.5,
            contract_status='已签订',
            invoice_status='已开票',
            invoiced_amount=43.25,
            payment_status='部分结清',
            settled_amount=30,
            payment_settlement_status='未结提成',
            author='马立亚',
            start_date=datetime.date(2026, 12, 1),
        )
        db.session.add(project)
        db.session.flush()
        project_id = project.id
        users['visitor'].visitor_projects_rel = [project]

        # 2 个已删除项目，供管理员回收站页面走查（不执行真实恢复/彻底删除）。
        for index, (name, owner_name) in enumerate((
            ('E2E 合成回收站项目 A', '合成业主单位甲'),
            ('E2E 合成回收站项目 B', '合成业主单位乙'),
        ), start=1):
            db.session.add(Project(
                name=name,
                user_id=users['owner'].id,
                is_valid=0,
                location='河北省邯郸市',
                owner=owner_name,
                total_investment=1000 * index,
                contract_amount=20.5 * index,
                contract_status='已签订',
                author='马立亚',
                deleted_by='qa_admin',
                deleted_at=now - datetime.timedelta(days=index),
            ))

        # 合成资料解析/索引/事实/任务，供工作台与后续扩展场景使用。
        att1 = Attachment(
            project_id=project_id,
            filename='合成资料-建设方案.docx',
            save_name='e2e_synthetic_construction_plan.docx',
            file_type='contract',
            upload_time=now,
            upload_user=USERNAMES['owner'],
        )
        att2 = Attachment(
            project_id=project_id,
            filename='合成资料-投资估算表.xlsx',
            save_name='e2e_synthetic_investment_estimate.xlsx',
            file_type='contract',
            upload_time=now,
            upload_user=USERNAMES['owner'],
        )
        db.session.add_all([att1, att2])
        db.session.flush()
        task1 = FileParseTask(
            project_id=project_id,
            file_id=att1.id,
            file_version='v1',
            parser_type='docx',
            status='已完成',
            created_at=now,
            started_at=now,
            completed_at=now,
            page_count=18,
        )
        db.session.add(task1)
        db.session.flush()
        idx1 = ProjectDocumentIndex(
            project_id=project_id,
            file_id=att1.id,
            parse_task_id=task1.id,
            file_version='v1',
            file_category='contract',
            file_title='合成建设方案',
            summary='合成测试摘要：项目背景、建设内容与规模。',
            parse_status='已完成',
            created_at=now,
            updated_at=now,
        )
        task2 = FileParseTask(
            project_id=project_id,
            file_id=att2.id,
            file_version='v1',
            parser_type='xlsx',
            status='待解析',
            created_at=now,
        )
        db.session.add_all([idx1, task2])
        db.session.flush()
        db.session.add(ProjectDocumentIndex(
            project_id=project_id,
            file_id=att2.id,
            parse_task_id=task2.id,
            file_version='v1',
            file_category='contract',
            file_title='合成投资估算表',
            parse_status='待解析',
            created_at=now,
            updated_at=now,
        ))

        fact1 = ProjectFact(
            project_id=project_id,
            fact_type='投资',
            fact_name='项目总投资',
            fact_value='12600',
            unit='万元',
            source_location='合成建设方案 p3',
            source_excerpt='合成示例：项目估算总投资 12600 万元。',
            verification_status='待确认',
            version=1,
        )
        fact2 = ProjectFact(
            project_id=project_id,
            fact_type='进度',
            fact_name='建设工期',
            fact_value='24',
            unit='个月',
            source_location='合成建设方案 p4',
            source_excerpt='合成示例：建设工期 24 个月。',
            verification_status='已确认',
            verified_by=users['owner'].id,
            verified_at=now,
            version=1,
        )
        db.session.add_all([fact1, fact2])
        db.session.flush()
        fact1_id, fact2_id = fact1.id, fact2.id

        db.session.add(AiTask(
            project_id=project_id,
            initiator_user_id=users['owner'].id,
            task_type='资料分析',
            task_name='合成资料完整性检查（待执行，不调用外部服务）',
            status='待执行',
            priority=2,
            input_payload=json.dumps({'project_id': project_id}, ensure_ascii=False),
        ))
        db.session.add(Log(
            project_id=project_id,
            user=USERNAMES['owner'],
            content='创建合成演示项目（离线 E2E 种子）',
            time=now,
        ))

        # 标准文件库 3 个合成文件（仅用于页面数据完整度，不含任何真实标准/客户资料）。
        standard_dir = data_dir / 'uploads' / 'standard_files'
        standard_dir.mkdir(parents=True, exist_ok=True)
        for index in range(1, 4):
            filename = 'e2e-synthetic-standard-%d.txt' % index
            (standard_dir / filename).write_text(
                '离线 E2E 合成标准文件 %d（非真实资料，仅用于本地测试）。\n' % index,
                encoding='utf-8',
            )
            db.session.add(StandardFile(
                filename=filename,
                standard_name='合成测试标准 %d' % index,
                version='1.0',
                file_type='建设标准',
                file_path=filename,
                upload_time=now,
                upload_user=USERNAMES['admin'],
            ))
        db.session.commit()

    # 通过真实 API 创建报告/版本/审核，保证章节树与状态来自当前应用逻辑。
    client = app.test_client()
    login_resp = client.post(
        '/auth/login',
        data={'username': USERNAMES['owner'], 'password': SYNTHETIC_PASSWORD},
        follow_redirects=False,
    )
    if login_resp.status_code not in (200, 302):
        raise RuntimeError('合成项目负责人登录失败：HTTP %d' % login_resp.status_code)

    report_resp = client.post(
        '/api/ai/projects/%d/reports' % project_id,
        json={
            'report_name': '邯郸市某区养老服务能力提升项目可行性研究报告',
            'template_type': 'government',
        },
    )
    if report_resp.status_code not in (200, 201):
        raise RuntimeError('创建合成报告失败：HTTP %d' % report_resp.status_code)
    report_id = ((report_resp.get_json() or {}).get('data') or {}).get('id')
    if not report_id:
        raise RuntimeError('创建合成报告未返回报告 id。')

    detail_resp = client.get('/api/ai/reports/%d' % report_id)
    if detail_resp.status_code != 200:
        raise RuntimeError('读取合成报告详情失败：HTTP %d' % detail_resp.status_code)
    detail = (detail_resp.get_json() or {}).get('data') or {}
    leaves = _leaves(detail.get('sections') or [], [])
    if len(leaves) < 4:
        raise RuntimeError('合成报告章节树叶子不足（实际 %d）。' % len(leaves))

    sample_contents = (
        """（一）项目名称
合成示例：邯郸市某区养老服务能力提升项目。

（二）建设地点
合成示例：项目位于邯郸市某区，拟对现有养老服务机构进行适老化改造与消防安全提升。

（三）建设内容与规模
合成示例：改造建筑面积约 18,600 平方米，设置养老床位 320 张。

（四）投资估算与资金来源
合成示例：项目估算总投资 12,600 万元，资金来源以区级财政资金为主。

（五）主要结论
合成示例：项目建设符合养老服务体系建设方向，建议尽快组织实施。""",
        """（一）项目单位基本情况
合成示例：项目单位为邯郸市某区民政局。

（二）机构与人员情况
合成示例：项目单位现有干部职工 42 人，具备政府投资项目管理经验。

（三）财务管理情况
合成示例：项目单位财务管理制度健全，会计核算规范。

（四）具备的建设条件
合成示例：项目单位已开展前期需求调研并明确专门人员推进前期工作。""",
        """（一）法律法规
合成示例：老年人权益保障、消防、建设工程质量管理等法律法规。

（二）规划与政策文件
合成示例：国家及河北省养老服务体系建设相关规划。

（三）标准规范
合成示例：老年人照料设施建筑设计、建筑设计防火等现行标准。

（四）造价与评价依据
合成示例：建设项目经济评价方法与参数及河北省现行计价依据。""",
    )

    def post_json(url, payload, label):
        resp = client.post(url, json=payload)
        if resp.status_code not in (200, 201):
            raise RuntimeError('%s失败：HTTP %d' % (label, resp.status_code))
        return (resp.get_json() or {}).get('data') or {}

    # 1.1 项目概况（第 1 个叶子）：保存版本并送审 -> 待人工审核。
    sid_pending = leaves[0]['id']
    post_json('/api/ai/sections/%d/versions' % sid_pending, {
        'content': sample_contents[0],
        'content_format': 'markdown',
        'source_reference': [{'type': 'fact', 'ref_id': fact1_id, 'label': '项目总投资'}],
    }, '保存章节 1.1 版本')
    post_json('/api/ai/sections/%d/status' % sid_pending, {
        'section_status': '待人工审核',
    }, '提交章节 1.1 待审')

    # 第 2 个叶子：保存版本、送审并通过审核 -> 已审核。
    sid_reviewed = leaves[1]['id']
    version_data = post_json('/api/ai/sections/%d/versions' % sid_reviewed, {
        'content': sample_contents[1],
        'content_format': 'markdown',
        'source_reference': [{'type': 'fact', 'ref_id': fact2_id, 'label': '建设工期'}],
    }, '保存章节 1.2 版本')
    post_json('/api/ai/sections/%d/status' % sid_reviewed, {
        'section_status': '待人工审核',
    }, '提交章节 1.2 待审')
    post_json('/api/ai/sections/%d/versions/%s/review' % (sid_reviewed, version_data.get('id')), {
        'review_result': '通过',
        'review_comment': '合成示例审核意见：表述清晰，同意。',
    }, '审核章节 1.2')

    # 第 3 个叶子：仅保存草稿版本 -> 编制中。
    sid_draft = leaves[2]['id']
    post_json('/api/ai/sections/%d/versions' % sid_draft, {
        'content': sample_contents[2],
        'content_format': 'markdown',
        'source_reference': [{'type': 'fact', 'ref_id': fact1_id, 'label': '项目总投资'}],
    }, '保存章节 1.3 草稿')

    if report_id != 1 or project_id != 1:
        raise RuntimeError(
            '隔离库主键不符合冒烟约定：project_id=%s report_id=%s' % (project_id, report_id)
        )
    if [leaves[0]['id'], leaves[1]['id'], leaves[2]['id']] != [2, 3, 4]:
        raise RuntimeError(
            '合成报告前三个叶子章节 id 不符合冒烟约定：%s'
            % [leaves[0]['id'], leaves[1]['id'], leaves[2]['id']]
        )

    with app.app_context():
        from web.report_models import ReportSection
        statuses = []
        for leaf in leaves[:3]:
            section = db.session.get(ReportSection, leaf['id'])
            statuses.append(section.section_status if section else None)
        if statuses != ['待人工审核', '已审核', '编制中']:
            raise RuntimeError('合成章节状态不符合预期：%s' % statuses)

        # F4 E2E 扩展：为项目 1 追加合成操作日志，覆盖“最近 100 条 + 总数/截断提示”。
        # 时间从 now+1 分钟起严格递增，确保 105 条 E2E 日志晚于既有种子日志与 API 日志；
        # 仅写入隔离 e2e.db，不删除或修改既有日志/数据。
        log_base = now + datetime.timedelta(minutes=1)
        for index in range(1, SYNTHETIC_LOG_COUNT + 1):
            db.session.add(Log(
                project_id=project_id,
                user=USERNAMES['owner'],
                content='%s%03d' % (SYNTHETIC_LOG_PREFIX, index),
                time=log_base + datetime.timedelta(minutes=index - 1),
            ))
        db.session.commit()

        # 种子自检：总数与“最近 100 条”的顺序必须确定、可复现，供冒烟脚本直接断言。
        logs_total = Log.query.filter_by(project_id=project_id).count()
        if logs_total != EXPECTED_PROJECT1_LOG_TOTAL:
            raise RuntimeError(
                '项目 1 合成操作日志总数不符合冒烟约定：实际 %d，期望 %d'
                % (logs_total, EXPECTED_PROJECT1_LOG_TOTAL)
            )
        recent_logs = (
            Log.query.filter_by(project_id=project_id)
            .order_by(Log.time.desc(), Log.id.desc())
            .limit(RECENT_LOG_WINDOW)
            .all()
        )
        expected_recent = [
            '%s%03d' % (SYNTHETIC_LOG_PREFIX, index)
            for index in range(SYNTHETIC_LOG_COUNT, SYNTHETIC_LOG_COUNT - RECENT_LOG_WINDOW, -1)
        ]
        if [row.content for row in recent_logs] != expected_recent:
            raise RuntimeError(
                '项目 1 最近 %d 条操作日志不符合冒烟约定（应为 E2E-Log-105..006 倒序）。'
                % RECENT_LOG_WINDOW
            )
        db.session.remove()
        db.engine.dispose()

    print(
        'SEED_OK project_id=%d report_id=%d leaves=%d sections=2,3,4 statuses=%s'
        ' logs_total=%d logs_recent=%d newest_log=%s oldest_recent_log=%s'
        % (project_id, report_id, len(leaves), ','.join(statuses),
           logs_total, len(recent_logs), expected_recent[0], expected_recent[-1])
    )
    return 0


def main(argv=None) -> int:
    # 兼容 `--reset`（种子始终只重建隔离目录；无需额外参数）。
    args = list(sys.argv[1:] if argv is None else argv)
    unknown = [arg for arg in args if arg not in ('--reset', '--verbose')]
    if unknown:
        print('用法：python tests/e2e/seed_demo.py [--reset]', file=sys.stderr)
        return 2
    return seed_database()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:  # 不输出配置/密钥，仅输出异常类型与安全信息。
        print('SEED_FAILED: %s: %s' % (type(exc).__name__, exc), file=sys.stderr)
        sys.exit(1)
