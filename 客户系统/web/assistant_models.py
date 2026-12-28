"""编制助手（N1）：项目级对话、变更集与变更项模型。

边界（见 DEC-001 附录 D / E、需求说明 V1.1）：
- 只新增 4 张表，不改现有业务表结构（对 report / report_section / snapshots 的扩展由迁移
  脚本以“可空列”方式添加，不在本模块定义）；
- 对话按项目保存（一个项目一条会话）；
- AI 的修改先进入变更集（待确认），用户确认后才落成章节新版本；
- 不自动改变正式业务状态、不自动确认项目事实、不直接生成正式成果。
"""

import datetime

from web.extensions import db


CHANGE_SET_KINDS = ('report_generation', 'section_modify')
CHANGE_SET_STATUSES = ('待确认', '已应用', '已放弃', '部分应用', '已过期')
CHANGE_ITEM_STATUSES = ('待确认', '已应用', '已放弃', '已过期')


class AssistantConversation(db.Model):
    __tablename__ = 'assistant_conversation'

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id'), nullable=False,
                           unique=True, index=True)
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow,
                           onupdate=datetime.datetime.utcnow)


class AssistantMessage(db.Model):
    __tablename__ = 'assistant_message'

    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(db.Integer, db.ForeignKey('assistant_conversation.id'),
                                nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id'), nullable=False, index=True)
    role = db.Column(db.String(20), nullable=False)  # user / assistant / system
    content = db.Column(db.Text, nullable=False, default='')
    kind = db.Column(db.String(30), nullable=False, default='text')
    meta_json = db.Column(db.Text)  # JSON: sources / change_set_id / task_id ...
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow, index=True)


class AssistantChangeSet(db.Model):
    __tablename__ = 'assistant_change_set'

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id'), nullable=False, index=True)
    conversation_id = db.Column(db.Integer, db.ForeignKey('assistant_conversation.id'),
                                nullable=True, index=True)
    report_id = db.Column(db.Integer, db.ForeignKey('report.id'), nullable=True, index=True)
    kind = db.Column(db.String(30), nullable=False, default='section_modify')
    status = db.Column(db.String(20), nullable=False, default='待确认', index=True)
    reason = db.Column(db.Text)          # 负责人指令原话 / 来源
    summary = db.Column(db.String(300))  # 可读摘要
    payload_json = db.Column(db.Text)    # 生成计划等附加信息
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow, index=True)
    applied_at = db.Column(db.DateTime)
    applied_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    snapshot_id = db.Column(db.Integer, nullable=True)


class AssistantChangeItem(db.Model):
    __tablename__ = 'assistant_change_item'

    id = db.Column(db.Integer, primary_key=True)
    change_set_id = db.Column(db.Integer, db.ForeignKey('assistant_change_set.id'),
                              nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id'), nullable=False, index=True)
    report_id = db.Column(db.Integer, db.ForeignKey('report.id'), nullable=False, index=True)
    section_id = db.Column(db.Integer, db.ForeignKey('report_section.id'), nullable=False, index=True)
    section_code = db.Column(db.String(40), nullable=False, default='')
    section_title = db.Column(db.String(200), nullable=False, default='')
    base_version_id = db.Column(db.Integer, nullable=True)      # 生成方案时的基准版本
    base_version_number = db.Column(db.Integer, nullable=True)
    new_content = db.Column(db.Text)                             # 拟写入的新正文（生成计划为空）
    new_content_format = db.Column(db.String(20), nullable=False, default='markdown')
    diff_text = db.Column(db.Text)                               # unified diff 纯文本（预览）
    added_lines = db.Column(db.Integer, nullable=False, default=0)
    removed_lines = db.Column(db.Integer, nullable=False, default=0)
    reason = db.Column(db.Text)
    source_kind = db.Column(db.String(30), nullable=False, default='chat')
    status = db.Column(db.String(20), nullable=False, default='待确认', index=True)
    applied_version_id = db.Column(db.Integer, nullable=True)
    applied_at = db.Column(db.DateTime)
    error_message = db.Column(db.String(300))
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
