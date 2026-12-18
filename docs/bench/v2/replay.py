"""Recalculate the component results from the CSVs. No apps, network or packages required."""

import csv
from collections import defaultdict
from pathlib import Path
from statistics import median


def load(name):
    with Path(__file__).with_name(name + ".csv").open(encoding="utf-8", newline="") as src:
        return list(csv.DictReader(src))


def grouped(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[key(row)].append(row)
    return groups


def ratio(flags):
    flags = list(flags)
    return f"{sum(flags)}/{len(flags)}"


def command_group(r):
    group, lang = r["group"], r["language"]
    if group not in ("app", "browser"):
        return group
    return lang if lang in ("ZH", "ES") else group + " " + lang


def ms(rows):
    return median(float(r["ms"]) for r in rows)


def commands():
    data = load("commands")
    models = ("old", "v2", "freefall", "skydive")
    groups = grouped(data, command_group)
    groups["all"] = data
    print("Local commands", *models)
    for key, rows in groups.items():
        print(key, *(ratio(r[m] == r["expected"] for r in rows) for m in models))


def controls():
    sections = grouped(load("controls"), lambda r: r["series"])
    # The arrow run re-tested only the four labels whose text changed.
    arrows = sections["arrow"]
    keys = {(r["site"], r["target"]) for r in arrows}
    literal = arrows + [r for r in sections["main"] if r["method"] == "ocr"
                        and r["model"] != "old" and (r["site"], r["target"]) not in keys]
    print("\nWeb controls, hits per 20 distinct targets and median ms over all 60 requests")
    for series, records in (("main", sections["main"]), ("literal", literal), ("paired", sections["paired"])):
        for key, rows in grouped(records, lambda r: (r["scale"], r["model"], r["method"])).items():
            targets = grouped(rows, lambda r: (r["site"], r["target"]))
            if len(targets) != 20 or any(sorted(r["run"] for r in t) != ["1", "2", "3"]
                                         or len({r["clicked"] for r in t}) != 1 for t in targets.values()):
                raise ValueError(f"Missing or inconsistent repeat in {series} {key}")
            unique = [t[0] for t in targets.values()]
            hits = ratio(r["target"] == r["clicked"] for r in unique)
            off = sum(bool(r["x"]) and not r["clicked"] for r in unique)
            wrong = sum(bool(r["clicked"]) and r["clicked"] != r["target"] for r in unique)
            print(series, *key, hits, round(ms(rows), 3), "outside", off, "wrong control", wrong)
            if series == "paired":
                print("  total", ratio(r["target"] == r["clicked"] for r in rows), "pass medians",
                      *(round(ms(run)) for run in grouped(rows, lambda r: r["run"]).values()))
    pair = grouped(sections["paired"], lambda r: r["model"])
    print(f"Paired median reduction {(1 - ms(pair['v2']) / ms(pair['old'])):.1%}")


def invoice():
    bounds = {r["target"]: [float(r[k]) for k in ("left", "top", "right", "bottom")] for r in load("boxes")}
    print("\nInvoice fixture, hits and median ms")
    for key, rows in grouped(load("invoice"), lambda r: (r["model"], r["method"])).items():
        if key[1] == "ocr":
            hits = []
            for r in rows:
                left, top, right, bottom = bounds[r["target"]]
                hits.append(left <= float(r["x"]) < right and top <= float(r["y"]) < bottom)
            print(*key, ratio(hits), round(ms(rows), 3))
        else:
            for ordinal, cases in grouped(rows, lambda r: r["request"] != r["target"]).items():
                print(key[0], "ordinal" if ordinal else "label", ratio(r["matched"] == r["target"] for r in cases))


def grid_ok(row, model):
    x, y = float(row[model + "_x"]), float(row[model + "_y"])
    if row.get("kind") in ("empty", "two"):
        return x < 0 and y < 0
    size, cell = int(row["size"]), int(row["cell"])
    side, gap = size // 16, size // 512
    top, left = (cell // 16) * side, (cell % 16) * side
    return left + gap <= x < left + side and top + gap <= y < top + side


def grid():
    print("\nGrid, correct outcomes and detector median ms")
    for (size, kind), rows in grouped(load("grid"), lambda r: (r["size"], r["kind"])).items():
        for model in ("old", "v2", "skydive"):
            time = "" if model == "old" else round(median(int(r[model + "_ns"]) for r in rows) / 1e6, 3)
            print(size, kind, model, ratio(grid_ok(r, model) for r in rows), time)
    for size, rows in grouped(load("sweep"), lambda r: r["size"]).items():
        if sorted(int(r["cell"]) for r in rows) != list(range(256)):
            raise ValueError(f"Incomplete sweep at size {size}")
        for model in ("old", "v2"):
            print(size, "sweep", model, ratio(grid_ok(r, model) for r in rows))


if __name__ == "__main__":
    commands()
    controls()
    invoice()
    grid()
    for model, rows in grouped(load("waits"), lambda r: r["model"]).items():
        print("Simulated activation waits in ms", model, sum(int(r["sleep_ms"]) for r in rows))
