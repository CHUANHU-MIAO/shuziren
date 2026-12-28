"""阶段 5：报告章节编制工作流模型（DATA-001 §3.8–3.10、REPORT-001、DEC-001 附录C）。

边界：
- 只新增 5 张表（report / report_section / report_section_version / ai_review_record /
  section_data_dependency），不修改任何现有业务表；建表须通过迁移脚本执行；
- 章节版本只增不删；人工审核记录保留历史不覆盖；
- 报告状态由业务系统统一管理（REPORT-001 §4.1），AI 不得变更报告整体状态；
- AI 输出的章节内容默认是草稿（AI 初稿完成状态），须经人工审核通过后才算已审核。
"""

import datetime

from web.extensions import db

# 报告整体状态（REPORT-001 §4.1）
REPORT_STATUSES = ('待编制', '资料准备中', '编制中', '审核中', '待确认', '已完成', '已暂停')

# 章节状态（REPORT-001 §4.2）
SECTION_STATUSES = ('待编制', '待资料', '编制中', 'AI初稿完成', 'AI审查中',
                    '待人工审核', '退回修改', '已审核', '已锁定')

# 依赖数据类型（DEC-001 附录C 口径4：三类）
DEPENDENCY_DATA_TYPES = ('fact', 'calculation', 'file')

# 依赖关系类型（REPORT-001 §6.2）
DEPENDENCY_TYPES = ('direct', 'indirect', 'logical', 'template')

# 影响标记状态（REPORT-001 §6.4）
IMPACT_STATUSES = ('无影响', '可能受影响', '确认受影响', '待重新计算', '待重新编制', '已重新审核')

# 大纲模板类型（304号：政府投资/企业投资）
OUTLINE_TEMPLATE_TYPES = ('government', 'enterprise')

# 正式成果状态（REPORT-001 §7：只增不改；修订=新记录，原版本保留；
# §10.3：废止解除成果保护，文件与记录保留）
DELIVERABLE_STATUSES = ('已生成', '已归档', '已废止')


class Report(db.Model):
    __tablename__ = 'report'

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id'), nullable=False, index=True)
    report_name = db.Column(db.String(200), nullable=False)
    report_type = db.Column(db.String(40), nullable=False, default='可行性研究报告')
    template_type = db.Column(db.String(20), nullable=False, default='government')
    template_version = db.Column(db.String(40), nullable=False, default='304号-2023')
    report_status = db.Column(db.String(20), nullable=False, default='待编制', index=True)
    current_version = db.Column(db.String(20))  # 报告工作版本 R1、R2…
    responsible_user_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow,
                           onupdate=datetime.datetime.utcnow)


class ReportSection(db.Model):
    __tablename__ = 'report_section'

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id'), nullable=False, index=True)
    report_id = db.Column(db.Integer, db.ForeignKey('report.id'), nullable=False, index=True)
    parent_section_id = db.Column(db.Integer, db.ForeignKey('report_section.id'), index=True)
    section_code = db.Column(db.String(40), nullable=False)   # 如 1、1.1、1.2
    section_title = db.Column(db.String(200), nullable=False)
    section_order = db.Column(db.Integer, nullable=False, default=0)
    section_status = db.Column(db.String(20), nullable=False, default='待编制', index=True)
    current_version_id = db.Column(db.Integer, db.ForeignKey('report_section_version.id'))
    assigned_task_id = db.Column(db.Integer, db.ForeignKey('ai_task.id'), index=True)
    required_inputs = db.Column(db.Text)  # JSON：编制所需输入清单
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow,
                           onupdate=datetime.datetime.utcnow)


class ReportSectionVersion(db.Model):
    __tablename__ = 'report_section_version'

    id = db.Column(db.Integer, primary_key=True)
    section_id = db.Column(db.Integer, db.ForeignKey('report_section.id'), nullable=False, index=True)
    version_number = db.Column(db.Integer, nullable=False)    # V1、V2…
    content = db.Column(db.Text, nullable=False, default='')
    content_format = db.Column(db.String(20), nullable=False, default='markdown')
    source_reference = db.Column(db.Text)  # JSON：来源引用清单（事实/文件/计算记录）
    generated_by_task_id = db.Column(db.Integer, db.ForeignKey('ai_task.id'), index=True)
    change_summary = db.Column(db.String(300))
    review_status = db.Column(db.String(20), nullable=False, default='未审核')
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
    # 编制助手 N1（可空列，迁移脚本 20261228_assistant_tables.py 添加）：内容哈希与原变更项
    content_hash = db.Column(db.String(64), nullable=True)
    source_change_item_id = db.Column(db.Integer, nullable=True)


class AiReviewRecord(db.Model):
    __tablename__ = 'ai_review_record'

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey('ai_task.id'), index=True)
    section_version_id = db.Column(db.Integer, db.ForeignKey('report_section_version.id'),
                                   nullable=False, index=True)
    reviewer_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    review_type = db.Column(db.String(40), nullable=False, default='人工审核')
    review_result = db.Column(db.String(20), nullable=False)  # 通过/退回修改/需要补充资料
    review_comment = db.Column(db.Text)
    reviewed_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)


class SectionDataDependency(db.Model):
    """三类依赖索引（DEC-001 附录C 口径4）：事实/计算记录/资料文件 → 章节反向索引。"""

    __tablename__ = 'section_data_dependency'

    id = db.Column(db.Integer, primary_key=True)
    section_id = db.Column(db.Integer, db.ForeignKey('report_section.id'), nullable=False, index=True)
    data_type = db.Column(db.String(20), nullable=False, index=True)  # fact/calculation/file
    data_ref_id = db.Column(db.Integer, nullable=False, index=True)   # 指向对应表主键
    dependency_type = db.Column(db.String(20), nullable=False, default='direct')
    impact_status = db.Column(db.String(20), nullable=False, default='无影响', index=True)
    impact_note = db.Column(db.String(300))
    marked_at = db.Column(db.DateTime)
    resolved_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)


class ReportSnapshot(db.Model):
    """报告工作版本快照（REPORT-001 §7.1）：记录一组章节在某一时间点的组合状态。

    snapshot_items JSON 数组，元素形如
      {"section_id": int, "section_code": str, "section_title": str,
       "version_id": int|None, "version_number": int|None, "section_status": str}
    只增不改：快照是历史事实，不随章节后续修改变化。
    """

    __tablename__ = 'report_snapshot'

    id = db.Column(db.Integer, primary_key=True)
    report_id = db.Column(db.Integer, db.ForeignKey('report.id'), nullable=False, index=True)
    snapshot_code = db.Column(db.String(20), nullable=False)  # R1、R2、R3…
    snapshot_items = db.Column(db.Text, nullable=False)
    note = db.Column(db.String(300))
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
    # 编制助手 N1（可空列，迁移脚本 20261228_assistant_tables.py 添加）：类 Git 版本链
    parent_snapshot_id = db.Column(db.Integer, nullable=True)
    source_type = db.Column(db.String(30), nullable=True, default='manual')
    source_ref_id = db.Column(db.Integer, nullable=True)
    changed_sections = db.Column(db.Text, nullable=True)  # JSON 数组：变更章节摘要


class ReportDeliverable(db.Model):
    """正式成果版本（REPORT-001 §7/§9/§10、DEV-001 阶段6）。

    只增不改：每次生成都是新记录（正式版 V1.0 → 修订版 V2.0），原版本保留；
    正式成果一经生成，普通 AI 任务不得覆盖其来源章节（成果保护，REPORT-001 §10.3）。
    generation_log JSON 记录 §9.6 要求的生成记录：前置检查结果、模板版本、
    使用的章节版本清单（含 snapshot 关联）、生成时间、操作人、文件标识。
    """

    __tablename__ = 'report_deliverable'

    id = db.Column(db.Integer, primary_key=True)
    report_id = db.Column(db.Integer, db.ForeignKey('report.id'), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id'), nullable=False, index=True)
    deliverable_code = db.Column(db.String(20), nullable=False)  # 正式版 V1.0、修订版 V2.0…
    snapshot_id = db.Column(db.Integer, db.ForeignKey('report_snapshot.id'), index=True)
    word_path = db.Column(db.String(500))       # 相对 storage 根目录的文件标识
    pdf_path = db.Column(db.String(500))
    file_size = db.Column(db.Integer)           # Word 文件字节数
    generation_log = db.Column(db.Text)         # JSON：§9.6 生成记录
    deliverable_status = db.Column(db.String(20), nullable=False, default='已生成', index=True)
    generated_by = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)


# ---- 304号大纲种子（政府投资/企业投资通用结构，REPORT-001 §3.2 说明：实际结构可按项目调整） ----

OUTLINE_SEEDS = {
    'government': [
        ('概述', ['项目概况', '项目单位概况', '编制依据', '主要结论和建议']),
        ('项目建设背景和必要性', ['项目建设背景', '规划政策符合性', '项目建设必要性']),
        ('项目需求分析与产出方案', ['项目需求分析', '项目产出方案']),
        ('项目选址与要素保障', ['项目选址', '项目建设条件', '要素保障分析']),
        ('项目建设方案', ['总体布局', '建设内容与规模', '技术方案', '设备方案', '工程方案', '建设管理方案']),
        ('项目运营方案', ['运营模式选择', '运营组织方案', '运营管理方案', '安全保障方案']),
        ('项目投融资与财务方案', ['投资估算', '资金筹措与融资方案', '盈利能力分析', '债务清偿能力分析', '财务可持续性分析']),
        ('项目影响效果分析', ['经济影响分析', '社会影响分析', '生态环境影响分析', '资源和能源利用效果分析', '碳达峰碳中和分析']),
        ('项目风险管控方案', ['风险识别与评价', '风险管控方案', '风险应急预案']),
        ('研究结论及建议', ['主要研究结论', '问题与建议']),
        ('附表、附图和附件', []),
    ],
    'enterprise': [
        ('概述', ['项目概况', '项目单位概况', '编制依据', '主要结论和建议']),
        ('项目建设背景、需求分析及产出方案', ['规划政策符合性', '企业发展战略需求分析', '市场需求分析', '建设内容与规模', '产出方案与商业模式']),
        ('项目选址与要素保障', ['项目选址或选线', '项目建设条件', '要素保障分析']),
        ('项目建设方案', ['技术方案', '设备方案', '工程方案', '建设管理方案', '数字化方案']),
        ('项目运营方案', ['运营模式选择', '运营组织方案', '运营管理方案']),
        ('项目投融资与财务方案', ['投资估算', '资金筹措与融资方案', '盈利能力分析', '债务清偿能力分析']),
        ('项目影响效果分析', ['经济影响分析', '社会影响分析', '生态环境影响分析', '资源和能源利用效果分析']),
        ('项目风险管控方案', ['风险识别与评价', '风险管控方案', '风险应急预案']),
        ('研究结论及建议', ['主要研究结论', '问题与建议']),
        ('附表、附图和附件', []),
    ],
}
