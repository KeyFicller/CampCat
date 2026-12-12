"""Prepare a bounded, non-thinking skill-selection policy and its new holdout."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import random
import re

from evaluate_terminal import frozen_prompts
from protocol import END, PREFIX, read_rows
from terminal_dialogue_data import ANCHORS, ROOT, key, make_row, serialize, write_rows


LETTERS = "ABCDEFG"
RECRUIT = "sanguo.recruit.free"
GRAMMAR = "root ::= [A-G]"
ACTION_LABELS = {
    "clarify": "请用户明确想打开哪个页面或执行哪个动作。",
    "no_match": "用户只询问、取消、否定、提出未支持的动作或限制，保持当前状态。",
}
INTRO = """你为 CampCat 选择最终技能。结合前文理解最后一句的对象，以最后一句决定做什么。
要求去页面看就选打开该页面。用户说「只看」「先停在页面」「别替我抽」时，仍可打开明确要求的页面。
只有最后一句明确让你实际招募才可选招募技能。招募技能有可能扣铜钱，用户要求仅免费时不能选它。
只选能完成请求的一项。输出对应的大写字母。
"""
FRESH_DIRECT = {
    "map-mail": (
        "麻烦领我到游戏收信的入口。", "进一下我收到的信函总目录。", "来信的清单调出来给我。",
        "专门收系统信件的那一栏请打开。", "我要自己浏览站内来件，请显示那个列表。",
        "先开信件大厅里的收件视图。", "把收到的消息归档页面切出来看看。",
        "进到游戏邮筒的来件列表就停。", "请开一下游戏邮件的收件区。",
        "把站内收到的信的标题页显示给我。", "带我跳到消息中心里存来信的地方。",
        "我收信，你帮我开游戏内来信页。", "麻烦回到装着收到信件的页面。",
        "翻出游戏邮局的收件区，我来选信。", "进来信列表，具体哪封等我来挑。",
    ),
    "map-reports": (
        "把我个人的出战结算记录页切出来。", "我想找自己刚结束的战事报告入口。",
        "替我打开本人的战场回顾列表。", "麻烦浏览到我的交战报告索引。",
        "那个收录本人攻防报告的界面帮我调出。", "个人的战局回顾页我现在要进。",
        "把我这几仗的战况列表开起来。", "先把战斗归档翻到我个人的那栏。",
        "我自己查内容，帮我切到个人战斗回执首页。", "将我参加过的对战报告列表打开。",
        "到我的出战报告总览等我。", "调出记录我攻守战绩的个人报告页。",
        "给我展示本人游戏战斗的报告目录。", "跳一下记录我个人仗况的页面。",
        "把我的战场记录总表摊开给我看。",
    ),
    "map-recruit": (
        "给我看一下武将池的选择大厅，到了就交给我。", "进能挑哪一类将池的那一屏。",
        "把武将征集的主菜单开到第一层。", "先调出显示各武将池的首页，抽取我来决定。",
        "我要去选招将档位的页面参观。", "帮我去卡池入口，只打开主菜单。",
        "从现在这屏带我到征召大厅，不替我使用机会。", "给我切到抽卡入口页，剩下我来点。",
        "开一下招将起始页，停在能挑池子那里。", "带我看武将池总入口，抽将放到下一步。",
    ),
    "recruit-cardbook": (
        "我要进武将卡收藏图谱的目录。", "去看那本武将卡的藏品总册。",
        "把用来核对收藏将卡的页面调出来。", "麻烦点开武将卡的藏品图录。",
        "给我看看武将卡收藏副本目录那一屏。", "从招募那边进武将收藏手册。",
        "到将卡收藏览表的入口等我。", "我想逛武将卡的图册索引。",
        "帮我开列着各种武将卡底图的收藏目录。", "打开将领卡的藏品图鉴就停。",
        "给我翻到武将卡收藏的查验页面。", "帮我转到武将卡入藏记录的图鉴。",
        "把武将卡收集清册展示给我。", "要去看将卡图鉴，不操作池子。",
        "切去收藏武将卡的册子页面。",
    ),
    "recruit.free": (
        "普通将领的铜板池直接替我拿一张卡，单次。", "这回让你从铜钱档给我单招一个普通将。",
        "我确认点一次金币将领招募，铜币可以出。", "常驻的铜钱武将池给我招回一个人。",
        "走能扣普通钱币的那档，实际抽一位武将。",
    ),
}
# Each pair shares an assistant answer, with a different final intent.
FRESH_PAIRS = {
    ("map-recruit", "recruit.free"): (
        ("选池大厅里有普通铜钱档。", "那带我到大厅就交给我。", "那替我抽一回普通铜钱档再交给我。"),
        ("你可以先浏览征召菜单，也可以招个铜钱武将。", "让我瞄一眼菜单，招下一次再说。", "直接做后一个，铜钱池点一下。"),
        ("开主屏后会显示各档，实际抽卡另算。", "先把第一步页面调出来，后面的不做。", "两步一起，我让你从铜钱池抽一个。"),
        ("铜钱卡池可以看，也可以单抽。", "今天行动只到选池菜单。", "今天行动做到从铜钱池单抽结束。"),
        ("可以先选浏览，也可以选普通铜币来一发。", "我选浏览那一项。", "我选来一发那项，允许付铜币。"),
        ("游戏里能打开武将池大厅，普通池里也可以招将。", "到了大厅可以停住，招将先搁下。", "先把普通池招将那一下做掉。"),
        ("金币武将是在招募菜单里选铜币池。", "给我去菜单看清楚，我未决定招。", "我决定招一个，麻烦帮我点单次。"),
        ("抽取要从征召的首页进。", "到首页就让我接着看，先别点抽取。", "到首页再在铜币池抽一张给我。"),
        ("如果只是想看，就进选池大厅；拿卡则可铜币单抽。", "我刚改成就看看大厅。", "我选择拿卡那个，铜币档一次。"),
        ("入口可以打开，后续普通铜币招将要另选。", "先做打开，扣铜币的步骤别走。", "把后续的普通招募也替我执行一次。"),
    ),
    ("recruit-cardbook", "recruit.free"): (
        ("有武将藏卡图册，也有常驻金币单抽。", "给我翻进藏卡图册，你先停。", "帮我来一次后面那个金币单抽。"),
        ("可以从这里浏览武将卡藏品，也能用铜板抽一张。", "进图鉴，让我自己核对藏卡。", "直接用铜板帮我抽到卡。"),
        ("你可以查图册的收集情况，或者付铜币招一位。", "这次只调出收集图册。", "这次付铜币招一回。"),
        ("前一项打开将卡图册，后一项花铜钱单抽武将。", "让前一项显示给我就行。", "我要实际执行后一项一次。"),
        ("能看武将收藏目录，也有铜钱档单抽。", "先看收藏目录，抽放一放。", "不看目录，铜钱单抽现在做掉。"),
    ),
    ("map-reports", "map-mail"): (
        ("现在能进自己参战记录的报告，也能看收到的信件列表。", "给我把前面那个列表切过来。", "给我把后面那个列表切过来。"),
        ("可以显示个人战斗报告，以及游戏的来函。", "只翻作战报告的个人栏目。", "只翻游戏来函的收件栏目。"),
        ("两项分别是当前账号战报、游戏站内收件。", "我要刚才说的第一项，带我过去。", "我要刚才说的第二项，带我过去。"),
        ("如果你想追战况请进个人战报，收到的通知在信箱。", "那我去追个人战况，帮我进页。", "那我去信箱看通知，帮我进页。"),
        ("战报或来件都可以先开。", "先看前者，给我展开个人的战斗报告。", "先看后者，给我展开来件清单。"),
    ),
}
FRESH_NO_ACTION = {
    "no_match": (
        "我只是打听一下单招铜板将要耗多少资源。", "先暂停，不要进入武将征召的任何页面。",
        "朋友刚才说要进战报，我是复述给你听。", "我改主意了，选池大厅别开，保持现状。",
        "我不想开收件区了，刚才那句收回。", "还在考虑要不要开武将收藏图谱，先照旧。",
        "限定免货币，不许扣铜币，没有免单就算了。", "普通武将那档我想一口气点八次。",
        "替我把游戏收件里的每封都标记为已读。", "我想看战斗页面里那份报告正文，你逐段念给我。",
        "系统补偿怎么领到？先告诉我步骤。", "把所有作战报告清掉。",
        "刚才说的图鉴入口是什么用的，你先讲讲。", "暂不进行任何招募相关步骤，包括开菜单。",
        "用高级玉符那档消费一次招将。", "只聊聊武将池，别把界面切过去。",
        "我没有同意开游戏的信件页面，当前保持。", "把刚才提过的页面记下，以后再说。",
        "等我授权以后才能花铜币，这回先停。", "我是在问你能不能做，暂时不要点进去。",
    ),
    "clarify": (
        "替我进去那个入口，哪个我还没指明。", "刚才两个功能我都提过，你先问我要哪一个。",
        "帮我看看那个列表，具体指哪个我补充下。", "武将这边好几种功能，你先问我想用哪项。",
        "帮我打开一下，想开哪一个让我选。",
    ),
}
EXTRA_CLARIFY = (
    "我现在要你帮我切页，具体是哪个我还没说。", "想用某个功能，你先让我选一下目标。",
    "替我继续刚才那个操作，先向我核对一下是哪种。", "给我打开那个东西，我再补一句具体名字。",
    "帮我看看，我还没有把要看的界面说清楚。", "这两个可能都要，我还没确定先用谁。",
    "替我操作一下，我还没想好是浏览还是抽。", "我现在没决定选哪项，先确认一下。",
)


def selection_key(row):
    return row["expected"].get("skill", row["expected"]["decision"])


def render_choice(row, seed=None):
    system, turns = row["prompt"].split(END + "\n", 1)
    location = system.index("当前位置 ")
    menu = system.index("可选的最终技能", location)
    context = system[location:menu].rstrip()
    descriptions = {line.strip().split(" | ", 1)[0]: line.strip()
                    for line in system[menu:].splitlines()[1:] if " | " in line}
    assert len(descriptions) == 5
    descriptions.update(ACTION_LABELS)
    choices = sorted(descriptions)
    if seed is not None:
        random.Random(f"{seed}:{row['id']}").shuffle(choices)
    rendered = [f"{letter}. {descriptions[action]}" for letter, action in zip(LETTERS, choices, strict=True)]
    prompt = "<|im_start|>system\n" + INTRO + context + "\n选项\n" + "\n".join(rendered) + END + "\n" + turns
    assert prompt.endswith(PREFIX)
    return row | {"prompt": prompt, "grammar": GRAMMAR, "choices": choices}


def render_source(row, systems, grammar):
    from train_terminal import render
    return row | {"prompt": render(systems[row["anchor"]], row["history"]), "grammar": grammar}


def fresh_cases(known):
    rows = []
    for label, requests in (FRESH_DIRECT | FRESH_NO_ACTION).items():
        for index, request in enumerate(requests):
            rows.append(make_row(f"reward-direct-{label}-{index:02d}", ANCHORS[index % len(ANCHORS)],
                                 label, request, "direct"))
    for pair_index, (labels, pairs) in enumerate(FRESH_PAIRS.items()):
        for index, (prior, left, right) in enumerate(pairs):
            for side, (expected, request) in enumerate(zip(labels, (left, right), strict=True)):
                history = [{"role": "assistant", "text": prior}]
                rows.append(make_row(f"reward-pair-{pair_index}-{index:02d}-{side}",
                                     ANCHORS[index % len(ANCHORS)], expected, request, f"pair-{pair_index}", history))
    assert len(rows) == 125
    assert sorted(Counter(selection_key(row) for row in rows).values()) == [5, 20, 20, 20, 20, 20, 20]
    previous = {key(row["history"])[-1] for row in known}
    assert previous.isdisjoint(key(row["history"])[-1] for row in rows)
    assert len({key(row["history"]) for row in rows}) == len(rows)
    random.Random(9583).shuffle(rows)
    return rows


def sha(path):
    return sha256(path.read_bytes()).hexdigest()


def main():
    from train_terminal import generate, load_prompts
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompts", required=True, type=Path)
    parser.add_argument("--old-dialogue-data", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    original, systems, grammar = load_prompts(args.prompts)
    old = frozen_prompts(args.old_dialogue_data / "heldout.jsonl", ROOT / "terminal-dialogue-frozen.json")
    train_source = generate(original, systems, grammar, expanded=True) + read_rows(args.old_dialogue_data / "train.jsonl")
    dev = read_rows(args.old_dialogue_data / "dev.jsonl") + [row for row in original if row["expected"]["decision"] != "run"]
    supplemental = [render_source(make_row(f"reward-train-clarify-{i}", page, "clarify", request, "clarify"),
                                  systems, grammar)
                    for i, (page, request) in enumerate((page, request) for page in ANCHORS for request in EXTRA_CLARIFY)]
    fresh = fresh_cases(original + old + train_source + dev + supplemental)
    fresh_source = [render_source(row, systems, grammar) for row in fresh]
    fresh_choice = [render_choice(row) for row in fresh_source]
    dataset = ROOT / "terminal-reward-cases.jsonl"
    manifest = ROOT / "terminal-reward-frozen.json"
    if not dataset.exists():
        write_rows(dataset, fresh)
    else:
        assert read_rows(dataset) == fresh
    snapshot = {"cases_file": dataset.name, "cases": len(fresh),
                "files": {path.name: sha(path) for path in (dataset, ROOT / "graph-sanguo.json")},
                "source_prompt_sha256": sha(args.prompts),
                "rendered_prompts_sha256": sha256(serialize(fresh_source).encode()).hexdigest(),
                "choice_prompts_sha256": sha256(serialize(fresh_choice).encode()).hexdigest(),
                "task": "exact final skill and abstention"}
    if not manifest.exists():
        with manifest.open("x", encoding="utf-8") as out:
            json.dump(snapshot, out, indent=2)
            out.write("\n")
    else:
        assert json.loads(manifest.read_text()) == snapshot

    train_source = [row for row in train_source if row.get("split") != "dev"] + supplemental
    unique = {}
    for row in train_source:
        unique.setdefault((row["anchor"], key(row["history"])), row)
    rng = random.Random(17909)
    train = []
    for label, maximum in ((name, 110 if name.startswith("sanguo.") else 70) for name in
                           sorted({selection_key(r) for r in unique.values()})):
        matching = [r for r in unique.values() if selection_key(r) == label]
        train.extend(rng.sample(matching, min(maximum, len(matching))))
    train = [row | {"id": f"reward-train-{i:04d}"} for i, row in enumerate(train)]
    args.output.mkdir(parents=True, exist_ok=False)
    files = {"train-choice": [render_choice(row, seed=17909) for row in train],
             "dev-choice": [render_choice(row) for row in dev],
             "old-choice": [render_choice(row) for row in old],
             "fresh-source": fresh_source, "fresh-choice": fresh_choice}
    for name, rows in files.items():
        write_rows(args.output / f"{name}.jsonl", rows)
        print(name, len(rows), Counter(selection_key(row) for row in rows), flush=True)


if __name__ == "__main__":
    main()
