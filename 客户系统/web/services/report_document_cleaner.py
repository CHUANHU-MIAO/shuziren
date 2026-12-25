"""正式报告 Word 输出的正文清洁（纯函数，不依赖 Flask/数据库）。

只作用于生成文档的呈现文本：章节版本内容、来源引用 source_reference
仍原样保留在数据库中用于追溯，不因这里的清洁而回写或删除。

清洁规则：
- 剥离 AI 起草过程标记（【已有事实】【AI分析】【外部资料】【待确认】【来源引用】）；
- 正文内联的【来源引用】引用清单块（到下一个空行/Markdown 标题前）不输出；
- 跳过「待确认事项 / 待确认事项清单」整节（Markdown 标题或普通行标题）；
- 按句（。；！？; 等）删除含 AI 过程/占位话术的句子，保留不含过程词的真实句子；
- 去除句内「（已确认）」标注；表格单元格先去掉括号内过程标注再按句清洁，
  尽量保留真实的数值/事实文本，同时不破坏 Markdown 管道表格结构；
- 标题去除过程标注；仍含过程词的标题不输出（避免标题本身出现内部话术）。
"""

import re


# Markdown ATX 标题（1-6 级；Word 渲染时封顶 Heading4）
MARKDOWN_HEADING_RE = re.compile(r'^(#{1,6})\s+(.*)$')

# 内部来源标记（AI 起草时用于区分来源）；正式成果一律剥离
_SOURCE_MARK_RE = re.compile(r'【(?:已有事实|AI分析|外部资料|待确认|来源引用)】')

# 句末标点：按句切分并保留标点；换行由调用方逐行处理
_SENTENCE_SPLIT_RE = re.compile(r'(?<=[。；！？!?;])')

# 「（已确认）」「（项目事实已确认）」不是报告正文，保留句子其余部分
_CONFIRMED_ANNOTATION_RE = re.compile(r'[（(]\s*(?:项目事实)?已确认\s*[）)]')

# 标题/表格单元格里的括号过程标注（仅去掉标注本身，保留其前后的真实文本）
_PENDING_QUALIFIER_RE = re.compile(
    r'[（(]\s*(?:项目事实)?待(?:确认|核实|补充)\s*[）)]')

# AI 过程/占位话术：包含这些表述的句子不进入正式成果
_PROCESS_PHRASES = (
    '待确认', '待核实', '待补充', '待提供', '待明确', '待完善',
    '资料未提供', '资料未提及', '资料中未提及', '未提供资料',
    '未提供相关资料', '未提供', '资料缺失', '资料不足',
    '暂无法列示', '暂无法确认', '无法列示', '无法核实', '无法判断',
    '均无记载', '未记载', '无记载',
    '任务授权材料', '检索资料', '检索材料', '检索结果', '检索不到', '未检索到',
    '核验状态', '核实状态', '需进一步确认', '需进一步核实', '需进一步明确',
    '需进一步复核',
    '须由项目单位提供证明材料', '需由项目单位提供', '需项目单位提供',
    '来源引用',
)

# “待建设单位确认/待项目单位明确/待主管部门核实”等未定事项表达（不仅限“待确认”连写）
_PENDING_ACTION_RE = re.compile(
    r'待[^，。；、！？!?,\s]{0,12}(?:确认|核实|明确|补充|定稿)')

# 普通行标题前的编号：一、 / （一） / 1. / 1.2.3 / ① / 第一章 等
_NUMBER_PREFIX_RE = re.compile(
    r'^(?:第[一二三四五六七八九十百零〇\d]+[章节部分篇]\s*'
    r'|[（(][一二三四五六七八九十百零〇\d]+[）)]\s*'
    r'|[一二三四五六七八九十百零〇]+[、.．]\s*'
    r'|\d+(?:[.．]\d+)*[、.．]?\s*'
    r'|[①-⑳]\s*)')

# 「待确认事项」「待确认事项清单」「待核实事项」等整节标题
_PENDING_SECTION_RE = re.compile(r'^待(?:确认|核实)(?:事项|问题|内容|信息|清单)')

# 普通行标题（非 Markdown 标题、非表格行、非列表项）
_BULLET_PREFIX_RE = re.compile(r'^[-*+•]\s+')


def strip_source_marks(text):
    """剥离内部来源标记（含【来源引用】），只保留正文。"""
    return _SOURCE_MARK_RE.sub('', text or '')


def contains_process_phrase(text):
    """文本是否含 AI 过程/占位话术。"""
    value = text or ''
    return any(phrase in value for phrase in _PROCESS_PHRASES) or bool(
        _PENDING_ACTION_RE.search(value))


def clean_process_sentences(text):
    """按句删除含过程话术的句子，保留其余真实句子及标点。

    换行不在本函数内处理：调用方逐行传入（避免破坏 Markdown 结构）。
    """
    if not text:
        return ''
    text = _CONFIRMED_ANNOTATION_RE.sub('', strip_source_marks(text))
    pieces = _SENTENCE_SPLIT_RE.split(text)
    kept = [piece for piece in pieces
            if piece and not contains_process_phrase(piece)]
    return ''.join(kept).strip()


def clean_cell_text(text):
    """表格单元格清洁：先去括号过程标注，再按句删除仍含过程话术的片段。"""
    if not text:
        return ''
    text = strip_source_marks(text)
    text = _CONFIRMED_ANNOTATION_RE.sub('', text)
    text = _PENDING_QUALIFIER_RE.sub('', text)
    return clean_process_sentences(text)


def _title_core(text):
    """普通标题归一化：去井号/加粗/列表符/编号/首尾标点/空白，便于识别。"""
    value = (text or '').strip()
    value = re.sub(r'^#{1,6}\s*', '', value)
    value = value.replace('**', '').replace('__', '').strip()
    value = re.sub(r'^[\s\-*+•]+', '', value)
    value = _NUMBER_PREFIX_RE.sub('', value, count=1).strip()
    value = value.strip('：:*_。.、').strip()
    return re.sub(r'\s+', '', value)


def is_pending_section_title(text):
    """是否为「待确认事项/待确认事项清单」类整节标题。"""
    core = _title_core(text)
    return bool(core) and _PENDING_SECTION_RE.match(core) is not None


def is_pending_plain_title(line):
    """普通行（非 Markdown 标题/表格行/列表项）是否为待确认整节标题。"""
    value = (line or '').strip()
    if not value or value.startswith('#') or value.startswith('|'):
        return False
    if _BULLET_PREFIX_RE.match(value):
        return False
    # 句子（含句末标点）不是整节标题，避免误吞后续真实正文
    if any(mark in value for mark in '。；！？;!?'):
        return False
    core = _title_core(value)
    return is_pending_section_title(core) and len(core) <= 30


def clean_heading_text(text):
    """标题文本清洁：去来源标记/括号过程标注；仍含过程词则返回空串（不输出）。"""
    value = strip_source_marks(text or '').strip()
    value = _CONFIRMED_ANNOTATION_RE.sub('', value)
    value = _PENDING_QUALIFIER_RE.sub('', value)
    value = re.sub(r'\s+', ' ', value).strip()
    if not value or contains_process_phrase(value):
        return ''
    return value


def clean_section_markdown(text):
    """章节 Markdown 清洁：跳过待确认整节、清理过程句、保留真实结构与表格。

    - Markdown 标题「待确认事项…」：跳到下一个同级或更高级标题（嵌套子标题一并跳过）；
    - 普通行标题「待确认事项…」：跳到下一个 Markdown 标题或章节结束；
    - 内联【来源引用】标记及其后的引用条目：整块跳过到下一个空行/Markdown 标题，
      同一行标记前若有真实正文则保留；
    - 管道表格行原样保留（仅已剥离来源标记），单元格在渲染时清洁，避免列数被破坏。
    """
    output = []
    skip_heading_level = None
    skip_plain = False
    skip_ref_block = False

    for raw_line in (text or '').splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        heading = MARKDOWN_HEADING_RE.match(stripped)

        if skip_ref_block:
            if not stripped:
                skip_ref_block = False
                continue
            if heading is None:
                continue
            skip_ref_block = False
        if skip_plain:
            if heading is None:
                continue
            skip_plain = False
        if skip_heading_level is not None:
            if heading is None or len(heading.group(1)) > skip_heading_level:
                continue
            skip_heading_level = None

        if '【来源引用】' in line:
            prefix = line.split('【来源引用】', 1)[0].strip()
            skip_ref_block = True
            prefix = clean_process_sentences(prefix)
            if not prefix.strip(' -*•·\t'):
                continue
            line = prefix
            stripped = line
            heading = MARKDOWN_HEADING_RE.match(stripped)

        line = strip_source_marks(line)
        stripped = line.strip()

        if heading is not None:
            heading_text = heading.group(2).strip()
            if is_pending_section_title(heading_text):
                skip_heading_level = len(heading.group(1))
                continue
            cleaned_heading = clean_heading_text(heading_text)
            if not cleaned_heading:
                continue
            output.append('%s %s' % (heading.group(1), cleaned_heading))
            continue

        if not stripped:
            output.append('')
            continue

        if is_pending_plain_title(stripped):
            skip_plain = True
            continue

        if stripped.startswith('|'):
            output.append(line)
            continue

        cleaned = clean_process_sentences(stripped)
        if cleaned:
            output.append(cleaned)

    return '\n'.join(output)


def _normalize_label(text):
    return re.sub(r'\s+', '', text or '').strip('：:。.、')


def is_duplicate_section_heading(heading_text, section_code=None,
                                 section_title=None):
    """Markdown 标题是否在重复当前章节的编号/标题（如 "# 1 概述"）。"""
    raw = re.sub(r'^#{1,6}\s*', '', heading_text or '').strip()
    heading = _normalize_label(raw)
    if not heading:
        return False
    code = _normalize_label(section_code)
    title = _normalize_label(section_title)
    if title and heading == title:
        return True
    if code:
        if heading == code + title:
            return True
        if title and heading.startswith(code):
            remainder = heading[len(code):]
            if remainder[:1] not in ('.', '．', '。') and \
                    remainder.lstrip('、.．:：-—') == title:
                return True
    return False
