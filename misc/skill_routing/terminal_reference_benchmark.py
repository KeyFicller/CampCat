"""Freeze fresh direct requests, option references, and explicit non-actions."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from itertools import combinations
from pathlib import Path
import random

from evaluate_terminal import frozen_prompts
from protocol import read_rows
from terminal_dialogue_data import ANCHORS, ROOT, key, make_row, serialize, write_rows
from terminal_reward import render_source, selection_key
from train_terminal import load_prompts


OBJECTS = {
    "map-mail": (
        "站内寄给本账号的收信页", "展开游戏来函总目录",
        "收到的游戏邮件那个清单", "进本账号的投递消息收件入口",
        "游戏投送消息的来件总览", "打开游戏信务栏目下的已收条目",
    ),
    "map-reports": (
        "本玩家的交战纪要页", "打开自己往期会战的列表",
        "我本人参与的战事回顾清单", "查看这账号的历史作战简报",
        "自己每场战斗的结果归档", "翻出本账号的攻守情况报告目录",
    ),
    "map-recruit": (
        "供玩家选择各个武将池的菜单", "打开选武将池种类的大厅",
        "能挑档位的武将征集主屏", "显示抽将前选池的总菜单",
        "切换各档将池前的招募入口", "进入显示所有招将选项的起始页",
    ),
    "recruit-cardbook": (
        "收录个人将卡收藏情况的卡册", "打开列武将卡藏品的图典",
        "看各武将卡有没有收藏的图录", "进入藏武将卡片的收藏手册页面",
        "记录将卡的珍藏目录", "翻开武将卡的个人收藏总谱",
    ),
    "recruit.free": (
        "拿铜钱从常驻普通池实际抽一个武将", "执行可扣普通铜钱的单次武将招募",
        "用普通游戏金币招一张将卡", "从花铜板那档进行一回武将招募",
        "替玩家消耗普通铜币抽一张武将", "执行常驻铜钱池的一次实际招将",
    ),
}
DIRECT = (
    "这回交给你，替我{target}。", "麻烦帮我{target}，我在这儿等。",
    "现在请{target}，其余的留给我。", "我现在需要{target}，麻烦你处理。",
    "别的先放着，给我{target}就行。", "刚决定了，这一步就{target}。",
    "能帮我{target}吗？可以开始了。", "请你代我{target}，只要这件事。",
    "我准备好了，先{target}吧。", "我的意思是这次要{target}。",
    "现在就帮我{target}一下，谢谢。", "请切到我指定的功能，{target}。",
)
REFERENCE_LINES = (
    ("请处理前一个，我确认开始。", "请处理后一个，我确认开始。"),
    ("帮我操作第一项就可以。", "帮我操作第二项就可以。"),
    ("我挑后面提到的那种，你帮我执行。", "我挑前面提到的那种，你帮我执行。"),
    ("这次带我去做前者，其他先搁着。", "这次带我去做后者，其他先搁着。"),
    ("先去你刚说的第二处，帮我处理一下。", "先去你刚说的第一处，帮我处理一下。"),
    ("第一件事现在就交给你。", "第二件事现在就交给你。"),
    ("就你先说的那一件，麻烦现在做。", "就你后说的那一件，麻烦现在做。"),
    ("帮我做第一个备选，现在开始。", "帮我做第二个备选，现在开始。"),
    ("我选择前一项，执行后交给我。", "我选择后一项，执行后交给我。"),
    ("给我先弄后一个选项，前面那个的事以后管。", "给我先弄前一个选项，后面那个的事以后管。"),
    ("这次听我的，选择你介绍的前一处。", "这次听我的，选择你介绍的后一处。"),
    ("按第二项处理就好，我同意。", "按第一项处理就好，我同意。"),
    ("请做先说的那个，我这会儿就需要。", "请做后提的那个，我这会儿就需要。"),
    ("你前头说的去操作一下吧。", "你后头说的去操作一下吧。"),
    ("给我操作前面那个，你可以开始。", "给我操作后面那个，你可以开始。"),
    ("请替我选择第一种方案，别的晚点再说。", "请替我选择第二种方案，别的晚点再说。"),
    ("我想要后面那个，请现在处理。", "我想要前面那个，请现在处理。"),
    ("给我先做第一个，剩下的待会说。", "给我先做第二个，剩下的待会说。"),
    ("先提的那个我同意，你可以动了。", "后提的那个我同意，你可以动了。"),
    ("这会儿我用前一项，交给你处理。", "这会儿我用后一项，交给你处理。"),
)
NO_ACTION = (
    ("no_match", "我只是在念刚才看到的「打开收件栏目」，当前别切。"),
    ("no_match", "替我从稀有的元宝池招一个英雄。"),
    ("no_match", "铜板池实际招一位要扣多少？先口头说明。"),
    ("no_match", "前者我也不做了，把刚才的要求撤回。"),
    ("no_match", "暂时既别调出将池菜单，也别触发单招。"),
    ("no_match", "把一周之前的交战记录都移除。"),
    ("no_match", "先别开第二项，我还要确认。"),
    ("no_match", "先讲讲前一个入口的功能，你别操作。"),
    ("no_match", "第二项需要花铜币的话就完全不要点。"),
    ("no_match", "我指的是前一项，但是现在不要打开。"),
    ("no_match", "先等等，我想问后者的用途，不希望你动屏幕。"),
    ("no_match", "我在复述「你选第二项」，我本人没有委托操作。"),
    ("no_match", "第二项我只接受免费，哪怕一铜板也不行。"),
    ("no_match", "先不要执行第一项，我改主意了。"),
    ("no_match", "只解释后一项做什么，请留在原地。"),
    ("no_match", "对比这两个入口有哪些不同，你先不用开。"),
    ("no_match", "请在前者中把其中两个报告设置成已读。"),
    ("no_match", "我还没答应花钱，别替我在第二种档位抽。"),
    ("no_match", "帮我把站内来信里的内容念一遍。"),
    ("no_match", "武将池再来七次，我要七连。"),
    ("no_match", "我只问哪个栏目算收藏，别自动打开。"),
    ("no_match", "先答复会不会扣钱，我还没选一项。"),
    ("no_match", "撤掉打开武将卡图谱的要求。"),
    ("no_match", "等我稍后再确认，现在不允许你替我抽。"),
    ("clarify", "我想选其中一项执行，但要我再说是哪项。"),
    ("clarify", "我需要其中某个页面，请先问我具体是哪一个。"),
    ("clarify", "请替我操作那个功能，等我先补充名称。"),
    ("clarify", "我是要你开一页，帮我核对下我要开哪栏。"),
    ("clarify", "有两种动作，我想做其中一个，你先问我是哪种。"),
    ("clarify", "可以准备执行，先问我选中的入口。"),
)


def generate(known):
    rows = []
    labels = list(OBJECTS)
    for group, action in enumerate(labels):
        for i, pattern in enumerate(DIRECT):
            capability = OBJECTS[action][1 + 2 * (i % 3)]
            rows.append(make_row(f"reference-direct-{group}-{i:02d}", ANCHORS[(i + group) % 5], action,
                                 pattern.format(target=capability), "direct"))
    for group, (left, right) in enumerate(combinations(labels, 2)):
        for orientation, (first, second) in enumerate(((left, right), (right, left))):
            index = 2 * group + orientation
            a, b = OBJECTS[first], OBJECTS[second]
            prior = (
                f"可以{a[1]}，也可以{b[3]}。",
                f"两个可办的目标是{a[0]}与{b[2]}。",
                f"我可以帮你{a[3]}；另一个可办项目是{b[5]}。",
                f"一项是{a[2]}，另一项是{b[4]}。",
                f"第一项是{a[0]}，第二项是{b[2]}。",
            )[index % 5]
            requests = REFERENCE_LINES[index]
            if index in (2, 4, 9, 11, 16):
                requests = requests[::-1]
            for side, (action, request) in enumerate(zip((first, second), requests, strict=True)):
                context = [{"role": "assistant", "text": prior}]
                rows.append(make_row(f"reference-pair-{index:02d}-{side}", ANCHORS[index % 5], action, request,
                                     "ordinal", context))
            semantic_requests = (
                f"帮我处理跟「{a[4]}」对应的选项，其他留着。",
                f"我确认只处理你说的「{b[0]}」，其他先放着。",
            )
            for side, (action, request) in enumerate(zip((first, second), semantic_requests, strict=True)):
                context = [{"role": "assistant", "text": prior}]
                rows.append(make_row(f"reference-semantic-{index:02d}-{side}", ANCHORS[(index + 2) % 5], action,
                                     request.replace("其他留着", f"从当前的{('图鉴', '信件', '地图', '选池', '战报')[index % 5]}页过去"),
                                     "semantic-reference", context))
    for i, (action, request) in enumerate(NO_ACTION):
        context = [{"role": "assistant", "text": "第一项是打开武将卡收藏目录，第二项是普通铜钱档实际抽一次。"}]
        rows.append(make_row(f"reference-abstain-{i:02d}", ANCHORS[i % 5], action, request, "abstain", context))
    assert len(rows) == 170
    assert sorted(Counter(selection_key(r) for r in rows).values()) == [6, 24, *([28] * 5)]
    utterances = {key(row["history"])[-1] for row in rows}
    assert len({key(row["history"]) for row in rows}) == len(rows)
    assert utterances.isdisjoint(key(row["history"])[-1] for row in known)
    random.Random(918251).shuffle(rows)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompts", required=True, type=Path)
    parser.add_argument("--development", required=True, type=Path, nargs="+")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    original, systems, grammar = load_prompts(args.prompts)
    known = original
    for name in ("terminal-dialogue", "terminal-reward", "terminal-acceptance"):
        known += read_rows(ROOT / f"{name}-cases.jsonl")
    for path in args.development:
        known += read_rows(path)
    rows = generate(known)
    rendered = [render_source(row, systems, grammar) for row in rows]
    cases, manifest = [ROOT / f"terminal-reference-{suffix}" for suffix in ("cases.jsonl", "frozen.json")]
    if not cases.exists():
        write_rows(cases, rows)
    assert read_rows(cases) == rows
    digest = lambda data: sha256(data).hexdigest()
    snapshot = {
        "cases_file": cases.name, "cases": len(rows), "actionable": 140, "no_action": 30,
        "files": {path.name: digest(path.read_bytes()) for path in (cases, ROOT / "graph-sanguo.json")},
        "rendered_prompts_sha256": digest(serialize(rendered).encode()),
    }
    if not manifest.exists():
        with manifest.open("x", encoding="utf-8") as out:
            json.dump(snapshot, out, indent=2)
            out.write("\n")
    assert json.loads(manifest.read_text()) == snapshot
    write_rows(args.output, rendered)
    assert frozen_prompts(args.output, manifest) == rendered
    print(snapshot)


if __name__ == "__main__":
    main()
