"""阶段 2：项目事实记录与人工确认基础。"""

import json
import re
from datetime import datetime

from flask import current_app

from web.ai_models import AiTask
from web.document_models import FileParseTask, ProjectDocumentIndex, ProjectFact
from web.extensions import db
from web.models import Attachment, Project


FACT_PENDING = '待确认'
FACT_CONFIRMED = '已确认'


def now_utc():
    return datetime.utcnow()


def _validate_references(project_id, source_file_id=None, parse_task_id=None, extraction_task_id=None):
    if source_file_id is not None:
        attachment = Attachment.query.get(source_file_id)
        if attachment is None or attachment.project_id != project_id:
            raise ValueError('来源文件不存在或不属于当前项目')
    if parse_task_id is not None:
        task = FileParseTask.query.get(parse_task_id)
        if task is None or task.project_id != project_id:
            raise ValueError('解析任务不存在或不属于当前项目')
    if extraction_task_id is not None:
        task = AiTask.query.get(extraction_task_id)
        if task is None or task.project_id != project_id:
            raise ValueError('AI 提取任务不存在或不属于当前项目')


def fact_to_dict(fact):
    return {
        'id': fact.id,
        'project_id': fact.project_id,
        'fact_type': fact.fact_type,
        'fact_name': fact.fact_name,
        'fact_value': fact.fact_value,
        'unit': fact.unit,
        'source_file_id': fact.source_file_id,
        'source_location': fact.source_location,
        'source_excerpt': fact.source_excerpt,
        'extraction_task_id': fact.extraction_task_id,
        'parse_task_id': fact.parse_task_id,
        'verification_status': fact.verification_status,
        'verified_by': fact.verified_by,
        'verified_at': fact.verified_at.isoformat() if fact.verified_at else None,
        'version': fact.version,
        'created_at': fact.created_at.isoformat() if fact.created_at else None,
        'updated_at': fact.updated_at.isoformat() if fact.updated_at else None,
    }


def create_fact(project_id, data):
    if Project.query.get(project_id) is None:
        raise ValueError('项目不存在')
    fact_name = (data.get('fact_name') or '').strip()
    if not fact_name:
        raise ValueError('fact_name 必填')
    source_file_id = data.get('source_file_id')
    parse_task_id = data.get('parse_task_id')
    extraction_task_id = data.get('extraction_task_id')
    _validate_references(project_id, source_file_id, parse_task_id, extraction_task_id)
    fact = ProjectFact(
        project_id=project_id,
        fact_type=data.get('fact_type'),
        fact_name=fact_name,
        fact_value=data.get('fact_value'),
        unit=data.get('unit'),
        source_file_id=source_file_id,
        source_location=data.get('source_location'),
        source_excerpt=data.get('source_excerpt'),
        parse_task_id=parse_task_id,
        extraction_task_id=extraction_task_id,
        verification_status=FACT_PENDING,
        version=1,
    )
    db.session.add(fact)
    db.session.commit()
    return fact


def extract_candidate_facts(raw_text):
    """从 Dify 工作流输出中解析事实 JSON；解析失败时返回空列表。"""
    text = str(raw_text or '')
    text = re.sub(r'<think>.*?</think>', '', text, flags=re.IGNORECASE | re.DOTALL)
    text = text.replace('<!--dify-deepseek-reasoning-->', '')
    start = text.find('{')
    end = text.rfind('}')
    if start < 0 or end <= start:
        return []
    try:
        payload = json.loads(text[start:end + 1])
    except (TypeError, ValueError):
        return []
    facts = payload.get('facts') if isinstance(payload, dict) else None
    return facts if isinstance(facts, list) else []


def import_candidate_facts(task, raw_text):
    """把工作流提取的候选事实写入项目事实表；仅待确认、带来源、幂等。"""
    if task is None or ProjectFact.query.filter_by(extraction_task_id=task.id).first():
        return 0
    indexes = ProjectDocumentIndex.query.filter_by(
        project_id=task.project_id, parse_status='已完成'
    ).order_by(ProjectDocumentIndex.id.desc()).all()
    index_by_name = {}
    for index in indexes:
        name = (index.file_title or '').strip()
        if name:
            index_by_name.setdefault(name, index)
    known = set()
    created = 0
    for item in extract_candidate_facts(raw_text)[:30]:
        if not isinstance(item, dict):
            continue
        fact_name = str(item.get('fact_name') or '').strip()[:200]
        if not fact_name:
            continue
        source_file = str(item.get('source_file') or '').strip()
        index = index_by_name.get(source_file)
        if index is None:
            for name, candidate in index_by_name.items():
                if name and (name in source_file or source_file in name):
                    index = candidate
                    break
        if index is None:
            continue
        fact_value = item.get('fact_value')
        fact_value = None if fact_value is None else str(fact_value)
        key = (fact_name, fact_value, index.file_id)
        if key in known:
            continue
        if ProjectFact.query.filter_by(
            project_id=task.project_id,
            extraction_task_id=task.id,
            fact_name=fact_name,
            fact_value=fact_value,
            source_file_id=index.file_id,
        ).first():
            continue
        known.add(key)
        location = str(item.get('source_location') or '').strip()[:300] or '位置待确认'
        db.session.add(ProjectFact(
            project_id=task.project_id,
            fact_type=str(item.get('fact_type') or '').strip()[:80] or None,
            fact_name=fact_name,
            fact_value=fact_value,
            unit=str(item.get('unit') or '').strip()[:50] or None,
            source_file_id=index.file_id,
            source_location=location,
            parse_task_id=index.parse_task_id,
            extraction_task_id=task.id,
            verification_status=FACT_PENDING,
            version=1,
        ))
        created += 1
    if created:
        db.session.flush()
    return created


def update_fact(fact, data):
    changed = False
    for field in ('fact_type', 'fact_name', 'fact_value', 'unit', 'source_location', 'source_excerpt'):
        if field not in data:
            continue
        value = data.get(field)
        if field == 'fact_name':
            value = (value or '').strip()
            if not value:
                raise ValueError('fact_name 不能为空')
        if getattr(fact, field) != value:
            setattr(fact, field, value)
            changed = True
    for field in ('source_file_id', 'parse_task_id', 'extraction_task_id'):
        if field not in data:
            continue
        value = data.get(field)
        if getattr(fact, field) != value:
            setattr(fact, field, value)
            changed = True
    _validate_references(fact.project_id, fact.source_file_id, fact.parse_task_id, fact.extraction_task_id)
    if changed:
        fact.version = (fact.version or 1) + 1
        fact.verification_status = FACT_PENDING
        fact.verified_by = None
        fact.verified_at = None
        fact.updated_at = now_utc()
        db.session.commit()
        _mark_report_sections_impacted(fact)
    return fact


def _mark_report_sections_impacted(fact):
    """阶段5挂钩：事实内容更新时，标记引用该事实的报告章节依赖为可能受影响。

    防御性调用：报告模块异常不影响既有事实更新流程（REPORT-001 §6.3、DEC-001 附录C）。
    """
    try:
        from web.services.report_review_service import mark_impacted
        mark_impacted('fact', [fact.id], note='项目事实内容更新（%s）' % (fact.fact_name or fact.id))
    except Exception:
        current_app.logger.exception('标记报告章节依赖受影响失败：fact #%s', fact.id)


def verify_fact(fact, verifier_user_id):
    fact.verification_status = FACT_CONFIRMED
    fact.verified_by = verifier_user_id
    fact.verified_at = now_utc()
    fact.version = (fact.version or 1) + 1
    fact.updated_at = now_utc()
    db.session.commit()
    return fact


def revert_fact(fact):
    """把已确认事实退回待确认；清空确认人并递增版本，保留来源。"""
    fact.verification_status = FACT_PENDING
    fact.verified_by = None
    fact.verified_at = None
    fact.version = (fact.version or 1) + 1
    fact.updated_at = now_utc()
    db.session.commit()
    return fact
