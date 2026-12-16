"""阶段 3：AI 任务结果的引用归一化与展示。

红线：不造假引用。只从 Dify 工作流 outputs 中真实存在的字段提取来源，
缺失的 版本/有效性/命中片段 一律留空并显式标注，绝不用模型编造的值填充。

知识库元数据（如 304 号大纲）作为「当前收录来源」单独展示，并明确标注
它不是本次检索的命中片段。
"""

import json

# 工作流输出中可能承载结构化引用的键（按优先级）。不同工作流字段名不统一，
# 这里做兼容读取，但绝不把一个纯文本摘要误当作结构化引用。
STRUCTURED_CITATION_KEYS = (
    'citations', 'sources', 'references', 'knowledge_sources',
    'retrieval_results', 'documents',
)
TEXT_SOURCE_KEYS = ('source_text', 'source_summary', 'retrieval_summary', '原文来源', '原文来源说明', '引用来源')


def _as_dict(value):
    return value if isinstance(value, dict) else None


def _clean(value, limit=600):
    if value is None:
        return None
    text = str(value).strip()
    return text[:limit] if text else None


def _parse_structured_item(item):
    """把一条引用归一化为展示结构；只保留真实字段，缺失项留空。"""
    data = _as_dict(item)
    if data is None:
        # 字符串形式只作为文本来源，不臆造版本/有效性
        text = _clean(item)
        return {'title': text, 'source': None, 'version': None,
                'validity': None, 'snippet': None, 'url': None} if text else None
    return {
        'title': _clean(data.get('title') or data.get('name') or data.get('文件名称') or data.get('政策文件')),
        'source': _clean(data.get('source') or data.get('发布机构') or data.get('来源')),
        'version': _clean(data.get('version') or data.get('version_no') or data.get('版本文号') or data.get('文号')),
        'validity': _clean(data.get('validity') or data.get('有效性') or data.get('有效性状态')),
        'snippet': _clean(data.get('snippet') or data.get('excerpt') or data.get('命中片段') or data.get('关键条款')),
        'url': _clean(data.get('url') or data.get('来源URL')),
    }


def normalize_citations(outputs):
    """归一化工作流输出的引用。

    返回 {'items': [...], 'text_sources': [...], 'has_citations': bool, 'note': str}
    """
    outputs = _as_dict(outputs) or {}
    items = []
    seen = set()

    for key in STRUCTURED_CITATION_KEYS:
        raw = outputs.get(key)
        if raw is None:
            continue
        candidates = raw if isinstance(raw, list) else [raw]
        for candidate in candidates:
            item = _parse_structured_item(candidate)
            if item is None:
                continue
            fingerprint = json.dumps(item, ensure_ascii=False, sort_keys=True)
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            items.append(item)

    text_sources = []
    for key in TEXT_SOURCE_KEYS:
        value = _clean(outputs.get(key))
        if value:
            text_sources.append({'label': key, 'text': value})

    has_citations = bool(items)
    if has_citations:
        note = '引用来自工作流输出，版本/有效性以实际输出为准；留空项表示输出未提供，需人工核实。'
    elif text_sources:
        note = '工作流仅提供文本形式的来源说明，未给出可结构化核验的逐条引用。'
    else:
        note = '本次任务输出未包含可解析的知识来源；不代表未使用知识库，需结合工作流运行记录确认。'

    return {
        'items': items,
        'text_sources': text_sources,
        'has_citations': has_citations,
        'note': note,
    }


# 当前知识库收录来源（静态元数据，来源：阶段3进度记录；非检索命中片段）
KNOWLEDGE_BASE_SOURCES = [
    {
        'name': '可研编写大纲（国家发改委304号）',
        'version': '发改投资规〔2023〕304号（2023年版）',
        'issuer': '国家发展改革委',
        'validity': '现行有效（截至2026-12-15核验，需季度复核）',
        'url': 'https://www.ndrc.gov.cn/xxgk/zcfb/ghxwj/202304/t20230407_1353356_ext.html',
        'is_hit': False,
    },
]


def knowledge_base_status():
    """返回当前知识库收录来源与空分类说明。"""
    return {
        'sources': KNOWLEDGE_BASE_SOURCES,
        'note': '以上为当前收录来源，非本次检索命中片段。政策法规库、技术标准库等仍为空，待确认有效来源后入库。',
        'policy_standard_lookup': {
            'name': '工标网（csres.com）',
            'role': '仅登记为规范标准版号/文号/时效状态的查询渠道，不抓取入库、不上传 Dify',
        },
    }
