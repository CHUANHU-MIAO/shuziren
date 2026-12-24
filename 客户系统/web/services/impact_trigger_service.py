"""阶段 5 C9-2：资料上传/替换与计算记录新增/确认的自动影响触发辅助。

口径（用户 2026-12-24 确认）：
- 自动触发范围增加「资料上传/替换」「计算记录确认/新增」；
- 触发动作只调用既有 ``report_review_service.mark_impacted`` 记录依赖为
  「可能受影响」并沿用既有收件人/深链通知逻辑；由人点击现有 AI 助手继续处理；
- 不自动创建重新编制/起草任务、不改章节/报告状态机、不改正文、不自动刷新
  前端一致性检查；
- 所有触发均为防御性：任何异常只记日志并清理失败会话，不影响上传/计算/确认
  主流程（主数据均在触发前已 commit）。
"""


def _dedupe_ids(data_ref_ids):
    """把任意可迭代的引用 id 规整为去重后的正整数列表（忽略非法值）。"""
    ids = []
    seen = set()
    for raw in data_ref_ids or ():
        if raw is None or isinstance(raw, bool):
            continue
        try:
            ref_id = int(raw)
        except (TypeError, ValueError):
            continue
        if ref_id not in seen:
            seen.add(ref_id)
            ids.append(ref_id)
    return ids


def _log_exception(message, *args):
    try:
        from flask import current_app
        current_app.logger.exception(message, *args)
    except Exception:
        pass


def mark_impacted_safely(data_type, data_ref_ids, note=None, log_context=None):
    """防御性调用 mark_impacted：id 去重；异常时回滚会话、记日志并返回 []。

    mark_impacted 可能在 commit 前失败并留下脏的依赖对象；此时主数据早已
    commit，回滚只丢弃本次未提交的影响标记，避免污染后续查询/提交。
    """
    ids = _dedupe_ids(data_ref_ids)
    if not ids:
        return []
    try:
        from web.services.report_review_service import mark_impacted
        return mark_impacted(data_type, ids, note=note)
    except Exception:
        try:
            from web.extensions import db
            db.session.rollback()
        except Exception:
            pass
        _log_exception('标记报告章节依赖受影响失败：%s', log_context or data_type)
        return []


def notify_project_file_uploaded(filename, replaced_ids, new_ids):
    """资料上传/替换：旧同名 Attachment id + 新 Attachment id 去重后一次标记。"""
    ids = _dedupe_ids(list(replaced_ids or ()) + list(new_ids or ()))
    return mark_impacted_safely(
        'file', ids,
        note='资料文件已上传或替换：%s' % filename,
        log_context='资料文件上传/替换 %s' % filename)


def _same_project_engine_record_ids(project_id, engine, new_record_id):
    """新记录 id + 同项目同引擎既有 CalculationRecord id；项目为空只保留新记录 id。"""
    ids = [new_record_id]
    if project_id is None:
        return ids
    try:
        from web.calc_models import CalculationRecord
        rows = CalculationRecord.query.filter_by(
            project_id=project_id, engine=engine).all()
        ids.extend(row.id for row in rows)
    except Exception:
        _log_exception('查询同项目同引擎计算记录失败：project %s engine %s', project_id, engine)
        try:
            from web.extensions import db
            db.session.rollback()
        except Exception:
            pass
    return _dedupe_ids(ids)


def notify_calculation_created(record, engine=None):
    """计算记录新增：仅当为新落库且成功的记录时触发（幂等命中/失败记录不触发）。"""
    if not isinstance(record, dict):
        return []
    if record.get('status') != '成功':
        return []
    new_record_id = record.get('id')
    if new_record_id is None:
        return []
    engine = engine or record.get('engine') or ''
    project_id = record.get('project_id')
    ids = _same_project_engine_record_ids(project_id, engine, new_record_id)
    return mark_impacted_safely(
        'calculation', ids,
        note='计算记录已新增（%s，记录 #%s）' % (engine, new_record_id),
        log_context='计算记录新增 %s #%s' % (engine, new_record_id))


def notify_calculation_confirmed(record_id, engine=None):
    """计算记录人工确认成功后触发（仅标记该记录 id）。"""
    if record_id is None:
        return []
    if engine:
        note = '计算记录已人工确认（%s，记录 #%s）' % (engine, record_id)
    else:
        note = '计算记录已人工确认（记录 #%s）' % record_id
    return mark_impacted_safely(
        'calculation', [record_id], note=note,
        log_context='计算记录人工确认 #%s' % record_id)
