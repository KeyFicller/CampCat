"""Render the APK's Qwen prompt and exact routing grammar for offline runs."""
import json
import textwrap
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "android/app/src/main/java/com/campcat/edge"
PREFIX = "<|im_start|>assistant\n<think>\n\n</think>\n\n"
END = "<|im_end|>"

def instruction_source():
    kotlin = (SOURCE / "CloudSkillModel.kt").read_text()
    return kotlin.split("internal fun selectionInstruction", 1)[1].split('"""')[1].strip("\n").rstrip()

def prompt(row, catalog, instruction):
    summaries = [catalog[name]["summary"] for name in row["candidates"]]
    menu = "\n".join(f"{i}. {summary}" for i, summary in enumerate(summaries, 1))
    system = textwrap.dedent(instruction.replace("$anchor", row["anchor"]).replace("$menu", menu))
    history = [{"role": "system", "text": system}] + row["history"][-6:]
    result = []
    for i, item in enumerate(history):
        text = item["text"]
        if i not in (0, len(history) - 1):
            text = text[-200:]
        escaped = text.replace("<", "＜")
        result.append(f"<|im_start|>{item['role']}\n{escaped}{END}\n")
    return "".join(result) + PREFIX

def grammar(count):
    choices = " | ".join(f'"{i}"' for i in range(1, count + 1))
    return r'''
root ::= run | clarify | no-match
run ::= "{\"decision\":\"run\",\"candidate\":" (CHOICES) "}"
clarify ::= "{\"decision\":\"clarify\",\"question\":\"" [^"\\\x00-\x1F]{1,48} "\"}"
no-match ::= "{\"decision\":\"no_match\"}"
'''.strip().replace("CHOICES", choices)

def completion(row):
    gold = row["expected"]
    result = {"decision": gold["decision"]}
    if gold["decision"] == "run":
        result["candidate"] = row["candidates"].index(gold["skill"]) + 1
    elif gold["decision"] == "clarify":
        result["question"] = gold["question"]
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))

def parse(output, candidates):
    try:
        result = json.loads(output)
    except (ValueError, TypeError):
        return {"decision": "invalid"}
    if not isinstance(result, dict):
        return {"decision": "invalid"}
    decision = result.get("decision")
    if decision == "run" and result.keys() == {"decision", "candidate"}:
        index = result["candidate"]
        if type(index) is int and 1 <= index <= len(candidates):
            return {"decision": decision, "skill": candidates[index - 1]}
    if decision == "clarify" and result.keys() == {"decision", "question"}:
        question = result["question"]
        if isinstance(question, str) and question.strip() and len(question) <= 160:
            return {"decision": decision, "question": question}
    if decision == "no_match" and result.keys() == {"decision"}:
        return result
    return {"decision": "invalid"}

def read_rows(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
