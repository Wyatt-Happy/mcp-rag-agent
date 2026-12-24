"""Shared decision criteria and deterministic checks on model-written prose.

These checks do not confer access. Inputs must come from this turn's authorized
receipts. Literal support is necessary for a quoted value, not proof of meaning.
"""
import re
import unicodedata
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from .answer_visibility import _Markdown
from .calculation import evaluate_expression

GOAL_REVIEW = (
    "以用户最后明确的要求为准。先分清交付对象、所需字段和证据范围，保留时间、版本、否定和排除条件。"
    "只有承接前文时才继承仍有效的约束。已经撤销的目标不再执行，新问题不沿用旧对象。"
    "只要求暂停或结束时直接确认，不查询。资料能回答的静态事实与必须实查的实时状态分开处理。"
)
ANSWER_REVIEW = (
    "交付前逐项核对用户要求。确认对象、时间、单位和比较方向一致，区分必要条件与充分条件，"
    "不要把缺失当否定或把局部样本当总数。跨来源合并需有同一对象的依据。"
    "计算时核对输入、量纲和结果，指出影响结论的缺项。只给用户需要的结论、依据和必要步骤，不展示草稿。"
)
PUBLIC_REVIEW = (
    "核实来源发布者、发布日期、适用对象与所问时点。摘要支持不了最新状态或原发布者身份时明确说明，"
    "不要从相似站名、域名或转载推断。"
)

# Exclude list ordinals and identifiers. Preserve signs, percentages and units
# when they are explicitly stated. This is intentionally not a unit converter.
_ORDINAL = re.compile(r"(?m)^[ \t]*[0-9]{1,4}(?:[.)][ \t]+|、)")
_VALUE = re.compile(
    r"(?<![A-Za-z0-9_.])(?<![A-Za-z0-9][-#])(?P<number>[-−+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"(?P<space>[ \t]*)(?P<unit>%|‰|°[CF]|[A-Za-zμ]+[23]?(?:[/·][A-Za-zμ]+[23]?)*)?"
)
# A space followed by an ordinary English word is not a measurement suffix.
# Only recognize spaced all-lowercase symbols with a known unit spelling.
_SYMBOL = re.compile(
    r"(?:[qryzafpnumcdhkμ]?(?:s|g|m[23]?|l|mol|cd|rad|sr|kat)|min|h|d|t|bar|atm|psi|ppm|ppb|ft|in|lb)"
)


def _unit(match: re.Match[str]) -> str:
    unit = match["unit"] or ""
    if match["space"] and unit.isascii() and unit.isalpha() and unit.islower() and not _SYMBOL.fullmatch(unit):
        return ""
    return unit


def _values(text: str) -> set[tuple[Decimal, str]]:
    values: set[tuple[Decimal, str]] = set()
    for match in _VALUE.finditer(unicodedata.normalize("NFKC", text)):
        token = match["number"].replace(",", "").replace("−", "-")
        try:
            values.add((Decimal(token), _unit(match)))
        except InvalidOperation:
            continue
    return values


def supported_values(claim: str, excerpts: Iterable[str]) -> bool:
    """Check numeric literals against the attached excerpts, never unrelated hits."""
    required = _values(_ORDINAL.sub("", claim))
    if not required:
        return True
    available = {pair for quote in excerpts for pair in _values(quote)}
    return required <= available


_EXPRESSION = re.compile(r"<calc>([^<>]{1,256})</calc>")


def verified_claim(text: str, excerpts: list[str], *, question: str = "", calculations: object = ()) -> str | None:
    """Check reported facts against quotations and derive only explicit, grounded arithmetic."""
    if not isinstance(calculations, (list, tuple)):
        return None
    if not calculations and "<calc" not in text.lower() and "</calc" not in text.lower():
        return text if supported_values(text, excerpts) else None
    facts = _EXPRESSION.sub(" ", text)
    if "<calc" in facts.lower() or "</calc" in facts.lower():
        return None
    allowed = {pair for source in excerpts for pair in _values(source)}
    grounded = {value for value, _ in allowed}
    assumptions = _values(question)
    symbols: dict[Decimal, set[str]] = {}
    for value, unit in allowed | assumptions:
        symbols.setdefault(value, set()).add(unit)
    used: set[Decimal] = set()

    def derive(expression: str) -> tuple[str, str]:
        operands: set[Decimal] = set()

        def available(value: Decimal) -> bool:
            operands.add(value)
            return value in symbols

        result = evaluate_expression(expression, check_input=available)
        if not operands.intersection(grounded):
            raise ValueError
        # A new result may feed a later expression of this section only.
        # Do not infer unit conversions, products or ratios of measurements.
        units = {symbol for value in operands for symbol in symbols[value]}
        if len(units) != 1 or (not result.additive and units != {""}):
            raise ValueError
        unit = units.pop()
        allowed.add((result.value, unit))
        symbols.setdefault(result.value, set()).add(unit)
        grounded.add(result.value)
        used.update(operands)
        return result.display, unit

    def render(match: re.Match[str]) -> str:
        display, expected = derive(match[1])
        # The renderer supplies the number. Any suffix outside the tag must
        # still agree with the unit of the operands.
        suffix = unicodedata.normalize("NFKC", text[match.end():match.end() + 64])
        stated = _VALUE.match("0" + suffix)
        if stated is None or stated["number"] != "0" or _unit(stated) != expected:
            raise ValueError
        return display

    try:
        for expression in calculations:
            if type(expression) is not str:
                return None
            derive(expression)
        answer = _EXPRESSION.sub(render, text)
    except (RuntimeError, ValueError):
        return None
    # A value supplied by the user may be repeated as an input, not as an
    # unrelated fact or the claimed result of a model-authored operation.
    allowed.update(pair for pair in assumptions if pair[0] in used)
    return answer if _values(_ORDINAL.sub("", facts)) <= allowed else None


# Match whole URL candidates before comparing; a subdomain, path, query or
# fragment cannot borrow the authority of a genuine result on the same site.
_LINK = re.compile(
    r"(?i)(?<![a-z0-9_@.-])(?:https?://[^\s<>「」“”‘’《》【】\"'，。！？；、（）\[\]]+"
    r"|(?:[a-z0-9][a-z0-9-]*\.)+[a-z]{2,}(?::[0-9]+)?(?:[/?#][^\s<>「」“”‘’《》【】\"'，。！？；、（）\[\]]*)?)"
)


class WebLinkStream:
    """Delay only a potential link, so a split URL cannot leak an unchecked path."""

    def __init__(self, urls: Iterable[str]) -> None:
        self.allowed: set[str] = set()
        self.hosts: set[str] = set()
        self._markdown = _Markdown()
        self._pending: list[str] = []
        self._example: list[str] = []
        for url in urls:
            if not isinstance(url, str) or not url.isprintable() or " " in url or "\\" in url:
                continue
            try:
                parsed = urlsplit(url)
                if (parsed.scheme in ("https", "http") and parsed.hostname and parsed.username is None
                        and parsed.password is None and parsed.port != 0):
                    self.allowed.add(url)
                    self.hosts.add(parsed.netloc.casefold())
            except ValueError:
                continue

    def _checked(self, match: re.Match[str]) -> str:
        candidate = match[0]
        if candidate in self.allowed:
            return candidate
        link = candidate.rstrip(".,!?:;")
        if link.endswith(")"):
            excess = max(link.count(")") - link.count("("), 0)
            closing = len(link) - len(link.rstrip(")"))
            link = link[:len(link) - min(excess, closing)]
        if link in self.allowed or link.casefold() in self.hosts:
            return candidate
        return "（网址未核实）" + candidate[len(link):]

    def _flush(self) -> str:
        word = "".join(self._pending)
        self._pending.clear()
        return _LINK.sub(self._checked, word)

    def feed(self, text: str, *, final: bool = False) -> str:
        output: list[str] = []
        for char in text:
            self._markdown.advance(char)
            if self._markdown.code is not None:
                if self._pending:
                    output.append(self._flush())
                # A dangling backtick is prose. Keep a possible example private
                # until the code delimiter closes, even across SSE frames.
                if self._example or char.isascii() and char.isalnum():
                    self._example.append(char)
                else:
                    output.append(char)
                continue
            if self._example:
                output.extend(self._example)
                self._example.clear()
            if (char.isspace()
                    or char in "<>「」“”‘’《》【】\"'，。！？；、（）[]：\x60"):
                if self._pending:
                    output.append(self._flush())
                output.append(char)
            elif self._pending or char.isascii() and (char.isalnum() or char in "@_.-"):
                self._pending.append(char)
            else:
                output.append(char)
        if final and self._pending:
            output.append(self._flush())
        if final and self._example:
            self._markdown.advance("\n")
            word = "".join(self._example)
            self._example.clear()
            output.append(word if self._markdown.code is None else _LINK.sub(self._checked, word))
        return "".join(output)


def verified_links(text: str, urls: Iterable[str]) -> str:
    """Keep only returned URLs or their exact hosts in a web answer's prose."""
    return WebLinkStream(urls).feed(text, final=True)
