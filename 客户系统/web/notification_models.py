"""阶段 5 第三期：站内通知模型（REPORT-001 §6.3 第6步"通知项目负责人"）。

边界：
- 只新增 1 张表（notification），不修改任何现有业务表；建表须通过迁移脚本
  scripts/20261216_stage5_report_tables.py 执行；
- 通知是提示性记录，不承载任何业务状态；已读/未读只是用户视角标记；
- 数据变更影响通知在 mark_impacted 内生成（防御性，不影响主流程）。
"""

import datetime

from web.extensions import db

NOTIFICATION_CATEGORIES = ('依赖影响', '审核退回', '任务状态')


class Notification(db.Model):
    __tablename__ = 'notification'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id'), index=True)
    category = db.Column(db.String(20), nullable=False, default='依赖影响')
    title = db.Column(db.String(200), nullable=False)
    content = db.Column(db.Text)
    link_ref = db.Column(db.String(200))   # 前端跳转锚点，如 /projects/3#report
    is_read = db.Column(db.Boolean, nullable=False, default=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)


def create_notification(user_id, title, project_id=None, category='依赖影响',
                        content=None, link_ref=None):
    """写入一条通知；防御性——任何异常只记录不抛出，不影响调用方主流程。"""
    try:
        row = Notification(
            user_id=int(user_id),
            project_id=int(project_id) if project_id else None,
            category=category if category in NOTIFICATION_CATEGORIES else '依赖影响',
            title=(title or '')[:200],
            content=content,
            link_ref=link_ref,
        )
        db.session.add(row)
        db.session.commit()
        return row
    except Exception:
        db.session.rollback()
        return None


def _clean_notification_item(item):
    """按 create_notification 同口径清洗一条批量通知；无效项返回 None（跳过）。"""
    if not isinstance(item, dict):
        return None
    raw_user_id = item.get('user_id')
    if raw_user_id is None or isinstance(raw_user_id, bool):
        return None
    try:
        user_id = int(raw_user_id)
    except (TypeError, ValueError):
        return None
    if user_id <= 0:
        return None
    raw_project_id = item.get('project_id')
    try:
        project_id = int(raw_project_id) if raw_project_id else None
    except (TypeError, ValueError):
        return None
    category = item.get('category')
    if category not in NOTIFICATION_CATEGORIES:
        category = '依赖影响'
    title = item.get('title')
    if not isinstance(title, str):
        title = '' if title is None else str(title)
    return Notification(
        user_id=user_id,
        project_id=project_id,
        category=category,
        title=title[:200],
        content=item.get('content'),
        link_ref=item.get('link_ref'),
        is_read=False,
    )


def create_notifications_bulk(items):
    """批量写入通知（C8）：逐项清洗后一次 add_all + 单次 commit。

    - 逐项规则与 create_notification 一致：user_id 必填且为有效正整数；
      project_id 可为空；category 不在白名单回退"依赖影响"；title 截断 200；
      content/link_ref 原样保留；is_read 默认 False；
    - 无效项跳过，不影响同批有效项；
    - 空批次不写库、不提交，返回 []；
    - 任意异常仅 rollback，返回 None，不向调用方抛出（通知失败隔离）。
    """
    try:
        rows = []
        for item in items or []:
            row = _clean_notification_item(item)
            if row is not None:
                rows.append(row)
        if not rows:
            return []
        db.session.add_all(rows)
        db.session.commit()
        return rows
    except Exception:
        db.session.rollback()
        return None


def notification_to_dict(row):
    return {
        'id': row.id,
        'user_id': row.user_id,
        'project_id': row.project_id,
        'category': row.category,
        'title': row.title,
        'content': row.content,
        'link_ref': row.link_ref,
        'is_read': row.is_read,
        'created_at': row.created_at.isoformat() + 'Z' if row.created_at else None,
    }
