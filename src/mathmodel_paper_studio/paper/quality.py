"""Content-focused writing checks for question-driven modeling papers."""
from __future__ import annotations

import re

_CHINESE_NUMERALS = ('一', '二', '三', '四', '五', '六', '七', '八', '九', '十', '十一', '十二')
_QUESTION_NUMBERS = {
    label: number for number, numeral in enumerate(_CHINESE_NUMERALS, start=1)
    for label in (numeral, str(number))
}
_NUMBER_PATTERN = r'[0-9０-９]+|[零〇一二三四五六七八九十]+'
_QUESTION_PREFIX = re.compile(rf'^(?:问题\s*({_NUMBER_PATTERN})|第\s*({_NUMBER_PATTERN})\s*问)')
COVERAGE_SECTION_MINIMUMS = {
    'problem_analysis': 220,
    'model': 240,
    'solution': 180,
    'results': 220,
    'conclusion': 120,
}
FINAL_COVERAGE_SECTION_MINIMUMS = {
    **COVERAGE_SECTION_MINIMUMS,
    # The model-core and model-derivation batches each contribute one part.
    'model': 480,
}
_BATCH_COVERAGE = {
    'analysis': 'problem_analysis',
    'model_core': 'model',
    'model_derivation': 'model',
    'solution': 'solution',
    'results': 'results',
    'closing': 'conclusion',
}


def problem_scopes(decomposition: dict) -> tuple[dict, ...]:
    """Build stable labels from the approved problem decomposition artifact."""
    if not isinstance(decomposition, dict) or set(decomposition) != {'subproblems'}:
        raise ValueError('题目分解结构无效，不能建立逐题写作范围。')
    subproblems = decomposition['subproblems']
    if not isinstance(subproblems, list) or not 1 <= len(subproblems) <= 64:
        raise ValueError('题目分解数量无效，不能建立逐题写作范围。')
    if any(not isinstance(text, str) or not text.strip() or len(text) > 8000 or '\0' in text
           for text in subproblems):
        raise ValueError('题目分解包含无效子问题。')
    descriptions = _group_numbered_questions(tuple(text.strip() for text in subproblems))
    if len(descriptions) > len(_CHINESE_NUMERALS):
        raise ValueError('无法从题目分解识别不超过十二个正式问题。')
    return tuple({
        'problem_id': f'problem_{index}',
        'heading': f'问题{_CHINESE_NUMERALS[index - 1]}',
        'description': description,
    } for index, description in enumerate(descriptions, start=1))


def _group_numbered_questions(subproblems):
    numbered = {}
    labeled_count = 0
    for text in subproblems:
        match = _QUESTION_PREFIX.match(text)
        if match is None:
            continue
        label = match.group(1) or match.group(2)
        if re.fullmatch(r'[0-9０-９]{1,2}', label):
            label = str(int(label))
        number = _QUESTION_NUMBERS.get(label)
        if number is None:
            return subproblems
        numbered.setdefault(number, []).append(text)
        labeled_count += 1
    ordered_numbers = tuple(range(1, len(numbered) + 1))
    if (not numbered or set(numbered) != set(ordered_numbers)
            or (labeled_count < len(subproblems) and labeled_count == len(numbered))):
        return subproblems
    # The full decomposition, including common tasks, is still supplied as
    # upstream context. Only numbered questions need their own subsections.
    return tuple('\n'.join(numbered[number]) for number in ordered_numbers)


def _matches_heading(title, heading):
    title = title.strip()
    return title.startswith(heading) and re.match(_NUMBER_PATTERN, title[len(heading):]) is None


def batch_problem_coverage(batch_id: str, scopes: tuple[dict, ...]) -> dict | None:
    """Return the bounded coverage requirement for a problem-focused batch."""
    if not isinstance(batch_id, str) or not isinstance(scopes, tuple):
        raise TypeError('论文子问题覆盖输入无效。')
    target = _BATCH_COVERAGE.get(batch_id)
    if target is None or not scopes:
        return None
    section_key = target
    return {
        'section_key': section_key,
        'minimum_characters': COVERAGE_SECTION_MINIMUMS[section_key],
        'require_evidence': batch_id == 'results',
        'problems': [dict(item) for item in scopes],
    }


def validate_problem_coverage(sections: list[dict], requirement: dict | None) -> None:
    """Require a substantive subsection for every decomposed problem in a batch."""
    if requirement is None:
        return
    if (not isinstance(requirement, dict)
            or set(requirement) != {'section_key', 'minimum_characters', 'require_evidence', 'problems'}
            or not isinstance(requirement['section_key'], str)
            or type(requirement['minimum_characters']) is not int
            or type(requirement['require_evidence']) is not bool
            or not isinstance(requirement['problems'], list)):
        raise ValueError('子问题覆盖要求无效。')
    section = next((item for item in sections
                    if isinstance(item, dict) and item.get('section_key') == requirement['section_key']), None)
    if section is None:
        raise ValueError('子问题覆盖缺少指定章节。')
    subsections = section.get('subsections', ())
    if not isinstance(subsections, (tuple, list)):
        raise ValueError('子问题覆盖小节结构无效。')
    for problem in requirement['problems']:
        if (not isinstance(problem, dict)
                or set(problem) != {'problem_id', 'heading', 'description'}
                or any(not isinstance(problem.get(key), str) for key in ('problem_id', 'heading', 'description'))):
            raise ValueError('子问题覆盖项无效。')
        matching = [item for item in subsections
                    if isinstance(item, dict)
                    and isinstance(item.get('title'), str)
                    and _matches_heading(item['title'], problem['heading'])]
        if len(matching) != 1:
            raise ValueError(f"子问题覆盖不完整：{problem['heading']}。")
        paragraphs = matching[0].get('paragraphs')
        if (not isinstance(paragraphs, (tuple, list)) or len(paragraphs) < 2
                or any(not isinstance(text, str) for text in paragraphs)
                or sum(len(text.strip()) for text in paragraphs) < requirement['minimum_characters']):
            raise ValueError(f"子问题覆盖内容不足：{problem['heading']}。")
        evidence_ids = matching[0].get('evidence_ids', ())
        if (requirement['require_evidence']
                and (not isinstance(evidence_ids, (tuple, list)) or not evidence_ids
                     or any(not isinstance(item, str) or not item for item in evidence_ids))):
            raise ValueError(f"子问题覆盖缺少已验证结果证据：{problem['heading']}。")


def problem_coverage_evidence(sections, scopes: tuple[dict, ...]) -> tuple[dict, ...]:
    """Carry validated result-evidence links into the DOCX quality manifest."""
    if not isinstance(sections, (tuple, list)) or not isinstance(scopes, tuple):
        raise TypeError('逐题结果证据映射输入无效。')
    results = next((item for item in sections if getattr(item, 'section_key', None) == 'results'), None)
    subsections = () if results is None else getattr(results, 'subsections', ())
    output = []
    for problem in scopes:
        heading = problem['heading']
        matching = [item for item in subsections
                    if isinstance(getattr(item, 'title', None), str)
                    and _matches_heading(item.title, heading)]
        evidence_ids = tuple(dict.fromkeys(
            evidence_id
            for item in matching
            for evidence_id in getattr(item, 'evidence_ids', ())
            if isinstance(evidence_id, str)
        )) if len(matching) == 1 else ()
        output.append({
            'problem_id': problem['problem_id'],
            'section_key': 'results',
            'evidence_ids': evidence_ids,
        })
    return tuple(output)
