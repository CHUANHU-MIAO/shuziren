"""阶段 7 / F2：「我的工作」（/my_projects）角色化入口回归测试。

覆盖：
1. 工程师：标题「我的工作」、三项概览按全部可见项目统计（不随筛选变化）、
   「继续编制」按更新时间倒序且仅含自己项目内的进行中报告（最多 3 条）、
   待审章节按钮直达首个待审章节（#sec-<id>）、新建项目主行动；
2. 管理员：标题「项目档案」、全部有效项目的统计与最近报告、返回经营总览；
3. 访客：标题「我的项目」、只显示授权项目与项目统计，不出现报告信息、
   新建/继续编制/待审链接、批量上传；
4. 筛选、重复项目视图（只看重复项目 / 重新检测表单）与空状态保留；
5. 模板 / JS / CSS 静态安全约束：无内联脚本与事件、无 innerHTML 拼接，
   保留既有锚点与接口路径、UI-001 设计令牌与响应式规则。

全部使用临时 SQLite、合成用户/项目/报告数据；不读写生产数据库、不访问远程服务。
运行方式（在 客户系统/ 目录）：
    python -m unittest tests.test_stage7_mywork -v
"""

import datetime
import os
import re
import tempfile
import unittest
from pathlib import Path

PASSWORD = 'MyWorkTestPass123!'

WEB_DIR = Path(__file__).resolve().parents[1] / 'web'
TEMPLATE_PATH = WEB_DIR / 'templates' / 'my_projects.html'
JS_PATH = WEB_DIR / 'static' / 'js' / 'my_work.js'
CSS_PATH = WEB_DIR / 'static' / 'css' / 'my_work.css'


class MyWorkPageTest(unittest.TestCase):
    PASSWORD = PASSWORD

    P1_NAME = '甲县综合服务中心项目'
    P2_NAME = '乙县示范项目二期'
    P_INVALID_NAME = '已作废不应显示项目'
    P_OTHER_NAME = '丙区产业园项目'

    R1_NAME = '甲县综合服务中心可行性研究报告'
    R2_NAME = '甲县综合服务中心节能报告'
    R3_NAME = '甲县综合服务中心已完成报告'
    R4_NAME = '乙县示范项目二期可行性研究报告'
    RB_NAME = '丙区产业园节能评估报告'

    @classmethod
    def setUpClass(cls):
        from web.config import Config

        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-mywork-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + os.path.join(cls._tempdir.name, 'mywork.db').replace('\\', '/')
        )
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = 'mywork-test-only-secret'
        Config.ADMIN_INITIAL_PASSWORD = 'mywork-test-initial-admin-pass'
        Config.AI_TASK_SCHEDULER_ENABLED = False

        from web.app import create_app
        from web.extensions import db
        from web.models import Project, User

        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        with cls.app.app_context():
            now = datetime.datetime.utcnow()
            users = {}
            for key, role in (
                ('eng', 'engineer'),
                ('other', 'engineer'),
                ('empty', 'engineer'),
                ('admin', 'admin'),
                ('visitor', 'visitor'),
            ):
                user = User(username='mw_%s' % key, role=role, last_active_time=now)
                user.set_password(cls.PASSWORD)
                db.session.add(user)
                users[key] = user
            db.session.flush()

            p1 = Project(
                name=cls.P1_NAME, user_id=users['eng'].id, is_valid=1, author='mw_eng',
                service_content='可行性研究报告', owner='甲县业主单位',
                start_date=datetime.date(2025, 5, 10), total_investment=1200,
                payment_settlement_status='已结提成',
            )
            p2 = Project(
                name=cls.P2_NAME, user_id=users['eng'].id, is_valid=1, author='mw_eng',
                service_content='可行性研究报告', owner='乙县业主单位',
                start_date=datetime.date(2026, 3, 15), total_investment=560,
                payment_settlement_status='未结提成',
            )
            # 与 p2 同名同服务内容：工程师 eng 视角的重复项目（p1 名称不同，不算重复）
            pdup = Project(
                name=cls.P2_NAME, user_id=users['eng'].id, is_valid=1, author='mw_eng',
                service_content='可行性研究报告', owner='乙县业主单位',
                start_date=datetime.date(2026, 4, 1), total_investment=580,
                payment_settlement_status='未结提成',
            )
            p_invalid = Project(
                name=cls.P_INVALID_NAME, user_id=users['eng'].id, is_valid=0, author='mw_eng',
                service_content='可行性研究报告', start_date=datetime.date(2026, 6, 1),
            )
            p_other = Project(
                name=cls.P_OTHER_NAME, user_id=users['other'].id, is_valid=1, author='mw_other',
                service_content='节能报告', owner='丙区业主单位',
                start_date=datetime.date(2026, 2, 1), total_investment=800,
                payment_settlement_status='未结提成',
            )
            db.session.add_all([p1, p2, pdup, p_invalid, p_other])
            db.session.flush()
            users['visitor'].visitor_projects_rel = [p1]
            db.session.commit()

            from web.services import report_service

            def create_report(project, name, creator_key):
                report, _sections = report_service.create_report(
                    project.id, {'report_name': name}, created_by=users[creator_key].id)
                return report

            r1 = create_report(p1, cls.R1_NAME, 'eng')
            r2 = create_report(p1, cls.R2_NAME, 'eng')
            r3 = create_report(p1, cls.R3_NAME, 'eng')
            r4 = create_report(p2, cls.R4_NAME, 'eng')
            rb = create_report(p_other, cls.RB_NAME, 'other')

            def first_leaf(report_id):
                tree = report_service.section_tree(report_id)
                return tree[0]['children'][0]['id']

            # 叶子章节：待编制 → 编制中 → 待人工审核（走状态机合法流转）
            s1 = first_leaf(r1.id)
            report_service.change_section_status(s1, '编制中')
            report_service.change_section_status(s1, '待人工审核')

            s4 = first_leaf(r4.id)
            report_service.change_section_status(s4, '编制中')
            report_service.change_section_status(s4, '待人工审核')

            sb = first_leaf(rb.id)
            report_service.change_section_status(sb, '编制中')
            report_service.change_section_status(sb, '待人工审核')

            # r2 报告状态改为编制中（合法流转），r3 用于验证「已完成」被排除
            report_service.change_report_status(r2.id, '编制中')
            done = report_service.get_report_or_error(r3.id)
            done.report_status = '已完成'
            db.session.commit()

            # 固定更新时间，验证排序与展示格式
            updated = {
                r1.id: datetime.datetime(2026, 12, 20, 9, 30),
                r2.id: datetime.datetime(2026, 12, 21, 10, 45),
                r3.id: datetime.datetime(2026, 12, 22, 8, 0),
                r4.id: datetime.datetime(2026, 12, 19, 16, 5),
                rb.id: datetime.datetime(2026, 12, 22, 23, 59),
            }
            for rid, ts in updated.items():
                report_service.get_report_or_error(rid).updated_at = ts
            db.session.commit()

            cls.ids = {
                'users': {key: user.id for key, user in users.items()},
                'p1': p1.id, 'p2': p2.id, 'pdup': pdup.id,
                'p_other': p_other.id,
                'r1': r1.id, 'r2': r2.id, 'r3': r3.id, 'r4': r4.id, 'rb': rb.id,
                's1': s1, 's4': s4, 'sb': sb,
            }

    @classmethod
    def tearDownClass(cls):
        from web.config import Config
        from web.extensions import db
        with cls.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        for key, value in cls._config_backup.items():
            setattr(Config, key, value)
        cls._tempdir.cleanup()

    # ---------- 辅助 ----------

    def _login_client(self, key):
        client = self.app.test_client()
        resp = client.post('/auth/login', data={
            'username': 'mw_%s' % key, 'password': self.PASSWORD,
        }, follow_redirects=False)
        self.assertEqual(resp.status_code, 302, '登录失败：%s' % key)
        return client

    def _get_page(self, key, query=''):
        client = self._login_client(key)
        resp = client.get('/my_projects' + query)
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        resp.close()
        return html

    def _main_tbody(self, html):
        start = html.index('id="myProjectTbody"')
        end = html.index('</tbody>', start)
        return html[start:end]

    def _report_link(self, project_key, report_key):
        return '/project/%d/report/%d' % (self.ids[project_key], self.ids[report_key])

    # ---------- 工程师 ----------

    def test_engineer_my_work_overview_and_continue_links(self):
        html = self._get_page('eng')

        self.assertIn('<title>我的工作</title>', html)
        self.assertIn('<h1 class="mw-title">我的工作</h1>', html)
        self.assertIn('data-role="engineer"', html)
        self.assertIn('先看今天该推进什么，再查全部项目档案', html)

        # 概览：3 个有效项目（作废项目不计）；进行中报告 r1/r2/r4（已完成 r3 不计）；
        # 待审章节 s1/s4（别的工程师项目的 sb 不计）
        self.assertIn('data-stat="projects_total">3<', html)
        self.assertIn('data-stat="ongoing_reports_total">3<', html)
        self.assertIn('data-stat="pending_review_sections_total">2<', html)
        self.assertIn('待我审核', html)
        self.assertIn('去审核 2 章', html)
        pending_href = 'href="/project/%d/report/%d#sec-%d"' % (
            self.ids['p1'], self.ids['r1'], self.ids['s1'])
        self.assertIn(pending_href, html)
        self.assertNotIn('暂无待审章节', html)

        # 继续编制：最多 3 条，按更新时间倒序 r2 → r1 → r4
        link_r2 = 'href="%s"' % self._report_link('p1', 'r2')
        link_r1 = 'href="%s"' % self._report_link('p1', 'r1')
        link_r4 = 'href="%s"' % self._report_link('p2', 'r4')
        for link in (link_r2, link_r1, link_r4):
            self.assertIn(link, html)
        self.assertLess(html.index(link_r2), html.index(link_r1))
        self.assertLess(html.index(link_r1), html.index(link_r4))
        self.assertIn('继续编制', html)
        self.assertIn('data-status="编制中"', html)
        self.assertIn('2026-12-21 10:45', html)
        self.assertIn('2026-12-20 09:30', html)
        self.assertIn('2026-12-19 16:05', html)

        # 已完成报告、别的工程师的项目/报告均不出现
        self.assertNotIn('href="%s"' % self._report_link('p1', 'r3'), html)
        self.assertNotIn('href="%s"' % self._report_link('p_other', 'rb'), html)
        self.assertNotIn(self.R3_NAME, html)
        self.assertNotIn(self.RB_NAME, html)
        self.assertNotIn(self.P_OTHER_NAME, html)
        self.assertNotIn(self.P_INVALID_NAME, html)

        # 主行动与工作台入口
        self.assertIn('href="/project/add"', html)
        self.assertIn('新建项目', html)
        self.assertIn('href="/project/detail/%d#reportCard"' % self.ids['p1'], html)
        self.assertIn('href="/project/edit/%d"' % self.ids['p1'], html)
        self.assertIn('href="/project/%d/investment"' % self.ids['p1'], html)
        self.assertIn('href="/project/%d/energy"' % self.ids['p1'], html)
        self.assertIn('href="/project/%d/finance"' % self.ids['p1'], html)

        # 不再出现旧的「返回首页」到落地页 / 的链接
        self.assertNotIn('返回首页', html)
        self.assertNotIn('href="/"', html)

    # ---------- 管理员 ----------

    def test_admin_sees_all_valid_projects_and_reports(self):
        html = self._get_page('admin')

        self.assertIn('<title>项目档案</title>', html)
        self.assertIn('<h1 class="mw-title">项目档案</h1>', html)
        self.assertIn('data-role="admin"', html)
        self.assertIn('全部项目档案与经营数据入口', html)

        # 全部有效项目：p1、p2、pdup、p_other（作废项目不计）
        self.assertIn('data-stat="projects_total">4<', html)
        # 进行中报告：r1、r2、r4、rb（r3 已完成不计）
        self.assertIn('data-stat="ongoing_reports_total">4<', html)
        # 待审章节：s1、s4、sb
        self.assertIn('data-stat="pending_review_sections_total">3<', html)
        self.assertIn('待审核章节', html)
        self.assertIn('去审核 3 章', html)
        self.assertIn('href="/project/%d/report/%d#sec-%d"' % (
            self.ids['p1'], self.ids['r1'], self.ids['s1']), html)

        # 最近 3 条进行中报告：rb（12-22 23:59）→ r2（12-21 10:45）→ r1（12-20 09:30）
        link_rb = 'href="%s"' % self._report_link('p_other', 'rb')
        link_r2 = 'href="%s"' % self._report_link('p1', 'r2')
        link_r1 = 'href="%s"' % self._report_link('p1', 'r1')
        for link in (link_rb, link_r2, link_r1):
            self.assertIn(link, html)
        self.assertLess(html.index(link_rb), html.index(link_r2))
        self.assertLess(html.index(link_r2), html.index(link_r1))
        self.assertIn('2026-12-22 23:59', html)
        self.assertIn(self.RB_NAME, html)
        # 第 4 条进行中报告（r4，12-19）超出最近 3 条，不进入继续编制
        self.assertNotIn('href="%s"' % self._report_link('p2', 'r4'), html)
        self.assertNotIn(self.R4_NAME, html)
        # 已完成报告不出现
        self.assertNotIn('href="%s"' % self._report_link('p1', 'r3'), html)
        self.assertNotIn(self.R3_NAME, html)

        self.assertIn(self.P_OTHER_NAME, html)
        self.assertIn(self.P2_NAME, html)
        self.assertNotIn(self.P_INVALID_NAME, html)
        self.assertIn('返回经营总览', html)
        self.assertIn('href="/home"', html)
        self.assertIn('href="/project/add"', html)
        self.assertNotIn('返回首页', html)
        self.assertNotIn('href="/"', html)

    # ---------- 访客 ----------

    def test_visitor_only_sees_authorized_projects_without_report_info(self):
        html = self._get_page('visitor')

        self.assertIn('<title>我的项目</title>', html)
        self.assertIn('<h1 class="mw-title">我的项目</h1>', html)
        self.assertIn('data-role="visitor"', html)
        self.assertIn('仅显示已授权项目', html)
        self.assertIn('data-stat="projects_total">1<', html)

        # 只见授权项目 p1，不见其他项目与作废项目
        self.assertIn(self.P1_NAME, html)
        for forbidden in (self.P2_NAME, self.P_OTHER_NAME, self.P_INVALID_NAME):
            self.assertNotIn(forbidden, html)
        tbody = self._main_tbody(html)
        self.assertIn(self.P1_NAME, tbody)
        self.assertNotIn(self.P2_NAME, tbody)

        # 不泄露报告信息与待审入口
        for report_name in (self.R1_NAME, self.R2_NAME, self.R3_NAME, self.R4_NAME, self.RB_NAME):
            self.assertNotIn(report_name, html)
        for project_key, report_key in (
            ('p1', 'r1'), ('p1', 'r2'), ('p1', 'r3'), ('p2', 'r4'), ('p_other', 'rb'),
        ):
            self.assertNotIn(self._report_link(project_key, report_key), html)
        for forbidden in ('#sec-', '继续编制', '去审核', '新建项目', '批量上传',
                          '进行中报告', '待我审核', '待审核章节'):
            self.assertNotIn(forbidden, html, forbidden)
        self.assertNotIn('data-stat="ongoing_reports_total"', html)
        self.assertNotIn('data-stat="pending_review_sections_total"', html)
        self.assertNotIn('id="batchUploadInput"', html)
        self.assertNotIn('id="mySettlement"', html)

        # 授权项目的详情入口与原有导出仍保留
        self.assertIn('href="/project/detail/%d#reportCard"' % self.ids['p1'], html)
        self.assertIn('href="/export_my_projects"', html)
        self.assertIn('导出Excel', html)

    # ---------- 筛选 / 重复项目 / 空状态 ----------

    def test_filter_changes_list_only_and_keeps_overview(self):
        html = self._get_page('eng', '?year=2025')

        # 概览按全部可见项目统计，不随筛选变化
        self.assertIn('data-stat="projects_total">3<', html)
        self.assertIn('data-stat="ongoing_reports_total">3<', html)
        self.assertIn('data-stat="pending_review_sections_total">2<', html)

        # 列表只剩 2025 年开始的 p1
        self.assertIn('id="myStatsBadge">共 1 个项目<', html)
        tbody = self._main_tbody(html)
        self.assertIn(self.P1_NAME, tbody)
        self.assertNotIn(self.P2_NAME, tbody)
        self.assertNotIn(self.P_INVALID_NAME, tbody)
        self.assertIn('id="myCountText">1<', html)
        self.assertIn('2025年', html)
        self.assertNotIn('id="myFilterInfo" hidden', html)
        self.assertIn('href="/export_my_projects?year=2025"', html)
        # 原有筛选/分页/上传/导出控件锚点仍在
        for anchor in ('id="myFilterBtn"', 'id="myResetBtn"', 'id="myTableArea"',
                       'id="myProjectTbody"', 'id="batchUploadInput"', 'id="myPagination"'):
            self.assertIn(anchor, html, anchor)

    def test_duplicate_warning_and_show_duplicates_view_retained(self):
        # 默认视图：提醒卡存在但明细折叠，保留「只看重复项目」
        html = self._get_page('eng')
        self.assertIn('id="dupWarningCard"', html)
        self.assertIn('只看重复项目', html)
        self.assertIn('class="mw-dup-card__body d-none" id="dupDetail"', html)
        self.assertIn('id="myDupToggle"', html)

        # show_duplicates=1：只展示重复组内项目，保留重新检测表单
        dup_html = self._get_page('eng', '?show_duplicates=1')
        self.assertIn('id="dupWarningCard"', dup_html)
        self.assertIn('修正完成，重新检测', dup_html)
        self.assertIn('action="/my_projects/recheck"', dup_html)
        self.assertIn('返回全部项目', dup_html)
        self.assertIn('show_duplicates=0', dup_html)
        self.assertIn('class="mw-dup-card__body" id="dupDetail"', dup_html)

        tbody = self._main_tbody(dup_html)
        self.assertNotIn(self.P1_NAME, tbody)
        self.assertNotIn(self.P_INVALID_NAME, tbody)
        # p2 与 pdup 同名：主表里应出现两条
        self.assertGreaterEqual(tbody.count(self.P2_NAME), 2)
        # 概览仍按全部可见项目统计
        self.assertIn('data-stat="projects_total">3<', dup_html)
        self.assertIn('data-stat="ongoing_reports_total">3<', dup_html)

        # 重新检测提交仍走原 POST 路由（存在重复时回到重复视图）
        client = self._login_client('eng')
        resp = client.post('/my_projects/recheck', data={
            'year': 'all', 'month': 'all', 'settlement': 'all',
        }, follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/my_projects?', resp.headers['Location'])
        self.assertIn('show_duplicates=1', resp.headers['Location'])

    def test_engineer_without_projects_gets_empty_states(self):
        html = self._get_page('empty')

        self.assertIn('<h1 class="mw-title">我的工作</h1>', html)
        self.assertIn('data-stat="projects_total">0<', html)
        self.assertIn('data-stat="ongoing_reports_total">0<', html)
        self.assertIn('data-stat="pending_review_sections_total">0<', html)
        self.assertIn('暂无待审章节', html)

        # 继续编制空状态：无项目时给「新建第一个项目」，不给 #myTableArea 锚点
        self.assertIn('还没有进行中的报告', html)
        self.assertIn('进入项目工作台，在报告编制区创建或继续', html)
        self.assertIn('新建第一个项目', html)
        self.assertNotIn('查看我的项目', html)
        self.assertNotIn('href="#myTableArea"', html)

        # 列表空状态：无筛选时显示「还没有项目」，不显示筛选无结果块
        self.assertIn('id="myEmptyNone"', html)
        self.assertNotIn('id="myEmptyNone" hidden', html)
        self.assertIn('id="myEmptyFiltered" hidden', html)
        self.assertIn('立即创建项目', html)

    def test_filtered_empty_list_has_reset_and_create_actions(self):
        html = self._get_page('eng', '?year=2024')

        self.assertIn('id="myStatsBadge">共 0 个项目<', html)
        self.assertIn('id="myEmptyFiltered"', html)
        self.assertNotIn('id="myEmptyFiltered" hidden', html)
        self.assertIn('id="myEmptyNone" hidden', html)  # 无结果块可见，默认空状态隐藏
        self.assertIn('未找到符合条件的项目', html)
        self.assertIn('重置筛选', html)
        # 概览仍按全部可见项目
        self.assertIn('data-stat="projects_total">3<', html)

    def test_my_projects_requires_login(self):
        client = self.app.test_client()
        resp = client.get('/my_projects', follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/auth/login', resp.headers['Location'])

    # ---------- 模板 / JS / CSS 静态检查 ----------

    def test_template_has_no_inline_script_or_unsafe_rendering(self):
        template = TEMPLATE_PATH.read_text(encoding='utf-8')

        self.assertIn('{% extends "base.html" %}', template)
        self.assertIn("filename='css/my_work.css'", template)
        self.assertIn("filename='js/my_work.js'", template)
        self.assertNotIn('<style', template.lower())

        # 所有 script 标签必须带 src（外链），移除后不得残留内联脚本块
        script_tags = re.findall(r'<script\b[^>]*>', template, flags=re.IGNORECASE)
        self.assertTrue(script_tags, '模板应通过外链加载 my_work.js')
        for tag in script_tags:
            self.assertIn('src=', tag)
        stripped = re.sub(r'<script\b[^>]*>\s*</script>', '', template, flags=re.IGNORECASE)
        self.assertNotIn('<script', stripped.lower())

        for forbidden in ('innerHTML', 'outerHTML', 'document.write', 'insertAdjacentHTML',
                          'onclick=', 'onsubmit=', 'onchange=', 'oninput=', 'onerror=', 'onload=',
                          'javascript:'):
            self.assertNotIn(forbidden, template, forbidden)
        self.assertNotIn('http://', template)
        self.assertNotIn('https://', template)

        # 保留的原有锚点与 form 字段名
        for anchor in (
            'id="myFilterBtn"', 'id="myResetBtn"', 'id="myTableArea"', 'id="myProjectTbody"',
            'id="batchUploadInput"', 'id="myBatchUploadBtn"', 'id="myStatsBadge"',
            'id="myFilterInfo"', 'id="myCountText"', 'id="myYear"', 'id="myMonth"',
            'id="mySettlement"', 'id="myFilterForm"', 'id="myExportLink"',
            'id="myPagination"', 'id="dupWarningCard"', 'id="dupDetail"',
            'id="myDupToggle"', 'id="myEmptyFiltered"', 'id="myEmptyNone"',
            'id="myWorkPage"', 'name="year"', 'name="month"', 'name="settlement"',
            'name="id"', 'action="/project/delete"', 'href="/project/add"',
        ):
            self.assertIn(anchor, template, anchor)

    def test_my_work_js_is_dom_safe_and_uses_existing_endpoints(self):
        js = JS_PATH.read_text(encoding='utf-8')

        for forbidden in ('innerHTML', 'outerHTML', 'document.write', 'insertAdjacentHTML',
                          'eval(', 'new Function', 'javascript:'):
            self.assertNotIn(forbidden, js, forbidden)

        for keyword in (
            '/api/projects/search', '/project/batch_upload', '/export_my_projects',
            'context', 'per_page', 'page', "append('file'", 'FormData',
            'myProjectTbody', 'myFilterForm', 'myFilterBtn', 'myResetBtn',
            'myWorkPage', 'myStatsBadge', 'myFilterInfo', 'myCountText', 'myPagination',
            'batchUploadInput', 'export_my_projects', 'pushState', 'popstate',
            'createElement', 'textContent', 'appendChild',
            'doMySearch', 'renderMyRows', 'renderPagination', 'showToast',
            'UI.toast', 'UI.busy', 'UI.confirm',
        ):
            self.assertIn(keyword, js, keyword)

    def test_my_work_css_tokens_responsive_and_local_fonts(self):
        css = CSS_PATH.read_text(encoding='utf-8')

        for token in ('#1E3A5F', '#2563EB', '#059669', '#F8FAFC', '#FFFFFF',
                      '#0F172A', '#475569', '#E4E7EB', '#DC2626'):
            self.assertIn(token, css, token)

        self.assertIn('"Noto Sans SC", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif', css)
        self.assertIn('.mw-page', css)
        self.assertIn('overflow-x: auto', css)
        self.assertIn('@media (max-width: 900px)', css)
        self.assertIn('@media (max-width: 600px)', css)
        self.assertIn('@media (max-width: 390px)', css)
        self.assertIn('prefers-reduced-motion', css)
        self.assertIn(':focus-visible', css)

        for forbidden in ('fonts.googleapis.com', 'fonts.gstatic.com', '@import',
                          'http://', 'https://'):
            self.assertNotIn(forbidden, css, forbidden)


if __name__ == '__main__':
    unittest.main()
