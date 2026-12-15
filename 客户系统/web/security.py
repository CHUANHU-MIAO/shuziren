"""权限与登录安全辅助函数。

权限口径来自 AUTH-001 与 AUDIT-000 附录 E：
- 项目负责人（engineer）之间可以跨项目查看、下载、上传与协助修改；
- 访客只能访问 visitor_projects 授权的项目，且首期禁止上传、删除；
- 删除项目文件仅允许管理员或该项目创建者（项目负责人）。

密码整改口径：
- 仍使用现有 users.last_active_time 作为“尚未完成首次登录激活”的标记，
  不新增数据库列。管理员/项目负责人 last_active_time 为 NULL 时，必须先修改密码；
- 修改密码成功后写入当前时间，后续不再强制。
"""

from web.models import User


def password_change_required(user) -> bool:
    return bool(
        user is not None
        and getattr(user, 'is_authenticated', False)
        and user.role in ('admin', 'engineer')
        and user.last_active_time is None
    )


def can_view_project_files(user, project) -> bool:
    if user is None or not getattr(user, 'is_authenticated', False):
        return False
    if user.role in ('admin', 'engineer'):
        return True
    if user.role == 'visitor':
        return project.visitors.filter(User.id == user.id).count() > 0
    return False


def can_upload_project_files(user, project) -> bool:
    return bool(
        user is not None
        and getattr(user, 'is_authenticated', False)
        and user.role in ('admin', 'engineer')
    )


def can_delete_project_files(user, project) -> bool:
    if user is None or not getattr(user, 'is_authenticated', False):
        return False
    if user.role == 'admin':
        return True
    return user.role == 'engineer' and project.user_id == user.id
