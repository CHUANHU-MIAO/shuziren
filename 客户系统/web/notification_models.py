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
