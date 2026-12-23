"""R1 文件访问权限回归测试（临时数据库与临时上传目录）。"""

import datetime
import io
import os
import tempfile
import unittest

from web.app import create_app
from web.config import Config
from web.extensions import db
from web.models import Attachment, Log, Project, User


class FileAccessTest(unittest.TestCase):
    PASSWORD = 'TestPass123!'

    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-r1-')
        cls._config_backup = {
            'BASEDIR': Config.BASEDIR,
            'SQLALCHEMY_DATABASE_URI': Config.SQLALCHEMY_DATABASE_URI,
            'UPLOAD_FOLDER': Config.UPLOAD_FOLDER,
            'STANDARD_FILES_FOLDER': Config.STANDARD_FILES_FOLDER,
            'SECRET_KEY': Config.SECRET_KEY,
            'ADMIN_INITIAL_PASSWORD': Config.ADMIN_INITIAL_PASSWORD,
        }
        Config.BASEDIR = cls._tempdir.name
        test_db = os.path.join(cls._tempdir.name, 'r1.db').replace('\\', '/')
        Config.SQLALCHEMY_DATABASE_URI = f'sqlite:///{test_db}'
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = 'r1-test-secret'
        Config.ADMIN_INITIAL_PASSWORD = 'r1-init-admin-pass'
        Config.AI_TASK_SCHEDULER_ENABLED = False

        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        now = datetime.datetime.utcnow()
        with cls.app.app_context():
            owner = User(username='eng_owner', role='engineer', last_active_time=now)
            owner.set_password(cls.PASSWORD)
            other = User(username='eng_other', role='engineer', last_active_time=now)
            other.set_password(cls.PASSWORD)
            visitor_ok = User(username='visitor_ok', role='visitor', last_active_time=now)
            visitor_ok.set_password(cls.PASSWORD)
            visitor_no = User(username='visitor_no', role='visitor', last_active_time=now)
            visitor_no.set_password(cls.PASSWORD)
            admin_user = User(username='admin_ok', role='admin', last_active_time=now)
            admin_user.set_password(cls.PASSWORD)
            db.session.add_all([owner, other, visitor_ok, visitor_no, admin_user])
            db.session.flush()

            project_a = Project(name='R1 测试项目 A', user_id=owner.id, is_valid=1)
            project_b = Project(name='R1 测试项目 B', user_id=owner.id, is_valid=1)
            db.session.add_all([project_a, project_b])
            db.session.flush()
            visitor_ok.visitor_projects_rel = [project_a]
            db.session.commit()

            cls.project_a_id = project_a.id
            cls.project_b_id = project_b.id

        cls._make_file(cls.project_a_id, 'contract.txt', b'contract a')
        cls._make_file(cls.project_b_id, 'secret.txt', b'secret b')

    @classmethod
    def tearDownClass(cls):
        with cls.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        for key, value in cls._config_backup.items():
            setattr(Config, key, value)
        cls._tempdir.cleanup()

    @classmethod
    def _make_file(cls, project_id, filename, content=b'file'):
        folder = os.path.join(Config.UPLOAD_FOLDER, str(project_id))
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, filename)
        with open(path, 'wb') as handle:
            handle.write(content)
        with cls.app.app_context():
            attachment = Attachment(
                project_id=project_id,
                filename=filename,
                save_name=filename,
                file_type='contract',
                upload_user='test',
            )
            db.session.add(attachment)
            db.session.commit()
        return path

    def setUp(self):
        self.client = self.app.test_client()

    def _login(self, username):
        # F2 角色落地：管理员 /home，项目负责人与访客 /my_projects
        with self.app.app_context():
            user = User.query.filter_by(username=username).first()
            self.assertIsNotNone(user, username)
            expected_landing = '/home' if user.role == 'admin' else '/my_projects'
        response = self.client.post(
            '/auth/login',
            data={'username': username, 'password': self.PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            response.headers['Location'].endswith(expected_landing),
            response.headers.get('Location'),
        )

    def test_anonymous_download_redirects_to_login(self):
        response = self.client.get(f'/files/download/{self.project_a_id}/contract.txt')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/auth/login', response.headers['Location'])

    def test_authorized_visitor_can_download(self):
        self._login('visitor_ok')
        response = self.client.get(f'/files/download/{self.project_a_id}/contract.txt')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b'contract a')
        with self.app.app_context():
            logged = Log.query.filter_by(
                project_id=self.project_a_id,
                content='下载了文件: contract.txt',
            ).first()
            self.assertIsNotNone(logged)
            self.assertEqual(logged.user, 'visitor_ok')

    def test_visitor_cannot_access_unauthorized_project(self):
        self._login('visitor_ok')
        download = self.client.get(f'/files/download/{self.project_b_id}/secret.txt')
        self.assertEqual(download.status_code, 403)
        viewer = self.client.get(f'/files/{self.project_b_id}')
        self.assertEqual(viewer.status_code, 403)

    def test_visitor_cannot_upload_or_delete(self):
        self._login('visitor_ok')
        upload = self.client.post(
            f'/files/upload/{self.project_a_id}',
            data={'files': (io.BytesIO(b'visitor upload'), 'visitor-upload.txt')},
            content_type='multipart/form-data',
        )
        self.assertEqual(upload.status_code, 403)
        delete = self.client.post(
            f'/files/delete/{self.project_a_id}/contract.txt'
        )
        self.assertEqual(delete.status_code, 403)
        self.assertTrue(
            os.path.exists(os.path.join(Config.UPLOAD_FOLDER, str(self.project_a_id), 'contract.txt'))
        )

    def test_engineer_can_download_other_project_files(self):
        self._login('eng_other')
        response = self.client.get(f'/files/download/{self.project_a_id}/contract.txt')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b'contract a')

    def test_only_project_owner_or_admin_can_delete(self):
        path = self._make_file(self.project_a_id, 'delete-owner.txt', b'delete me')
        self._login('eng_other')
        denied = self.client.post(
            f'/files/delete/{self.project_a_id}/delete-owner.txt'
        )
        self.assertEqual(denied.status_code, 403)
        self.assertTrue(os.path.exists(path))

        self._login('eng_owner')
        allowed = self.client.post(
            f'/files/delete/{self.project_a_id}/delete-owner.txt'
        )
        self.assertEqual(allowed.status_code, 302)
        self.assertFalse(os.path.exists(path))

    def test_admin_can_download_any_project_file(self):
        self._login('admin_ok')
        response = self.client.get(f'/files/download/{self.project_b_id}/secret.txt')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b'secret b')


if __name__ == '__main__':
    unittest.main()
