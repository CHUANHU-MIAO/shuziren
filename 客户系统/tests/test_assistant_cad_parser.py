"""图纸解析增强测试：DXF 实体类型摘要 + 可选 DWG -> DXF 转换入口。

全部使用合成 DXF / 占位 DWG / 临时伪造转换脚本与临时目录，不读取真实 CAD 文件，不连生产。
"""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SAMPLE_DXF_PAIRS = [
    ('0', 'SECTION'), ('2', 'ENTITIES'),
    ('0', 'LINE'), ('8', '0'), ('10', '0.0'), ('20', '0.0'), ('11', '100.0'), ('21', '0.0'),
    ('0', 'LWPOLYLINE'), ('8', '0'), ('90', '3'),
    ('0', 'CIRCLE'), ('8', '0'), ('10', '50.0'), ('20', '50.0'), ('40', '20.0'),
    ('0', 'ARC'), ('8', '0'), ('10', '10.0'), ('20', '10.0'), ('40', '5.0'), ('50', '0.0'), ('51', '90.0'),
    ('0', 'TEXT'), ('8', '0'), ('1', '综合楼一层平面图'),
    ('0', 'MTEXT'), ('8', '0'), ('1', '消防通道净宽不应小于1.1米'), ('3', '第二行说明'),
    ('0', 'DIMENSION'), ('8', '0'), ('1', '标注说明'),
    ('0', 'HATCH'), ('8', '0'), ('2', 'SOLID'),
    ('0', 'INSERT'), ('8', '0'), ('2', '图框'),
    ('0', 'POLYLINE'), ('8', '0'),
    ('0', 'VERTEX'), ('8', '0'),
    ('0', 'VERTEX'), ('8', '0'),
    ('0', 'SEQEND'), ('8', '0'),
    ('0', 'ENDSEC'),
    # OBJECTS 段中的非实体对象不计入 geometry_summary。
    ('0', 'SECTION'), ('2', 'OBJECTS'),
    ('0', 'DICTIONARY'), ('8', '0'),
    ('0', 'ENDSEC'),
    ('0', 'EOF'),
]
SAMPLE_DXF = '\n'.join('%s\n%s' % (code, value) for code, value in SAMPLE_DXF_PAIRS) + '\n'

EXPECTED_GEOMETRY = {
    'LINE': 1,
    'LWPOLYLINE': 1,
    'CIRCLE': 1,
    'ARC': 1,
    'TEXT': 1,
    'MTEXT': 1,
    'DIMENSION': 1,
    'HATCH': 1,
    'INSERT': 1,
    'POLYLINE': 1,
}


class AssistantCadParserTest(unittest.TestCase):

    def setUp(self):
        from web.services import cad_converter
        self.cad_converter = cad_converter
        self._env_backup = {}
        for key in (cad_converter.CONVERTER_ENV, cad_converter.TIMEOUT_ENV):
            self._env_backup[key] = os.environ.get(key)
            os.environ.pop(key, None)
        self._tmp = tempfile.TemporaryDirectory(prefix='xmglxtv5-cad-test-')
        self.tmp = Path(self._tmp.name)
        # 让 cad_converter 的临时目录落在测试目录内，便于断言转换后已清理。
        self._saved_tempdir = tempfile.tempdir
        tempfile.tempdir = str(self.tmp)

    def tearDown(self):
        leftover = list(self.tmp.glob(self.cad_converter.TEMP_DIR_PREFIX + '*'))
        tempfile.tempdir = self._saved_tempdir
        self._tmp.cleanup()
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.assertEqual(leftover, [], '存在未清理的 DWG 转换临时目录')

    def _make_dwg(self, name='合成图纸.dwg'):
        path = self.tmp / name
        path.write_bytes(b'AC1032 binary dwg placeholder')
        return path

    def _write_script(self, name, body):
        path = self.tmp / name
        path.write_text(body, encoding='utf-8')
        return path

    def _use_template(self, script):
        os.environ[self.cad_converter.CONVERTER_ENV] = (
            '"%s" "%s" "{input}" "{output}"' % (sys.executable, script)
        )

    def _write_success_script(self):
        body = '\n'.join([
            'import sys',
            'from pathlib import Path',
            'DXF = %r' % SAMPLE_DXF,
            'source = Path(sys.argv[1])',
            'target = Path(sys.argv[2])',
            'if not source.is_file():',
            '    raise SystemExit(2)',
            "target.write_text(DXF, encoding='utf-8')",
            '',
        ])
        return self._write_script('fake_success_converter.py', body)

    def test_01_dxf_geometry_summary_and_text_backward_compatible(self):
        from web.services.document_parser import parse_file
        dxf = self.tmp / '合成图纸.dxf'
        dxf.write_text(SAMPLE_DXF, encoding='utf-8')
        result = parse_file(dxf, '合成图纸.dxf')
        self.assertEqual(result['parser_type'], 'dxf')
        self.assertFalse(result['needs_ocr'])
        structured = result['structured']
        self.assertEqual(structured['geometry_summary'], EXPECTED_GEOMETRY)
        self.assertEqual(structured['entity_count'], sum(EXPECTED_GEOMETRY.values()))
        self.assertEqual(structured['format'], 'dxf')
        self.assertNotIn('converted_from', structured)
        self.assertEqual(structured['text_entities'], len(result['chunks']))
        self.assertEqual(
            [chunk['location'] for chunk in result['chunks']],
            ['DXF 文本（组码 1）', 'DXF 文本（组码 1）', 'DXF 文本（组码 3）', 'DXF 文本（组码 1）'],
        )
        for expected_text in ('综合楼一层平面图', '消防通道净宽不应小于1.1米', '第二行说明', '标注说明'):
            self.assertIn(expected_text, result['text'])
        self.assertNotIn('AC1032', result['text'])

    def test_02_dwg_without_converter_fails_explicitly(self):
        from web.services.document_parser import parse_file, DocumentParseError
        dwg = self._make_dwg()
        with mock.patch('shutil.which', return_value=None):
            self.assertIsNone(self.cad_converter.convert_dwg_to_dxf(dwg))
            with self.assertRaises(DocumentParseError) as ctx:
                parse_file(dwg, '合成图纸.dwg')
        message = str(ctx.exception)
        self.assertIn('DWG', message)
        self.assertIn('转换', message)
        self.assertIn('DWG_CONVERTER_CMD', message)

    def test_03_dwg_success_via_env_template_parses_and_cleans_temp(self):
        from web.services.document_parser import parse_file
        dwg = self._make_dwg('合成 图纸.dwg')
        script = self._write_success_script()
        self._use_template(script)
        captured = {}
        original = self.cad_converter.convert_dwg_to_dxf

        def spy(path):
            converted = original(path)
            captured['converted'] = converted
            return converted

        with mock.patch.object(self.cad_converter, 'convert_dwg_to_dxf', side_effect=spy):
            result = parse_file(dwg, '合成 图纸.dwg')
        self.assertEqual(result['parser_type'], 'dxf')
        self.assertFalse(result['needs_ocr'])
        structured = result['structured']
        self.assertEqual(structured.get('converted_from'), 'dwg')
        self.assertEqual(structured['geometry_summary'], EXPECTED_GEOMETRY)
        self.assertEqual(structured['entity_count'], sum(EXPECTED_GEOMETRY.values()))
        self.assertIn('综合楼一层平面图', result['text'])
        self.assertIn('第二行说明', result['text'])
        self.assertIsNotNone(captured.get('converted'))
        # parse_file 在返回前清理 cad_converter 创建的临时目录；原 DWG 不受影响。
        self.assertFalse(captured['converted'].exists())
        self.assertFalse(captured['converted'].parent.exists())
        self.assertTrue(dwg.is_file())

    def test_04_conversion_failure_missing_tool_and_timeout_are_explicit(self):
        from web.services.document_parser import parse_file, DocumentParseError
        dwg = self._make_dwg()
        # 转换工具返回非零退出码。
        fail_script = self._write_script('fake_fail_converter.py', 'import sys\nsys.exit(3)\n')
        self._use_template(fail_script)
        with self.assertRaises(self.cad_converter.DwgConversionError) as ctx:
            self.cad_converter.convert_dwg_to_dxf(dwg)
        self.assertIn('返回码 3', str(ctx.exception))
        with self.assertRaises(DocumentParseError) as ctx:
            parse_file(dwg, '合成图纸.dwg')
        message = str(ctx.exception)
        self.assertIn('DWG', message)
        self.assertIn('转换', message)
        self.assertIn('返回码 3', message)
        self.assertEqual(list(self.tmp.glob(self.cad_converter.TEMP_DIR_PREFIX + '*')), [])

        # 转换工具返回 0 但产出空 DXF。
        empty_script = self._write_script(
            'fake_empty_converter.py',
            'import sys\nfrom pathlib import Path\n'
            'Path(sys.argv[2]).write_text("", encoding="utf-8")\n',
        )
        self._use_template(empty_script)
        with self.assertRaises(self.cad_converter.DwgConversionError) as ctx:
            self.cad_converter.convert_dwg_to_dxf(dwg)
        self.assertIn('为空', str(ctx.exception))
        self.assertEqual(list(self.tmp.glob(self.cad_converter.TEMP_DIR_PREFIX + '*')), [])

        # 配置了不存在的转换工具路径。
        os.environ[self.cad_converter.CONVERTER_ENV] = str(self.tmp / 'not-installed-converter.exe')
        with self.assertRaises(DocumentParseError) as ctx:
            parse_file(dwg, '合成图纸.dwg')
        self.assertIn('转换', str(ctx.exception))

        # 命令模板缺少 {output} 占位符时拒绝执行。
        os.environ[self.cad_converter.CONVERTER_ENV] = (
            '"%s" "%s" "{input}"' % (sys.executable, fail_script)
        )
        with self.assertRaises(self.cad_converter.DwgConversionError) as ctx:
            self.cad_converter.convert_dwg_to_dxf(dwg)
        self.assertIn('占位符', str(ctx.exception))

        # 超时路径：子进程被杀掉并清理临时目录，parse_file 仍抛明确的 DocumentParseError。
        slow_script = self._write_script('fake_slow_converter.py', 'import time\ntime.sleep(10)\n')
        self._use_template(slow_script)
        os.environ[self.cad_converter.TIMEOUT_ENV] = '0.3'
        with self.assertRaises(DocumentParseError) as ctx:
            parse_file(dwg, '合成图纸.dwg')
        message = str(ctx.exception)
        self.assertIn('转换', message)
        self.assertIn('超时', message)
        self.assertEqual(list(self.tmp.glob(self.cad_converter.TEMP_DIR_PREFIX + '*')), [])

    def test_05_auto_detected_dwg2dxf_uses_argument_list_without_shell(self):
        dwg = self._make_dwg()
        recorded = {}

        def fake_run(command, **kwargs):
            recorded['command'] = list(command)
            recorded['kwargs'] = kwargs
            target = Path(command[command.index('-o') + 1])
            target.write_text(SAMPLE_DXF, encoding='utf-8')
            return mock.Mock(returncode=0)

        def fake_which(name):
            return r'C:\fake\bin\dwg2dxf.exe' if name == 'dwg2dxf' else None

        with mock.patch.object(self.cad_converter.shutil, 'which', side_effect=fake_which), \
                mock.patch.object(self.cad_converter.subprocess, 'run', side_effect=fake_run):
            converted = self.cad_converter.convert_dwg_to_dxf(dwg)
        try:
            self.assertIsNotNone(converted)
            self.assertEqual(converted.name, 'converted.dxf')
            self.assertTrue(converted.is_file())
            self.assertIsInstance(recorded['command'], list)
            self.assertEqual(recorded['command'][0], r'C:\fake\bin\dwg2dxf.exe')
            self.assertEqual(recorded['command'][1], '-o')
            self.assertTrue(recorded['command'][2].endswith('.dxf'))
            self.assertEqual(recorded['command'][3], str(dwg.resolve()))
            self.assertIs(recorded['kwargs']['shell'], False)
            self.assertEqual(
                recorded['kwargs']['timeout'], self.cad_converter.DEFAULT_TIMEOUT_SECONDS
            )
            self.assertEqual(recorded['kwargs']['cwd'], str(converted.parent))
        finally:
            if converted is not None:
                shutil.rmtree(converted.parent, ignore_errors=True)

    def test_06_auto_detected_oda_converter_uses_isolated_directories(self):
        dwg = self._make_dwg()
        recorded = {}

        def fake_run(command, **kwargs):
            recorded['command'] = list(command)
            input_dir, output_dir = Path(command[1]), Path(command[2])
            self.assertTrue((input_dir / 'source.dwg').is_file())
            self.assertEqual([p.name for p in input_dir.iterdir()], ['source.dwg'])
            (output_dir / 'source.dxf').write_text(SAMPLE_DXF, encoding='utf-8')
            return mock.Mock(returncode=0)

        def fake_which(name):
            if name in ('ODAFileConverter', 'ODAFileConverter.exe'):
                return r'C:\fake\ODAFileConverter.exe'
            return None

        with mock.patch.object(self.cad_converter.shutil, 'which', side_effect=fake_which), \
                mock.patch.object(self.cad_converter.subprocess, 'run', side_effect=fake_run):
            converted = self.cad_converter.convert_dwg_to_dxf(dwg)
        try:
            self.assertIsNotNone(converted)
            self.assertEqual(converted.name, 'source.dxf')
            self.assertTrue(converted.is_file())
            self.assertEqual(
                recorded['command'][3:],
                ['ACAD2018', 'DXF', '0', '1', '*.dwg'],
            )
        finally:
            if converted is not None:
                shutil.rmtree(converted.parent.parent, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
