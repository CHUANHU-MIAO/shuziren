"""阶段 3 收口：引用归一化展示、知识库状态、检索评测记录。不访问 Dify。"""

import datetime
import os
import tempfile
import unittest

from web.ai_models import AiTask
from web.app import create_app
from web.config import Config
from web.extensions import db
from web.models import Project, User
from web.services.ai_task_service import create_task
from web.services.citation_service import (
    knowledge_base_status,
    normalize_citations,
)


class CitationNormalizeTest(unittest.TestCase):
    def test_no_citation_returns_empty_and_honest_note(self):
        result = normalize_citations({'summary': '分析完成', 'result': '一段结论'})
        self.assertFalse(result['has_citations'])
        self.assertEqual(result['items'], [])
        self.assertIn('未包含可解析', result['note'])

    def test_structured_citations_extracted_missing_fields_left_blank(self):
        outputs = {
            'summary': 'ok',
            'citations': [
                {'title': '304号大纲', 'version': '发改投资规〔2023〕304号',
                 'source': '国家发展改革委', 'snippet': '第三章 项目选址'},
                {'name': '某行业标准', 'validity': '现行'},
            ],
        }
        result = normalize_citations(outputs)
        self.assertTrue(result['has_citations'])
        self.assertEqual(len(result['items']), 2)
        first = result['items'][0]
        self.assertEqual(first['title'], '304号大纲')
        self.assertEqual(first['version'], '发改投资规〔2023〕304号')
        self.assertEqual(first['snippet'], '第三章 项目选址')
        # 输出未提供的字段必须留空，不得编造
        self.assertIsNone(first['validity'])
        self.assertIsNone(first['url'])
        second = result['items'][1]
        self.assertEqual(second['validity'], '现行')
        self.assertIsNone(second['version'])

    def test_text_source_not_treated_as_structured_citation(self):
        outputs = {'原文来源': '依据304号大纲编制'}
        result = normalize_citations(outputs)
        # '原文来源' 既是候选结构化键；字符串形式作为文本来源，不作为结构化命中
        self.assertFalse(result['has_citations'])
        self.assertTrue(result['text_sources'])
        self.assertIn('文本形式', result['note'])

    def test_dedup_and_limit(self):
        outputs = {'sources': [
            {'title': 'A', 'version': 'v1'},
            {'title': 'A', 'version': 'v1'},
        ]}
        result = normalize_citations(outputs)
        self.assertEqual(len(result['items']), 1)

    def test_knowledge_base_status_marks_not_hit_and_lookup_channel(self):
        status = knowledge_base_status()
        self.assertEqual(len(status['sources']), 1)
        self.assertFalse(status['sources'][0]['is_hit'])
        self.assertIn('304', status['sources'][0]['version'])
        self.assertEqual(status['policy_standard_lookup']['name'], '工标网（csres.com）')
        self.assertIn('不抓取入库', status['policy_standard_lookup']['role'])


class CitationApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage3-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + os.path.join(cls._tempdir.name, 'cite.db').replace('\\', '/')
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = 'cite-test-secret'
        Config.ADMIN_INITIAL_PASSWORD = 'cite-init-admin-pass'
        Config.AI_TASK_SCHEDULER_ENABLED = False
        cls.app = create_app()
        cls.app.config.update(TESTING=True)
        with cls.app.app_context():
            now = datetime.datetime.utcnow()
            owner = User(username='cite_owner', role='engineer', last_active_time=now)
            owner.set_password('CitePass123!')
            db.session.add(owner)
            db.session.flush()
            project = Project(name='阶段3引用测试项目', user_id=owner.id, is_valid=1)
            db.session.add(project)
            db.session.commit()
            cls.owner_id = owner.id
            cls.project_id = project.id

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
            AiTask.query.delete()
            db.session.commit()
        self.client.post('/auth/login', data={
            'username': 'cite_owner', 'password': 'CitePass123!'
        }, follow_redirects=False)

    def test_task_detail_includes_citations_and_knowledge_base(self):
        import json
        with self.app.app_context():
            task = create_task(
                self.project_id, self.owner_id, '政策与标准研究', '引用展示测试',
                workflow_code='wf-03-policy-standard-research',
            )
            task.status = '已完成'
            task.result_payload = json.dumps({
                'summary': '研究完成',
                'citations': [{'title': '304号大纲', 'version': '发改投资规〔2023〕304号',
                               'source': '国家发展改革委'}],
            }, ensure_ascii=False)
            db.session.commit()
            task_id = task.id

        resp = self.client.get(f'/api/ai/tasks/{task_id}')
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()['data']
        self.assertIn('citations', data)
        self.assertTrue(data['citations']['has_citations'])
        self.assertEqual(data['citations']['items'][0]['title'], '304号大纲')
        self.assertIsNone(data['citations']['items'][0]['snippet'])
        self.assertIn('knowledge_base', data)
        self.assertFalse(data['knowledge_base']['sources'][0]['is_hit'])

    def test_project_detail_has_citation_entry(self):
        with self.app.app_context():
            task = create_task(self.project_id, self.owner_id, '资料分析', '展示引用按钮')
            task_id = task.id
        body = self.client.get(f'/project/detail/{self.project_id}').get_data(as_text=True)
        self.assertIn('引用', body)
        self.assertIn(f'showCitations({task_id})', body)
        self.assertIn('citationPanel', body)


if __name__ == '__main__':
    unittest.main()
