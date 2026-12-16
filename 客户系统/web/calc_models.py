"""阶段 4：计算公式版本与计算结果记录模型（DATA-001 附录 A）。

边界：
- 只新增表，不修改任何现有业务表；建表须通过迁移脚本执行（scripts/20261216_stage4_calc_tables.py）；
- 计算记录只读留存，不覆盖 projects 的投资/合同等正式业务字段；
- 公式版本保存口径快照与依据来源，计算记录保存输入快照/原始结果/展示结果，
  用于 AI 引用数值的来源追溯（REPORT-001）与 R4 口径对拍。
"""

import datetime

from web.extensions import db


class CalcFormulaVersion(db.Model):
    __tablename__ = 'calc_formula_version'

    id = db.Column(db.Integer, primary_key=True)
    engine = db.Column(db.String(40), nullable=False, index=True)
    formula_code = db.Column(db.String(80), nullable=False, index=True)
    version = db.Column(db.String(40), nullable=False)
    rule_json = db.Column(db.Text, nullable=False)
    source_type = db.Column(db.String(40), nullable=False)
    source_ref = db.Column(db.String(300), nullable=False)
    effective_from = db.Column(db.DateTime)
    effective_to = db.Column(db.DateTime)
    confirmed_by = db.Column(db.Integer, db.ForeignKey('users.id'))
    confirmed_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)


class CalculationRecord(db.Model):
    __tablename__ = 'calculation_record'

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id'), index=True)
    task_id = db.Column(db.Integer, db.ForeignKey('ai_task.id'), index=True)
    step_id = db.Column(db.Integer, db.ForeignKey('ai_task_step.id'))
    engine = db.Column(db.String(40), nullable=False, index=True)
    formula_code = db.Column(db.String(80), nullable=False)
    formula_version_id = db.Column(db.Integer, db.ForeignKey('calc_formula_version.id'))
    input_snapshot = db.Column(db.Text, nullable=False)
    unit_system = db.Column(db.String(40), nullable=False)
    factor_source_version = db.Column(db.String(80))
    raw_result = db.Column(db.Text)
    display_result = db.Column(db.Text)
    status = db.Column(db.String(20), nullable=False, index=True)
    error_code = db.Column(db.String(80))
    error_message = db.Column(db.Text)
    called_by = db.Column(db.String(40), nullable=False)
    caller_ref = db.Column(db.String(100))
    needs_human_confirm = db.Column(db.Boolean, nullable=False, default=False)
    idempotency_key = db.Column(db.String(150), index=True)
    confirmed_by = db.Column(db.Integer, db.ForeignKey('users.id'))
    confirmed_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
