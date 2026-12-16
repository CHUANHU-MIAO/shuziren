"""阶段 6 第二期：报告定时跟进模型（DEV-001 阶段6 第9~12条、REPORT-001 §10）。

口径：
- 报告状态变为"已完成"（终态）后，按 DEV-001 完成标准"报告完成约 4—5 天后
  能够触发跟进任务"取下限，延迟 FOLLOWUP_DELAY_DAYS 天创建跟进记录；
- 跟进是只读核实动作：只检查项目资料目录变化、只 SELECT 业务系统正式记录，
  绝不修改审批/合同/应收款/回款等业务状态（DEV-001 附录"不擅自修改正式业务状态"）；
- 跟进结果写入 checks JSON，形成可查询的跟进记录（DEV-001 阶段6 第12条）。

边界：
- 只新增 1 张表（report_followup），不修改任何现有业务表；建表须通过迁移脚本
  scripts/20261216_stage6_followup_tables.py 执行；
- 跟进记录只增不改：执行后状态流转为已跟进，取消后不可再执行。
"""

import datetime

from web.extensions import db

# DEV-001 阶段6 完成标准："报告完成约 4—5 天后能够触发跟进任务"，
# 取下限 4 天作为调度延迟（第 9 条：报告完成后的定时跟进任务）。
FOLLOWUP_DELAY_DAYS = 4

# 跟进状态（状态机：待跟进 → 已跟进 / 已取消；已跟进、已取消均为终态）
FOLLOWUP_STATUSES = ('待跟进', '已跟进', '已取消')
FOLLOWUP_STATUS_PENDING = '待跟进'
FOLLOWUP_STATUS_DONE = '已跟进'
FOLLOWUP_STATUS_CANCELLED = '已取消'

# 触发来源：定时 = 报告状态机流转到"已完成"时自动创建；手动 = 预留人工登记入口
TRIGGER_SOURCES = ('定时', '手动')
TRIGGER_SOURCE_SCHEDULED = '定时'
TRIGGER_SOURCE_MANUAL = '手动'


class ReportFollowup(db.Model):
    """报告定时跟进记录（DEV-001 阶段6 第9~12条）。

    checks JSON 结构：
      {
        "directory": {                # 第10条：项目目录变化检查
          "project_dir": str,         # 项目资料目录（UPLOAD_FOLDER/<project_id>）
          "is_baseline": bool,        # 无历史快照时本次记录为基线
          "file_count": int,
          "files": [{"name": str, "mtime": iso}],   # 本次快照（供下次对比）
          "added": [str], "modified": [str], "removed": [str]
        },
        "business_status": {          # 第11条：四类状态只读核实
          "approval": {...},          # 审批
          "contract": {...},          # 合同
          "receivable": {...},        # 应收款
          "payment": {...}            # 回款
        },
        "checked_at": iso
      }
    """

    __tablename__ = 'report_followup'

    id = db.Column(db.Integer, primary_key=True)
    report_id = db.Column(db.Integer, db.ForeignKey('report.id'), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id'), nullable=False, index=True)
    deliverable_id = db.Column(db.Integer, db.ForeignKey('report_deliverable.id'), index=True)
    followup_code = db.Column(db.String(20), nullable=False)   # 同项目内递增：F1、F2…
    trigger_source = db.Column(db.String(20), nullable=False, default=TRIGGER_SOURCE_SCHEDULED)
    scheduled_at = db.Column(db.DateTime, nullable=False, index=True)
    executed_at = db.Column(db.DateTime)
    status = db.Column(db.String(20), nullable=False, default=FOLLOWUP_STATUS_PENDING, index=True)
    checks = db.Column(db.Text)          # JSON：目录变化 + 四类状态核实结果
    followup_note = db.Column(db.String(300))
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
