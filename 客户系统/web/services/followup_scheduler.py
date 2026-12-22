"""阶段 6 第二期：报告定时跟进调度线程（DEV-001 阶段6 第9条）。

参照 web/services/ai_task_scheduler.py 的后台线程模式：
默认不自动启动；生产推荐由独立单实例 worker（ai_task_worker.py）显式启动本线程，
避免 gunicorn 多 worker 各自起调度。每 FOLLOWUP_SCHEDULER_INTERVAL_SECONDS
（默认 30 分钟）扫描一次 status=待跟进 且 scheduled_at<=now 的跟进记录并执行 execute_followup。
多进程部署时建议只启用一个调度实例（执行以状态机约束兜底：已跟进/已取消不可再执行）。
"""

import datetime
import threading

FOLLOWUP_SCHEDULER_INTERVAL_SECONDS = 30 * 60  # 每 30 分钟扫描一次


class FollowupScheduler(threading.Thread):
    def __init__(self, app, interval=FOLLOWUP_SCHEDULER_INTERVAL_SECONDS):
        super().__init__(name='followup-scheduler', daemon=True)
        self.app = app
        self.interval = max(1.0, float(interval))
        self.stop_event = threading.Event()

    def run(self):
        with self.app.app_context():
            while not self.stop_event.is_set():
                try:
                    self.run_pending_followups()
                except Exception:
                    self.app.logger.exception('报告跟进调度器执行异常')
                self.stop_event.wait(self.interval)

    def run_pending_followups(self):
        """执行所有已到期且待跟进的记录；单条失败不影响其余记录。"""
        from web.extensions import db
        from web.followup_models import FOLLOWUP_STATUS_PENDING, ReportFollowup
        from web.services.followup_service import execute_followup

        due = ReportFollowup.query.filter(
            ReportFollowup.status == FOLLOWUP_STATUS_PENDING,
            ReportFollowup.scheduled_at <= datetime.datetime.utcnow(),
        ).order_by(ReportFollowup.scheduled_at.asc()).all()
        executed = []
        for followup in due:
            try:
                execute_followup(followup.id)
                executed.append(followup.id)
            except Exception:
                db.session.rollback()
                self.app.logger.exception('跟进记录 %s 执行失败', followup.id)
        return executed

    def stop(self):
        self.stop_event.set()


def start_followup_scheduler(app):
    if not app.config.get('FOLLOWUP_SCHEDULER_ENABLED'):
        return None
    existing = app.extensions.get('followup_scheduler')
    if existing is not None and existing.is_alive():
        return existing
    scheduler = FollowupScheduler(
        app,
        interval=app.config.get('FOLLOWUP_SCHEDULER_INTERVAL_SECONDS',
                                FOLLOWUP_SCHEDULER_INTERVAL_SECONDS),
    )
    app.extensions['followup_scheduler'] = scheduler
    scheduler.start()
    app.logger.info('报告跟进调度器已启动')
    return scheduler
