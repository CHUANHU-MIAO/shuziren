"""阶段 2：将现有 Attachment 原文件解析为独立结果、资料索引与项目事实基础。"""

import hashlib
import json
import os
from datetime import datetime

from flask import current_app

from web.document_models import FileParseTask, ProjectDocumentIndex
from web.extensions import db
from web.models import Attachment, Log, Project
from web.services.document_parser import DocumentParseError, parse_file


PARSE_PENDING = '待解析'
PARSE_RUNNING = '解析中'
PARSE_DONE = '已完成'
PARSE_NEEDS_OCR = '需OCR'
PARSE_FAILED = '失败'

INDEX_DONE = '已完成'
INDEX_NEEDS_OCR = '需OCR'
INDEX_FAILED = '失败'


def now_utc():
    return datetime.utcnow()


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def attachment_path(attachment):
    upload_folder = os.path.abspath(current_app.config['UPLOAD_FOLDER'])
    project_folder = os.path.abspath(os.path.join(upload_folder, str(attachment.project_id)))
    file_path = os.path.abspath(os.path.join(project_folder, attachment.save_name))
    if os.path.commonpath([project_folder, file_path]) != project_folder:
        raise ValueError('文件路径超出项目文件目录')
    return file_path


def get_latest_parse_task(file_id):
    return FileParseTask.query.filter_by(file_id=file_id).order_by(FileParseTask.id.desc()).first()


def get_latest_document_index(file_id):
    return ProjectDocumentIndex.query.filter_by(file_id=file_id).order_by(ProjectDocumentIndex.id.desc()).first()


def _summary(result, limit=500):
    if result is None:
        return ''
    text = (result.get('text') or '').strip()
    if text:
        return text[:limit]
    if result.get('needs_ocr'):
        return '未提取到可用文本，进入 OCR 待处理。'
    return '文件未包含可提取的文本内容。'


def _upsert_index(attachment, task, result, status, error_message=None):
    index = ProjectDocumentIndex.query.filter_by(
        project_id=attachment.project_id,
        file_id=attachment.id,
        file_version=task.file_version,
    ).order_by(ProjectDocumentIndex.id.desc()).first()
    if index is None:
        index = ProjectDocumentIndex(
            project_id=attachment.project_id,
            file_id=attachment.id,
            file_version=task.file_version,
            index_version=1,
        )
        db.session.add(index)
    else:
        index.index_version = (index.index_version or 1) + 1
    index.parse_task_id = task.id
    index.file_category = attachment.file_type or os.path.splitext(attachment.filename)[1].lstrip('.').lower()
    index.file_title = attachment.filename
    index.parse_status = status
    index.updated_at = now_utc()
    if result is not None:
        index.summary = _summary(result)
        index.keywords = json.dumps(sorted({
            result.get('parser_type') or '',
            os.path.splitext(attachment.filename)[1].lstrip('.').lower(),
        } - {''}), ensure_ascii=False)
        locations = [chunk.get('location') for chunk in (result.get('chunks') or []) if chunk.get('location')]
        index.source_location = json.dumps(locations[:500], ensure_ascii=False)
    else:
        index.summary = (error_message or '解析失败')[:500]
        index.keywords = None
        index.source_location = None
    return index


def parse_attachment(attachment_id, actor_username=None):
    """同步执行一次文件解析并落库；原文件只读，解析结果保存到独立目录。"""
    attachment = Attachment.query.get(attachment_id)
    if attachment is None:
        raise ValueError('文件不存在')
    project = Project.query.get(attachment.project_id)
    if project is None:
        raise ValueError('文件所属项目不存在')
    now = now_utc()
    try:
        path = attachment_path(attachment)
    except ValueError:
        path = None
    file_version = None
    if path and os.path.isfile(path):
        file_version = _sha256(path)
    task = FileParseTask(
        project_id=attachment.project_id,
        file_id=attachment.id,
        file_version=file_version,
        status=PARSE_RUNNING,
        created_at=now,
        started_at=now,
    )
    db.session.add(task)
    db.session.commit()

    if actor_username:
        db.session.add(Log(
            project_id=attachment.project_id,
            user=actor_username,
            content=f'发起文件解析: {attachment.filename}',
            time=now,
        ))
        db.session.commit()

    try:
        if path is None:
            raise DocumentParseError('文件路径超出项目文件目录')
        if not os.path.isfile(path):
            raise DocumentParseError('原文件不存在')
        result = parse_file(path, attachment.filename)
        task.parser_type = result['parser_type']
        task.parser_version = result['parser_version']
        task.page_count = result.get('page_count')
        task.status = PARSE_NEEDS_OCR if result.get('needs_ocr') else PARSE_DONE
        task.error_message = None
        task.completed_at = now_utc()

        parsed_dir = os.path.join(
            current_app.config['UPLOAD_FOLDER'], '_parsed', str(attachment.project_id), str(attachment.id)
        )
        os.makedirs(parsed_dir, exist_ok=True)
        stem = file_version or f'no-version-{task.id}'
        text_path = os.path.join(parsed_dir, stem + '.txt')
        json_path = os.path.join(parsed_dir, stem + '.json')
        with open(text_path, 'w', encoding='utf-8') as handle:
            handle.write(result.get('text') or '')
        with open(json_path, 'w', encoding='utf-8') as handle:
            structured = result.get('structured') or {}
            json.dump({
                'parser_type': result.get('parser_type'),
                'parser_version': result.get('parser_version'),
                'page_count': result.get('page_count'),
                'needs_ocr': result.get('needs_ocr'),
                'ocr_confidence_avg': structured.get('ocr_confidence_avg'),
                'ocr_confidence_min': structured.get('ocr_confidence_min'),
                'error_message': result.get('error_message'),
                'chunks': result.get('chunks') or [],
                'structured': structured,
            }, handle, ensure_ascii=False, default=str)
        upload_folder = os.path.abspath(current_app.config['UPLOAD_FOLDER'])
        task.extracted_content_reference = os.path.relpath(text_path, upload_folder).replace('\\', '/')
        task.structured_result_reference = os.path.relpath(json_path, upload_folder).replace('\\', '/')
        index_status = INDEX_NEEDS_OCR if result.get('needs_ocr') else INDEX_DONE
        _upsert_index(attachment, task, result, index_status)
    except Exception as error:  # 记录失败并保留原文件
        task.status = PARSE_FAILED
        task.error_message = str(error)[:2000]
        task.completed_at = now_utc()
        db.session.rollback()
        # 重新读取任务并写入失败状态；rollback 后原任务对象仍按主键处理
        task = FileParseTask.query.get(task.id)
        if task is not None:
            task.status = PARSE_FAILED
            task.error_message = str(error)[:2000]
            task.completed_at = now_utc()
            _upsert_index(attachment, task, None, INDEX_FAILED, error_message=str(error))
    db.session.commit()
    return task


def load_parse_result(task):
    """返回解析结果文本与结构化快照；用于详情/后续上下文引用，不返回原文件。"""
    if task is None:
        return None
    upload_folder = os.path.abspath(current_app.config['UPLOAD_FOLDER'])
    result = {
        'text': '',
        'structured': None,
        'parsed_metadata': None,
        'ocr_confidence_avg': None,
        'ocr_confidence_min': None,
        'error_message': None,
        'extracted_content_reference': task.extracted_content_reference,
        'structured_result_reference': task.structured_result_reference,
    }
    for key, ref_key, target in (
        ('text', 'extracted_content_reference', 'text'),
        ('structured', 'structured_result_reference', 'structured'),
    ):
        reference = getattr(task, ref_key)
        if not reference:
            continue
        path = os.path.abspath(os.path.join(upload_folder, reference))
        if os.path.commonpath([upload_folder, path]) != upload_folder or not os.path.isfile(path):
            continue
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                content = handle.read()
        except OSError:
            continue
        if target == 'structured':
            try:
                parsed = json.loads(content)
                result['parsed_metadata'] = parsed
                result['structured'] = parsed.get('structured') if isinstance(parsed, dict) else None
                if isinstance(parsed, dict):
                    result['ocr_confidence_avg'] = parsed.get('ocr_confidence_avg')
                    result['ocr_confidence_min'] = parsed.get('ocr_confidence_min')
                    result['error_message'] = parsed.get('error_message')
            except ValueError:
                result['structured'] = None
        else:
            result['text'] = content
    return result
