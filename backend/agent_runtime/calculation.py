"""Bounded exact arithmetic with Decimal output for SDK answers and host streams."""
import ast
import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DecimalException,
    Inexact,
    localcontext,
)
from fractions import Fraction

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
    intermediates: tuple[Decimal, ...] = ()


def evaluate_expression(expression: str, *, check_input: Callable[[Decimal], bool] | None = None,
                        include_intermediates: bool = False) -> ArithmeticResult:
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
        intermediates: list[Decimal] = []

        def evaluate(node: ast.AST, depth: int = 0) -> Fraction:
            if depth > 16:
                raise ValueError
            signed = isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub))
            literal = node.operand if isinstance(node, ast.UnaryOp) and signed else node
            if isinstance(literal, ast.Constant) and type(literal.value) in (int, float):
                token = ast.get_source_segment(expression, literal)
                if (token is None or not re.fullmatch(r'(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)', token)
                        or sum(character.isdigit() for character in token) > 18):
                    raise ValueError
                operand = Decimal(token)
                if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
                    operand = -operand
                if check_input is not None and not check_input(operand):
                    raise ValueError
                value = Fraction(operand)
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
            if abs(value) > 10**18 or value and abs(value) < Fraction(1, 10**18):
                raise ValueError
            if include_intermediates and depth and isinstance(node, ast.BinOp):
                candidate = Decimal(value.numerator) / Decimal(value.denominator)
                if Fraction(candidate) == value:
                    intermediates.append(candidate)
            return value

        with localcontext(Context(prec=28, rounding=ROUND_HALF_EVEN, Emin=-100, Emax=100)) as context:
            if check_input is not None and not any(isinstance(part, ast.BinOp) for part in ast.walk(tree)):
                raise ValueError
            # A recurring intermediate fraction may cancel out in the final result.
            exact = evaluate(tree.body)
            context.clear_flags()
            value = Decimal(exact.numerator) / Decimal(exact.denominator)
            approximate = context.flags[Inexact]
        number = format(value if value else Decimal(0), 'f')
        if '.' in number:
            number = number.rstrip('0').rstrip('.')
        display = ' '.join(expression.split())
        return ArithmeticResult(value, f'{display} {"≈" if approximate else "="} {number}',
                                not any(isinstance(node, (ast.Mult, ast.Div)) for node in ast.walk(tree)),
                                tuple(intermediates))
    except (SyntaxError, ValueError, TypeError, ZeroDivisionError, DecimalException, RecursionError):
        raise RuntimeError('answer_calculation_invalid') from None


def calculate(expression: str, *, check_input: Callable[[Decimal], bool] | None = None) -> str:
    return evaluate_expression(expression, check_input=check_input).display


class CalculationStream:
    """Only <calc>...</calc> is a calculation; never expose an unfinished tag.

    Inputs and formula selection remain the model's responsibility. This does not
    validate ordinary prose arithmetic, source support, units or engineering meaning.
    """

    _PREFIX = 256 + 2  # Formula, preceding boundary and equals sign.
    _ECHO = 96  # Longer continuations are emitted unchanged.
    _UNIT = re.compile(r'[a-zA-Z\u4e00-\u9fff°℃%²³]{0,8}')

    def __init__(self) -> None:
        self.pending = ''
        self._before = '\n'
        self._number = ''

    def _render(self, expression: str) -> str:
        display = calculate(expression)
        if re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', expression.strip()):
            # A label or ordinal tagged as arithmetic has no operation to show.
            return expression.strip()
        formula, _, self._number = display.partition(' = ')
        # Keep already streamed text. Only an entire matching clause can stand
        # in for the formula; matching an operand suffix would change the math.
        clauses = re.split(r'[\n\r。；;！？]|(?<=[A-Za-z\u4e00-\u9fff])[：:，]', self._before)
        self._before = ''
        if self._number and len(clauses) > 1:
            prefix = clauses[-1].translate(TRANSLATION).replace('＝', '=')
            if re.findall(r'[0-9.]+|\S', prefix) == re.findall(r'[0-9.]+|\S', formula) + ['=']:
                return self._number
        return display

    def _repeat(self, cursor: int, final: bool) -> tuple[str, int] | None:
        # Only defer a short prospective echo, never a whole sentence or answer.
        # An ambiguous continuation (including another operation) passes through.
        probe = self.pending[cursor:cursor + self._ECHO]
        end = re.search(r'[。；;！？\r\n]', probe)
        if not end and len(probe) == self._ECHO:
            return '', cursor
        complete = bool(end) or final
        phrase = probe[:end.start()] if end else probe
        parts = re.split(r'[=＝]|，即', phrase, maxsplit=1)
        if len(parts) == 1:
            if not complete and self._UNIT.fullmatch(phrase.removesuffix('，').strip(' \t')):
                return None
            return '', cursor
        unit = parts[0].strip(' \t')
        if not self._UNIT.fullmatch(unit):
            return '', cursor
        echo = parts[1].strip(' \t')
        if not echo.startswith(self._number):
            return None if not complete and self._number.startswith(echo) else ('', cursor)
        repeated_unit = echo[len(self._number):].lstrip(' \t')
        if not complete and unit.startswith(repeated_unit):
            return None
        if complete and repeated_unit == unit:
            return parts[0].rstrip(' \t'), cursor + len(phrase.rstrip(' \t'))
        return '', cursor

    def feed(self, text: str, *, final: bool = False) -> str:
        self.pending += text
        output = []
        cursor = 0
        while cursor < len(self.pending):
            if self._number:
                repeat = self._repeat(cursor, final)
                if repeat is None:
                    break
                unit, cursor = repeat
                output.append(unit)
                self._number = ''
            position = self.pending.find('<', cursor)
            plain = self.pending[cursor:position if position >= 0 else None]
            self._before = (self._before + plain[-self._PREFIX:])[-self._PREFIX:]
            output.append(plain)
            cursor += len(plain)
            if position < 0:
                break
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
                output.append(self._render(self.pending[position + 6:end]))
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
                self._before = ''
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
