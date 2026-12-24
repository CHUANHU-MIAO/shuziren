"""C13 Phase 1：正式成果知识库同步调度线程（独立 worker 专用）。

参照 ``followup_scheduler.py`` / ``ai_task_scheduler.py`` 的后台线程模式：
- 默认不启动；只有 ``DIFY_DELIVERABLE_SYNC_ENABLED=1`` 时，由独立单实例 worker
  （``ai_task_worker.py`` 的 ``start_worker_schedulers``）显式启动；
- web 进程（gunicorn）的 ``create_app`` 不启动本调度，不新增 web 自动线程；
- 线程启动后先执行一次 ``recover_stale_syncs``（把遗留“同步中”恢复为“待同步”），
  随后每隔 ``DIFY_DELIVERABLE_SYNC_POLL_INTERVAL_SECONDS``（默认 5 秒）串行处理
  待同步/索引中的成果；单条失败/异常不影响线程与其它调度器；
- 调度器本身不发起任何 HTTP，全部通过 ``deliverable_knowledge_service`` 完成，
  便于测试直接调用 ``run_once()`` / 注入假客户端。
"""

import threading

from web.services import deliverable_knowledge_service as knowledge_service


class DeliverableKnowledgeScheduler(threading.Thread):
    def __init__(self, app, interval=None):
        super().__init__(name='deliverable-knowledge-scheduler', daemon=True)
        self.app = app
        if interval is None:
            interval = knowledge_service.poll_interval_seconds()
        # 默认 5 秒；允许较小值便于测试，生产由环境变量控制。
        self.interval = max(0.05, float(interval))
        self.stop_event = threading.Event()

    def run(self):
        with self.app.app_context():
            try:
                recovered = knowledge_service.recover_stale_syncs()
                if recovered:
                    self.app.logger.info(
                        '知识库同步：已恢复 %s 个中断遗留的“同步中”成果为“待同步”', recovered)
            except Exception:
                self.app.logger.exception('知识库同步调度器启动恢复异常')
            while not self.stop_event.is_set():
                try:
                    self.run_once()
                except Exception:
                    self.app.logger.exception('知识库同步调度器执行异常')
                self.stop_event.wait(self.interval)

    def run_once(self):
        """处理一轮待同步/索引中记录；返回本轮处理过的成果 id 列表。"""
        return knowledge_service.process_pending_syncs()

    def stop(self):
        self.stop_event.set()


def start_deliverable_knowledge_scheduler(app):
    """仅当 DIFY_DELIVERABLE_SYNC_ENABLED=1 时启动；同进程重复调用复用存活实例。"""
    if not knowledge_service.is_sync_enabled():
        return None
    existing = app.extensions.get('deliverable_knowledge_scheduler')
    if existing is not None and existing.is_alive():
        return existing
    scheduler = DeliverableKnowledgeScheduler(app)
    app.extensions['deliverable_knowledge_scheduler'] = scheduler
    try:
        scheduler.start()
    except Exception:
        if app.extensions.get('deliverable_knowledge_scheduler') is scheduler:
            app.extensions.pop('deliverable_knowledge_scheduler', None)
        raise
    app.logger.info('正式成果知识库同步调度器已启动（独立 worker，interval=%s 秒）',
                    scheduler.interval)
    return scheduler
