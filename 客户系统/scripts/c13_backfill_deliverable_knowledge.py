"""C13 Phase 2：历史已归档正式成果回填入队（Dify 派生检索副本生命周期）。

说明：
- 默认 dry-run：只扫描并输出“计划入队/跳过”计数，不写数据库、不调用 Dify，
  不需要 DIFY_DELIVERABLE_SYNC_ENABLED=1；
- --apply：管理员显式操作，要求 DIFY_DELIVERABLE_SYNC_ENABLED=1 且同步配置完整
  （DIFY_BASE_URL / DIFY_DELIVERABLE_DATASET_ID / DIFY_DELIVERABLE_DATASET_API_KEY），
  不受 DIFY_DELIVERABLE_AUTO_SYNC_ENABLED 限制；只调用队列函数写
  generation_log.dify_sync=待同步（或已创建文档的失败记录重置为索引中续查），
  不直接调用 Dify，不创建 AiTask，不改成果/报告状态；
- 只处理“已归档”且尚未同步/dify_sync 为空或可重试失败的成果；已同步、进行中、
  已废止、已移除/待移除/移除失败/已取消、源文件不一致/不可重试/缺源文件的跳过；
- 不删除任何业务数据/成果文件，不读取/输出任何密钥；可重复执行（幂等）。

用法（在仓库根目录或客户系统目录均可）：
    python 客户系统/scripts/c13_backfill_deliverable_knowledge.py --dry-run
    python 客户系统/scripts/c13_backfill_deliverable_knowledge.py --apply
    python 客户系统/scripts/c13_backfill_deliverable_knowledge.py --dry-run --project-id 291 --report-id 1
    python 客户系统/scripts/c13_backfill_deliverable_knowledge.py --apply --json
"""

import argparse
import json
import os
import sys
from pathlib import Path

CLIENT_ROOT = Path(__file__).resolve().parents[1]
if str(CLIENT_ROOT) not in sys.path:
    sys.path.insert(0, str(CLIENT_ROOT))


def build_parser():
    parser = argparse.ArgumentParser(
        description='C13 Phase 2 历史已归档成果知识库回填入队（仅写 Dify 派生索引状态；不删除业务数据/文件）')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='只扫描并输出计划（默认，不写库）')
    mode.add_argument('--apply', action='store_true',
                      help='实际写入待同步队列（需 DIFY_DELIVERABLE_SYNC_ENABLED=1 且配置完整）')
    parser.add_argument('--project-id', type=int, default=None, help='仅扫描指定项目 id')
    parser.add_argument('--report-id', type=int, default=None, help='仅扫描指定报告 id')
    parser.add_argument('--json', action='store_true', help='以 JSON 输出摘要（不含任何密钥）')
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    apply = bool(args.apply)

    # 脚本只读库/入队：强制关闭进程内 AI 任务调度线程，避免启动后台线程。
    os.environ['AI_TASK_SCHEDULER_ENABLED'] = '0'

    try:
        from web.app import create_app
    except Exception as error:  # 只输出异常类名，避免泄漏环境/密钥细节
        print('初始化应用失败：%s' % type(error).__name__)
        return 2

    try:
        app = create_app()
    except Exception as error:
        print('初始化应用失败：%s' % type(error).__name__)
        return 2

    from web.extensions import db
    from web.services import deliverable_knowledge_service as service
    from web.services.deliverable_knowledge_service import SyncConfigError
    from web.services.report_service import ReportError

    with app.app_context():
        try:
            summary = service.backfill_queue(
                apply=apply, project_id=args.project_id, report_id=args.report_id)
        except (SyncConfigError, ReportError) as error:
            print('回填未执行：%s' % error)
            return 2
        except Exception as error:
            print('回填异常终止：%s' % type(error).__name__)
            return 2
        finally:
            db.session.remove()

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        mode_label = '实际入队（--apply）' if apply else '预演（dry-run，未写入）'
        print('C13 历史成果知识库回填：%s' % mode_label)
        print('扫描 %d 条；计划入队 %d 条；实际入队 %d 条；跳过 %d 条'
              % (summary['scanned'], summary['would_queue'],
                 summary['queued'], summary['skipped']))
        for item in summary['items']:
            if item['action'] in ('queue', 'failed'):
                print('  成果#%s report=%s project=%s：%s（%s）'
                      % (item['deliverable_id'], item['report_id'], item['project_id'],
                         '入队' if item['action'] == 'queue' else '入队失败',
                         item['reason']))
        print('说明：仅写 generation_log.dify_sync 派生状态；不删除业务记录/成果文件，不创建 AiTask。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
