"""阶段 1：AI 任务与工作流运行数据模型。

任务由业务系统控制，Dify 只执行工作流；本模块不写入项目正式业务字段。
新增 AI 表须通过迁移脚本升级，字段以 DATA-001/TASK-001 的基线和阶段 1 实现说明为准。
"""

import datetime

from web.extensions import db


class AiTask(db.Model):
    __tablename__ = 'ai_task'
    __table_args__ = (
        db.UniqueConstraint('project_id', 'idempotency_key', name='uq_ai_task_project_idempotency'),
        db.Index('ix_ai_task_status_next', 'status', 'next_attempt_at'),
    )

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id'), nullable=False, index=True)
    task_type = db.Column(db.String(80), nullable=False)
    task_name = db.Column(db.String(200), nullable=False)
    task_description = db.Column(db.Text)
    status = db.Column(db.String(20), nullable=False, default='待执行', index=True)
    priority = db.Column(db.Integer, nullable=False, default=1)
    initiator_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    assigned_agent = db.Column(db.String(100))
    workflow_code = db.Column(db.String(100))
    workflow_version = db.Column(db.String(50))
    input_summary = db.Column(db.Text)
    input_payload = db.Column(db.Text)
    result_summary = db.Column(db.Text)
    result_payload = db.Column(db.Text)
    error_message = db.Column(db.Text)
    retry_count = db.Column(db.Integer, nullable=False, default=0)
    max_retries = db.Column(db.Integer, nullable=False, default=2)
    next_attempt_at = db.Column(db.DateTime)
    cancel_requested = db.Column(db.Boolean, nullable=False, default=False)
    idempotency_key = db.Column(db.String(150))
    retry_of_task_id = db.Column(db.Integer, db.ForeignKey('ai_task.id'))
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
    started_at = db.Column(db.DateTime)
    completed_at = db.Column(db.DateTime)
    updated_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.datetime.utcnow,
        onupdate=datetime.datetime.utcnow,
    )


class WorkflowRun(db.Model):
    __tablename__ = 'workflow_run'

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey('ai_task.id'), nullable=False, index=True)
    step_id = db.Column(db.Integer, db.ForeignKey('ai_task_step.id'))
    workflow_code = db.Column(db.String(100))
    workflow_version = db.Column(db.String(50))
    external_run_id = db.Column(db.String(200), index=True)
    status = db.Column(db.String(30), nullable=False, default='运行中')
    input_snapshot = db.Column(db.Text)
    output_snapshot = db.Column(db.Text)
    error_message = db.Column(db.Text)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
    started_at = db.Column(db.DateTime)
    completed_at = db.Column(db.DateTime)


class AiTaskStep(db.Model):
    __tablename__ = 'ai_task_step'

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey('ai_task.id'), nullable=False, index=True)
    step_code = db.Column(db.String(80), nullable=False)
    step_name = db.Column(db.String(200))
    step_order = db.Column(db.Integer, nullable=False, default=0)
    status = db.Column(db.String(20), nullable=False, default='待执行')
    input_reference = db.Column(db.Text)
    output_reference = db.Column(db.Text)
    error_message = db.Column(db.Text)
    depends_on_step_id = db.Column(db.Integer, db.ForeignKey('ai_task_step.id'))
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
    started_at = db.Column(db.DateTime)
    completed_at = db.Column(db.DateTime)
    updated_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.datetime.utcnow,
        onupdate=datetime.datetime.utcnow,
    )


class AiTaskFile(db.Model):
    __tablename__ = 'ai_task_file'

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey('ai_task.id'), nullable=False, index=True)
    file_id = db.Column(db.Integer, db.ForeignKey('attachments.id'), nullable=False, index=True)
    file_role = db.Column(db.String(30), nullable=False, default='input')
    access_scope = db.Column(db.String(30), nullable=False, default='read')
    file_version = db.Column(db.String(80))
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)


class AiTaskLog(db.Model):
    __tablename__ = 'ai_task_log'

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey('ai_task.id'), nullable=False, index=True)
    event_type = db.Column(db.String(50), nullable=False)
    message = db.Column(db.Text)
    actor_user_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
