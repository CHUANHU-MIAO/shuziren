"""阶段 1：AI 任务状态机、数据库队列与 Dify 执行服务。"""

import json
import re
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import func, or_, update
from sqlalchemy.exc import IntegrityError

from web.ai_models import AiTask, AiTaskFile, AiTaskLog, AiTaskStep, WorkflowRun
from web.extensions import db
from web.models import Attachment, Project


TASK_PENDING = '待执行'
TASK_QUEUED = '排队中'
TASK_RUNNING = '执行中'
TASK_WAITING = '等待人工'
TASK_DONE = '已完成'
TASK_FAILED = '失败'
TASK_CANCELED = '已取消'
TERMINAL_STATUSES = {TASK_DONE, TASK_FAILED, TASK_CANCELED}
PRIORITY_LABELS = {0: '低', 1: '普通', 2: '高'}

STEP_PENDING = '待执行'
STEP_QUEUED = '排队中'
STEP_RUNNING = '执行中'
STEP_WAITING = '等待人工'
STEP_DONE = '已完成'
STEP_FAILED = '失败'
STEP_CANCELED = '已取消'
PROJECT_CONTEXT_WORKFLOW_CODES = {
    'wf-01-project-analysis',
    'wf-02-completeness-check',
    'wf-fact-extraction',
    'wf-03-policy-standard-research',
}
# 阶段5/7：报告编制类工作流全码（以 scripts/build_stage5_dify_workflows.py 为准）。
# 这些工作流的 task_id/project_id 必须绑定任务记录，覆盖调用方传入值（防伪造）。
REPORT_WORKFLOW_CODES = {
    'wf-04-project-background',
    'wf-05-construction-conditions',
    'wf-06-market-analysis',
    'wf-07-investment-assist',
    'wf-08-finance-assist',
    'wf-09-energy-assist',
    'wf-11-report-section-drafting',
    'wf-12-report-quality-review',
}
MAX_DIFY_DOCUMENT_CHARS = 60000


def now_utc():
    return datetime.utcnow()


def normalize_priority(value):
    if isinstance(value, int) and not isinstance(value, bool):
        return min(max(value, 0), 2)
    if isinstance(value, str):
        if value in PRIORITY_LABELS.values():
            return {label: level for level, label in PRIORITY_LABELS.items()}[value]
        if value.isdigit():
            return min(max(int(value), 0), 2)
    return 1


def _add_log(task_id, event_type, message='', actor_user_id=None):
    db.session.add(AiTaskLog(
        task_id=task_id,
        event_type=event_type,
        message=message,
        actor_user_id=actor_user_id,
        created_at=now_utc(),
    ))


# C7：AI 任务终态通知（只通知任务发起人；已完成/失败/等待人工；已取消及中间态不通知）
TASK_NOTIFY_LABELS = {
    TASK_DONE: '已完成',
    TASK_FAILED: '失败',
    TASK_WAITING: '等待人工',
}
TASK_NOTIFY_SUMMARY_LIMIT = 200


def _notify_task_terminal(task):
    """任务状态已提交到 已完成/失败/等待人工 后，通知任务发起人（防御性、幂等）。

    - 仅在终态/等待人工转换 commit 之后调用；通知内部 commit；
    - 收件人仅 task.initiator_user_id，且必须是存在的用户；
    - 幂等：同任务同状态若已有任务状态通知（标题前缀唯一标识）则跳过，重复调用不重复发；
    - link_ref 指向现有项目工作台（/project/detail/<pid>）的 AI 任务页签 #tasks（
      workbench.js 已支持该 hash），不使用外部/不可信输入拼链接；
    - 任何异常只记录并回滚通知会话，不影响任务执行/状态机/队列。
    """
    try:
        label = TASK_NOTIFY_LABELS.get(task.status)
        if label is None or not task.initiator_user_id:
            return None
        from web.models import User
        from web.notification_models import Notification, create_notifications_bulk

        initiator = User.query.get(task.initiator_user_id)
        if initiator is None:
            return None
        task_id = task.id
        title_prefix = 'AI 任务%s：#%d ' % (label, task_id)
        existing = Notification.query.filter(
            Notification.user_id == initiator.id,
            Notification.category == '任务状态',
            Notification.title.like(title_prefix + '%'),
        ).first()
        if existing is not None:
            return None
        task_name = (task.task_name or '').strip() or '未命名任务'
        summary = _clean_model_text(task.result_summary or '').strip()
        if len(summary) > TASK_NOTIFY_SUMMARY_LIMIT:
            summary = summary[:TASK_NOTIFY_SUMMARY_LIMIT] + '…'
        error_text = (task.error_message or '').strip()
        if len(error_text) > TASK_NOTIFY_SUMMARY_LIMIT:
            error_text = error_text[:TASK_NOTIFY_SUMMARY_LIMIT] + '…'
        if task.status == TASK_FAILED:
            detail = '错误信息：%s' % (error_text or '未提供错误信息')
        elif task.status == TASK_WAITING:
            detail = '工作流需要人工确认，请到项目工作台任务详情确认继续。'
            if summary:
                detail += '结果摘要：%s' % summary
        else:
            detail = '结果摘要：%s' % (summary or '未提供结果摘要')
        content = '任务 #%d「%s」（类型：%s）状态：%s；%s' % (
            task_id, task_name, task.task_type or 'general', task.status, detail)
        # 内部整数项目 id → 现有项目工作台地址与 AI 任务页签 hash（未使用任何外部输入）
        link_ref = ('/project/detail/%d#tasks' % task.project_id) if task.project_id else None
        return create_notifications_bulk([{
            'user_id': initiator.id,
            'project_id': task.project_id,
            'category': '任务状态',
            'title': title_prefix + task_name,
            'content': content,
            'link_ref': link_ref,
        }])
    except Exception as error:
        db.session.rollback()
        try:
            current_app.logger.warning(
                'AI 任务终态通知写入失败（task_id=%s）：%s',
                getattr(task, 'id', None), type(error).__name__)
        except Exception:
            pass
        return None


def _task_step(task_id):
    return AiTaskStep.query.filter_by(task_id=task_id).order_by(AiTaskStep.step_order.asc()).first()


def _task_steps(task_id):
    return AiTaskStep.query.filter_by(task_id=task_id).order_by(
        AiTaskStep.step_order.asc(), AiTaskStep.id.asc()
    ).all()


def _ready_step(task_id):
    steps = _task_steps(task_id)
    by_id = {step.id: step for step in steps}
    for step in steps:
        if step.status not in (STEP_PENDING, STEP_QUEUED, STEP_WAITING):
            continue
        if step.depends_on_step_id is None:
            return step, steps
        dependency = by_id.get(step.depends_on_step_id)
        if dependency is not None and dependency.status == STEP_DONE:
            return step, steps
    return None, steps


def _to_json(value):
    return json.dumps(value, ensure_ascii=False, default=str)


def _from_json(value, default):
    if not value:
        return default
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _clean_model_text(text):
    if not text:
        return ''
    cleaned = re.sub(r'<think>.*?</think>', '', str(text), flags=re.IGNORECASE | re.DOTALL)
    cleaned = cleaned.replace('<!--dify-deepseek-reasoning-->', '')
    return cleaned.strip()


def _enrich_project_context_inputs(task, inputs):
    """为分析/检索类工作流补充业务系统已解析的项目资料文本。"""
    if task.workflow_code not in PROJECT_CONTEXT_WORKFLOW_CODES:
        return inputs
    enriched = dict(inputs or {})
    project = Project.query.get(task.project_id)
    if project is not None:
        enriched.setdefault('project_name', project.name)
        enriched['project_id'] = task.project_id
    if not enriched.get('document_text'):
        from web.document_models import FileParseTask, ProjectDocumentIndex
        from web.services.document_service import load_parse_result

        indexes = ProjectDocumentIndex.query.filter_by(
            project_id=task.project_id, parse_status='已完成'
        ).order_by(ProjectDocumentIndex.updated_at.desc()).all()
        documents = []
        file_list = []
        for index in indexes:
            parse_task = FileParseTask.query.get(index.parse_task_id)
            parsed = load_parse_result(parse_task) if parse_task is not None else None
            text = (parsed or {}).get('text', '').strip()
            if not text:
                continue
            parsed_metadata = (parsed or {}).get('parsed_metadata') or {}
            chunks = parsed_metadata.get('chunks') or []
            if chunks:
                body = '\n'.join(
                    f'[{chunk.get("location") or "位置待确认"}] {chunk.get("text") or ""}'
                    for chunk in chunks if (chunk.get('text') or '').strip()
                )
                if not body:
                    body = text
            else:
                body = text
            documents.append(f'【文件：{index.file_title or "未命名文件"}】\n{body}')
            file_list.append(index.file_title or '未命名文件')
        if documents:
            combined = '\n\n'.join(documents)
            if len(combined) > MAX_DIFY_DOCUMENT_CHARS:
                combined = combined[:MAX_DIFY_DOCUMENT_CHARS] + '\n\n[资料文本过长已截断]'
            enriched['document_text'] = combined
            enriched.setdefault('file_list', '\n'.join(file_list))
    if task.workflow_code in ('wf-02-completeness-check', 'wf-03-policy-standard-research') and not enriched.get('knowledge_query'):
        if task.workflow_code == 'wf-03-policy-standard-research':
            enriched['knowledge_query'] = '项目所在地固定资产投资项目管理、可行性研究报告编制和评审相关的政策、规划、技术标准及可研编制规范有哪些？'
        else:
            enriched['knowledge_query'] = '2023年版政府投资项目可行性研究报告编写通用大纲的章节目录和主要编制要求'
    return enriched


def _bind_report_task_context(workflow_code, task, inputs):
    """报告类工作流最终输入强制注入 task_id/project_id（以任务记录为准，覆盖伪造值）。"""
    if workflow_code not in REPORT_WORKFLOW_CODES:
        return inputs
    bound = dict(inputs or {})
    bound['task_id'] = task.id
    bound['project_id'] = task.project_id
    return bound


def _import_extracted_facts(task, outputs):
    if task.workflow_code != 'wf-fact-extraction':
        return
    raw_text = outputs.get('summary') or outputs.get('result') or _to_json(outputs)
    try:
        from web.services.project_fact_service import import_candidate_facts

        count = import_candidate_facts(task, raw_text)
        if count:
            _add_log(task.id, 'facts_imported', f'已写入 {count} 条候选项目事实（待确认）')
        else:
            _add_log(task.id, 'facts_imported', '未发现可入库的候选项目事实')
    except Exception as error:
        _add_log(task.id, 'facts_import_failed', f'候选事实入库失败：{error}')


def create_task(
    project_id,
    initiator_user_id,
    task_type,
    task_name,
    *,
    task_description=None,
    priority='普通',
    assigned_agent=None,
    workflow_code=None,
    workflow_version=None,
    input_payload=None,
    input_summary=None,
    max_retries=None,
    idempotency_key=None,
    file_ids=None,
    retry_of_task_id=None,
    steps=None,
):
    project = Project.query.get(project_id)
    if project is None:
        raise ValueError('项目不存在')
    if idempotency_key:
        existing = AiTask.query.filter_by(
            project_id=project_id, idempotency_key=idempotency_key
        ).first()
        if existing is not None:
            return existing

    if input_payload is None:
        input_payload = {}
    if not isinstance(input_payload, dict):
        raise ValueError('input_payload 必须是 JSON 对象')
    payload_text = _to_json(input_payload)
    if input_summary is None:
        input_summary = payload_text[:500]
    if max_retries is None:
        max_retries = int(current_app.config.get('AI_TASK_MAX_RETRIES', 2))
    if steps is None:
        steps = [{'step_code': 'run_workflow', 'step_name': '调用 Dify 工作流'}]
    if not isinstance(steps, list) or not steps:
        raise ValueError('steps 必须是非空列表')
    normalized_steps = []
    codes = {}
    for index, spec in enumerate(steps):
        if not isinstance(spec, dict):
            raise ValueError('每个步骤必须是对象')
        code = str(spec.get('step_code') or '').strip()
        if not code:
            raise ValueError('步骤 step_code 必填')
        if code in codes:
            raise ValueError(f'步骤 step_code 重复：{code}')
        try:
            order = int(spec.get('step_order', index + 1))
        except (TypeError, ValueError) as error:
            raise ValueError('步骤 step_order 必须是整数') from error
        step_input = spec.get('input_payload')
        if step_input is not None and not isinstance(step_input, dict):
            raise ValueError('步骤 input_payload 必须是 JSON 对象')
        dependency = spec.get('depends_on_step_code') or spec.get('depends_on')
        dependency = str(dependency).strip() if dependency else None
        normalized_steps.append({
            'step_code': code,
            'step_name': spec.get('step_name') or code,
            'step_order': order,
            'depends_on_step_code': dependency,
            'input_reference': _to_json(step_input) if step_input is not None else payload_text,
        })
        codes[code] = dependency
    for code, dependency in codes.items():
        if dependency:
            if dependency == code:
                raise ValueError('步骤不能依赖自身')
            if dependency not in codes:
                raise ValueError(f'步骤依赖不存在：{dependency}')
    for code in codes:
        seen = set()
        current = code
        while current in codes and codes[current]:
            if current in seen:
                raise ValueError('步骤依赖存在循环')
            seen.add(current)
            current = codes[current]

    task = AiTask(
        project_id=project_id,
        task_type=(task_type or '').strip() or 'general',
        task_name=(task_name or '').strip() or '未命名 AI 任务',
        task_description=task_description,
        status=TASK_PENDING,
        priority=normalize_priority(priority),
        initiator_user_id=initiator_user_id,
        assigned_agent=assigned_agent,
        workflow_code=workflow_code or current_app.config.get('DIFY_WORKFLOW_CODE') or (task_type or 'general'),
        workflow_version=workflow_version,
        input_summary=input_summary,
        input_payload=payload_text,
        retry_count=0,
        max_retries=max(0, int(max_retries)),
        idempotency_key=idempotency_key,
        retry_of_task_id=retry_of_task_id,
    )
    db.session.add(task)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        if idempotency_key:
            existing = AiTask.query.filter_by(
                project_id=project_id, idempotency_key=idempotency_key
            ).first()
            if existing is not None:
                return existing
        raise

    step_objects = {}
    for spec in normalized_steps:
        step = AiTaskStep(
            task_id=task.id,
            step_code=spec['step_code'],
            step_name=spec['step_name'],
            step_order=spec['step_order'],
            status=STEP_PENDING,
            input_reference=spec['input_reference'],
        )
        db.session.add(step)
        step_objects[spec['step_code']] = step
    db.session.flush()
    for spec in normalized_steps:
        dependency = spec['depends_on_step_code']
        if dependency:
            step_objects[spec['step_code']].depends_on_step_id = step_objects[dependency].id
    if file_ids:
        normalized_ids = list(dict.fromkeys(int(file_id) for file_id in file_ids))
        attachments = Attachment.query.filter(Attachment.id.in_(normalized_ids)).all()
        if len(attachments) != len(normalized_ids):
            raise ValueError('存在不存在的文件 ID')
        if any(attachment.project_id != project_id for attachment in attachments):
            raise ValueError('文件不属于当前项目')
        for attachment in attachments:
            db.session.add(AiTaskFile(
                task_id=task.id,
                file_id=attachment.id,
                file_role='input',
                access_scope='read',
            ))

    _add_log(task.id, 'created', f'创建 AI 任务：{task.task_name}', initiator_user_id)
    db.session.commit()
    return task


def cancel_task(task_id, actor_user_id=None):
    task = AiTask.query.get(task_id)
    if task is None:
        raise ValueError('任务不存在')
    if task.status in TERMINAL_STATUSES:
        raise ValueError('终态任务不能取消')
    now = now_utc()
    if task.status == TASK_RUNNING:
        task.cancel_requested = True
        _add_log(task.id, 'cancel_requested', '请求取消正在执行的任务', actor_user_id)
    else:
        task.status = TASK_CANCELED
        task.completed_at = now
        task.next_attempt_at = None
        for step in _task_steps(task.id):
            if step.status not in (STEP_DONE, STEP_FAILED):
                step.status = STEP_CANCELED
                step.completed_at = now
        _add_log(task.id, 'canceled', '任务已取消', actor_user_id)
    task.updated_at = now
    db.session.commit()
    return task


def resume_task(task_id, actor_user_id=None):
    task = AiTask.query.get(task_id)
    if task is None:
        raise ValueError('任务不存在')
    if task.status != TASK_WAITING:
        raise ValueError('只有等待人工任务可以确认继续')
    now = now_utc()
    task.status = TASK_QUEUED
    task.next_attempt_at = now
    task.updated_at = now
    for step in _task_steps(task.id):
        if step.status == STEP_WAITING:
            step.status = STEP_QUEUED
    _add_log(task.id, 'human_resumed', '人工确认继续执行', actor_user_id)
    db.session.commit()
    return task


def retry_task(task_id, actor_user_id=None):
    original = AiTask.query.get(task_id)
    if original is None:
        raise ValueError('任务不存在')
    if original.status not in (TASK_FAILED, TASK_CANCELED):
        raise ValueError('只有失败或已取消任务可以重新创建')
    original_steps = _task_steps(original.id)
    code_by_id = {step.id: step.step_code for step in original_steps}
    step_defs = []
    for step in original_steps:
        definition = {
            'step_code': step.step_code,
            'step_name': step.step_name,
            'step_order': step.step_order,
        }
        if step.depends_on_step_id and step.depends_on_step_id in code_by_id:
            definition['depends_on_step_code'] = code_by_id[step.depends_on_step_id]
        if step.input_reference:
            definition['input_payload'] = _from_json(step.input_reference, {})
        step_defs.append(definition)
    new_task = create_task(
        project_id=original.project_id,
        initiator_user_id=actor_user_id or original.initiator_user_id,
        task_type=original.task_type,
        task_name=original.task_name,
        task_description=original.task_description,
        priority=original.priority,
        assigned_agent=original.assigned_agent,
        workflow_code=original.workflow_code,
        workflow_version=original.workflow_version,
        input_payload=_from_json(original.input_payload, {}),
        input_summary=original.input_summary,
        max_retries=original.max_retries,
        retry_of_task_id=original.id,
        steps=step_defs or None,
    )
    _add_log(original.id, 'retry_created', f'已创建重试任务 #{new_task.id}', actor_user_id)
    db.session.commit()
    return new_task


def recover_interrupted_tasks():
    """进程重启后恢复遗留的「执行中」任务（阶段 7 中断恢复）。

    首期只启用一个调度实例：调度线程启动时不可能有其他 worker 正在执行，
    因此将所有「执行中」任务及其步骤重置回「排队中」重新调度。
    副作用说明：Dify 工作流可能在中断前已实际运行，恢复会重新执行该步骤；
    恢复事件写入任务日志（interrupted_recovered）以便追溯。
    """
    now = now_utc()
    tasks = AiTask.query.filter(AiTask.status == TASK_RUNNING).all()
    recovered = 0
    for task in tasks:
        task.status = TASK_QUEUED
        task.next_attempt_at = now
        task.updated_at = now
        for step in _task_steps(task.id):
            if step.status == STEP_RUNNING:
                step.status = STEP_QUEUED
                step.updated_at = now
        _add_log(task.id, 'interrupted_recovered', '检测到进程中断遗留的执行中任务，已重置回排队待重新执行')
        recovered += 1
    if recovered:
        db.session.commit()
    return recovered


def claim_next_task():
    now = now_utc()
    for _ in range(5):
        task = (
            AiTask.query
            .filter(
                AiTask.status.in_((TASK_PENDING, TASK_QUEUED)),
                or_(AiTask.next_attempt_at.is_(None), AiTask.next_attempt_at <= now),
            )
            .order_by(AiTask.priority.desc(), AiTask.created_at.asc())
            .first()
        )
        if task is None:
            return None
        result = db.session.execute(
            update(AiTask)
            .where(
                AiTask.id == task.id,
                AiTask.status.in_((TASK_PENDING, TASK_QUEUED)),
                or_(AiTask.next_attempt_at.is_(None), AiTask.next_attempt_at <= now),
            )
            .values(
                status=TASK_RUNNING,
                started_at=func.coalesce(AiTask.started_at, now),
                updated_at=now,
            )
        )
        db.session.commit()
        if result.rowcount != 1:
            continue
        db.session.refresh(task)
        step, steps = _ready_step(task.id)
        if step is None:
            if steps and all(item.status == STEP_DONE for item in steps):
                task.status = TASK_DONE
                task.completed_at = now
                task.updated_at = now
                _add_log(task.id, 'completed', '全部步骤已完成')
                db.session.commit()
                _notify_task_terminal(task)
            else:
                _mark_failure(task, None, '没有可执行的就绪步骤', False)
            continue
        step.status = STEP_RUNNING
        if step.started_at is None:
            step.started_at = now
        step.updated_at = now
        _add_log(task.id, 'started', f'调度器已领取任务（步骤 {step.step_code}）')
        db.session.commit()
        return task
    return None


def _retry_delay(task):
    base = int(current_app.config.get('AI_TASK_RETRY_BACKOFF_SECONDS', 30))
    return base * (2 ** max(0, task.retry_count - 1))


def _mark_failure(task, run, error, retryable, step=None):
    now = now_utc()
    message = str(error)
    task.error_message = message
    task.updated_at = now
    if run is not None:
        run.status = 'failed'
        run.error_message = message
        run.completed_at = now
    if step is None:
        ready, steps = _ready_step(task.id)
        step = ready or next(
            (item for item in steps if item.status not in (STEP_DONE, STEP_FAILED, STEP_CANCELED)),
            None,
        )
    if task.cancel_requested:
        task.status = TASK_CANCELED
        task.completed_at = now
        task.next_attempt_at = None
        for item in _task_steps(task.id):
            if item.status != STEP_DONE:
                item.status = STEP_CANCELED
                item.completed_at = now
                if step is not None and item.id == step.id:
                    item.error_message = message
        _add_log(task.id, 'canceled', '任务取消后执行失败，已取消')
    elif retryable and task.retry_count < task.max_retries:
        task.retry_count += 1
        task.status = TASK_QUEUED
        task.next_attempt_at = now + timedelta(seconds=_retry_delay(task))
        if step is not None:
            step.status = STEP_QUEUED
            step.error_message = message
        _add_log(task.id, 'retry_scheduled', f'第 {task.retry_count} 次重试已排队：{message}')
    else:
        task.status = TASK_FAILED
        task.completed_at = now
        task.next_attempt_at = None
        if step is not None:
            step.status = STEP_FAILED
            step.error_message = message
            step.completed_at = now
        _add_log(task.id, 'failed', f'任务失败：{message}')
    db.session.commit()
    if task.status == TASK_FAILED:
        _notify_task_terminal(task)
    return task


def execute_task(task_id, client=None):
    from web.services.dify_client import DifyClient, DifyError

    task = AiTask.query.get(task_id)
    if task is None or task.status != TASK_RUNNING:
        raise ValueError('任务不存在或未处于执行中')
    now = now_utc()
    all_steps = _task_steps(task.id)
    step = next((item for item in all_steps if item.status == STEP_RUNNING), None)
    if step is None:
        step, all_steps = _ready_step(task.id)
    if step is None:
        return _mark_failure(task, None, '没有可执行的就绪步骤', False)
    step.status = STEP_RUNNING
    if step.started_at is None:
        step.started_at = now
    step.updated_at = now
    inputs = _from_json(step.input_reference, {}) if step.input_reference else _from_json(task.input_payload, {})
    inputs = _enrich_project_context_inputs(task, inputs)
    workflow_code = task.workflow_code or current_app.config.get('DIFY_WORKFLOW_CODE') or task.task_type
    inputs = _bind_report_task_context(workflow_code, task, inputs)

    run = WorkflowRun(
        task_id=task.id,
        step_id=step.id,
        workflow_code=workflow_code,
        workflow_version=task.workflow_version,
        status='运行中',
        input_snapshot=_to_json({
            'inputs': inputs,
            'task_id': task.id,
            'step_id': step.id,
            'step_code': step.step_code,
            'project_id': task.project_id,
            'initiator_user_id': task.initiator_user_id,
            'task_type': task.task_type,
        }),
        started_at=now,
    )
    db.session.add(run)
    db.session.commit()

    try:
        if client is None:
            client = DifyClient.from_config(current_app.config, workflow_code=workflow_code)
        result = client.run_workflow(inputs, f'xmglxtv5:{task.initiator_user_id}')
    except DifyError as error:
        return _mark_failure(task, run, error, error.retryable, step=step)
    except Exception as error:  # 未预期的执行异常不自动重试，避免重复副作用
        return _mark_failure(task, run, f'AI 执行异常: {error}', False, step=step)

    finished = now_utc()
    workflow_status = result.get('status') or 'unknown'
    outputs = result.get('outputs') if isinstance(result.get('outputs'), dict) else {}
    run.external_run_id = result.get('workflow_run_id')
    run.output_snapshot = _to_json(result.get('raw') or result)
    run.completed_at = finished
    if workflow_status not in ('succeeded', 'success') or result.get('error'):
        run.status = 'failed'
        run.error_message = result.get('error') or f'Dify 工作流状态：{workflow_status}'
        return _mark_failure(task, run, run.error_message, True, step=step)

    run.status = 'succeeded'
    task.result_payload = _to_json(outputs)
    task.result_summary = _clean_model_text(
        outputs.get('summary') or outputs.get('result') or _to_json(outputs)
    )[:5000]
    task.error_message = None
    task.updated_at = finished
    task.next_attempt_at = None
    requires_human = any(
        outputs.get(flag) for flag in ('requires_human', 'need_human', 'needs_human', 'requires_manual_review')
    )
    if task.cancel_requested:
        task.status = TASK_CANCELED
        task.completed_at = finished
        for item in _task_steps(task.id):
            if item.status != STEP_DONE:
                item.status = STEP_CANCELED
                item.completed_at = finished
        _add_log(task.id, 'canceled', '任务取消，工作流结果已丢弃为取消状态')
    elif requires_human:
        task.status = TASK_WAITING
        step.status = STEP_WAITING
        step.output_reference = task.result_payload
        _add_log(task.id, 'waiting_human', '工作流需要人工确认')
    else:
        step.status = STEP_DONE
        step.completed_at = finished
        step.output_reference = task.result_payload
        remaining = [
            item for item in _task_steps(task.id)
            if item.status not in (STEP_DONE, STEP_CANCELED)
        ]
        if remaining:
            task.status = TASK_QUEUED
            task.completed_at = None
            task.next_attempt_at = finished
            _add_log(task.id, 'step_completed', f'步骤 {step.step_code} 已完成，后续步骤排队')
        else:
            task.status = TASK_DONE
            task.completed_at = finished
            _add_log(task.id, 'completed', '任务执行完成')
    if task.status not in (TASK_CANCELED, TASK_WAITING):
        _import_extracted_facts(task, outputs)
    db.session.commit()
    if task.status in (TASK_DONE, TASK_WAITING):
        _notify_task_terminal(task)
    return task


def process_next_task(client=None):
    task = claim_next_task()
    if task is None:
        return None
    return execute_task(task.id, client=client)


def task_to_dict(task, include_summary=True):
    """把 AI 任务序列化为字典。

    include_summary 默认为 True，保持原有完整输出（键与顺序不变）；
    仅当显式传入 False 时省略 input_summary/result_summary，且不读取这两个字段，
    供任务列表端点按需投影；任务详情端点始终使用默认完整输出。
    """
    data = {
        'id': task.id,
        'project_id': task.project_id,
        'task_type': task.task_type,
        'task_name': task.task_name,
        'task_description': task.task_description,
        'status': task.status,
        'priority': task.priority,
        'priority_label': PRIORITY_LABELS.get(task.priority, '普通'),
        'initiator_user_id': task.initiator_user_id,
        'assigned_agent': task.assigned_agent,
        'workflow_code': task.workflow_code,
        'workflow_version': task.workflow_version,
    }
    if include_summary:
        data['input_summary'] = task.input_summary
        data['result_summary'] = task.result_summary
    data.update({
        'error_message': task.error_message,
        'retry_count': task.retry_count,
        'max_retries': task.max_retries,
        'retry_of_task_id': task.retry_of_task_id,
        'created_at': task.created_at.isoformat() if task.created_at else None,
        'started_at': task.started_at.isoformat() if task.started_at else None,
        'completed_at': task.completed_at.isoformat() if task.completed_at else None,
        'updated_at': task.updated_at.isoformat() if task.updated_at else None,
    })
    return data


def step_to_dict(step):
    return {
        'id': step.id,
        'task_id': step.task_id,
        'step_code': step.step_code,
        'step_name': step.step_name,
        'step_order': step.step_order,
        'status': step.status,
        'input_reference': step.input_reference,
        'output_reference': step.output_reference,
        'error_message': step.error_message,
        'depends_on_step_id': step.depends_on_step_id,
        'started_at': step.started_at.isoformat() if step.started_at else None,
        'completed_at': step.completed_at.isoformat() if step.completed_at else None,
    }


def run_to_dict(run):
    return {
        'id': run.id,
        'task_id': run.task_id,
        'step_id': run.step_id,
        'workflow_code': run.workflow_code,
        'workflow_version': run.workflow_version,
        'external_run_id': run.external_run_id,
        'status': run.status,
        'error_message': run.error_message,
        'started_at': run.started_at.isoformat() if run.started_at else None,
        'completed_at': run.completed_at.isoformat() if run.completed_at else None,
        'output_snapshot': run.output_snapshot,
    }


def log_to_dict(log):
    return {
        'id': log.id,
        'task_id': log.task_id,
        'event_type': log.event_type,
        'message': log.message,
        'actor_user_id': log.actor_user_id,
        'created_at': log.created_at.isoformat() if log.created_at else None,
    }
