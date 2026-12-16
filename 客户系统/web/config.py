import os

from env_loader import load_env_file

load_env_file()


class Config:
    BASEDIR = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))

    UPLOAD_FOLDER = os.environ.get(
        'UPLOAD_FOLDER',
        os.path.abspath(os.path.join(BASEDIR, '上传的文件'))
    )
    STANDARD_FILES_FOLDER = os.path.join(UPLOAD_FOLDER, 'standard_files')

    SQLALCHEMY_DATABASE_URI = f'sqlite:///{os.path.join(BASEDIR, "instance", "system.db")}'

    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SECRET_KEY = os.environ.get('SECRET_KEY')
    ADMIN_INITIAL_PASSWORD = os.environ.get('ADMIN_INITIAL_PASSWORD')
    # 阶段 1：Dify 与 AI 任务调度（Dify Key 只从服务端环境变量读取）
    DIFY_BASE_URL = os.environ.get('DIFY_BASE_URL')
    DIFY_API_KEY = os.environ.get('DIFY_API_KEY')
    DIFY_WORKFLOW_API_KEYS = os.environ.get('DIFY_WORKFLOW_API_KEYS', '')
    DIFY_WORKFLOW_CODE = os.environ.get('DIFY_WORKFLOW_CODE', '')
    DIFY_TIMEOUT_SECONDS = int(os.environ.get('DIFY_TIMEOUT_SECONDS', '120'))
    AI_TASK_SCHEDULER_ENABLED = os.environ.get('AI_TASK_SCHEDULER_ENABLED', '').lower() in ('1', 'true', 'yes', 'on')
    AI_TASK_POLL_INTERVAL_SECONDS = float(os.environ.get('AI_TASK_POLL_INTERVAL_SECONDS', '2'))
    AI_TASK_MAX_RETRIES = int(os.environ.get('AI_TASK_MAX_RETRIES', '2'))
    AI_TASK_RETRY_BACKOFF_SECONDS = int(os.environ.get('AI_TASK_RETRY_BACKOFF_SECONDS', '30'))
    # 阶段 6 第二期：报告定时跟进调度线程（DEV-001 阶段6 第9条），默认关闭
    FOLLOWUP_SCHEDULER_ENABLED = os.environ.get('FOLLOWUP_SCHEDULER_ENABLED', '').lower() in ('1', 'true', 'yes', 'on')
    # 阶段 1：AI 服务身份（只从服务端环境变量读取；未配置时服务级请求一律拒绝，不回落默认口令）
    AI_SERVICE_TOKEN = os.environ.get('AI_SERVICE_TOKEN')
    AI_SERVICE_ID = os.environ.get('AI_SERVICE_ID', 'xmglxtv5-ai-service')
    VERSION = 'V5.0.1'
