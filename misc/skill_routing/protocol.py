"""Render the APK's Qwen prompt and exact routing grammar for offline runs."""
import json
import re
import textwrap
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "android/app/src/main/java/com/campcat/edge"
PREFIX = "<|im_start|>assistant\n<think>\n\n</think>\n\n"
END = "<|im_end|>"

def instruction_source():
    kotlin = (SOURCE / "CloudSkillModel.kt").read_text()
    return kotlin.split("internal fun selectionInstruction", 1)[1].split('"""')[1].strip("\n").rstrip()

def graph_context_source():
    kotlin = (SOURCE / "GraphSelection.kt").read_text()
    return {
        "rule": re.search(r'GRAPH_RULE = "([^"]+)"', kotlin)[1],
        "description_limit": int(re.search(r"DESCRIPTION_LIMIT = (\d+)", kotlin)[1]),
        "nearby_limit": int(re.search(r"NEARBY_LIMIT = (\d+)", kotlin)[1]),
    }

def graph_context(graph, anchor, skills, settings):
    def description(id):
        value = " ".join(graph["descriptions"].get(id, "").split()).replace("<", "＜")
        return (" " + json.dumps(value[:settings["description_limit"]], ensure_ascii=False)) if value else ""

    destinations = {skill["to"] for skill in skills}
    numbered = {(skill["from"], skill["to"]) for skill in skills}
    nearby = {(link["from"], link["to"]) for link in graph["links"]
              if link["from"] != link["to"] and (link["from"], link["to"]) not in numbered
              and (link["from"] == anchor or link["from"] in destinations)}
    routes = sorted(nearby, key=lambda edge: (edge[0] == anchor, *edge))[:settings["nearby_limit"]]
    lines = [settings["rule"], f"当前位置 {anchor}{description(anchor)}"]
    lines.extend(f"候选 {i} {skill['from']} -> {skill['to']}{description(skill['to'])}"
                 for i, skill in enumerate(skills, 1))
    lines.extend(f"参考边 {source} -> {target}" for source, target in routes)
    return "\n".join(lines)

def selection_messages(row, catalog, instruction, graph=None, settings=None):
    summaries = [catalog[name]["summary"] for name in row["candidates"]]
    menu = "\n".join(f"{i}. {summary}" for i, summary in enumerate(summaries, 1))
    system = textwrap.dedent(instruction.replace("$anchor", row["anchor"]).replace("$menu", menu))
    if graph is not None:
        skills = [catalog[name] for name in row["candidates"]]
        system += "\n\n" + graph_context(graph, row["anchor"], skills, settings)
    history = row["history"][-(4 if graph is not None else 6):]
    limit = 120 if graph is not None else 200
    return [{"role": "system", "content": system.replace("<", "＜")}] + [
        {"role": item["role"], "content":
         (item["text"] if i == len(history)-1 else item["text"][-limit:]).replace("<", "＜")}
        for i, item in enumerate(history)
    ]

def prompt(row, catalog, instruction, graph=None, settings=None):
    messages = selection_messages(row, catalog, instruction, graph, settings)
    return "".join(f"<|im_start|>{item['role']}\n{item['content']}{END}\n" for item in messages) + PREFIX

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
