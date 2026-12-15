"""Web 最小冒烟测试基线（阶段 0）。

只使用临时 SQLite 数据库和临时上传目录，不读写生产 instance/system.db 与真实文件。
运行方式（在 客户系统/ 目录）：
    python -m unittest discover -s tests -p "test_*.py" -v
"""

import os
import tempfile
import unittest

from web.app import create_app
from web.config import Config
from web.extensions import db
from web.models import User


class WebSmokeTest(unittest.TestCase):
    INITIAL_ADMIN_PASSWORD = 'smoke-initial-password'
    NEW_ADMIN_PASSWORD = 'smoke-new-password'

    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-smoke-')
        cls._config_backup = {
            'BASEDIR': Config.BASEDIR,
            'SQLALCHEMY_DATABASE_URI': Config.SQLALCHEMY_DATABASE_URI,
            'UPLOAD_FOLDER': Config.UPLOAD_FOLDER,
            'STANDARD_FILES_FOLDER': Config.STANDARD_FILES_FOLDER,
            'SECRET_KEY': Config.SECRET_KEY,
            'ADMIN_INITIAL_PASSWORD': Config.ADMIN_INITIAL_PASSWORD,
        }

        Config.BASEDIR = cls._tempdir.name
        test_db = os.path.join(cls._tempdir.name, 'smoke.db').replace('\\', '/')
        Config.SQLALCHEMY_DATABASE_URI = f'sqlite:///{test_db}'
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = 'smoke-test-only-secret'
        Config.ADMIN_INITIAL_PASSWORD = cls.INITIAL_ADMIN_PASSWORD
        Config.AI_TASK_SCHEDULER_ENABLED = False

        cls.app = create_app()
        cls.app.config.update(TESTING=True)

    @classmethod
    def tearDownClass(cls):
        with cls.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

        for key, value in cls._config_backup.items():
            setattr(Config, key, value)
        cls._tempdir.cleanup()

    def setUp(self):
        self.client = self.app.test_client()
        with self.app.app_context():
            admin = User.query.filter_by(username='admin').first()
            admin.set_password(self.INITIAL_ADMIN_PASSWORD)
            admin.last_active_time = None
            db.session.commit()

    def test_login_page_renders(self):
        response = self.client.get('/auth/login')
        self.assertEqual(response.status_code, 200)

    def test_protected_home_redirects_to_login(self):
        response = self.client.get('/home')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/auth/login', response.headers['Location'])

    def test_bootstrap_admin_must_change_password_then_can_open_home(self):
        response = self.client.post(
            '/auth/login',
            data={'username': 'admin', 'password': self.INITIAL_ADMIN_PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers['Location'].endswith('/auth/change_password'))

        blocked_home = self.client.get('/home')
        self.assertEqual(blocked_home.status_code, 302)
        self.assertIn('/auth/change_password', blocked_home.headers['Location'])

        changed = self.client.post(
            '/auth/change_password',
            data={
                'old_password': self.INITIAL_ADMIN_PASSWORD,
                'new_password': self.NEW_ADMIN_PASSWORD,
                'confirm_password': self.NEW_ADMIN_PASSWORD,
            },
            follow_redirects=False,
        )
        self.assertEqual(changed.status_code, 302)
        self.assertTrue(changed.headers['Location'].endswith('/home'))

        home = self.client.get('/home')
        self.assertEqual(home.status_code, 200)

    def test_legacy_default_admin_password_is_rejected(self):
        response = self.client.post(
            '/auth/login',
            data={'username': 'admin', 'password': 'admin123'},
        )
        self.assertEqual(response.status_code, 200)

    def test_missing_secret_key_refuses_start(self):
        original = Config.SECRET_KEY
        Config.SECRET_KEY = None
        try:
            with self.assertRaises(RuntimeError):
                create_app()
        finally:
            Config.SECRET_KEY = original


if __name__ == '__main__':
    unittest.main()
