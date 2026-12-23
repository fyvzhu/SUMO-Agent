"""Shape computed traffic statistics for the chat renderer. No simulation or I/O."""


def item(label, count):
    return {"label": label if len(label) <= 100 else label[:99] + "…", "count": count}


def distribution(kind, items):
    title = {"donut": "计划车型占比", "bars": "分时段计划发车量（秒）", "turns": "计划转向占比"}
    return {"kind": kind, "title": title[kind], "items": items}


def mix_comparison(result):
    if result is None or not {"before_mix", "after_mix"} <= result.keys():
        return None
    return {"kind": "mix", "title": "计划车型构成对比",
            "before_mix": result["before_mix"], "after_mix": result["after_mix"]}
