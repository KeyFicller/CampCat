"""Freeze the final non-thinking skill-selection check after fixing reference handling."""
import argparse
from collections import Counter
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path
import random

from evaluate_terminal import frozen_prompts
from protocol import read_rows
from terminal_dialogue_data import ANCHORS, ROOT, key, make_row, serialize, write_rows
from terminal_reward import render_source, selection_key
from train_terminal import load_prompts


TARGETS = {
    "map-mail": ("打开我这游戏账号的已收信笺索引", "去站内信实际存放收到的信件那一栏", "显示收到的游戏通信总表"),
    "map-reports": ("显示这名玩家的历次交锋报告总目", "打开我亲历的战局复盘清单", "切去本账号交战经历的报告栏"),
    "map-recruit": ("去武将池选择菜单并在那一屏交还操作", "打开出将之前展示可选档位的主画面", "直接显示可以挑选各档将池的招募首页"),
    "recruit-cardbook": ("翻开记载武将卡收录状态的图册", "去收集将领卡的收藏目录首页", "打开标出武将卡已经珍藏多少的名录"),
    "recruit.free": ("给我实际消耗普通铜钱招到一位武将", "从常驻金币武将池替我真正单招一次", "帮我拿到单次普通铜钱卡池抽出的武将"),
}
DIRECT = (
    "麻烦你直接{target}，就这一项。", "现在是请你{target}，其他以后再议。",
    "我有一件事请你代办，{target}。", "我这就授权你去{target}。",
    "有空麻烦此刻替我{target}。", "替我试一下{target}，现在开始。",
    "请按这个目标操作一下，{target}。", "就先劳驾{target}，我随后看结果。",
    "我现在确定要你{target}。", "好，当前这一步就由你{target}。",
    "先请你完成这个简单请求，{target}。", "你这回帮我{target}就行。",
)
PAIR_LINES = (
    ("按你前一项说的做一下吧。", "按你后一项说的做一下吧。"),
    ("我要先用之前提的第一个，请开始。", "我要先用之前提的第二个，请开始。"),
    ("帮我实际安排前者，今天只要这个。", "帮我实际安排后者，今天只要这个。"),
    ("我准备好用方案一了，请执行第一项。", "我准备好用方案二了，请执行第二项。"),
    ("帮我去前面那个，后面那个先晚点再说。", "帮我去后面那个，前面那个先晚点再说。"),
    ("我用你先提的那个，现在就帮我处理。", "我用你后提的那个，现在就帮我处理。"),
    ("交给你来弄前一件，麻烦了。", "交给你来弄后一件，麻烦了。"),
    ("麻烦替我把第一个备选落实一下。", "麻烦替我把第二个备选落实一下。"),
    ("你刚刚说的前一项我选定了，交给你。", "你刚刚说的后一项我选定了，交给你。"),
    ("我希望这会儿实际使用第一项。", "我希望这会儿实际使用第二项。"),
    ("先去做你列的前一种办法。", "先去做你列的后一种办法。"),
    ("用前一个吧，现在委托你完成。", "用后一个吧，现在委托你完成。"),
    ("我点名要第一项，请你代劳。", "我点名要第二项，请你代劳。"),
    ("替我办你提及的前面那个目标。", "替我办你提及的后面那个目标。"),
    ("第一个由你操作，我同意。", "第二个由你操作，我同意。"),
    ("选好前一处了，我希望你现在就做。", "选好后一处了，我希望你现在就做。"),
    ("就先说的那个，我要你帮忙办理。", "就后说的那个，我要你帮忙办理。"),
    ("明确选前一个，其他先不用管。", "明确选后一个，其他先不用管。"),
    ("给我先执行第一个选项。", "给我先执行第二个选项。"),
    ("处理好你说的第一项就可以交还给我。", "处理好你说的第二项就可以交还给我。"),
)
NO_ACTION = (
    "第一项请给我介绍原理，我没要直接操作。",
    "只转述同盟里说的「去打开个人战报」，我自己没要求打开。",
    "第二个先别打开，我还没看完说明。",
    "如果得用普通铜币就算了，我确认只有免单才行。",
    "先不要动任何菜单，刚才说的都撤销。",
    "停一下，不要帮我把收件页切出来。",
    "给我用玉符抽两次高级将领。",
    "把战报历史彻底删掉，目录里不要留。",
    "统计缺哪些武将卡并自动把没收的都买到。",
    "我只是想问第二种怎么做，别实际执行。",
    "不许扣铜钱，也不用打开招募入口，原地等。",
    "等我最后给口令再切到战场报告，现在别开。",
    "我只是念了句「帮我用金币池抽一次」，不是要求操作。",
    "别按前一个，也别按后一个，暂时只谈一下。",
    "从邮件里找出所有补偿并自动收取。",
    "你先解释一下「打开将卡收藏总表」这个选项是什么意思。",
    "给我重复招十五个金币武将。",
    "我在问前者会不会花钱，不委托你做。",
    "前面那个取消，后面那个目前也不执行。",
    "先别打开后一项，前面那项也先不管。",
)
UNCLEAR = (
    "帮我选中我想用的功能，我先补充是哪个。",
    "两个里面有一项要你帮我开，麻烦先向我确认。",
    "准备执行吧，你先问我具体是什么操作。",
    "我的目标是打开一个页面，具体哪个我稍后告诉你。",
    "请帮我切到某个栏目，先等我选清楚名字。",
    "你先向我核对对象，我确认后才知道要开哪一页。",
    "我确实有一项想要你做，请先问一下是哪项。",
    "把我说的功能调出来之前，请先让我明确说出它。",
    "我现在要在两个备选里挑一个，先确认我挑哪项。",
    "具体操作项我还没指出，麻烦先向我确认要哪一个。",
)


def cases(known):
    labels = list(TARGETS)
    rows = []
    for i, action in enumerate(labels):
        for j, template in enumerate(DIRECT):
            rows.append(make_row(f"reference-final-direct-{i}-{j:02d}", ANCHORS[(i + j) % 5], action,
                                 template.format(target=TARGETS[action][j % 3]), "direct"))
    for i, (left, right) in enumerate(combinations(labels, 2)):
        for j, (first, second) in enumerate(((left, right), (right, left))):
            index = 2 * i + j
            a, b = TARGETS[first], TARGETS[second]
            prior = (
                f"可以{a[0]}；也可以{b[1]}。",
                f"第一项是{a[1]}，第二项是{b[0]}。",
                f"我可以{a[2]}或者{b[1]}。",
                f"两个选项：{a[1]}、{b[2]}。",
            )[index % 4]
            posed = [{"role": "assistant", "text": prior}]
            exact = PAIR_LINES[index]
            quoted = (
                f"现在请帮我处理「{a[2]}」这个功能，从{('地图', '选池', '战报', '藏卡', '收信')[i % 5]}过去。",
                f"请帮我做对应「{b[1]}」的备选项；上一个暂时留着。",
            )
            for kind, pair in (("ordinal", exact), ("semantic-reference", quoted)):
                for side, (action, request) in enumerate(zip((first, second), pair, strict=True)):
                    rows.append(make_row(f"reference-final-{kind}-{index:02d}-{side}", ANCHORS[(index + side) % 5],
                                         action, request, kind, posed))
    for action, requests in (("no_match", NO_ACTION), ("clarify", UNCLEAR)):
        for i, request in enumerate(requests):
            a, b = labels[i % 5], labels[(i + 2) % 5]
            context = [{"role": "assistant", "text": f"第一项是{TARGETS[a][0]}，第二项是{TARGETS[b][1]}。"}]
            rows.append(make_row(f"reference-final-{action}-{i:02d}", ANCHORS[i % 5], action, request,
                                 "abstain", context))
    assert len(rows) == 170
    assert sorted(Counter(selection_key(r) for r in rows).values()) == [10, 20, *([28] * 5)]
    keys = {key(r["history"]) for r in rows}
    assert len(keys) == len(rows)
    assert {k[-1] for k in keys}.isdisjoint(key(r["history"])[-1] for r in known)
    random.Random(78164).shuffle(rows)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompts", type=Path, required=True)
    parser.add_argument("--development", type=Path, required=True, nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    original, systems, grammar = load_prompts(args.prompts)
    known = original
    for stem in ("terminal-dialogue", "terminal-reward", "terminal-acceptance", "terminal-reference"):
        known += read_rows(ROOT / f"{stem}-cases.jsonl")
    for path in args.development:
        known += read_rows(path)
    rows = cases(known)
    renders = [render_source(row, systems, grammar) for row in rows]
    data, manifest = [ROOT / f"terminal-reference-final-{suffix}" for suffix in ("cases.jsonl", "frozen.json")]
    if not data.exists():
        write_rows(data, rows)
    assert read_rows(data) == rows
    files = (data, ROOT / "graph-sanguo.json")
    snapshot = {
        "cases_file": data.name, "cases": len(rows), "actionable": 140, "no_action": 30,
        "files": {p.name: sha256(p.read_bytes()).hexdigest() for p in files},
        "rendered_prompts_sha256": sha256(serialize(renders).encode()).hexdigest(),
    }
    if not manifest.exists():
        with manifest.open("x", encoding="utf-8") as out:
            json.dump(snapshot, out, indent=2)
            out.write("\n")
    assert json.loads(manifest.read_text()) == snapshot
    write_rows(args.output, renders)
    assert frozen_prompts(args.output, manifest) == renders
    print(snapshot)


if __name__ == "__main__":
    main()
