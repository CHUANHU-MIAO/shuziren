"""阶段 2：项目资料解析（Word/PDF/Excel/文本）。

解析只读取 Attachment 对应的原文件，不修改或覆盖原文件。
图片、扫描 PDF 以及无可用文本的 PDF 会返回 needs_ocr=True，由调用方记录为待 OCR。
"""

import csv
import io
import os
import re
import shutil
from pathlib import Path


PARSER_VERSION = '1'
_IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff', '.webp'}
_TEXT_EXTENSIONS = {'.txt', '.md', '.csv', '.json', '.log', '.xml'}


class DocumentParseError(Exception):
    pass


def _cell_text(value):
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _make_result(parser_type, *, page_count=None, needs_ocr=False, text='', chunks=None, structured=None):
    return {
        'parser_type': parser_type,
        'parser_version': PARSER_VERSION,
        'page_count': page_count,
        'needs_ocr': bool(needs_ocr),
        'text': text,
        'chunks': chunks or [],
        'structured': structured or {},
    }


def _configure_ocr(pytesseract):
    """读取服务端 OCR 配置；Windows 默认路径仅作本机自动发现。"""
    command = os.environ.get('TESSERACT_CMD')
    if not command and os.name == 'nt':
        candidate = r'C:\Program Files\Tesseract-OCR\tesseract.exe'
        if os.path.isfile(candidate):
            command = candidate
    if command:
        pytesseract.pytesseract.tesseract_cmd = command
    tessdata_dir = os.environ.get('TESSERACT_TESSDATA_DIR')
    lang = os.environ.get('TESSERACT_LANG', 'chi_sim+eng')
    config = f'--tessdata-dir {tessdata_dir}' if tessdata_dir else ''
    return lang, config


def _ocr_confidence(image, lang, config):
    """尽量从 Tesseract 取逐词置信度，返回 (平均, 最小)。不可用返回 (None, None)。

    置信度只作参考信号写入解析元数据，不影响 needs_ocr 判定，也不冒充识别准确度承诺。
    """
    try:
        import pytesseract

        data = pytesseract.image_to_data(
            image, lang=lang, config=config, output_type=pytesseract.Output.DICT
        )
        values = []
        for raw in data.get('conf', []):
            try:
                confidence = float(raw)
            except (TypeError, ValueError):
                continue
            if confidence >= 0:
                values.append(confidence)
        if not values:
            return None, None
        return round(sum(values) / len(values), 2), round(min(values), 2)
    except Exception:
        return None, None


def _summarize_ocr_confidence(confidence_out_list):
    """汇总多页 OCR 置信度：平均取各页平均值的均值，最小取全局最小。"""
    avgs = [item.get('ocr_confidence_avg') for item in confidence_out_list if item.get('ocr_confidence_avg') is not None]
    mins = [item.get('ocr_confidence_min') for item in confidence_out_list if item.get('ocr_confidence_min') is not None]
    return {
        'avg': round(sum(avgs) / len(avgs), 2) if avgs else None,
        'min': round(min(mins), 2) if mins else None,
    }


def _ocr_pil_image(image, confidence_out=None):
    try:
        import pytesseract
    except ImportError:
        return ''
    try:
        lang, config = _configure_ocr(pytesseract)
        text = pytesseract.image_to_string(image, lang=lang, config=config).strip()
        if confidence_out is not None:
            avg, minimum = _ocr_confidence(image, lang, config)
            confidence_out.update({'ocr_confidence_avg': avg, 'ocr_confidence_min': minimum})
        return text
    except Exception:
        return ''


def _parse_docx(path):
    try:
        from docx import Document
    except ImportError as error:
        raise DocumentParseError('缺少 python-docx，无法解析 Word') from error
    document = Document(str(path))
    chunks = []
    paragraphs = []
    outline = []
    for index, paragraph in enumerate(document.paragraphs, start=1):
        text = paragraph.text.strip()
        if not text:
            continue
        location = f'段落 {index}'
        style_name = paragraph.style.name if paragraph.style else ''
        heading_level = None
        match = re.match(r'^(?:Heading|标题)\s*(\d+)$', style_name or '')
        if match:
            heading_level = int(match.group(1))
        paragraphs.append({
            'location': location,
            'text': text,
            'style': style_name,
            'heading_level': heading_level,
        })
        if heading_level is not None:
            outline.append({'level': heading_level, 'text': text, 'location': location})
        chunks.append({'location': location, 'text': text})
    tables = []
    for table_index, table in enumerate(document.tables, start=1):
        table_rows = []
        for row_index, row in enumerate(table.rows, start=1):
            cells = [cell.text.strip() for cell in row.cells]
            if not any(cells):
                continue
            location = f'表格 {table_index} 行 {row_index}'
            row_text = ' | '.join(cells)
            table_rows.append({'location': location, 'cells': cells})
            chunks.append({'location': location, 'text': row_text})
        tables.append({'table_index': table_index, 'rows': table_rows})
    text = '\n'.join(chunk['text'] for chunk in chunks)
    return _make_result(
        'docx',
        text=text,
        chunks=chunks,
        structured={'paragraphs': paragraphs, 'tables': tables, 'outline': outline},
    )


def _parse_pdf(path):
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf
        except ImportError as error:
            raise DocumentParseError('缺少 PyMuPDF，无法解析 PDF') from error
    chunks = []
    pages = []
    ocr_pages = {}
    ocr_confidences = []
    try:
        with pymupdf.open(str(path)) as document:
            page_count = document.page_count
            for index, page in enumerate(document, start=1):
                text = page.get_text('text').strip()
                pages.append({'page': index, 'text': text})
                if text:
                    chunks.append({'location': f'第 {index} 页', 'text': text})
            if page_count > 0 and len('\n'.join(chunk['text'] for chunk in chunks).strip()) < 20:
                # 扫描型 PDF：渲染页面后交给本地 OCR。
                try:
                    from PIL import Image
                except ImportError:
                    Image = None
                if Image is not None:
                    for index, page in enumerate(document, start=1):
                        try:
                            pixmap = page.get_pixmap(dpi=200)
                            image = Image.open(io.BytesIO(pixmap.tobytes('png')))
                            confidence_out = {}
                            ocr_text = _ocr_pil_image(image, confidence_out=confidence_out)
                            ocr_confidences.append(confidence_out)
                        except Exception:
                            ocr_text = ''
                        if ocr_text:
                            ocr_pages[index] = ocr_text
                            chunks.append({'location': f'第 {index} 页（OCR）', 'text': ocr_text})
    except Exception as error:
        raise DocumentParseError(f'PDF 解析失败：{error}') from error
    text = '\n'.join(chunk['text'] for chunk in chunks)
    needs_ocr = page_count > 0 and len(text.strip()) < 20
    ocr_used = bool(ocr_pages)
    ocr_meta = _summarize_ocr_confidence(ocr_confidences)
    return _make_result(
        'pdf-ocr' if ocr_used else 'pdf',
        page_count=page_count,
        needs_ocr=needs_ocr,
        text=text,
        chunks=chunks,
        structured={
            'pages': pages, 'ocr_pages': ocr_pages, 'ocr_used': ocr_used,
            'ocr_confidence_avg': ocr_meta['avg'],
            'ocr_confidence_min': ocr_meta['min'],
        },
    )


def _parse_xlsx(path):
    try:
        from openpyxl import load_workbook
    except ImportError as error:
        raise DocumentParseError('缺少 openpyxl，无法解析 Excel') from error
    try:
        workbook = load_workbook(str(path), read_only=True, data_only=True)
    except Exception as error:
        raise DocumentParseError(f'Excel 解析失败：{error}') from error
    chunks = []
    sheets = []
    try:
        for worksheet in workbook.worksheets:
            rows = []
            for row_index, row in enumerate(worksheet.iter_rows(values_only=True), start=1):
                cells = [_cell_text(value) for value in row]
                while cells and cells[-1] == '':
                    cells.pop()
                if not cells:
                    continue
                location = f'工作表 {worksheet.title} 行 {row_index}'
                row_text = ' | '.join(cells)
                rows.append({'row': row_index, 'cells': cells})
                chunks.append({'location': location, 'text': row_text})
            sheets.append({'name': worksheet.title, 'rows': rows})
    finally:
        workbook.close()
    text = '\n'.join(chunk['text'] for chunk in chunks)
    return _make_result(
        'xlsx',
        text=text,
        chunks=chunks,
        structured={'sheets': sheets},
    )


def _parse_xls(path):
    try:
        import xlrd
    except ImportError as error:
        raise DocumentParseError('缺少 xlrd，无法解析 .xls') from error
    try:
        workbook = xlrd.open_workbook(str(path))
    except Exception as error:
        raise DocumentParseError(f'Excel(.xls) 解析失败：{error}') from error
    chunks = []
    sheets = []
    for sheet in workbook.sheets():
        rows = []
        for row_index in range(sheet.nrows):
            cells = [_cell_text(sheet.cell_value(row_index, col)) for col in range(sheet.ncols)]
            while cells and cells[-1] == '':
                cells.pop()
            if not cells:
                continue
            location = f'工作表 {sheet.name} 行 {row_index + 1}'
            row_text = ' | '.join(cells)
            rows.append({'row': row_index + 1, 'cells': cells})
            chunks.append({'location': location, 'text': row_text})
        sheets.append({'name': sheet.name, 'rows': rows})
    text = '\n'.join(chunk['text'] for chunk in chunks)
    return _make_result('xls', text=text, chunks=chunks, structured={'sheets': sheets})


def _parse_text(path, parser_type='text'):
    try:
        raw = path.read_text(encoding='utf-8-sig')
    except UnicodeDecodeError:
        raw = path.read_text(encoding='gb18030', errors='replace')
    chunks = []
    for index, line in enumerate(raw.splitlines(), start=1):
        line_text = line.rstrip()
        if line_text.strip():
            chunks.append({'location': f'第 {index} 行', 'text': line_text})
    text = '\n'.join(chunk['text'] for chunk in chunks)
    structured = {'line_count': len(raw.splitlines())}
    if parser_type == 'csv':
        try:
            rows = list(csv.reader(io.StringIO(raw)))
            structured['csv_rows'] = rows
        except csv.Error:
            pass
    return _make_result(parser_type, text=text, chunks=chunks, structured=structured)


def _parse_image(path):
    """图片默认进入 OCR 流程；如本机已安装 pytesseract 与 Tesseract，可尝试识别。"""
    try:
        from PIL import Image

        with Image.open(path) as image:
            confidence_out = {}
            text = _ocr_pil_image(image, confidence_out=confidence_out)
        if text:
            return _make_result(
                'ocr',
                needs_ocr=False,
                text=text,
                chunks=[{'location': 'OCR 文本', 'text': text}],
                structured={
                    'ocr_engine': 'pytesseract',
                    'ocr_confidence_avg': confidence_out.get('ocr_confidence_avg'),
                    'ocr_confidence_min': confidence_out.get('ocr_confidence_min'),
                },
            )
    except Exception:
        pass
    return _make_result('image', needs_ocr=True, text='', chunks=[], structured={'ocr_engine': 'unavailable'})


# DXF 中组码 0 的非实体/容器关键字（子实体 VERTEX/SEQEND/ATTRIB 等不单独计数）。
_DXF_NON_ENTITY_TYPES = frozenset({
    'SECTION', 'ENDSEC', 'EOF',
    'BLOCK', 'ENDBLK', 'VERTEX', 'SEQEND', 'ATTRIB', 'ATTDEF',
    'TABLE', 'ENDTAB', 'CLASS', 'ENDCLASS',
    'DICTIONARY', 'DICTIONARYVAR', 'LAYOUT', 'PLACEHOLDER',
    'XRECORD', 'ACDBDICTIONARYWDFLT', 'ACDBPLACEHOLDER',
})


def _parse_dxf(path):
    """DXF 图纸文本抽取与实体类型计数（无第三方 CAD 依赖的轻量解析）。

    读取 ASCII DXF 的组码/值对：
    - 抽取文本类组码（1 / 3：TEXT / MTEXT 等文字内容）用于文字标注 / 说明索引；
    - 统计组码 0 的实体类型出现次数写入 ``geometry_summary``（仅类型计数，
      不计算长度 / 面积 / 工程量，也不做几何量测）。
    """
    try:
        raw = path.read_text(encoding='utf-8-sig')
    except UnicodeDecodeError:
        raw = path.read_text(encoding='gb18030', errors='replace')
    lines = raw.splitlines()
    chunks = []
    geometry_summary = {}
    index = 0
    seen = set()
    section = None
    expect_section_name = False
    ended = False
    while index + 1 < len(lines):
        code = lines[index].strip()
        value = lines[index + 1].rstrip('\r')
        index += 2
        if expect_section_name:
            expect_section_name = False
            if code == '2':
                section = value.strip().upper()
                continue
        if code == '0':
            entity_type = value.strip().upper()
            if entity_type == 'SECTION':
                expect_section_name = True
            elif entity_type == 'ENDSEC':
                section = None
            elif entity_type == 'EOF':
                ended = True
            elif (
                entity_type
                and not ended
                and entity_type not in _DXF_NON_ENTITY_TYPES
                and section in (None, 'ENTITIES', 'BLOCKS')
            ):
                geometry_summary[entity_type] = geometry_summary.get(entity_type, 0) + 1
            continue
        if code in ('1', '3') and value.strip():
            text = value.strip()
            key = (code, text)
            if key in seen:
                continue
            seen.add(key)
            chunks.append({'location': 'DXF 文本（组码 %s）' % code, 'text': text})
    text = '\n'.join(chunk['text'] for chunk in chunks)
    return _make_result(
        'dxf', text=text, chunks=chunks,
        structured={
            'text_entities': len(chunks), 'format': 'dxf',
            'geometry_summary': geometry_summary,
            'entity_count': sum(geometry_summary.values()),
        })


def parse_file(path, original_filename=None):
    path = Path(path)
    if not path.is_file():
        raise DocumentParseError('原文件不存在')
    filename = original_filename or path.name
    ext = os.path.splitext(filename)[1].lower()
    if ext == '.docx':
        return _parse_docx(path)
    if ext == '.pdf':
        return _parse_pdf(path)
    if ext in ('.xlsx', '.xlsm'):
        return _parse_xlsx(path)
    if ext == '.xls':
        return _parse_xls(path)
    if ext == '.csv':
        return _parse_text(path, 'csv')
    if ext in _TEXT_EXTENSIONS:
        return _parse_text(path, 'text')
    if ext in _IMAGE_EXTENSIONS:
        return _parse_image(path)
    if ext == '.dxf':
        return _parse_dxf(path)
    if ext == '.dwg':
        # DWG 为二进制格式，先尝试可选的 DWG -> DXF 转换；没有工具或转换失败时明确报错。
        from . import cad_converter

        converted_path = None
        try:
            try:
                converted_path = cad_converter.convert_dwg_to_dxf(path)
            except cad_converter.DwgConversionError as error:
                raise DocumentParseError(
                    'DWG 为二进制图纸格式，转换失败：%s；请安装并配置 DWG 转换工具'
                    '（环境变量 DWG_CONVERTER_CMD，或安装 dwg2dxf / ODAFileConverter），'
                    '或先转换为 PDF / 图片 / DXF 后上传，或先用 CAD 工具导出 PDF。' % error
                ) from error
            if converted_path is None:
                raise DocumentParseError(
                    'DWG 为二进制图纸格式，当前不能直接解析；请安装并配置 DWG 转换工具'
                    '（环境变量 DWG_CONVERTER_CMD，或安装 dwg2dxf / ODAFileConverter）后重试，'
                    '或先转换为 PDF / 图片 / DXF 后上传，或先用 CAD 工具导出 PDF。'
                )
            result = _parse_dxf(Path(converted_path))
            structured = dict(result.get('structured') or {})
            structured['converted_from'] = 'dwg'
            result['structured'] = structured
            return result
        finally:
            # 只清理 cad_converter 自己创建（固定前缀）的临时目录，不删除调用方/测试传入的文件。
            if converted_path is not None:
                try:
                    parent = Path(converted_path).resolve().parent
                    if parent.name.startswith(cad_converter.TEMP_DIR_PREFIX):
                        shutil.rmtree(parent, ignore_errors=True)
                except OSError:
                    pass
    raise DocumentParseError(f'暂不支持的文件类型：{ext or "无扩展名"}')
