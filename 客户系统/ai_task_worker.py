"""独立单实例 AI 任务 worker（阶段 7 生产调度接线）。

用法（在 客户系统/ 目录下执行）：
    python ai_task_worker.py

职责：
- 先执行本机授权校验，失败直接退出；
- 在导入 web 配置前强制 AI_TASK_SCHEDULER_ENABLED='0'，避免 create_app
  在进程内自动启动 AI 调度线程（即使 .env 误设为 1）；
- 创建 Flask app 后，显式启动 AiTaskScheduler 与 FollowupScheduler 各一个实例，
  复用原有状态机与调度类；
- 主线程等待退出信号，收到 SIGINT/SIGTERM 后置停止事件并等待线程收尾。

部署约定：gunicorn web 服务保持调度关闭，由本进程独占两个调度线程。
"""

import os
import signal
import threading


def _followup_interval(app):
    """跟进调度间隔：app.config → 环境变量 → 调度类默认值。

    web/config.py 目前未显式声明 FOLLOWUP_SCHEDULER_INTERVAL_SECONDS，
    但 .env 会在导入 Config 时加载进进程环境变量，因此这里补一次环境变量读取。
    """
    configured = app.config.get('FOLLOWUP_SCHEDULER_INTERVAL_SECONDS')
    if configured is None:
        configured = os.environ.get('FOLLOWUP_SCHEDULER_INTERVAL_SECONDS')
    if configured in (None, ''):
        from web.services.followup_scheduler import FOLLOWUP_SCHEDULER_INTERVAL_SECONDS
        configured = FOLLOWUP_SCHEDULER_INTERVAL_SECONDS
    return configured


def start_worker_schedulers(app):
    """显式启动 AI 任务与报告跟进两个调度线程，返回 (ai_scheduler, followup_scheduler)。

    不受 AI_TASK_SCHEDULER_ENABLED / FOLLOWUP_SCHEDULER_ENABLED 开关限制，
    专供独立 worker 使用；同进程重复调用时复用仍在运行的线程。
    任一调度器启动失败时，回滚本次已启动的线程后再抛出异常。
    """
    from web.services.ai_task_scheduler import AiTaskScheduler
    from web.services.followup_scheduler import FollowupScheduler

    ai_scheduler = app.extensions.get('ai_task_scheduler')
    ai_created = False
    if ai_scheduler is None or not ai_scheduler.is_alive():
        ai_scheduler = AiTaskScheduler(
            app,
            interval=app.config.get('AI_TASK_POLL_INTERVAL_SECONDS', 2.0),
        )
        ai_created = True

    followup_scheduler = app.extensions.get('followup_scheduler')
    followup_created = False
    if followup_scheduler is None or not followup_scheduler.is_alive():
        followup_scheduler = FollowupScheduler(
            app,
            interval=_followup_interval(app),
        )
        followup_created = True

    started = []
    try:
        if ai_created:
            ai_scheduler.start()
            app.extensions['ai_task_scheduler'] = ai_scheduler
            started.append((ai_scheduler, 'ai_task_scheduler'))
        if followup_created:
            followup_scheduler.start()
            app.extensions['followup_scheduler'] = followup_scheduler
            started.append((followup_scheduler, 'followup_scheduler'))
    except BaseException:
        for scheduler, extension_key in reversed(started):
            scheduler.stop()
            if scheduler.is_alive():
                scheduler.join(timeout=5)
            if app.extensions.get(extension_key) is scheduler:
                app.extensions.pop(extension_key, None)
        raise

    if ai_created:
        app.logger.info(
            'AI 任务调度器已启动（独立 worker，interval=%s 秒）', ai_scheduler.interval
        )
    if followup_created:
        app.logger.info(
            '报告跟进调度器已启动（独立 worker，interval=%s 秒）',
            followup_scheduler.interval,
        )
    return ai_scheduler, followup_scheduler


def stop_worker_schedulers(schedulers, timeout=None):
    """置停止事件并等待调度线程退出；先全部置位，避免串行等待。"""
    active = [scheduler for scheduler in (schedulers or ()) if scheduler is not None]
    for scheduler in active:
        scheduler.stop()
    for scheduler in active:
        if scheduler.is_alive():
            scheduler.join(timeout=timeout)


def _prepare_worker():
    """按顺序完成授权校验、强制关闭进程内自动调度，再创建 Flask app。"""
    from license_manager import check_license_or_exit

    check_license_or_exit()
    # 必须在导入 web.config / create_app 之前设置：env_loader 不覆盖已有环境变量，
    # 因此即使 .env 误设 AI_TASK_SCHEDULER_ENABLED=1，create_app 也不会另起线程。
    os.environ['AI_TASK_SCHEDULER_ENABLED'] = '0'
    from web.app import create_app

    return create_app()


def _install_stop_handlers(stop_event):
    previous = {}

    def _request_stop(signum, frame):
        stop_event.set()

    for signal_name in ('SIGINT', 'SIGTERM'):
        signum = getattr(signal, signal_name, None)
        if signum is None:
            continue
        try:
            previous[signum] = signal.getsignal(signum)
            signal.signal(signum, _request_stop)
        except (ValueError, OSError):
            continue
    return previous


def _restore_signal_handlers(previous):
    for signum, handler in previous.items():
        try:
            signal.signal(signum, handler)
        except (ValueError, OSError):
            pass


def main():
    app = _prepare_worker()
    stop_event = threading.Event()
    previous_handlers = _install_stop_handlers(stop_event)
    schedulers = None
    try:
        schedulers = start_worker_schedulers(app)
        app.logger.info(
            'AI 任务 worker 已启动（pid=%s），按 Ctrl+C 或发送 SIGTERM 停止', os.getpid()
        )
        while not stop_event.is_set():
            stop_event.wait(1.0)
    except KeyboardInterrupt:
        app.logger.info('收到键盘中断，AI 任务 worker 正在停止')
    finally:
        try:
            if schedulers is not None:
                stop_worker_schedulers(schedulers)
        finally:
            _restore_signal_handlers(previous_handlers)
        app.logger.info('AI 任务 worker 已停止')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
