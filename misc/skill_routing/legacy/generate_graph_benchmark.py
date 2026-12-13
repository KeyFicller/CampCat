"""Freeze graph-grounded routing cases with independent dialogue patterns."""
import argparse
import json
from pathlib import Path
import random

from .check_data import ROOT, fingerprint, sha, validate
from .protocol import graph_context_source, instruction_source, read_rows

TURNS = {
    "train": (
        ("按你复述的那两个来，选{index}并开到那屏", "run"),
        ("我确认了，直接切你列出的{index}", "run"),
        ("先问我把这两项中的哪项打开", "clarify"),
        ("这是备忘列表，当前画面维持原样", "no_match"),
        ("同事和我说过“进入{alias}”，我把原话给你记一下", "no_match"),
        ("进去{alias}供我看即可，里头的控件留给我自己处理", "run"),
    ),
    "dev": (
        ("照刚刚整理的先后顺序，第{digit}个帮我带过去", "run"),
        ("我还在比较这两页，先问我把哪页放在前面", "clarify"),
        ("这两个名字只是我说给你听的，没有授权切屏", "no_match"),
        ("导航到{alias}便结束这一回合，我接着自己看", "run"),
        ("先解释{alias}里能干什么，我还在考虑去不去", "no_match"),
    ),
    "test": (
        ("就照你上一句列的顺序，把第{digit}个界面拉到前台", "run"),
        ("我选你复述里的第{digit}个，页面到了就交给我", "run"),
        ("刚才那两项我挑{position}说的，替我切过去吧", "run"),
        ("我想先睇下你讲嗰两项入面排第{digit}嗰个，帮我开", "run"),
        ("那两屏都得看呀，我还没决定先翻哪屏，问我以后再切", "clarify"),
        ("对话里两个候选页面还没排优先级，帮我确认选谁", "clarify"),
        ("客服说过“切到{alias}”，这句我只是原样复述", "no_match"),
        ("今天到此为止，撤掉去{alias}的打算，留在原画面", "no_match"),
        ("去{alias}露出页面就行，后续操作我接手", "run"),
        ("只需要你口头讲清{alias}的功能，暂时留在这屏", "no_match"),
        ("我想在{alias}内自动搜索某个玩家并提交，这才是这次要做的操作", "no_match"),
    ),
    "test_new_skill": (
        ("按你回话里的排列，帮我进没有排在第{opposite}的那个", "run"),
        ("替我翻到你刚才把它放在第{digit}的那屏，我来继续看", "run"),
        ("这两个页面我拿不准，帮我确认一下到底先选谁", "clarify"),
        ("先给我停在当前画面，关于刚说的{alias}只是记个待办", "no_match"),
        ("能把{alias}那一屏显示给我么，页面内的具体动作先放一放", "run"),
        ("请帮我核实{alias}的所有条目内容，并生成统计", "no_match"),
    ),
}

CLUES = {
    "sanguo.map-reports": "有个人、同盟、收藏三个页签的记录页",
    "sanguo.map-mail": "有同盟、通告、分组、系统几个页签的收件页",
    "sanguo.map-inventory": "有战法、宝物、道具、外观、货币页签的页面",
}

CONTEXT = {
    "train": ("我记了两个想看的地方，{a}和{b}。", "我记下的顺序是{a}、{b}。"),
    "dev": ("先把去{a}和去{b}这两件事记下来。", "这轮的提议依次是{a}、{b}。"),
    "test": ("候选页面我数到两个，一个是{a}，另一个是{b}。", "你刚列的是{a}，然后是{b}。"),
    "test_new_skill": ("我想比较{a}与{b}两个界面。", "刚才我先提{a}，再提{b}。"),
}

def generate(catalog, graph, earlier):
    nav = [skill for skill in catalog.values() if skill["effect"] == "navigation"]
    routes = {(link["name"], link["from"], link["to"]) for link in graph["links"]}
    for skill in nav:
        if (skill["name"], skill["from"], skill["to"]) not in routes:
            raise ValueError(f"Audited route is missing from graph: {skill['name']}")
        if not graph["descriptions"].get(skill["to"]):
            raise ValueError(f"Goal page has no description: {skill['to']}")
    used = {fingerprint(row) for row in earlier}
    cases = []

    def add(split, group, anchor, candidates, text, decision, skill=None, history=None):
        expected = {"decision": decision}
        if decision == "run":
            expected["skill"] = skill
        if decision == "clarify":
            expected["question"] = "你想先打开哪个页面？"
        row = {"id": f"{split}/graph-v1/{group}/{len(cases)}", "intent_group": f"graph-v1/{group}",
               "split": split, "graph": graph["graph"], "anchor": anchor, "request": text,
               "history": (history or []) + [{"role": "user", "text": text}],
               "candidates": [s["name"] for s in candidates], "preflight_excluded": [],
               "expected": expected}
        key = fingerprint(row)
        if key in used:
            return
        used.add(key)
        random.Random(row["id"]).shuffle(row["candidates"])
        cases.append(row)

    for split, patterns in TURNS.items():
        is_new = split == "test_new_skill"
        for target in nav:
            if bool(target.get("heldout")) != is_new:
                continue
            anchor = target["from"]
            pool = [s for s in nav if s["from"] == anchor and (is_new or not s.get("heldout"))]
            rivals = [s for s in pool if s != target]
            if split != "train":
                rivals = rivals[:2]
            for j, rival in enumerate(rivals):
                a, b = target["aliases"][j % 3], rival["aliases"][(j + 1) % 3]
                for n, (template, decision) in enumerate(patterns):
                    second = (n + j) % 2 == 0
                    ordered = (b, a) if second else (a, b)
                    history = [{"role": role, "text": line.format(a=ordered[0], b=ordered[1])}
                               for role, line in zip(("user", "assistant"), CONTEXT[split], strict=True)]
                    text = template.format(alias=a, index="第二项" if second else "第一项",
                                           digit="二" if second else "一", position="后" if second else "前",
                                           opposite="一" if second else "二")
                    group = f"{split}/dialogue/{target['name']}/{rival['name']}"
                    add(split, group, anchor, pool, text, decision, target["name"], history)

    for skill, clue in CLUES.items():
        target = catalog[skill]
        pool = [s for s in nav if s["from"] == target["from"] and not s.get("heldout")]
        for request, decision in (
            (f"帮我打开{clue}，停在那屏就可以。", "run"),
            (f"提供一下{clue}的位置说明，先不要替我进入。", "no_match"),
        ):
            add("test", f"test/page-clue/{skill}", target["from"], pool, request, decision, skill)

    for target in nav:
        if target["from"] == "sanguo.map":
            continue
        pool = [s for s in nav if s["from"] == "sanguo.map" and not s.get("heldout")]
        if any(source == "sanguo.map" and goal == target["to"] for _, source, goal in routes):
            continue
        if not any(source == "sanguo.map" and goal == target["from"] for _, source, goal in routes):
            continue
        split = "test_new_skill" if target.get("heldout") else "test"
        if split == "test_new_skill":
            pool = [s for s in nav if s["from"] == "sanguo.map"]
        goal = target["aliases"][1]
        add(split, f"{split}/no-direct/{target['name']}", "sanguo.map", pool,
            f"我要求从这里一步就到{goal}，需要先切到任何中间页的话就别动。", "no_match")
    return cases

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph", type=Path, required=True)
    args = parser.parse_args()
    graph = json.loads(args.graph.read_text())
    catalog = {s["name"]: s for s in json.loads((ROOT / "catalog.json").read_text())["skills"]}
    rows = generate(catalog, graph, read_rows(ROOT / "cases.jsonl"))
    validate(rows, catalog)
    data_file, graph_file, manifest_file = (ROOT / name for name in
        ("graph-cases.jsonl", "graph-sanguo.json", "graph-frozen.json"))
    if any(path.exists() for path in (data_file, graph_file, manifest_file)):
        raise FileExistsError("Graph benchmark already frozen")
    data_file.write_text("".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows))
    graph_file.write_bytes(args.graph.read_bytes())
    manifest = {
        "graph_file": graph_file.name, "cases_file": data_file.name,
        "files": {path.name: sha(path) for path in (data_file, graph_file, ROOT / "catalog.json")},
        "protocol": {"selection_instruction": instruction_source(), "graph": graph_context_source(),
                     "context": 2048, "max_output_tokens": 96, "temperature": 0},
    }
    manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    for split in TURNS:
        print(split, sum(row["split"] == split for row in rows))

if __name__ == "__main__":
    main()
