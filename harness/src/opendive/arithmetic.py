"""Small, closed grammar for exact arithmetic in Ask. No code, lookups or model calls."""
from __future__ import annotations

import ast
from fractions import Fraction
import re

_NUMBER = r"(?:[0-9]{1,24}(?:\.[0-9]{1,16})?)"
_OPS = (
    (r"times|multiplied by|умнож(?:ить|ь) на|per|mal|por|fois", "*"),
    (r"divided by|раздел(?:ить|и) на|поделить на|diviso|dividido por|divisé par", "/"),
    (r"plus|плюс|più|más|mais", "+"),
    (r"minus|минус|meno|menos|moins", "-"),
)
_MORE = (
    (r"subtract|вычти|отними|sottrai|resta|soustrais", "-"),
    (r"add|прибавь|добавь|aggiungi|suma|ajoute", "+"),
    (r"multiply (?:it )?by|умножь на|moltiplica per", "*"),
    (r"divide (?:it )?by|раздели на|dividi per", "/"),
)


def calculate(text: str, previous: str | None = None) -> str | None:
    if len(text) > 200:
        return None
    s = " ".join(text.casefold().split()).strip(" ?!.。？")
    s = re.sub(r"[!?.] (?:reply with only (?:the result|the number)|ответь только числом|solo il risultato)$", "", s)
    s = re.sub(r"^(?:calculate|compute|what is|what's|сколько(?: будет)?|посчитай|вычисли|calcola|quanto fa|"
               r"cuánto es|combien font|wie viel ist)[: ]+", "", s)
    s = s.replace("×", "*").replace("÷", "/").replace("−", "-")
    if re.fullmatch(r"\d{1,4}[-/]\d{1,2}[-/]\d{1,4}", s) or re.search(r"\d,\d{3}\b", s):
        return None
    s = re.sub(r"(?<=\d)[,](?=\d)", ".", s)
    if previous and re.fullmatch(rf"-?{_NUMBER}", previous):
        for command, op in _MORE:
            m = re.fullmatch(rf"(?:now |теперь |ora |ahora )?(?:{command}) ({_NUMBER})"
                             r"(?: from (?:that number|it|the result)| to (?:it|that number)| из результата)?", s)
            if m:
                s = f"{previous}{op}{m[1]}"
                break
    for words, op in _OPS:
        s = re.sub(rf" (?:{words}) ", op, s)
    s = re.sub(r"(?<=\d)\s*[xх]\s*(?=\d)", "*", s)
    if not re.fullmatch(r"[0-9.()+*/ -]+", s) or not re.search(r"\d\s*\)?\s*[+*/-]", s):
        return None
    if sum(s.count(c) for c in "()+-*/") > 24 or "//" in s or "**" in s:
        return None

    def value(node):
        if isinstance(node, ast.Constant):
            raw = ast.get_source_segment(s, node)
            if raw and re.fullmatch(_NUMBER, raw):
                return Fraction(raw)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            v = value(node.operand)
            return v if isinstance(node.op, ast.UAdd) else -v
        if isinstance(node, ast.BinOp):
            left, right = value(node.left), value(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                return left / right
        raise ValueError

    try:
        answer = value(ast.parse(s, mode="eval").body)
    except (SyntaxError, ValueError, ArithmeticError):
        return None
    # Finite decimals are displayed exactly. Keep recurring decimals as exact fractions.
    if 10**16 % answer.denominator:
        return str(answer)
    scaled = abs(answer.numerator) * 10**16 // answer.denominator
    whole, part = divmod(scaled, 10**16)
    return ("-" if answer < 0 else "") + f"{whole}.{part:016d}".rstrip("0").rstrip(".")
