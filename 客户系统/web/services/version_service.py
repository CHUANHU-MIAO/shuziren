"""编制助手 N1：报告版本（类 Git 快照链）、回滚、历史下载与 304 结构校验。

设计（见 docs/03-技术方案/20261228-编制助手时间线与类Git版本管理技术调研.md）：
- 章节版本（ReportSectionVersion）只增不改；内容层不可变。
- 报告版本 = 现有 ReportSnapshot 的扩展（父版本 / 来源 / 变更摘要），复用表不改语义。
- 回滚 = 以历史版本内容生成新的章节版本 + 新的快照；不删历史、不回写旧版本。
- 不引入 Git 依赖、不向用户暴露 git 命令。
"""

import datetime
import difflib
import json
import re

from web.extensions import db
from web.models import User
from web.report_models import (
    OUTLINE_SEEDS,
    AiReviewRecord,
    Report,
    ReportDeliverable,
    ReportSection,
    ReportSectionVersion,
    ReportSnapshot,
)
from web.services import report_service
from web.services.report_service import ReportError


def _iso(dt):
    return dt.isoformat() + 'Z' if dt else None


def _safe_filename(value):
    return re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]+', '_', str(value or '')).strip(' .') or '文件'


def _user_name(user_id):
    if not user_id:
        return None
    user = User.query.get(user_id)
    return user.username if user else None


def _json(value, default):
    if not value:
        return default
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _diff_stats(old_text, new_text):
    old_lines = (old_text or '').splitlines()
    new_lines = (new_text or '').splitlines()
    added = removed = 0
    diff_rows = []
    for row in difflib.unified_diff(old_lines, new_lines, lineterm='', n=3):
        diff_rows.append(row)
        if row.startswith('+') and not row.startswith('+++'):
            added += 1
        elif row.startswith('-') and not row.startswith('---'):
            removed += 1
    return added, removed, '\n'.join(diff_rows)


def enrich_snapshot(snapshot, with_contents=False, created_by_name=None):
    """把快照转成带父链 / 来源 / 变更摘要的版本对象（不改变数据库）。"""
    items = _json(snapshot.snapshot_items, [])
    changed = _json(getattr(snapshot, 'changed_sections', None), [])
    if not changed and items:
        # 历史快照没有 changed_sections：按父快照尽力推导
        parent = ReportSnapshot.query.get(snapshot.parent_snapshot_id) if getattr(snapshot, 'parent_snapshot_id', None) else None
        changed = report_service._compute_changed_sections(parent, items) if parent else []
    out_items = []
    for item in items:
        row = dict(item)
        if with_contents:
            version = ReportSectionVersion.query.get(item.get('version_id')) if item.get('version_id') else None
            row['content'] = version.content if version else ''
            row['content_format'] = version.content_format if version else 'markdown'
            row['change_summary'] = version.change_summary if version else None
        out_items.append(row)
    source_type = getattr(snapshot, 'source_type', None) or 'manual'
    if created_by_name is None:
        created_by_name = _user_name(snapshot.created_by)
        if not created_by_name and source_type == 'assistant_change':
            created_by_name = '编制助手'
        created_by_name = created_by_name or '系统'
    return {
        'id': snapshot.id,
        'report_id': snapshot.report_id,
        'snapshot_code': snapshot.snapshot_code,
        'parent_snapshot_id': getattr(snapshot, 'parent_snapshot_id', None),
        'source_type': source_type,
        'source_ref_id': getattr(snapshot, 'source_ref_id', None),
        'note': snapshot.note or '',
        'created_by': snapshot.created_by,
        'created_by_name': created_by_name,
        'created_at': _iso(snapshot.created_at),
        'items': out_items,
        'changed_sections': changed,
        'section_count': len(items),
        'changed_count': len(changed),
    }


def list_versions(report_id):
    report_service.get_report_or_error(report_id)
    rows = ReportSnapshot.query.filter_by(report_id=report_id).order_by(ReportSnapshot.id.desc()).all()
    return [enrich_snapshot(row) for row in rows]


def get_version(report_id, snapshot_id, with_contents=True):
    report_service.get_report_or_error(report_id)
    snapshot = ReportSnapshot.query.get(snapshot_id)
    if snapshot is None or snapshot.report_id != int(report_id):
        raise ReportError('版本不存在或不属于该报告', 404)
    return enrich_snapshot(snapshot, with_contents=with_contents)


def rollback_to_snapshot(report_id, snapshot_id, user_id):
    """回滚到某历史版本：生成新的章节版本与新快照（历史只增不删）。"""
    report = report_service.get_report_or_error(report_id)
    from web.services import deliverable_service
    if deliverable_service.has_active_deliverable(report.id):
        raise ReportError('该报告存在未废止的正式成果，受成果保护，不能回滚；请先按正式成果流程处理。', 409)
    target = ReportSnapshot.query.get(snapshot_id)
    if target is None or target.report_id != report.id:
        raise ReportError('版本不存在或不属于该报告', 404)
    target_items = _json(target.snapshot_items, [])
    latest = ReportSnapshot.query.filter_by(report_id=report.id).order_by(ReportSnapshot.id.desc()).first()
    parent_id = latest.id if latest else None

    plan = []
    changed = []
    locked = []
    missing = []
    for item in target_items:
        sid = item.get('section_id')
        version_id = item.get('version_id')
        if not sid or not version_id:
            continue
        section = ReportSection.query.get(sid)
        if section is None or section.report_id != report.id:
            missing.append('%s %s' % (item.get('section_code') or '', item.get('section_title') or sid))
            continue  # 章节已被删除：无法完整恢复
        if section.current_version_id == version_id:
            continue
        if section.section_status == '已锁定':
            locked.append(section.section_code or section.section_title)
            continue
        old = ReportSectionVersion.query.get(version_id)
        if old is None or old.section_id != section.id:
            missing.append('%s %s（V%s）' % (
                item.get('section_code') or '', item.get('section_title') or sid, item.get('version_number') or '?'))
            continue
        cur = ReportSectionVersion.query.get(section.current_version_id) if section.current_version_id else None
        if cur is not None and (cur.content or '') == (old.content or ''):
            continue  # 内容一致：无需生成新版本（即使 version_id 不同）
        plan.append((section, old))
    if locked:
        raise ReportError('以下章节已锁定，无法回滚：%s' % '、'.join(locked), 409)
    if missing:
        raise ReportError('目标版本中的以下章节或版本已被删除，无法完整回滚：%s。请先确认章节结构。' % '、'.join(missing[:10]), 409)

    try:
        for section, old in plan:
            cur = ReportSectionVersion.query.get(section.current_version_id) if section.current_version_id else None
            added, removed, _diff = _diff_stats(cur.content if cur else '', old.content)
            try:
                source_ref = json.loads(old.source_reference) if old.source_reference else []
            except (TypeError, ValueError):
                source_ref = []
            new_version = report_service.save_section_version(
                section.id,
                {
                    'content': old.content,
                    'content_format': old.content_format or 'markdown',
                    'change_summary': ('回滚至 %s（原 V%d）' % (target.snapshot_code, old.version_number))[:300],
                    'source_reference': source_ref,
                },
                created_by=user_id,
                commit=False,
            )
            # 回滚产生的是新的未审核版本：章节必须退出"已审核 / 已锁定"等终态，等待重新审核。
            section.section_status = '编制中'
            changed.append({
                'section_id': section.id,
                'section_code': section.section_code,
                'section_title': section.section_title,
                'from_version_id': cur.id if cur else None,
                'from_version_number': cur.version_number if cur else None,
                'to_version_id': new_version.id,
                'to_version_number': new_version.version_number,
                'rollback_from_version_id': old.id,
                'rollback_from_version_number': old.version_number,
                'added': added,
                'removed': removed,
            })
        if not changed:
            db.session.rollback()
            return {'changed': False, 'snapshot': None, 'message': '当前内容已与 %s 一致，无需回滚' % target.snapshot_code}
        snapshot = report_service.create_snapshot(
            report.id,
            created_by=user_id,
            note='回滚至 %s' % target.snapshot_code,
            parent_snapshot_id=parent_id,
            source_type='rollback',
            source_ref_id=target.id,
            changed_sections=changed,
            commit=False,
        )
        db.session.commit()
    except ReportError:
        db.session.rollback()
        raise
    except Exception as exc:
        db.session.rollback()
        raise ReportError('回滚失败，已整体回滚：%s' % exc, 400)
    return {
        'changed': True,
        'snapshot': enrich_snapshot(snapshot),
        'message': '已回滚到 %s，生成新版本 %s' % (target.snapshot_code, snapshot.snapshot_code),
    }


def section_version_download(section_id, version_id):
    section = report_service._section_or_error(section_id)
    version = ReportSectionVersion.query.get(version_id)
    if version is None or version.section_id != section.id:
        raise ReportError('版本不存在或不属于该章节', 404)
    base = '%s-%s-V%d' % (section.section_code or '章节', section.section_title or '', version.version_number)
    filename = _safe_filename(base) + '.md'
    header = '<!-- 历史版本：%s %s V%d；下载时间：%s -->\n\n' % (
        section.section_code or '', section.section_title or '', version.version_number,
        datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    return filename, header + (version.content or '')


def snapshot_download(report_id, snapshot_id):
    report = report_service.get_report_or_error(report_id)
    snapshot = ReportSnapshot.query.get(snapshot_id)
    if snapshot is None or snapshot.report_id != report.id:
        raise ReportError('版本不存在或不属于该报告', 404)
    items = _json(snapshot.snapshot_items, [])
    parts = [
        '# %s（历史版本 %s，非正式成果）' % (report.report_name or '报告', snapshot.snapshot_code),
        '',
        '> 历史版本（非正式成果）。生成/下载时间：%s；版本来源：%s；备注：%s' % (
            datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            getattr(snapshot, 'source_type', None) or 'manual', snapshot.note or ''),
        '',
    ]
    for item in items:
        version = ReportSectionVersion.query.get(item.get('version_id')) if item.get('version_id') else None
        if version is None:
            continue
        title = ('%s %s' % (item.get('section_code') or '', item.get('section_title') or '')).strip()
        parts.append('## %s（V%s）' % (title, version.version_number))
        parts.append('')
        parts.append(version.content or '')
        parts.append('')
    filename = _safe_filename('历史版本-%s-%s' % (report.report_name or ('报告%d' % report.id), snapshot.snapshot_code)) + '.md'
    return filename, '\n'.join(parts)


def _normalize_title(text):
    return re.sub(r'\s+', '', str(text or '')).strip('、.．')


def validate_report_structure(report):
    """校验报告是否包含 304 大纲的全部必备章节（按模板类型）。

    只按章节标题判断存在性（允许 304 之上的增补章节；不允许缺项）。
    返回 {'ok': bool, 'missing': [...], 'required_count': int, 'present_count': int,
          'extra_titles': [...], 'template_type': str}
    """
    outline = OUTLINE_SEEDS.get(report.template_type or 'government', OUTLINE_SEEDS['government'])
    sections = ReportSection.query.filter_by(report_id=report.id).all()
    titles = {_normalize_title(s.section_title) for s in sections}
    required = []
    for chapter_title, subs in outline:
        required.append({'title': chapter_title, 'level': 1, 'parent': None})
        for sub in subs:
            required.append({'title': sub, 'level': 2, 'parent': chapter_title})
    required_names = {_normalize_title(row['title']) for row in required}
    missing = [row for row in required if _normalize_title(row['title']) not in titles]
    present_required = len(required) - len(missing)
    extras = sorted({s.section_title for s in sections
                     if _normalize_title(s.section_title) not in required_names})
    return {
        'ok': not missing,
        'template_type': report.template_type or 'government',
        'required_count': len(required),
        'present_count': present_required,
        'missing': missing,
        'extra_titles': extras,
    }


def leaf_sections(report_id):
    """按 304 大纲顺序返回叶子章节（无子章节的章节；顶层章节若无子章节也算）。"""
    sections = ReportSection.query.filter_by(report_id=report_id).order_by(ReportSection.id.asc()).all()
    parents = {s.parent_section_id for s in sections if s.parent_section_id}
    leaves = [s for s in sections if s.id not in parents]
    return sorted(leaves, key=lambda s: [int(x) if x.isdigit() else 0 for x in re.findall(r'\d+', s.section_code or '')] or [0])
