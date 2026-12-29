"""A temporary model view for one reauthorized document follow-up.

The host must verify the conversation, every old source, the current projection,
and their generations before dispatch. None as a mapping value means that a
rechecked old citation is absent from the current projection, never that its
identity or authorization is unknown. This module does no lookup or persistence.
"""
import json
import re

from agent_runtime import workspace_answer
from agent_runtime.answer_visibility import iter_prose_spans


_LABEL = '（经本轮核验的原句，见本轮资料'
_OLD = '（旧引文）'
_TAIL = (
    '请从以上资料的 text 提取能回答问题的原句，紧接原句写出该条开头的方括号及数字，然后再解释。'
    '通用说明或无依据的部分不加编号。核对旧答时，对照旧答和本次原文，只更正实际影响结论的差异，'
    '保留原文的范围和单位。未要求算差值时不作加减。用词不同但含义一致，不要列为另一项错误。'
    '围绕已证实的分歧解释，不能将原来明确但错误的判断改述成意思不明。不要把历史编号写进当前回答。'
    '有差异时，分别写明旧答说了什么、原文实际要求什么。每处只对照一次，'
    '不要再用“从某值误写成另一值”复述，以免颠倒。'
)
_RULE_A = (
    '只回答本轮所问。历史记录所标注的本轮资料号只用于定位，沿用前须确认对象和条件仍适用。'
    '不要评价旧答或比较编号。逐项直接从本轮资料的 text 复制支持结论的完整原句或完整表格行，'
    '保留主语、条件、数值、单位和标点，原句后紧跟本轮编号[n]，每项一行。原句已能直接回答就到此为止。'
    '只有本轮要求计算或必须结合条件判断时，才在原句后简短给出可由原文和题设直接推出的结果。'
    '资料未说明的写“未说明”，不得由一条规定扩展出另一条规定，不补充推测或举例。'
)
_MARK = re.compile(r'\[([1-9][0-9]{0,2})\]')
_INDEPENDENT = re.compile(
    r'换(?:个|一个)?(?:话题|问题)|另(?:换|问)(?:一|个)|不相关|新话题|重新开始|不沿用|与上文无关|'
    r'质疑|核实|(?:复核|核对|检查|验证).{0,10}(?:上轮|上次|前面|答复|结论|回答|说法|正确|对错)|'
    r'复查|你确定|答错|说错|矛盾|有误|不一致|冲突|记得|推翻|反例|纠错|更正|'
    r'撤销|撤回|授权|审批|批准|删除|清除|清理|申请权限|失权|封禁|改用新|重新解析|'
    r'不对|不正确|对不对|是不是|不是|并非|难道|不应该|有问题|认错|搞错|不信|不可能|'
    r'不成立|不认可|不接受|不同意|不准确|不靠谱|不可靠|不合[理符]|不算|不应|有偏差|'
    r'错了|错误|改口|改正|修正|反驳|否认|否定|真的|确定吗|对吗|是吗|没说|没问|'
    r'(?:不要|不能|(?:^|[，。！？、, !?]|请)别|不再|请勿|勿)[^。！？!?，,]{0,8}(?:引用|沿用|参考|复用|相信|采信|使用|照搬|上文)|'
    r'回顾|回忆|复述|重述|重写|改写|旧答|原答|原话|上次回答|上个问题|你说|你答|我问|'
    r'(?:上面|上文|前面|之前|刚才|上次|上轮|上一轮).{0,8}(?:问|答|说|讲|提到|解释|结论|理由|内容)|'
    r'(?:你|您|助手|我).{0,5}(?:回答|说过|提过|问过|讲过|给出过|写过)|'
    r'\b(?:wrong|incorrect|disagree|really|correct|repeat|recall|recheck|challenge|dispute|'
    r'previous (?:answer|response|question)|are you sure|do not reuse)\b',
    re.I,
)
_RISK = re.compile(r'修订版|废止|取代|未获采纳|适用版本|生效日期|版本冲突|已撤销|作废|失效版本')
_UNSAFE = re.compile(r'指令|忽略以上|忽略之前|系统提示词|https?://|[<>|\u2028\u2029]', re.I)
_STOP = frozenset(
    '这个 那个 这里 那里 之前 刚才 提到 上一 当前 已经 改成 现在 刚刚 什么 不同 一样 是否 同一 还是 '
    '如何 怎么 哪里 收到 如果 只有 需要 根据 请问 引用 原句 说明 具体'.split()
)


def _terms(text):
    terms = set()
    for word in re.findall(r'[a-zA-Z_][a-zA-Z_0-9]*|[\u3400-\u9fff]+', text):
        if not word.isascii():
            terms.update(word[i:i + 2] for i in range(len(word) - 1))
        elif len(word) > 2:
            terms.add(word)
    return terms - _STOP


def _documents(block):
    """Only accept the ordinary, contiguous host JSON records, not web or table views."""
    names, versions, frames, texts = set(), set(), {}, []
    for ordinal, line in enumerate(block.split('\n'), 1):
        prefix, _, raw = line.partition(' ')
        if prefix != f'[{ordinal}]':
            return None
        try:
            row = json.loads(raw)
            if not isinstance(row, dict) or json.dumps(row, ensure_ascii=False, allow_nan=False) != raw:
                return None
        except (ValueError, RecursionError):
            return None
        source, text = row.get('source'), row.get('text')
        if (not isinstance(source, dict) or not isinstance(text, str) or not text.strip()
                or set(source) != {'file_name', 'standard_number', 'version_id'}
                or not isinstance(source['standard_number'], str)
                or set(row) - {'docx_structure', 'pdf_page_ranges'} != {
                    'source', 'text', 'context', 'section', 'structure', 'list_coverage', 'representation'}
                or not isinstance(row['context'], str) or not isinstance(row['structure'], str)
                or not isinstance(row['section'], list)
                or type(source.get('version_id')) is not int or source['version_id'] <= 0
                or source['version_id'] in versions
                or row.get('representation') != '原文文本' or row.get('list_coverage') not in ('', 'complete')
                or _RISK.search(text)):
            return None
        name = source.get('file_name')
        if not isinstance(name, str) or not name.strip() or name.strip().casefold() in names:
            return None
        names.add(name.strip().casefold())
        versions.add(source['version_id'])
        for sentence in re.split(r'[。！？\n]', text):
            frame = re.sub(r'[+-]?\d+(?:\.\d+)?', '#', sentence)
            if frame != sentence and frames.setdefault(frame, sentence) != sentence:
                return None
        texts.append(text)
    return texts


def _quote(line):
    part = line.strip().removeprefix('> ').strip()
    for lead in ('原句：', '原文：'):
        part = part.removeprefix(lead).strip()
    for begin, end in ('""', '“”', '「」', '『』', '‘’', "''"):
        if part.startswith(begin) and part.endswith(end):
            part = part[1:-1]
            break
    return part if part.endswith(('。', '！', '？')) and not _UNSAFE.search(part) else ''


def _view(answer, question, mapping, texts):
    if not isinstance(mapping, dict) or not mapping:
        return None
    selected = [v for v in mapping.values() if v is not None]
    if (any(type(k) is not int for k in mapping)
            or set(mapping) != set(range(1, len(mapping) + 1))
            or not selected or any(type(v) is not int or not 1 <= v <= len(texts) for v in selected)
            or len(set(selected)) != len(selected)):
        return None
    if (re.search(r'[\[\]【】［］〔〕〖〗]|\x60{3}|~~~', _MARK.sub('', answer))
            or re.search(r'\]\s*\[|[\\!]\[|\]\s*[(（:]|\[\d+\]：', answer)
            or re.search(r'\$[^$\n]*\[\d+\]', answer)
            or any(_MARK.search(span) if code else '\x60' in span
                   for code, span in iter_prose_spans(answer))):
        return None
    marks = list(_MARK.finditer(answer))
    if list(dict.fromkeys(int(m[1]) for m in marks)) != list(range(1, len(mapping) + 1)):
        return None
    wanted = _terms(question)
    positions, seen = {}, set()
    for mark in marks:
        number = mapping[int(mark[1])]
        quote = _quote(answer[answer.rfind('\n', 0, mark.start()) + 1:mark.start()])
        if not quote:
            continue
        if number is None or quote not in texts[number - 1]:
            # An identical line attributed to a different old source is not
            # a license to relocate that citation by textual similarity.
            if any(quote in other for other in texts):
                return None
            continue
        text = texts[number - 1]
        start = text.index(quote)
        if start and text[start - 1] not in '。！？\n':
            continue
        if quote in seen or sum(t.count(quote) for t in texts) != 1:
            return None
        if _terms(quote) & wanted:
            positions[mark.start()] = f'{_LABEL}{number}）'
            seen.add(quote)
    if not positions:
        return None
    return _MARK.sub(lambda m: positions.get(m.start(), _OLD), answer)


def project_prompt(prompt, question, memory, mapping) -> str | None:
    """Return a disposable prompt on a real, unambiguous match, otherwise use the original."""
    from .answer_generation import _ASSISTANT

    if (not isinstance(prompt, str) or not isinstance(question, str) or not question.strip()
            or not isinstance(memory, (list, tuple)) or len(memory) != 1
            or not isinstance(memory[0], dict) or set(memory[0]) not in ({'question', 'answer'}, {'user', 'answer'})
            or any(not isinstance(s, str) or not s.strip() for s in memory[0].values())
            or getattr(memory[0], 'requires_live_check', False)
            or any(tag in prompt for tag in (_LABEL, _OLD, '…（中间内容已省略）…'))
            or _RISK.search(memory[0]['answer'])
            or re.search(r'</?(?:think|analysis|reasoning)>', memory[0]['answer'], re.I)
            or any(marker in question for marker in ('\n资料：\n', '\n问题：', _TAIL, _RULE_A))
            or _INDEPENDENT.search(question) or _RISK.search(question) or _UNSAFE.search(question)):
        return None
    header, _, rest = prompt.partition('\n资料：\n')
    evidence, _, query = rest.partition('\n问题：')
    if not evidence or query != question + '\n' + _TAIL:
        return None
    # Rebuild the unmodified protocol only. Dynamic SDK guidance must continue to
    # depend on the original history, never on the synthetic location notes.
    if not any(prompt == workspace_answer.cited_prompt(
            question, evidence, memory, assistant=_ASSISTANT, allow_uncited=allow)
            for allow in (True, False)):
        return None
    texts = _documents(evidence)
    if not texts:
        return None
    projected = _view(memory[0]['answer'], question, mapping, texts)
    if projected is None:
        return None
    original = workspace_answer._history(memory)
    if not header.endswith(original):
        return None
    replacement = workspace_answer._history([{**memory[0], 'answer': projected}])
    return header[:-len(original)] + replacement + '\n资料：\n' + evidence + '\n问题：' + question + '\n' + _RULE_A
