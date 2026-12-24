"""Bounded Decimal arithmetic shared by SDK answers and host streams."""
import ast
import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Context, Decimal, DecimalException, Inexact, ROUND_HALF_EVEN, localcontext

from .answer_visibility import iter_prose_spans

TRANSLATION = str.maketrans('×÷＋－−／（）', '*/+--/()')
ARITHMETIC = (
    '仅在需要代入四则运算时，将算式写在 <calc> 与 </calc> 内。只写十进制数、括号及四则运算符，'
    '不写等号或另报计算结果，系统会填入算式和结果。单位放在标签外，输入不全时说明缺项。'
)


@dataclass(frozen=True, slots=True)
class ArithmeticResult:
    value: Decimal
    display: str
    additive: bool


def evaluate_expression(expression: str, *, check_input: Callable[[Decimal], bool] | None = None) -> ArithmeticResult:
    expression = expression.translate(TRANSLATION).strip()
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

        def evaluate(node: ast.AST, depth: int = 0) -> Decimal:
            if depth > 16:
                raise ValueError
            signed = isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub))
            literal = node.operand if isinstance(node, ast.UnaryOp) and signed else node
            if isinstance(literal, ast.Constant) and type(literal.value) in (int, float):
                token = ast.get_source_segment(expression, literal)
                if (token is None or not re.fullmatch(r'(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)', token)
                        or sum(character.isdigit() for character in token) > 18):
                    raise ValueError
                value = Decimal(token)
                if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
                    value = -value
                if check_input is not None and not check_input(value):
                    raise ValueError
            elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
                if check_input is not None and isinstance(node.operand, ast.UnaryOp):
                    raise ValueError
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
            if check_input is not None and not any(isinstance(part, ast.BinOp) for part in ast.walk(tree)):
                raise ValueError
            value = evaluate(tree.body)
            approximate = context.flags[Inexact]
        number = format(value if value else Decimal(0), 'f')
        if '.' in number:
            number = number.rstrip('0').rstrip('.')
        display = ' '.join(expression.split())
        return ArithmeticResult(value, f'{display} {"≈" if approximate else "="} {number}',
                                not any(isinstance(node, (ast.Mult, ast.Div)) for node in ast.walk(tree)))
    except (SyntaxError, ValueError, TypeError, DecimalException, RecursionError):
        raise RuntimeError('answer_calculation_invalid') from None


def calculate(expression: str, *, check_input: Callable[[Decimal], bool] | None = None) -> str:
    return evaluate_expression(expression, check_input=check_input).display


class CalculationStream:
    """Only <calc>...</calc> is a calculation; never expose an unfinished tag.

    Inputs and formula selection remain the model's responsibility. This does not
    validate ordinary prose arithmetic, source support, units or engineering meaning.
    """

    def __init__(self) -> None:
        self.pending = ''

    def feed(self, text: str, *, final: bool = False) -> str:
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
                output.append(calculate(self.pending[position + 6:end]))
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


def render_calculations(prose: str) -> str:
    """Substitute explicit operations in plain prose, preserving literal examples."""
    if '<calc' not in prose.lower() and '</calc' not in prose.lower():
        return prose
    return ''.join(text if code else CalculationStream().feed(text, final=True)
                   for code, text in iter_prose_spans(prose))
