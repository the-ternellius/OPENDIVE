"""Literal inputs for the three file roles. Leave free-form requests to the configured model."""
from __future__ import annotations

import json
import re

_COUNTS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
           "один": 1, "два": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6}
_COUNT = r"(\d{1,2}|" + "|".join(_COUNTS) + r")"
_SIDE = r"([1-9]\d{0,3}(?:\.\d{1,4})?|0\.\d{1,4})"
_SIZE = r"\s*(?:by|x|×|х|на)\s*".join([_SIDE] * 3)
_LAYOUT = r"(stacked|stack|tower|row|стопка|башня|ряд)"


def blocks(text: str) -> dict | None:
    """A stack or row of equal boxes specified as a count and three lengths in model units."""
    s = " ".join(text.lower().split()).rstrip(".!")
    s = re.sub(r"^(?:create|make|build|сделай|построй|создай) (?:a )?(?:(?:3d|3д) (?:model of |модель )?)?", "", s)
    s = re.sub(r" (?:starting )?at the origin$|, starting at the origin$| от начала координат$", "", s)
    m = re.fullmatch(_COUNT + " " + _LAYOUT + " " + _SIZE + r" (cubes?|boxes|blocks)", s)
    if m:
        count, layout, x, y, z, kind = m.groups()
    else:
        m = re.fullmatch(_LAYOUT + r" (?:из |of )?" + _COUNT +
                         r" (cubes?|boxes|blocks|кубов|куба|блоков|блока) (?:размером |of size )?" + _SIZE, s)
        if not m:
            return None
        layout, count, kind, x, y, z = m.groups()
    n = _COUNTS[count] if count in _COUNTS else int(count)
    size = [float(t) for t in (x, y, z)]
    if not (1 <= n <= 48 and min(size) > 0):
        return None
    if kind.startswith(("cube", "куб")) and len(set(size)) != 1:
        return None
    axis = 0 if layout in ("row", "ряд") else 2
    boxes = []
    for i in range(n):
        pos = [0, 0, 0]
        pos[axis] = round(i * size[axis], 4)
        boxes.append({"origin": pos, "size": size})
    return {"type": "model", "boxes": boxes}


def literal(role: str, text: str) -> str | None:
    def valid(label: str) -> bool:
        return 0 < len(label) <= 45 and label.isprintable()

    doc = None
    if role == "design":
        doc = blocks(text)
    elif role == "diagrams" and ("\u2192" in text or "->" in text):
        nodes = [n.strip() for n in re.split("→|->", text)]
        if 2 <= len(nodes) <= 8 and len(set(nodes)) == len(nodes) and all(map(valid, nodes)):
            doc = {"type": "diagram", "nodes": nodes, "edges": [[i, i + 1] for i in range(len(nodes)-1)]}
    elif role == "tables" and "\t" in text:
        headers, *rows = [line.split("\t") for line in text.splitlines()]
        if (1 <= len(headers) <= 12 and len(headers) == len(set(headers)) and all(map(valid, headers))
                and 1 <= len(rows) <= 200 and all(len(row) == len(headers) for row in rows)
                and all(len(c) <= 100 and c.isprintable() for row in rows for c in row)):
            doc = {"type": "table", "headers": headers, "rows": rows}
    if doc is None:
        return None
    result = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
    return result if len(result) <= 12000 else None
