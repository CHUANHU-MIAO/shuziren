"""阶段 2：项目资料解析、文档索引与项目事实数据模型。"""

import datetime

from web.extensions import db


class FileParseTask(db.Model):
    __tablename__ = 'file_parse_task'

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id'), nullable=False, index=True)
    file_id = db.Column(db.Integer, db.ForeignKey('attachments.id'), nullable=False, index=True)
    file_version = db.Column(db.String(80))
    parser_type = db.Column(db.String(40))
    parser_version = db.Column(db.String(30))
    status = db.Column(db.String(20), nullable=False, default='待解析', index=True)
    extracted_content_reference = db.Column(db.String(500))
    structured_result_reference = db.Column(db.String(500))
    page_count = db.Column(db.Integer)
    error_message = db.Column(db.Text)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
    started_at = db.Column(db.DateTime)
    completed_at = db.Column(db.DateTime)


class ProjectDocumentIndex(db.Model):
    __tablename__ = 'project_document_index'
    __table_args__ = (
        db.Index('ix_project_document_file_version', 'file_id', 'file_version'),
    )

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id'), nullable=False, index=True)
    file_id = db.Column(db.Integer, db.ForeignKey('attachments.id'), nullable=False, index=True)
    parse_task_id = db.Column(db.Integer, db.ForeignKey('file_parse_task.id'))
    file_version = db.Column(db.String(80))
    file_category = db.Column(db.String(80))
    file_title = db.Column(db.String(300))
    summary = db.Column(db.Text)
    keywords = db.Column(db.Text)
    parse_status = db.Column(db.String(20), nullable=False, default='待解析')
    source_location = db.Column(db.Text)
    index_version = db.Column(db.Integer, nullable=False, default=1)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
    updated_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.datetime.utcnow,
        onupdate=datetime.datetime.utcnow,
    )


class ProjectFact(db.Model):
    __tablename__ = 'project_fact'

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id'), nullable=False, index=True)
    fact_type = db.Column(db.String(80))
    fact_name = db.Column(db.String(200), nullable=False)
    fact_value = db.Column(db.Text)
    unit = db.Column(db.String(50))
    source_file_id = db.Column(db.Integer, db.ForeignKey('attachments.id'))
    source_location = db.Column(db.String(300))
    source_excerpt = db.Column(db.Text)
    extraction_task_id = db.Column(db.Integer, db.ForeignKey('ai_task.id'))
    parse_task_id = db.Column(db.Integer, db.ForeignKey('file_parse_task.id'))
    verification_status = db.Column(db.String(20), nullable=False, default='待确认', index=True)
    verified_by = db.Column(db.Integer, db.ForeignKey('users.id'))
    verified_at = db.Column(db.DateTime)
    version = db.Column(db.Integer, nullable=False, default=1)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
    updated_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.datetime.utcnow,
        onupdate=datetime.datetime.utcnow,
    )
