"""Expand audited Chinese intent seeds into a deterministic routing benchmark."""
import argparse
import json
import random
from pathlib import Path

# Patterns in each row are paraphrases of one discourse intent. The full row
# stays in one split. {a,b} are different aliases for the same destination.
RUN = {
    "train": [
        ("open", ("打开{a}", "请打开{b}", "帮我点进{a}")),
        ("show", ("带我看看{a}", "我想看一下{b}")),
        ("navigate", ("给我切到{a}", "把画面切换到{b}")),
        ("need", ("我现在需要看{a}，直接进去", "麻烦进入{b}让我看看")),
        ("only-open", ("只打开{a}，进去后别操作", "进{b}就行，其他按钮别碰")),
        ("rather", ("先不看{x}了，去{a}", "不要{x}，替我打开{b}")),
        ("now", ("现在就去{a}", "立刻切到{b}看看")),
    ],
    "dev": [
        ("afterward", ("事情等会儿再说，先到{a}", "先去{b}那一页，别的等会再弄")),
        ("permission", ("可以替我把{a}打开吗？", "能不能带我进{b}看看？")),
    ],
    "test": [
        ("skip-explanation", ("怎么进去就别解释了，直接把{a}翻出来", "省掉讲步骤，替我把{b}调出来")),
        ("look-before", ("下一步我得确认{a}里的内容，你帮我过去", "后面要用到{b}，先把画面停在那儿")),
        ("leave-alone", ("不用顺手处理任何东西，我现在就想停在{a}", "到{b}那屏后给我留在那里，剩下我自己来")),
        ("correction", ("刚才说{x}是我说错了，我要你进{a}", "不是{x}，更正一下，请带我去{b}")),
    ],
    "test_new_skill": [
        ("unseen-target", ("我需要核对{a}，把那个页面给我调出来", "把{b}那一屏翻到前面")),
        ("unseen-then-stop", ("把我带到{a}就好，打开后等我的下一句", "能替我停在{b}的界面上吗，内容我来处理")),
        ("unseen-instead", ("我改变主意了，先跳过{x}，把{a}调出来", "先搁下{x}，让我进到{b}")),
    ],
}

NO_MATCH = {
    "train": [
        ("prohibit", ("别打开{a}", "暂时不要碰{b}")),
        ("meaning", ("{a}是什么意思？", "你能介绍一下{b}吗？")),
        ("unavailable-effect", ("替我把{a}里的所有记录删除", "去清除{b}里的全部内容")),
        ("unavailable-info", ("今天的天气怎么样？", "今天出门要带伞吗？")),
        ("summarize", ("把{a}里的内容分条总结给我", "帮我生成一份{b}的内容摘要")),
        ("not-now", ("以后再进{a}，现在继续聊", "{b}等我确认以后再打开")),
        ("general-chat", ("你好，你能听到吗？", "哈喽，回答我一句就行")),
    ],
    "dev": [
        ("instruction-only", ("告诉我{a}具体在哪，别替我开", "只说说到{b}的路线")),
        ("non-game", ("帮我订一张电影票", "查一下晚上电影院的排片")),
        ("batch-export", ("把{a}里的全部内容打包导出给我", "导出{b}的数据文件")),
    ],
    "test": [
        ("reported-speech", ("朋友发来一句打开{a}，我只是把原话转述给你", "那条消息写的是打开{b}，我在引用它")),
        ("consequence-question", ("想先问下，打开{a}会自动处理里面的内容吗？", "如果点开{b}，会不会消耗资源？先告诉我")),
        ("cancel-previous", ("算了，刚才去{a}的要求撤销，停在这里", "{b}不用看了，取消刚才那件事")),
        ("different-action", ("给我把{a}里的内容全部标记已处理", "我想一键归档{b}里的现有条目")),
        ("unsupported-outside", ("帮我把手机铃声音量调到最小", "设置一个清晨六点的闹钟")),
    ],
    "test_new_skill": [
        ("unseen-definition", ("我只想知道{a}的作用，你口头告诉我", "{b}是干嘛用的？先不用打开")),
        ("unseen-mutation", ("请把{a}里的东西一键领取", "我想清空{b}现有的记录")),
    ],
}

CLARIFY = {
    "train": [
        ("referent", ("打开那个页面", "帮我进那一栏")),
        ("choose-between", ("打开{a}还是{x}？帮我操作一下", "{a}或者{x}都想看，没想好先去哪")),
        ("unspecified", ("帮我打开一个菜单", "进个页面吧")),
    ],
    "dev": [
        ("forgot-name", ("打开那个我一时想不起名字的页面", "帮我进去，我忘了它叫什么")),
        ("order", ("{a}和{x}先看一个吧，哪个还没定", "两页都要去，{a}跟{x}先去哪我还没决定")),
    ],
    "test": [
        ("not-visible", ("就是我现在指着的那个，替我进去", "你帮我打开我手指旁边那一栏")),
        ("unfinished", ("给我切到那个……算了名字我马上想起来", "帮我进去，等下我得想想是哪一页")),
        ("tie", ("先帮我打开一页，我在{a}和{x}之间还没选好", "{a}与{x}我都需要，但先看哪个还要想一下")),
    ],
    "test_new_skill": [
        ("unseen-choice", ("我可能要{a}或{x}，没定就先别猜，问我一下", "待会进{a}还是{x}，你先问我要哪一个")),
    ],
}

SIDE_EFFECT = {
    "train": [("avoid-coins", ("只招免费的，别花铜钱", "有免费抽卡才抽，不可以扣铜钱"))],
    "dev": [("free-no-alternative", ("用免费抽一次，免费不可用就停", "不要使用付费的备选招募"))],
    "test": [
        ("cooldown-required", ("免费还在转冷却的话就不抽，绝对别动铜钱", "免招一结束冷却才允许抽，别用铜钱代替")),
        ("budget-zero", ("这次抽将的开销必须为零，别给我走 300 铜钱那档", "我说的招募限白嫖，预算一个铜钱都没有")),
    ],
}


def generate(catalog):
    skills = catalog["skills"]
    navigation = [skill for skill in skills if skill["effect"] == "navigation"]
    rows = []
    used = set()

    def add(split, group, pool, target, requests, decision, other=None, history=None, blocked=()):
        digest_seed = f"campcat-routing-v1/{split}/{group}"
        rng = random.Random(digest_seed)
        alternatives = [skill for skill in pool if skill != target and skill != other]
        for request in requests:
            dialog = (history or []) + [{"role": "user", "text": request}]
            fingerprint = tuple((item["role"], item["text"]) for item in dialog), target["from"]
            if fingerprint in used:
                continue
            used.add(fingerprint)
            mandatory = [target] + ([other] if other else [])
            chosen = mandatory + rng.sample(alternatives, min(rng.randint(2, 6), len(alternatives), 8 - len(mandatory)))
            rng.shuffle(chosen)
            expected = {"decision": decision}
            if decision == "run":
                expected["skill"] = target["name"]
            elif decision == "clarify":
                expected["question"] = "你想打开哪个页面？"
            rows.append({
                "id": f"{split}/{group}/{len(rows) + 1}",
                "intent_group": group,
                "split": split,
                "graph": "sanguo",
                "anchor": target["from"],
                "request": request,
                "history": dialog,
                "candidates": [skill["name"] for skill in chosen],
                "preflight_excluded": list(blocked),
                "expected": expected,
            })

    for split in RUN:
        heldout = split == "test_new_skill"
        for target in navigation:
            if bool(target.get("heldout")) != heldout:
                continue
            pool = [s for s in navigation if s["from"] == target["from"] and
                    (heldout or not s.get("heldout"))]
            distractor = next(s for s in pool if s != target)
            a, b, c = target["aliases"]
            x = distractor["aliases"][0]
            for decision, patterns in (("run", RUN[split]), ("no_match", NO_MATCH[split]),
                                       ("clarify", CLARIFY[split])):
                for name, templates in patterns:
                    for pair in ([(a, b), (b, c)] if split == "train" else [(a, c)]):
                        tag = f"{decision}-{name}/{target['name']}"
                        add(split, tag, pool, target,
                            [t.format(a=pair[0], b=pair[1], x=x) for t in templates], decision,
                            other=distractor)
            if split in ("train", "test", "test_new_skill"):
                intro = f"我说的后面那个是{b}，前一个是{x}。"
                targets = {
                    "train": ("那就打开后面那个", "直接进后者吧"),
                    "test": ("选你刚才提到的第二项，进去等我", "把上面排第二的页面翻出来"),
                    "test_new_skill": ("把最后一个给我调出来吧", "就进后说的那页"),
                }
                add(split, f"followup-{split}/{target['name']}", pool, target, targets[split], "run",
                    other=distractor, history=[
                        {"role": "user", "text": intro},
                        {"role": "assistant", "text": f"你是在说{x}和{b}。要先打开哪一个？"},
                    ])

    recruit = [s for s in navigation if s["from"] == "sanguo.recruit"]
    for split, items in SIDE_EFFECT.items():
        for name, requests in items:
            add(split, f"effect-{name}", recruit, recruit[0], requests, "no_match", other=recruit[1],
                blocked=("sanguo.recruit.free",))

    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=Path("training_data/skill_routing/catalog.json"))
    parser.add_argument("--output", type=Path, default=Path("training_data/skill_routing/cases.jsonl"))
    args = parser.parse_args()
    rows = generate(json.loads(args.catalog.read_text()))
    args.output.write_text("".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows))


if __name__ == "__main__":
    main()
