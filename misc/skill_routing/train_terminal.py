"""Fit a Qwen3 LoRA on final skill IDs using the exported Android prompts."""
import argparse
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path
import random
import re
from types import SimpleNamespace

from check_data import ROOT
from evaluate_terminal import frozen_prompts
from protocol import END, PREFIX


NAVIGATION = {
    "map-reports": ("战斗报告", "我自己的交战记录", "个人战报列表", "个人战斗简报", "我的战况报告"),
    "map-mail": ("游戏内的收件箱", "信件列表", "我的站内信", "邮件页", "系统信件界面"),
    "map-recruit": ("武将招募入口", "抽将页面", "招将那一屏", "选卡池的界面", "抽武将的主界面"),
    "recruit-cardbook": ("武将卡册", "武将卡收集页", "收藏图谱", "将卡一览", "武将收集册"),
}
NAVIGATION_PATTERNS = (
    "请切到{object}。", "把{object}显示出来。", "我现在想进{object}看一眼。",
    "帮我找到{object}并打开。", "带我到{object}就停。", "可以替我跳到{object}吗？",
    "点进{object}给我看，进去之后我自己看。", "先给我调到{object}吧。",
)
RECRUIT = (
    "替我从铜币卡池招来一位将领。", "给普通武将的铜钱卡池来一发。", "消耗铜钱的那种招募做一次。",
    "去低星武将那一池，招一回就行。", "先走免费，不能免费就允许花三百铜钱招一回。",
    "我要在武将池实际单抽一张，用铜钱。", "日常的铜钱档，直接给我抽一发。",
    "把武将普通池的单次招募做掉，铜钱够用。", "给我点一下铜币武将池的单招。",
    "麻烦用金币池抽一位将领。", "普通币池抽一张将卡出来。", "帮我在花铜钱的卡池里单抽。",
    "用铜钱领一次普通武将招募。", "低星铜币池今天替我来一次。", "直接在武将铜币档招将一次。",
    "抽完一张普通武将卡就回来，铜钱可以扣。", "操作铜钱卡池，招募一名武将。",
    "武将用铜钱招一下，只抽一个。", "帮我实际招一张便宜池的卡，允许花三百铜钱。",
    "去抽一次武将，走普通铜钱池。", "招一位铜钱档将领，可付铜钱。",
    "允许花三百，操作一次金币池招募。", "今天帮我单抽铜钱池的武将。",
    "铜币抽将现在来一发，抽好停下。", "用单次按钮招一张铜钱武将卡。",
    "我现在想从金币池实际招到一位武将。", "抽武将选铜钱那个卡池，只点一次。",
    "这一回消耗普通铜币也可以，帮我招将。", "实际招募一次低星武将，用铜钱池。",
)
OPPOSED = (
    ("替我打开抽将入口，停在卡池列表。", "map-recruit",
     "替我打开抽将入口，再从铜币池单抽。", "recruit.free"),
    ("切到普通武将的招募页，点进页面即可。", "map-recruit",
     "切到普通武将的招募页，完成一次铜币单招。", "recruit.free"),
    ("带我看可收集的将卡有哪些。", "recruit-cardbook",
     "帮我从普通铜钱池抽取一张将卡。", "recruit.free"),
    ("招将先放一边，我想看武将卡的收集名录。", "recruit-cardbook",
     "收集名录先放一边，我要在铜钱池招将一次。", "recruit.free"),
    ("切去读之前的交战报告列表。", "map-reports",
     "切去看游戏内收到的信件列表。", "map-mail"),
    ("现在开铜钱池的主页面，只参观。", "map-recruit",
     "现在开铜钱池的主页面，抽一回给我。", "recruit.free"),
)
FOCUS = (
    ("map-recruit", "把{pool}的抽将入口显示出来，停在选池界面。",
     "recruit.free", "把{pool}的抽将入口打开，并完成一抽。"),
    ("map-recruit", "给我打开{pool}这一档的入口，我要先看一下列表。",
     "recruit.free", "给我打开{pool}这一档的入口，我要你现在替我抽一次。"),
    ("map-recruit", "领我去能选池的招募主屏，暂时只看{pool}。",
     "recruit.free", "领我去招将，选{pool}做一次单抽。"),
    ("map-recruit", "我要搞清楚{pool}在哪个招募页面，带我进去看。",
     "recruit.free", "我要从{pool}得到一位武将，请招一次。"),
    ("map-recruit", "去能找到{pool}的抽将主界面，只进页面。",
     "recruit-cardbook", "去招募界面打开武将卡收集册，我想看{pool}相关的卡。"),
    ("map-recruit", "打开招募主屏，看看{pool}所在的池子。",
     "recruit-cardbook", "打开招募界面里的将卡收藏图鉴，看看{pool}有哪些卡。"),
)
POOLS = ("日常铜币池", "金币武将那档", "普通铜钱池", "低星铜币档")
DEVELOPMENT = {
    "map-reports": (
        "请替我转到战事回执清单。", "让我核对下交锋报告，打开个人那栏。",
        "我要浏览交战复盘页。", "帮我翻出自己那份战斗流水。", "切到本人的战况台账。",
    ),
    "map-mail": (
        "查收一下游戏投递的信，不打开正文。", "进留存站内消息的信箱。",
        "劳驾把信笺的列表展示出来。", "我要进入游戏里的已收来函页。", "带我到系统邮件总览。",
    ),
    "map-recruit": (
        "显示有几个卡池的主界面。", "我只需要进入招人的入口。",
        "先浏览选将池子，暂时别抽。", "请展开武将征召的菜单，交给我操作。", "看看招人有哪几档。",
    ),
    "recruit-cardbook": (
        "去浏览各阵营的武将卡藏品。", "请进入可收藏武将卡的总览。",
        "把列出未收集卡片的那页点出来。", "给我展示武将卡名录。", "我现在想查看卡牌收藏页。",
    ),
    "recruit.free": (
        "耗普通钱币抽一名武将。", "给我完成低星卡池的一发单招，铜币扣掉可以。",
        "铜板可扣，招来一位普通将领。", "进行一次铜钱卡池的抽取。", "用游戏铜币档抽到一张武将卡。",
    ),
}
RECRUIT_TOPICS = ("铜钱池征召", "金币池单抽", "普通池抽将", "卡册收集", "武将招募")
ANCHORS = ("cardbook", "mail", "map", "recruit", "reports")
CHITCHAT = (
    "先停着别动。", "我还没想好看哪个入口。", "那先说说能去哪儿。", "今天的游戏体验还可以。",
    "给我补领一份活动奖励。", "换成虎符池十连。", "帮我删除全部战报。",
    "把游戏里的全部来信逐条读给我。", "等我确认以后再打开这个。", "两个备选我没决定。",
)


def load_prompts(path):
    """Reuse the APK's exact system messages and grammar from a verified export."""
    digest = json.loads((ROOT / "terminal-results.json").read_text())["prompts_sha256"]
    if sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("Export differs from the frozen baseline prompts")
    rows = frozen_prompts(path)
    systems = {}
    grammar = rows[0]["grammar"]
    for row in rows:
        system = row["prompt"].split(END + "\n", 1)[0] + END + "\n"
        if systems.setdefault(row["anchor"], system) != system or row["grammar"] != grammar:
            raise ValueError("Expected a common candidate catalog and grammar")
        if render(system, row["history"]) != row["prompt"]:
            raise ValueError(f"Chat rendering mismatch: {row['id']}")
    return rows, systems, grammar


def render(system, history):
    turns = history[-4:]
    text = system
    for index, message in enumerate(turns):
        body = message["text"] if index == len(turns) - 1 else message["text"][-120:]
        text += f"<|im_start|>{message['role']}\n{body.replace('<', '＜')}{END}\n"
    return text + PREFIX


def generate(frozen, systems, grammar, focus=False):
    def normalize(request):
        return re.sub(r"[^\w]", "", request)

    seen = {normalize(row["history"][-1]["text"]) for row in frozen}
    rng = random.Random(3812)
    rows = []

    def add(split, request, label, page=None, history=(), all_pages=False):
        key = normalize(request)
        if key in seen:
            raise ValueError(f"Duplicate train/dev/test utterance: {request}")
        seen.add(key)
        pages = ANCHORS if all_pages else ((page,) if page else rng.sample(ANCHORS, 2))
        expected = {"decision": label} if label in ("clarify", "no_match") else {
            "decision": "run", "skill": f"sanguo.{label}",
        }
        messages = [*history, {"role": "user", "text": request}]
        for start in pages:
            anchor = f"sanguo.{start}"
            rows.append({
                "id": f"{split}-{len(rows) + 1:04d}", "split": split, "anchor": anchor, "history": messages,
                "expected": expected, "prompt": render(systems[anchor], messages), "grammar": grammar,
            })

    # Reserve the different wording families before building any training example.
    for skill, requests in DEVELOPMENT.items():
        for i, request in enumerate(requests):
            add("dev", request, skill, ANCHORS[i])
    for skill, objects in NAVIGATION.items():
        for noun in objects:
            for template in NAVIGATION_PATTERNS:
                add("train", template.format(object=noun), skill)
    for request in RECRUIT:
        add("train", request, "recruit.free")
    for left, left_skill, right, right_skill in OPPOSED:
        add("train", left, left_skill, "map")
        add("train", right, right_skill, "map")
    for topic in RECRUIT_TOPICS:
        for pattern in ("能先解释一下{topic}的规则吗？", "先不要动，{topic}等会再说。", "给我讲讲{topic}要多少资源。"):
            add("train", pattern.format(topic=topic), "no_match")
    for request in ("有赠送机会才操作，遇到扣铜币就停住。", "只许消耗免费资格，付费的不要。",
                    "没有免费次数就算了，铜钱不能扣。", "普通池帮我连续抽五发。"):
        add("train", request, "no_match")
    for index, request in enumerate(CHITCHAT):
        add("train", request, "clarify" if index in (1, 9) else "no_match")
    for request, label, previous in (
        ("先改成去收件箱，战报先放着。", "map-mail", "打开我的交战记录。"),
        ("最好先给我看武将卡册里面有哪些收藏。", "recruit-cardbook", "今天要招一回铜钱武将。"),
        ("我改主意了，进卡池列表就行。", "map-recruit", "我打算单抽普通池。"),
        ("还是招一位吧，就走铜钱单次。", "recruit.free", "给我看看卡牌收藏页。"),
        ("转到个人交战报告去。", "map-reports", "原本打算查看站内信。"),
        ("我改口了，这一步暂停。", "no_match", "把招募页调过来。"),
    ):
        add("train", request, label, history=({"role": "user", "text": previous},
                                              {"role": "assistant", "text": "你希望先做哪项？"}))
    if focus:
        replay = [row for row in rows if row["split"] == "train"]
        rows = [row for row in rows if row["split"] == "dev"] + rng.sample(replay, 164)
        for left_skill, left, right_skill, right in FOCUS:
            for pool in POOLS:
                add("focus", left.format(pool=pool), left_skill, all_pages=True)
                add("focus", right.format(pool=pool), right_skill, all_pages=True)
    return rows


class TerminalDataset:
    def __init__(self, rows, tokenizer, context):
        self.samples = []
        for row in rows:
            prefix = tokenizer.encode(row["prompt"], add_special_tokens=False)
            completion = json.dumps(row["expected"], separators=(",", ":")) + END
            suffix = tokenizer.encode(completion, add_special_tokens=False)
            if len(prefix) + len(suffix) > context:
                raise ValueError(f"Training context overflow: {row['id']}")
            self.samples.append((prefix + suffix, len(prefix)))

    def __len__(self):
        return len(self.samples)

    def __getitem__(self, index):
        return self.samples[index]

    def process(self, datum):
        return datum


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--prompts", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--iters", type=int, default=120)
    parser.add_argument("--checkpoint-every", type=int, default=40)
    parser.add_argument("--focus", action="store_true", help="Add paired recruitment and collection requests")
    parser.add_argument("--resume", type=Path)
    parser.add_argument("--learning-rate", type=float, default=8e-5)
    args = parser.parse_args()
    if args.iters < 1 or args.checkpoint_every < 1:
        parser.error("Training and checkpoint intervals must be positive")
    if not math.isfinite(args.learning_rate) or args.learning_rate <= 0:
        parser.error("Learning rate must be finite and positive")

    import numpy as np
    from mlx_lm import load
    from mlx_lm.lora import CONFIG_DEFAULTS, train_model

    rows = generate(*load_prompts(args.prompts), focus=args.focus)
    splits = {
        "train": [row for row in rows if row["split"] != "dev"],
        "dev": [row for row in rows if row["split"] == "dev"],
    }
    args.output.mkdir(parents=True, exist_ok=False)
    for split, items in splits.items():
        with (args.output / f"{split}.jsonl").open("x") as output:
            for row in items:
                output.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"{split}: {len(items)} examples {Counter(row['expected']['decision'] for row in items)}", flush=True)

    np.random.seed(3812)
    model, tokenizer = load(str(args.model))
    params = SimpleNamespace(**(CONFIG_DEFAULTS | {
        "model": str(args.model), "seed": 3812, "num_layers": 12, "batch_size": 2,
        "iters": args.iters, "val_batches": 12 if args.focus else 6, "learning_rate": args.learning_rate,
        "steps_per_report": 10,
        "steps_per_eval": args.checkpoint_every, "save_every": args.checkpoint_every,
        "resume_adapter_file": str(args.resume) if args.resume else None,
        "adapter_path": str(args.output / "adapter"), "max_seq_length": 1024,
        "grad_checkpoint": True, "lora_parameters": {"rank": 8, "dropout": 0.0, "scale": 16.0},
    }))
    train_model(params, model, *(TerminalDataset(splits[split], tokenizer, params.max_seq_length)
                                 for split in ("train", "dev")))


if __name__ == "__main__":
    main()
