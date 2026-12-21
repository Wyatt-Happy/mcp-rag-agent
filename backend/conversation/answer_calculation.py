"""Bounded four-operator calculations, evaluated before cited text is released."""
import ast
import json
import re
import unicodedata
from collections import Counter
from decimal import Context, Decimal, DecimalException, Inexact, ROUND_HALF_EVEN, localcontext


_TRANSLATION = str.maketrans('×÷＋－−／（）', '*/+--/()')


def _unequal_weighted_average(tree, expression):
    """Prove only the submitted arithmetic form, not its domain applicability."""
    def terms(node):
        return terms(node.left) + terms(node.right) if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) else [node]

    def literal(node):
        if not isinstance(node, ast.Constant) or type(node.value) not in (int, float):
            return None
        token = ast.get_source_segment(expression, node)
        if token is None:
            raise ValueError
        return Decimal(token)

    root = tree.body
    if not isinstance(root, ast.BinOp) or not isinstance(root.op, ast.Div):
        return False
    weights = [literal(node) for node in terms(root.right)]
    products = terms(root.left)
    if (len(weights) < 2 or len(products) != len(weights)
            or any(weight is None or weight <= 0 for weight in weights) or len(set(weights)) < 2):
        return False
    choices = []
    for node in products:
        if not isinstance(node, ast.BinOp) or not isinstance(node.op, ast.Mult):
            return False
        factors = [literal(node.left), literal(node.right)]
        if any(value is None or value < 0 for value in factors):
            return False
        choices.append(set(factors).intersection(weights))
    remaining = Counter(weights)

    def match(index):
        if index == len(choices):
            return True
        for weight in choices[index]:
            if remaining[weight]:
                remaining[weight] -= 1
                if match(index + 1):
                    return True
                remaining[weight] += 1
        return False

    return match(0)


def render_calculation_answer(raw, chunks, *, question=''):
    """Render only server-evaluated arithmetic and excerpts of supplied originals.

    This does not prove formula applicability, input selection or unit dimensions.
    Model-authored narrative/results are not part of this small output contract.
    """
    def unique_object(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError
            value[key] = item
        return value

    def reject_constant(value):
        raise ValueError

    def source_numbers(value):
        if (not isinstance(value, list) or not value or len(value) > len(chunks)
                or any(type(number) is not int or not 1 <= number <= len(chunks) for number in value)
                or len(set(value)) != len(value)):
            raise ValueError
        return ''.join(f'[{number}]' for number in value)

    def escaped(value):
        # The Vue answer renderer uses text nodes, not HTML entity decoding.
        # Replace directive syntax visibly; keep decimal points, signs and units.
        value = value.translate(str.maketrans('<>[]［］【】\\`*_#|$', '＜＞〔〕〔〕〔〕＼｀＊＿＃｜＄'))
        return re.sub(r'(?m)^([^\S\n]*)([-+])(?=\s)',
                      lambda match: match[1] + ('－' if match[2] == '-' else '＋'), value)

    try:
        if (not isinstance(raw, str) or not raw
                or not isinstance(chunks, (list, tuple)) or not 1 <= len(chunks) <= 16
                or any(not isinstance(getattr(chunk, 'text', None), str) for chunk in chunks)):
            raise ValueError
        raw.encode('utf-8')
        raw = raw.strip()
        if fenced := re.fullmatch(r'```(?:json)?\r?\n([\s\S]*?)\r?\n```', raw):
            raw = fenced[1]
        data = json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)
        if (not isinstance(data, dict) or set(data) != {'calculations'}
                or not isinstance(data['calculations'], list)):
            raise ValueError
        rendered, expressions = [], set()
        used: list[int] = []
        labels = '甲乙丙丁戊己庚辛'
        for index, item in enumerate(data['calculations']):
            if (not isinstance(item, dict)
                    or set(item) not in ({'expression', 'source_numbers'}, {'expression', 'source_numbers', 'unit'})):
                raise ValueError
            expression = item['expression']
            if not isinstance(expression, str) or not 0 < len(expression) <= 256:
                raise ValueError
            expression_tree = ast.parse(expression.translate(_TRANSLATION).strip(), mode='eval')
            if not any(isinstance(node, ast.BinOp) for node in ast.walk(expression_tree)):
                raise ValueError
            identity = ''.join(expression.translate(_TRANSLATION).split())
            if identity in expressions:
                raise ValueError
            expressions.add(identity)
            citations = source_numbers(item['source_numbers'])
            unit = item.get('unit', '')
            if (not isinstance(unit, str) or len(unit) > 32
                    or unit and (not re.fullmatch(r'[A-Za-zµμ℃°%/·²³一-龥]+', unit)
                                 or any(unicodedata.numeric(character, None) is not None for character in unit)
                                 or not any(unit in chunks[number - 1].text for number in item['source_numbers']))):
                raise ValueError
            label = labels[index] if len(data['calculations']) <= len(labels) else str(index + 1)
            rendered.append(f'**计算结果{label}**：{_calculate(expression)}'
                            + (' ' + unit if unit else '') + citations)
            if _unequal_weighted_average(expression_tree, expression.translate(_TRANSLATION).strip()):
                rendered.append('该算式按权重分配各项贡献；权重不同，不能把各项按相同权重直接平均。' + citations)
            used.extend(number for number in item['source_numbers'] if number not in used)
        if data['calculations'] and isinstance(question, str) and re.search(r'假设|算例|示例', question):
            rendered.append('以上仅为问题给定假设数值的计算，不能据此认定现场实测结果。')
        if not data['calculations']:
            rendered.append('现有资料或输入不足，未给出可核验的计算式。')
            used = list(range(1, len(chunks) + 1))
        for number in used:
            text = chunks[number - 1].text
            if not text.strip():
                raise ValueError
            display_quote = text.replace('\r\n', '\n').replace('\r', '\n')
            rendered.append('原文摘录：' + escaped(display_quote).replace('\n', '\n原文：') + f'[{number}]')
        answer = '\n\n'.join(rendered)
        answer.encode('utf-8')
        return answer
    except (ValueError, TypeError, KeyError, SyntaxError, RecursionError, UnicodeError):
        raise RuntimeError('answer_calculation_invalid') from None


def _calculate(expression):
    expression = expression.translate(_TRANSLATION).strip()
    try:
        if not 0 < len(expression) <= 256 or not re.fullmatch(r'[0-9.+*/()\s-]+', expression):
            raise ValueError
        nesting = 0
        for character in expression:
            nesting += (character == '(') - (character == ')')
            if nesting > 16:
                raise ValueError
        tree = ast.parse(expression, mode='eval')
        if sum(1 for _ in ast.walk(tree)) > 64:
            raise ValueError

        def evaluate(node, depth=0):
            if depth > 16:
                raise ValueError
            if isinstance(node, ast.Constant) and type(node.value) in (int, float):
                token = ast.get_source_segment(expression, node)
                if (token is None or not re.fullmatch(r'(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)', token)
                        or sum(character.isdigit() for character in token) > 18):
                    raise ValueError
                value = Decimal(token)
            elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
                value = evaluate(node.operand, depth + 1)
                if isinstance(node.op, ast.USub):
                    value = -value
            elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
                left, right = evaluate(node.left, depth + 1), evaluate(node.right, depth + 1)
                if isinstance(node.op, ast.Add):
                    value = left + right
                elif isinstance(node.op, ast.Sub):
                    value = left - right
                elif isinstance(node.op, ast.Mult):
                    value = left * right
                else:
                    value = left / right
            else:
                raise ValueError
            if not value.is_finite() or abs(value) > Decimal('1e18') or value and abs(value) < Decimal('1e-18'):
                raise ValueError
            return value

        with localcontext(Context(prec=28, rounding=ROUND_HALF_EVEN, Emin=-100, Emax=100)) as context:
            value = evaluate(tree.body)
            approximate = context.flags[Inexact]
        number = format(value if value else Decimal(0), 'f')
        if '.' in number:
            number = number.rstrip('0').rstrip('.')
        display = ' '.join(expression.split())
        return f'{display} {"≈" if approximate else "="} {number}'
    except (SyntaxError, ValueError, TypeError, DecimalException, RecursionError):
        raise RuntimeError('answer_calculation_invalid') from None


class CalculationStream:
    """Only <calc>...</calc> is a calculation; never expose an unfinished tag.

    Inputs and formula selection remain the model's responsibility. This does not
    validate ordinary prose arithmetic, source support, units or engineering meaning.
    """

    def __init__(self):
        self.pending = ''

    def feed(self, text, *, final=False):
        self.pending += text
        output = []
        cursor = 0
        while cursor < len(self.pending):
            position = self.pending.find('<', cursor)
            if position < 0:
                output.append(self.pending[cursor:])
                cursor = len(self.pending)
                break
            output.append(self.pending[cursor:position])
            cursor = position
            # Only a possible tag needs case normalization, even in a long batch.
            lower = self.pending[position:position + 7].lower()
            if lower.startswith('<calc>'):
                if not self.pending.startswith('<calc>', position):
                    raise RuntimeError('answer_calculation_invalid')
                end = self.pending.find('</calc>', position + 6, position + 6 + 256 + 7)
                if end < 0:
                    if final or len(self.pending) - position > 6 + 256 + 7:
                        raise RuntimeError('answer_calculation_invalid')
                    interior = self.pending[position + 6:]
                    if '<' in interior and not '</calc>'.startswith(interior[interior.index('<'):]):
                        raise RuntimeError('answer_calculation_invalid')
                    break
                output.append(_calculate(self.pending[position + 6:end]))
                cursor = end + 7
            elif any(len(lower) < len(tag) and tag.startswith(lower) for tag in ('<calc>', '</calc>')):
                if final:
                    if len(lower) > 1:
                        raise RuntimeError('answer_calculation_invalid')
                    output.append('<')
                    cursor += 1
                break
            elif lower.startswith(('<calc', '</calc')):
                raise RuntimeError('answer_calculation_invalid')
            else:
                # Keep unrelated comparison signs and legacy non-calculation text.
                output.append('<')
                cursor += 1
        self.pending = self.pending[cursor:]
        return ''.join(output)
