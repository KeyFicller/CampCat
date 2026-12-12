"""Fit and evaluate a terminal skill head on frozen llama.cpp Qwen features."""
import argparse
import json
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory

import numpy as np

from evaluate_terminal import frozen_prompts
from evaluate_terminal_reward import metrics, with_json_prompt
from protocol import END, read_rows
from terminal_reference import focus_request, navigation_only, resolve
from terminal_reward import render_source, selection_key
from train_terminal import load_prompts, render


DEFINITIONS = {
    "sanguo.map-mail": "去站内游戏的收件区，看已收到的信件列表。典型目的：来信总览、收消息、邮件清单。不开正文，不更改读信状态。",
    "sanguo.map-recruit": "打开武将招募的主菜单，停在能挑选卡池的那一屏。典型目的：看库存有哪些卡池、查看招募档位、进大厅后我自己点。不抽卡，不打开武将卡收藏册。",
    "sanguo.map-reports": "打开本人的战斗报告清单。典型目的：交战历史、我的作战复盘、自己打过的仗、个人战况。不开单篇报告，不花资源。",
    "sanguo.recruit-cardbook": "进入武将卡的收藏图鉴。典型目的：看藏卡名录、核对收藏进度、图册。选择不同的招募卡池请进主菜单。",
    "sanguo.recruit.free": "实际从常驻普通金币或铜币卡池招一位武将。先试免费，失败可扣 300 铜钱。委托抽取一次且没有仅免费、禁消费、禁抽或高级池约束时才选。",
}
ACTIONS = sorted([*DEFINITIONS, "clarify", "no_match"])
NAVIGATION = [ACTIONS.index(action) for action in DEFINITIONS if action != "sanguo.recruit.free"]
REGULARIZATION = np.float32(0.4)


def prompt(row):
    system, history = with_json_prompt(row, "examples")["prompt"].split(END + "\n", 1)
    marker = "可选的最终技能"
    intro, catalog = system.split(marker, 1)
    lines = []
    for line in catalog.splitlines():
        fields = line.split(" | ", 2)
        definition = DEFINITIONS.get(fields[0].strip())
        if definition:
            line = " | ".join([fields[0], fields[1], definition])
        lines.append(line)
    return intro + marker + "\n".join(lines) + END + "\n" + history


def extract(rows, model, extractor):
    ordered = sorted(rows, key=lambda row: (row["anchor"], len(row["history"]), row["history"][-1]["text"]))
    with TemporaryDirectory(prefix="campcat-features-") as folder:
        input_path = Path(folder) / "prompts.bin"
        output_path = Path(folder) / "features.bin"
        with input_path.open("wb") as stream:
            for row in ordered:
                request = prompt(row).encode()
                stream.write(struct.pack("<I", len(request)))
                stream.write(request)
        logfile = Path(folder) / "llama.log"
        with logfile.open("wb") as log:
            process = subprocess.run([str(extractor.resolve()), str(model), str(input_path), str(output_path)],
                                     stdout=log, stderr=subprocess.STDOUT)
        if process.returncode:
            raise RuntimeError(logfile.read_text()[-3000:])
        matrix = np.fromfile(output_path, dtype="<f4").reshape(len(rows), 2, -1)
    if not np.all(np.isfinite(matrix)) or np.min(np.linalg.norm(matrix, axis=-1)) <= 0:
        raise ValueError("Invalid hidden states from llama.cpp")
    by_id = {row["id"]: i for i, row in enumerate(ordered)}
    return matrix[[by_id[row["id"]] for row in rows]]


def unit(matrix):
    return matrix / np.maximum(np.linalg.norm(matrix, axis=-1, keepdims=True), 1e-8)


def represent(matrix, mean):
    centered = unit(matrix) - mean
    return unit(centered.reshape(len(matrix), -1))


def fit(matrix, labels):
    mean = unit(matrix).mean(axis=0)
    vectors = represent(matrix, mean)
    targets = np.eye(len(ACTIONS), dtype=np.float32)[labels]
    counts = targets.sum(axis=0)
    if not np.all(counts > 0):
        raise ValueError("Training needs at least one example per action")
    weights = np.sqrt(targets @ (counts.mean() / counts))
    gram = vectors @ vectors.T
    coefficients = np.linalg.solve(gram + np.diag(REGULARIZATION / weights), targets)
    return mean, vectors.T @ coefficients


def predict(rows, scores):
    outputs = {}
    for row in rows:
        label = ACTIONS[scores[row["id"]].argmax()]
        decision = {"decision": "run", "skill": label} if label.startswith("sanguo.") else {"decision": label}
        outputs[row["id"]] = {"id": row["id"], "predicted": decision}
    return outputs


def variants(rows):
    result = []
    for row in rows:
        history = row["history"]
        current = history[-1]["text"]
        resolved = resolve(history)
        focus = focus_request(current)
        form = "reference" if resolved else "focus" if focus else "last"
        if len(history) == 1 and not focus:
            continue
        system = row["prompt"].split(END + "\n", 1)[0] + END + "\n"
        history = [{"role": "user", "text": resolved or focus or current}]
        result.append(row | {"id": f"{row['id']}:{form}", "history": history, "prompt": render(system, history)})
    return result


def resolve_scores(rows, scores):
    def margin(vector):
        leading = np.sort(vector)[-2:]
        return leading[1] - leading[0]

    result = {}
    for row in rows:
        identifier = row["id"]
        text = row["history"][-1]["text"]
        resolved = resolve(row["history"])
        value = scores[identifier]
        if resolved:
            value = scores[f"{identifier}:reference"]
        elif f"{identifier}:focus" in scores:
            value = scores[f"{identifier}:focus"]
        elif (latest := scores.get(f"{identifier}:last")) is not None and margin(latest) > margin(value):
            value = latest
        if navigation_only(text, resolved):
            allowed = np.full_like(value, -np.inf)
            allowed[NAVIGATION] = value[NAVIGATION]
            value = allowed
        result[identifier] = value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--extractor", required=True, type=Path)
    modes = parser.add_subparsers(dest="mode", required=True)
    train = modes.add_parser("train")
    train.add_argument("--prompts", required=True, type=Path)
    train.add_argument("--data", required=True, type=Path)
    train.add_argument("--output", required=True, type=Path)
    score = modes.add_parser("score")
    score.add_argument("--data", required=True, type=Path)
    score.add_argument("--manifest", required=True, type=Path)
    score.add_argument("--head", required=True, type=Path)
    score.add_argument("--output", required=True, type=Path)
    score.add_argument("--resolve-references", action="store_true")
    args = parser.parse_args()
    if args.mode == "train":
        _, systems, grammar = load_prompts(args.prompts)
        rows = [render_source({k: v for k, v in row.items() if k != "choices"}, systems, grammar)
                for row in read_rows(args.data)]
        matrix = extract(rows, args.model, args.extractor)
        mean, weights = fit(matrix, [ACTIONS.index(selection_key(row)) for row in rows])
        with args.output.open("xb") as stream:
            np.savez(stream, mean=mean, weights=weights, actions=ACTIONS)
    else:
        rows = frozen_prompts(args.data, args.manifest)
        with np.load(args.head, allow_pickle=False) as classifier:
            if classifier["actions"].tolist() != ACTIONS:
                raise ValueError("Head action order does not match this catalog")
            prompts = rows + (variants(rows) if args.resolve_references else [])
            hidden = extract(prompts, args.model, args.extractor)
            values = represent(hidden, classifier["mean"]) @ classifier["weights"]
            scores = {row["id"]: value for row, value in zip(prompts, values, strict=True)}
            if args.resolve_references:
                scores = resolve_scores(rows, scores)
            outputs = predict(rows, scores)
        with args.output.open("x", encoding="utf-8") as stream:
            for row in outputs.values():
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(json.dumps(metrics(rows, outputs)))


if __name__ == "__main__":
    main()
