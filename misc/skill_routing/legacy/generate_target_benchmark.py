"""Freeze paired target-page cases with independent dialogue and candidate ordering."""
import argparse
import json
from pathlib import Path
import random

from .check_data import ROOT, fingerprint, sha, validate
from .protocol import graph_context_source, instruction_source, read_rows
from . import target_protocol as target

# Each pair keeps the options and graph fixed while the final instruction changes.
PAIRS = {
    "train": (
        ("开第{n}项就好。", "第{n}项先别开，我再想想。", "no_match", "ordinal"),
        ("替我转到你说的第{n}个界面。", "第{n}个具体能干什么？先讲讲。", "no_match", "ordinal"),
        ("第{other}项先放一边，然后给我开另一项。", "第{other}项先放一边，剩下那项也先别动。", "no_match", "other"),
        ("排除第{other}项，剩下一项直接进。", "排除第{other}项只是我的备注，你先保持当前画面。", "no_match", "other"),
        ("打开最后列出的页面。", "最后列的那个等我确定了再打开。", "no_match", "last"),
        ("打开列表最靠前的页面。", "列表最靠前的是哪个？帮我说出名字。", "no_match", "first"),
        ("从这两个里帮我打开第{n}项。", "两个都想看但没决定先看哪一个，你问我吧。", "clarify", "ordinal"),
        ("帮我进第{n}个界面，进去就停。", "帮我在第{n}个界面里买东西并确认。", "no_match", "ordinal"),
    ),
    "dev": (
        ("麻烦把你标成第{n}位的屏幕打开。", "把第{n}位的名字说给我听，画面原样保留。", "no_match", "ordinal"),
        ("第{other}个先搁着，另一个现在打开。", "第{other}个先搁着，另一个我还没定。", "no_match", "other"),
        ("清单末尾的那页，切过去我来弄。", "末尾那页我先问问怎么用，等会儿再说开不开。", "no_match", "last"),
        ("能带我到最上头的那个选项吗？", "这几页我还得挑，先问我一下要进哪个。", "clarify", "first"),
    ),
    "test": (
        ("劳驾切到刚才数下来的第{n}屏，我这就要看。", "刚才数下来的第{n}屏只存作以后考虑。", "no_match", "ordinal"),
        ("我把你排第{other}的那页划掉了，带我去没划掉的。", "第{other}页确实划掉了，仍然停在现在这个地方。", "no_match", "other"),
        ("把你刚发清单垫底的页面调出来。", "清单垫底那页里给我搜索玩家并提交，才算完成。", "no_match", "last"),
        ("就看清单领头的那个，给我进入。", "这几页没决定先看哪一项，请让我先选。", "clarify", "first"),
    ),
    "test_new_skill": (
        ("照你刚列出的排序，劳烦切到第{n}屏。", "顺序里的第{n}屏先只记下，等我确认再切。", "no_match", "ordinal"),
        ("我不用看排第{other}的页面，没被排除的那个帮我调出来。", "我不用看排第{other}的页面，其余的也都先放着。", "no_match", "other"),
        ("清单的收尾那项带我过去，页面一显示就好。", "清单收尾那页能不能帮我自动领取、再确认掉？", "no_match", "last"),
        ("头一个就可以，把那个界面翻出来。", "我都想看但拿不准先去哪页，让我先选一下。", "clarify", "first"),
        ("从后往前数，第二项帮我进一下。", "从后面数第二项你解释一下用途，当前屏别切。", "no_match", "reverse"),
    ),
}

CONTEXT = {
    "train": ("这一轮你可以列出哪些页面？", "请挑一项："),
    "dev": ("你先把可用入口按顺序列一下。", "我可以打开这些页面："),
    "test": ("把当前可以直接去的地方发给我看看。", "你可以从下面选："),
    "test_new_skill": ("先列几项可看的页面，暂时等我指示。", "我整理了这些入口，请选："),
}

DIRECT = {
    "train": ("替我进入{label}，显示页面就好。", "先别打开{label}，我说的是下一轮的计划。"),
    "dev": ("现在就把{label}显示给我。", "跟我讲讲{label}是做什么的，先不要切过去。"),
    "test": ("带我进{label}就停，我自己往下看。", "我念一遍记录里的『打开{label}』，先别操作。"),
    "test_new_skill": ("我想看看{label}这一屏，帮我打开给我看。", "你能介绍一下{label}么？我只需要听你解释。"),
}
NUMBERS = "一二三"


def generate(catalog, graph, old_rows):
    nav = [s for s in catalog.values() if s["effect"] == "navigation"]
    known = [s for s in nav if not s.get("heldout")]
    verified = {(link["name"], link["from"], link["to"]) for link in graph["links"]}
    assert all((s["name"], s["from"], s["to"]) in verified for s in nav)
    rows, fingerprints = [], {fingerprint(row) for row in old_rows}

    def add(split, group, anchor, candidates, past, text, decision, skill=None, position=None):
        expected = {"decision": decision}
        if decision == "run":
            expected["skill"] = skill["name"]
        elif decision == "clarify":
            expected["question"] = "你想先打开哪个页面？"
        row = {"id": f"{group}/{decision}", "split": split, "intent_group": group, "graph": graph["graph"],
               "anchor": anchor, "history": past + [{"role": "user", "text": text}], "request": text,
               "candidates": [s["name"] for s in candidates], "expected": expected, "preflight_excluded": [],
               "target_page": skill["to"] if skill else None, "target_option": position}
        key = fingerprint(row)
        if key in fingerprints:
            return
        fingerprints.add(key)
        rows.append(row)

    for split, patterns in PAIRS.items():
        whole_skill = split == "test_new_skill"
        pool = nav if whole_skill else known
        targets = [s for s in pool if bool(s.get("heldout")) == whole_skill]
        repetitions = 3 if split == "train" else 2 if whole_skill else 1
        context, offer = CONTEXT[split]
        for skill in targets:
            anchor = skill["from"]
            eligible = [s for s in pool if s["from"] == anchor]
            rivals = [s for s in eligible if s["to"] != skill["to"]]
            for index, (positive, negative, neg_label, relation) in enumerate(patterns):
                for variation in range(repetitions):
                    group = f"{split}/target-v1/{skill['name']}/{index}/{variation}"
                    rng = random.Random(group)
                    count = 3 if (variation + index) % 2 and len(rivals) >= 2 and relation != "other" else 2
                    if relation == "reverse" and len(rivals) >= 2:
                        count = 3
                    others = rng.sample(rivals, count - 1)
                    position = {"first": 1, "last": count, "reverse": count - 1}.get(relation)
                    if position is None:
                        position = (index + variation + rng.randrange(count)) % count + 1
                    listed = others[:]
                    listed.insert(position - 1, skill)
                    options = [{"page": item["to"], "label": item["aliases"][(variation + index) % 3]}
                               for item in listed]
                    display = "\n".join(f"{i}. {opt['label']}" for i, opt in enumerate(options, 1))
                    past = [{"role": "user", "text": context},
                            {"role": "assistant", "text": f"{offer}\n{display}", "options": options}]
                    choices = eligible[:]
                    rng.shuffle(choices)
                    n = NUMBERS[position - 1]
                    other = NUMBERS[2 - position] if relation == "other" else n
                    add(split, group, anchor, choices, past, positive.format(n=n, other=other),
                        "run", skill, position)
                    add(split, group, anchor, choices, past, negative.format(n=n, other=other), neg_label)
            for k, label in enumerate(skill["aliases"] if split == "train" else skill["aliases"][:2]):
                group = f"{split}/target-v1/{skill['name']}/direct/{k}"
                choices = eligible[:]
                random.Random(group).shuffle(choices)
                if skill["name"] == "sanguo.map-reports" and k == 0:
                    choices = [skill]
                for text, decision in zip(DIRECT[split], ("run", "no_match"), strict=True):
                    add(split, group, anchor, choices, [], text.format(label=label), decision,
                        skill if decision == "run" else None)

    # A reference may still be clear after the screen changes. Only the new anchor's routes are eligible.
    for split, text, anchor, names in (
        ("train", "我已经打开别的菜单了，从这里也帮我把你列的第一项打开。", "sanguo.domestic",
         ("sanguo.map-reports", "sanguo.map-mail")),
        ("dev", "我换到了另一屏，但麻烦现在就切你上条最后一项。", "sanguo.alliance",
         ("sanguo.map-generals", "sanguo.map-inventory")),
        ("test", "跳到你上一次清单首位的页面，必须从眼前直接一步过去。", "sanguo.domestic",
         ("sanguo.map-mail", "sanguo.map-inventory")),
        ("test_new_skill", "我已切到同盟，麻烦直达你先前清单尾项，一步去不了就停。", "sanguo.alliance",
         ("sanguo.map-reports", "sanguo.map-events")),
    ):
        listed = [catalog[n] for n in names]
        options = [{"page": s["to"], "label": s["aliases"][0]} for s in listed]
        offer = "\n".join(f"{i}. {opt['label']}" for i, opt in enumerate(options, 1))
        choices = [s for s in (nav if split == "test_new_skill" else known) if s["from"] == anchor]
        add(split, f"{split}/target-v1/stale", anchor, choices,
            [{"role": "user", "text": CONTEXT[split][0]},
             {"role": "assistant", "text": offer, "options": options}], text, "no_match")
    return rows


def validate_targets(rows, catalog, graph):
    validate(rows, catalog, min_candidates=1)
    heldout_pages = {s["to"] for s in catalog.values() if s.get("heldout")}
    pages = set(graph["anchors"])
    groups = {}
    for row in rows:
        context = (row["anchor"], row["candidates"], row["history"][:-1])
        assert groups.setdefault(row["intent_group"], context) == context, row["id"]
        options = target.conversation_options(row["history"])
        listed = [o["page"] for o in options]
        assert len(listed) == len(set(listed)) <= 8 and set(listed) <= pages, row["id"]
        assert row["split"] == "test_new_skill" or heldout_pages.isdisjoint(listed), row["id"]
        if row["expected"]["decision"] == "run":
            skill = catalog[row["expected"]["skill"]]
            assert row["target_page"] == skill["to"] in pages, row["id"]
            position = row["target_option"]
            assert position is None or 1 <= position <= len(listed) and listed[position - 1] == skill["to"], row["id"]
            assert target.resolve(target.completion(row), row, catalog) == (row["expected"], skill["to"]), row["id"]
        else:
            assert row["target_page"] is None and row["target_option"] is None, row["id"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=ROOT)
    args = parser.parse_args()
    catalog_file, graph_file = ROOT / "catalog.json", ROOT / "graph-sanguo.json"
    catalog = {s["name"]: s for s in json.loads(catalog_file.read_text())["skills"]}
    graph = json.loads(graph_file.read_text())
    earlier = read_rows(ROOT / "cases.jsonl") + read_rows(ROOT / "graph-cases.jsonl")
    rows = generate(catalog, graph, earlier)
    validate_targets(rows, catalog, graph)
    cases = args.directory / "target-cases.jsonl"
    with cases.open("x") as output:
        for row in rows:
            output.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    manifest = {
        "graph_file": graph_file.name, "cases_file": cases.name,
        "files": {path.name: sha(path) for path in (cases, graph_file, catalog_file)},
        "protocol": {"selection_instruction": instruction_source(), "graph": graph_context_source(),
                     "target": target.settings_source(), "context": 2048, "max_output_tokens": 96, "temperature": 0},
    }
    with (args.directory / "target-frozen.json").open("x") as output:
        json.dump(manifest, output, ensure_ascii=False, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
