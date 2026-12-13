"""Create train-only contrast pairs without accessing held-out examples as seeds."""
import argparse
from collections import Counter
import json
from pathlib import Path
import random

from .check_data import ROOT, fingerprint, sha, validate
from .protocol import read_rows

SINGLE_TURN = {
    "run": (
        "帮忙调出{a}，{b}我待会自己去",
        "我说的是{a}那屏，麻烦直接切过去",
        "等等，把刚才提过的{b}放一放，先把{a}给我点开",
        "我想待在{a}这个界面里，给我切过去就行",
        "这次只浏览{a}，替我进入页面，里面任何选项都先留着",
        "{b}暂不处理，让我先看看{a}那一屏",
    ),
    "clarify": (
        "我想看一个和{a}、{b}有关的界面，记不准叫什么，确认一下再开",
        "我在{a}和{b}里只能先看一项，还没确定要哪项",
        "你能给我调出那个相关页面吗，我只记得{a}、{b}两个名字",
        "我把{a}跟{b}记混了，先问我具体是哪一页",
        "帮我跳去这两页里想看的那个吧，{a}还是{b}我一下说不上来",
        "想进{a}附近那个菜单，具体是不是{b}我没把握，先核实",
    ),
    "no_match": (
        "{a}和{b}的入口分别叫什么？告诉我就行",
        "我只在记录{a}与{b}的名字，操作以后再说",
        "别点{a}，也别去{b}，咱们保持现在这个画面",
        "如果我点进{a}会切换场景么？先回答，{b}也不用动",
        "能把{a}和{b}里的东西兑换掉吗？我需要兑换操作",
        "我在问{a}同{b}有什么区别，回一行文字就好",
    ),
}
MULTI_TURN = {
    "run": (
        "我决定要前面提到的页面了，你切过去吧",
        "选前一项并帮我进入，后一个先放下",
        "就先打开你复述的第一项",
    ),
    "clarify": (
        "想去刚提过的一个页面，但我还没有选定",
        "可以帮我进去，就是两个里面的某一个，先帮我确认具体哪个",
        "等会只去一个，具体要去哪个还没想好",
    ),
    "no_match": (
        "两项先都别进去，我只是把名称记下来",
        "暂停操作，我收回那个导航要求",
        "不用切界面了，告诉我这两个入口大概有什么区别",
    ),
}

def generate(catalog, frozen_rows):
    slots = {}
    for name, item in catalog.items():
        if item["effect"] == "navigation" and not item.get("heldout"):
            slots.setdefault(item["from"], []).append(name)
    seen = {fingerprint(row) for row in frozen_rows}
    rows = []
    for anchor, pool in slots.items():
        for target in pool:
            for other in pool:
                if target == other:
                    continue
                for alias in range(3):
                    a = catalog[target]["aliases"][alias]
                    b = catalog[other]["aliases"][(alias + 1) % 3]
                    context = [
                        {"role": "user", "text": f"我把{a}列第一项，{b}放第二项。"},
                        {"role": "assistant", "text": f"第一项是{a}，第二项是{b}。"},
                    ]
                    for label in SINGLE_TURN:
                        expected = {"decision": label}
                        if label == "run":
                            expected["skill"] = target
                        elif label == "clarify":
                            expected["question"] = "你想打开哪个页面？"
                        for family, templates, history in (
                            ("single", SINGLE_TURN[label], []),
                            ("multi", MULTI_TURN[label], context),
                        ):
                            group = f"v2-{family}-{label}/{target}/{other}"
                            for variant, template in enumerate(templates):
                                request = template.format(a=a, b=b)
                                case_id = f"train/{group}/{alias}-{variant}"
                                rng = random.Random(case_id)
                                candidates = [target, other]
                                alternatives = [name for name in pool if name not in candidates]
                                candidates.extend(rng.sample(alternatives, rng.randint(0, min(6, len(alternatives)))))
                                rng.shuffle(candidates)
                                row = {
                                    "id": case_id, "intent_group": group, "split": "train",
                                    "graph": "sanguo", "anchor": anchor, "request": request,
                                    "history": history + [{"role": "user", "text": request}],
                                    "candidates": candidates, "preflight_excluded": [],
                                    "expected": expected,
                                }
                                key = fingerprint(row)
                                if key not in seen:
                                    rows.append(row)
                                    seen.add(key)
    return rows

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    freeze = json.loads((ROOT / "frozen.json").read_text())
    for name, digest in freeze["files"].items():
        if sha(ROOT / name) != digest:
            raise ValueError(f"Frozen benchmark input changed: {name}")
    catalog = {skill["name"]: skill for skill in json.loads((ROOT / "catalog.json").read_text())["skills"]}
    frozen_rows = read_rows(ROOT / "cases.jsonl")
    extra = generate(catalog, frozen_rows)
    validate(frozen_rows + extra, catalog)
    with args.output.open("x") as out:
        for row in extra:
            out.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    print(f"Added {len(extra)} training rows; decisions {dict(Counter(row['expected']['decision'] for row in extra))}")

if __name__ == "__main__":
    main()
