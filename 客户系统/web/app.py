from flask import Flask, request, render_template, redirect, url_for, flash
from sqlalchemy import text
from web.config import Config
from web.extensions import db, login_manager
import os


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)
    if not app.config.get('SECRET_KEY'):
        raise RuntimeError('SECRET_KEY 未配置：请通过环境变量 SECRET_KEY 设置随机密钥后再启动。')

    os.makedirs(os.path.join(app.config['BASEDIR'], 'instance'), exist_ok=True)
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

    db.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = 'auth.login'

    # 静态文件缓存优化（30天）
    @app.after_request
    def add_cache_header(response):
        if request.path.startswith('/static/'):
            response.headers['Cache-Control'] = 'public, max-age=2592000'
        return response

    from web.models import User, EnergyFactor, Project, PettyCash
    from web import ai_models  # noqa: F401 - 注册阶段1 AI 任务表
    from web import document_models  # noqa: F401 - 注册阶段2 资料解析/索引/事实表
    from web import calc_models  # noqa: F401 - 注册阶段4 计算记录表
    from web import notification_models  # noqa: F401 - 注册阶段5 站内通知表
    from web import report_models  # noqa: F401 - 注册阶段5 报告章节编制表
    from web import assistant_models  # noqa: F401 - 注册编制助手 N1 会话/变更集表

    @login_manager.user_loader
    def load_user(user_id):
        return User.query.get(int(user_id))

    from web.blueprints.auth import auth_bp
    from web.blueprints.projects import projects_bp
    from web.blueprints.admin import admin_bp
    from web.blueprints.files import files_bp
    from web.blueprints.estimation import estimation_bp
    from web.blueprints.seal import seal_bp
    from web.blueprints.ai_tasks import ai_tasks_bp
    from web.blueprints.ai_documents import ai_documents_bp
    from web.blueprints.ai_facts import ai_facts_bp
    from web.blueprints.ai_service_api import ai_service_bp
    from web.blueprints.ai_calc import ai_calc_bp  # 阶段4：服务级受控计算
    from web.blueprints.ai_reports import ai_reports_bp  # 阶段5：报告章节编制
    from web.blueprints.ai_followup import ai_followup_bp  # 阶段6：报告定时跟进
    from web.blueprints.ai_assistant import ai_assistant_bp  # 编制助手 N1：对话/变更集/版本/时间线

    @app.route('/')
    def landing():
        return render_template('landing.html')

    @app.route('/wentian')
    def wentian():
        import os
        file_path = os.path.join(app.root_path, 'templates', 'wentian.html')
        with open(file_path, 'r', encoding='utf-8') as f:
            return f.read()

    app.register_blueprint(auth_bp)
    app.register_blueprint(projects_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(files_bp)
    app.register_blueprint(estimation_bp)
    app.register_blueprint(seal_bp)
    app.register_blueprint(ai_tasks_bp)
    app.register_blueprint(ai_documents_bp)
    app.register_blueprint(ai_facts_bp)
    app.register_blueprint(ai_service_bp)
    app.register_blueprint(ai_calc_bp)
    app.register_blueprint(ai_reports_bp)
    app.register_blueprint(ai_followup_bp)
    app.register_blueprint(ai_assistant_bp)

    from flask_login import current_user
    from web.security import password_change_required

    @app.before_request
    def require_password_change():
        if not current_user.is_authenticated or not password_change_required(current_user):
            return None
        if request.endpoint in ('auth.change_password', 'auth.logout', 'static'):
            return None
        flash('请先修改初始密码后再继续使用系统')
        return redirect(url_for('auth.change_password'))

    @app.context_processor
    def inject_version():
        from flask_login import current_user
        role = current_user.role if current_user.is_authenticated else None
        return dict(system_version=app.config.get('VERSION', ''), role=role)

    with app.app_context():
        db.create_all()

        # 兼容已有数据库：添加 deleted_by / deleted_at 列
        cols = [r[1] for r in db.session.execute(text('PRAGMA table_info(projects)')).fetchall()]
        if 'deleted_by' not in cols:
            db.session.execute(text('ALTER TABLE projects ADD COLUMN deleted_by VARCHAR(80)'))
        if 'deleted_at' not in cols:
            db.session.execute(text('ALTER TABLE projects ADD COLUMN deleted_at DATETIME'))
        db.session.commit()

        db.session.execute(text('CREATE INDEX IF NOT EXISTS idx_projects_is_valid ON projects (is_valid)'))
        db.session.execute(text('CREATE INDEX IF NOT EXISTS idx_projects_start_date ON projects (start_date)'))
        db.session.execute(text('CREATE INDEX IF NOT EXISTS idx_projects_updated_at ON projects (updated_at)'))
        db.session.execute(text('CREATE INDEX IF NOT EXISTS idx_projects_user_id ON projects (user_id)'))
        db.session.execute(text('CREATE INDEX IF NOT EXISTS idx_projects_is_valid_deleted ON projects (is_valid, deleted_at)'))
        db.session.commit()

        if not User.query.filter_by(username='admin').first():
            initial_password = app.config.get('ADMIN_INITIAL_PASSWORD')
            if not initial_password:
                raise RuntimeError(
                    '未找到管理员账号：请设置环境变量 ADMIN_INITIAL_PASSWORD 后重启，'
                    '以创建初始管理员并在首次登录后立即修改密码。'
                )
            if len(initial_password) < 6:
                raise RuntimeError('ADMIN_INITIAL_PASSWORD 至少需要 6 位。')
            admin = User(username='admin', role='admin')
            admin.set_password(initial_password)
            db.session.add(admin)
            db.session.commit()

        if not EnergyFactor.query.first():
            energy_factors = [
                {'name': '电力', 'unit': '万kWh', 'equivalent_coef': 1.229, 'equivalent_note': '当量值: 1.229 tce/万kWh', 'equivalent_coef_val': 3.015, 'equivalent_val_note': '等价值: 3.015 tce/万kWh', 'category': '能源', 'sort_order': 1},
                {'name': '天然气', 'unit': '万m³', 'equivalent_coef': 12.143, 'equivalent_note': '12.143 tce/万m³', 'equivalent_coef_val': 12.143, 'equivalent_val_note': '', 'category': '能源', 'sort_order': 2},
                {'name': '热力', 'unit': 'GJ', 'equivalent_coef': 0.0341, 'equivalent_note': '0.0341 tce/GJ', 'equivalent_coef_val': 0.0341, 'equivalent_val_note': '', 'category': '能源', 'sort_order': 3},
                {'name': '原煤', 'unit': 't', 'equivalent_coef': 0.7143, 'equivalent_note': '0.7143 tce/t', 'equivalent_coef_val': 0.7143, 'equivalent_val_note': '', 'category': '能源', 'sort_order': 4},
                {'name': '洗精煤', 'unit': 't', 'equivalent_coef': 0.9000, 'equivalent_note': '0.9000 tce/t', 'equivalent_coef_val': 0.9000, 'equivalent_val_note': '', 'category': '能源', 'sort_order': 5},
                {'name': '焦炭', 'unit': 't', 'equivalent_coef': 0.9714, 'equivalent_note': '0.9714 tce/t', 'equivalent_coef_val': 0.9714, 'equivalent_val_note': '', 'category': '能源', 'sort_order': 6},
                {'name': '汽油', 'unit': 't', 'equivalent_coef': 1.4714, 'equivalent_note': '1.4714 tce/t', 'equivalent_coef_val': 1.4714, 'equivalent_val_note': '', 'category': '能源', 'sort_order': 7},
                {'name': '柴油', 'unit': 't', 'equivalent_coef': 1.4571, 'equivalent_note': '1.4571 tce/t', 'equivalent_coef_val': 1.4571, 'equivalent_val_note': '', 'category': '能源', 'sort_order': 8},
                {'name': '燃料油', 'unit': 't', 'equivalent_coef': 1.4286, 'equivalent_note': '1.4286 tce/t', 'equivalent_coef_val': 1.4286, 'equivalent_val_note': '', 'category': '能源', 'sort_order': 9},
                {'name': '液化石油气', 'unit': 't', 'equivalent_coef': 1.7143, 'equivalent_note': '1.7143 tce/t', 'equivalent_coef_val': 1.7143, 'equivalent_val_note': '', 'category': '能源', 'sort_order': 10},
                {'name': '炼厂干气', 'unit': 't', 'equivalent_coef': 1.5714, 'equivalent_note': '1.5714 tce/t', 'equivalent_coef_val': 1.5714, 'equivalent_val_note': '', 'category': '能源', 'sort_order': 11},
                {'name': '煤焦油', 'unit': 't', 'equivalent_coef': 1.1429, 'equivalent_note': '1.1429 tce/t', 'equivalent_coef_val': 1.1429, 'equivalent_val_note': '', 'category': '能源', 'sort_order': 12},
                {'name': '粗苯', 'unit': 't', 'equivalent_coef': 1.4286, 'equivalent_note': '1.4286 tce/t', 'equivalent_coef_val': 1.4286, 'equivalent_val_note': '', 'category': '能源', 'sort_order': 13},
                {'name': '甲醇', 'unit': 't', 'equivalent_coef': 0.7143, 'equivalent_note': '0.7143 tce/t', 'equivalent_coef_val': 0.7143, 'equivalent_val_note': '', 'category': '能源', 'sort_order': 14},
                {'name': '乙醇', 'unit': 't', 'equivalent_coef': 0.9286, 'equivalent_note': '0.9286 tce/t', 'equivalent_coef_val': 0.9286, 'equivalent_val_note': '', 'category': '能源', 'sort_order': 15},
                {'name': '氢气', 'unit': '万m³', 'equivalent_coef': 5.0000, 'equivalent_note': '5.0000 tce/万m³', 'equivalent_coef_val': 5.0000, 'equivalent_val_note': '', 'category': '能源', 'sort_order': 16},
                {'name': '生物质颗粒', 'unit': 't', 'equivalent_coef': 0.5000, 'equivalent_note': '0.5000 tce/t', 'equivalent_coef_val': 0.5000, 'equivalent_val_note': '', 'category': '能源', 'sort_order': 17},
                {'name': '除盐水', 'unit': 't', 'equivalent_coef': 0.0000, 'equivalent_note': '', 'equivalent_coef_val': 0.0980, 'equivalent_val_note': '等价值: 0.0980 tce/t', 'category': '耗能工质', 'sort_order': 18},
                {'name': '压缩空气', 'unit': '万m³', 'equivalent_coef': 0.0000, 'equivalent_note': '', 'equivalent_coef_val': 0.4000, 'equivalent_val_note': '等价值: 0.4000 tce/万m³', 'category': '耗能工质', 'sort_order': 19},
                {'name': '氧气', 'unit': '万m³', 'equivalent_coef': 0.0000, 'equivalent_note': '', 'equivalent_coef_val': 0.4000, 'equivalent_val_note': '等价值: 0.4000 tce/万m³', 'category': '耗能工质', 'sort_order': 20},
                {'name': '氮气', 'unit': '万m³', 'equivalent_coef': 0.0000, 'equivalent_note': '', 'equivalent_coef_val': 0.2000, 'equivalent_val_note': '等价值: 0.2000 tce/万m³', 'category': '耗能工质', 'sort_order': 21},
                {'name': '水', 'unit': 't', 'equivalent_coef': 0.0000, 'equivalent_note': '', 'equivalent_coef_val': 0.0857, 'equivalent_val_note': '等价值: 0.0857 tce/t', 'category': '耗能工质', 'sort_order': 22},
            ]
            for ef in energy_factors:
                factor = EnergyFactor(
                    name=ef['name'],
                    unit=ef['unit'],
                    equivalent_coef=ef['equivalent_coef'],
                    equivalent_note=ef['equivalent_note'],
                    equivalent_coef_val=ef['equivalent_coef_val'],
                    equivalent_val_note=ef['equivalent_val_note'],
                    category=ef['category'],
                    sort_order=ef['sort_order'],
                )
                db.session.add(factor)
            db.session.commit()

    from web.services.ai_task_scheduler import start_ai_task_scheduler
    start_ai_task_scheduler(app)

    return app
