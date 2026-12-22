"""阶段 1：AI 任务轮询调度线程。

默认不自动启动；单进程/开发部署设置 AI_TASK_SCHEDULER_ENABLED=1 后，
create_app 会启动一个后台轮询线程。生产 gunicorn 多 worker 应保持该开关关闭，
由独立单实例 worker（ai_task_worker.py）显式启动调度线程。
多进程部署时数据库原子领取用于避免重复执行，仍建议首期只启用一个调度实例。
"""

import threading

from web.services.ai_task_service import process_next_task, recover_interrupted_tasks


class AiTaskScheduler(threading.Thread):
    def __init__(self, app, interval=2.0):
        super().__init__(name='ai-task-scheduler', daemon=True)
        self.app = app
        self.interval = max(0.2, float(interval))
        self.stop_event = threading.Event()

    def run(self):
        with self.app.app_context():
            try:
                recovered = recover_interrupted_tasks()
                if recovered:
                    self.app.logger.info('AI 任务中断恢复：%s 个执行中任务已重置回队列', recovered)
            except Exception:
                self.app.logger.exception('AI 任务中断恢复检查失败')
            while not self.stop_event.is_set():
                try:
                    processed = process_next_task()
                except Exception:
                    self.app.logger.exception('AI 任务调度器执行异常')
                    processed = None
                if processed is None:
                    self.stop_event.wait(self.interval)
                else:
                    self.stop_event.wait(0.05)

    def stop(self):
        self.stop_event.set()


def start_ai_task_scheduler(app):
    if not app.config.get('AI_TASK_SCHEDULER_ENABLED'):
        return None
    existing = app.extensions.get('ai_task_scheduler')
    if existing is not None and existing.is_alive():
        return existing
    scheduler = AiTaskScheduler(
        app,
        interval=app.config.get('AI_TASK_POLL_INTERVAL_SECONDS', 2.0),
    )
    app.extensions['ai_task_scheduler'] = scheduler
    scheduler.start()
    app.logger.info('AI 任务调度器已启动')
    return scheduler
