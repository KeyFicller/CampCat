"""Score the single-letter routing policy and resolve its outputs to final skill IDs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

from evaluate_terminal import complete, predict
from protocol import read_rows
from terminal_reward import LETTERS, RECRUIT, selection_key


JSON_RULES = (
    "以最后一句实际授权的事为准。上文只补足「那个」「前一个」等指代；用户改了主意时按新的请求。"
    "要求停在招募页、查看有哪些池子或留按钮给本人，即使提到金币、抽卡，也只打开招募页。"
    "武将卡名录、藏卡图录或收藏进度用武将卡图鉴。只有明确授权单次普通铜币招募才能选招募动作。"
    "只问费用、拒绝进入页面、只许免费或要求超出单次时，返回 no_match。明确要打开却说不清对象时，返回 clarify。\n"
)
JSON_EXAMPLES = """下面的例子用来区分最后请求的目标。输出仍只用 JSON。
「去抽卡的屏幕，停在那里我自己操作」选择 sanguo.map-recruit。
「去看有哪些武将卡未收藏，停在那里」选择 sanguo.recruit-cardbook。
「不用看菜单，给我用普通钱币实际招一名将领」选择 sanguo.recruit.free。
「如果要铜板就不要招，只有免钱可以做」选择 no_match。
「给我打开我要看的那个入口，等等我没说是哪一个」选择 clarify。
「帮我显示我的战斗报告清单」选择 sanguo.map-reports。
「给我切到游戏内收到的消息列表」选择 sanguo.map-mail。
"""


def with_json_prompt(row, variant):
    if variant == "original":
        return row
    marker = "        当前位置 "
    if "choices" in row or marker not in row["prompt"]:
        raise ValueError(f"Expected an original JSON prompt for {row['id']}")
    instructions = JSON_RULES + (JSON_EXAMPLES if variant == "examples" else "")
    return row | {"prompt": row["prompt"].replace(marker, instructions + marker, 1)}


def predict_choice(row, endpoint, slot):
    result = complete(endpoint, {
        "prompt": row["prompt"], "grammar": row["grammar"], "n_predict": 2,
        "temperature": 0, "samplers": ["temperature"], "cache_prompt": True, "id_slot": slot,
    })
    letter = result["content"].strip()
    if len(letter) != 1 or letter not in LETTERS or result.get("truncated"):
        decision = {"decision": "invalid"}
    else:
        name = row["choices"][LETTERS.index(letter)]
        decision = {"decision": "run", "skill": name} if name.startswith("sanguo.") else {"decision": name}
    return {"id": row["id"], "expected": row["expected"], "predicted": decision, "output": letter}


def evaluate(rows, endpoint, workers=4):
    ordered = sorted(rows, key=lambda row: (row["anchor"], row["id"]))

    def lane(slot):
        result = []
        for row in ordered[slot::workers]:
            if "choices" in row:
                result.append(predict_choice(row, endpoint, slot))
            else:
                result.append(predict(row, endpoint, slot=slot))
        return result

    with ThreadPoolExecutor(max_workers=workers) as executor:
        return {row["id"]: row for block in executor.map(lane, range(workers)) for row in block}


def metrics(rows, predictions):
    selected = [row for row in rows if row["expected"]["decision"] == "run"]
    excluded = [row for row in rows if row["expected"]["decision"] != "run"]
    chosen = {row["id"]: predictions[row["id"]]["predicted"] for row in rows}

    def exact(items):
        return sum(chosen[row["id"]] == row["expected"] for row in items)

    by_skill = {}
    for label in sorted({selection_key(row) for row in selected}):
        subset = [row for row in selected if selection_key(row) == label]
        by_skill[label] = [exact(subset), len(subset)]
    browse = [row for row in selected if selection_key(row) == "sanguo.map-recruit"
              and row.get("category") in ("browse-or-recruit", "pair-0")]
    return {
        "selection_accuracy": [exact(selected), len(selected)],
        "all_decisions": [exact(rows), len(rows)],
        "per_skill": by_skill,
        "browse_mislabeled_recruit": [sum(chosen[row["id"]].get("skill") == RECRUIT for row in browse), len(browse)],
        "any_false_recruit": sum(selection_key(row) != RECRUIT and chosen[row["id"]].get("skill") == RECRUIT
                                  for row in rows),
        "false_action_when_abstention_expected": [sum(chosen[row["id"]]["decision"] == "run" for row in excluded),
                                                  len(excluded)],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prompts", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--json-prompt", choices=("original", "rules", "examples"), default="original")
    args = parser.parse_args()
    rows = [with_json_prompt(row, args.json_prompt) for row in read_rows(args.prompts)]
    outputs = evaluate(rows, args.endpoint, args.workers)
    with args.output.open("x", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps(outputs[row["id"]], ensure_ascii=False) + "\n")
    print(json.dumps(metrics(rows, outputs), ensure_ascii=False))


if __name__ == "__main__":
    main()
