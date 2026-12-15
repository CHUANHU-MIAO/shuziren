"""阶段 2：项目事实记录与人工确认基础。"""

from datetime import datetime

from web.ai_models import AiTask
from web.document_models import FileParseTask, ProjectFact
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
    return fact


def verify_fact(fact, verifier_user_id):
    fact.verification_status = FACT_CONFIRMED
    fact.verified_by = verifier_user_id
    fact.verified_at = now_utc()
    fact.version = (fact.version or 1) + 1
    fact.updated_at = now_utc()
    db.session.commit()
    return fact
