"""Mirror the Android target-page protocol for training and blinded evaluation."""
import json
import re
import textwrap

from .protocol import END, PREFIX, SOURCE


def settings_source():
    source = (SOURCE / "TargetRouting.kt").read_text()
    return {
        "instruction": source.split("val system = ", 1)[1].split('"""')[1].strip("\n").rstrip(),
        "description_limit": int(re.search(r"TARGET_DESCRIPTION_LIMIT = (\d+)", source)[1]),
    }


def conversation_options(history):
    return next((m["options"] for m in reversed(history[-4:])
                 if m["role"] == "assistant" and m.get("options")), [])


def messages(row, catalog, graph, settings):
    lines = []
    for name in row["candidates"]:
        skill = catalog[name]
        description = " ".join(graph["descriptions"].get(skill["to"], "").split())
        description = description[:settings["description_limit"]]
        excerpt = " " + json.dumps(description, ensure_ascii=False) if description else ""
        lines.append(f"{skill['to']} | {skill['summary']}{excerpt}")
    options = conversation_options(row["history"])
    options_text = "\n".join(f"{i}. {o['page']} | {o['label']}" for i, o in enumerate(options, 1)) or "无"
    system = textwrap.dedent(settings["instruction"].replace("$anchor", row["anchor"])
                             .replace("$menu", "\n".join(lines)).replace("$options", options_text))
    history = row["history"][-4:]
    return [{"role": "system", "content": system.replace("<", "＜")}] + [
        {"role": item["role"], "content":
            (item["text"] if i == len(history) - 1 else item["text"][-120:]).replace("<", "＜")}
        for i, item in enumerate(history)
    ]


def prompt(row, catalog, graph, settings):
    return "".join(f"<|im_start|>{m['role']}\n{m['content']}{END}\n"
                   for m in messages(row, catalog, graph, settings)) + PREFIX


def grammar(row, catalog):
    options = conversation_options(row["history"])
    pages = dict.fromkeys(catalog[name]["to"] for name in row["candidates"])
    if not pages or any(not re.fullmatch(r"[A-Za-z0-9._-]+", p) for p in pages) or len(options) > 8:
        raise ValueError(f"Unrepresentable choices: {row['id']}")
    targets = " | ".join(json.dumps(json.dumps(page)) for page in pages)
    rules = [
        "root ::= target | clarify | no-match" + (" | option" if options else ""),
        rf'target ::= "{{\"decision\":\"run\",\"target\":" ({targets}) "}}"',
        r'clarify ::= "{\"decision\":\"clarify\"}"',
        r'no-match ::= "{\"decision\":\"no_match\"}"',
    ]
    if options:
        positions = " | ".join(json.dumps(str(i)) for i in range(1, len(options) + 1))
        rules.append(rf'option ::= "{{\"decision\":\"run\",\"option\":" ({positions}) "}}"')
    return "\n".join(rules)


def completion(row):
    decision = row["expected"]["decision"]
    answer = {"decision": decision}
    if decision == "run":
        position = row.get("target_option")
        if position is None:
            answer["target"] = row["target_page"]
        else:
            answer["option"] = position
    return json.dumps(answer, ensure_ascii=False, separators=(",", ":"))


def resolve(output, row, catalog):
    """Return validated execution decision and the resolved page, even when not reachable."""
    try:
        answer = json.loads(output)
    except (TypeError, ValueError):
        answer = None
    invalid = {"decision": "invalid"}
    if not isinstance(answer, dict):
        return invalid, None
    if answer in ({"decision": "clarify"}, {"decision": "no_match"}):
        return answer, None
    if answer.get("decision") != "run":
        return invalid, None
    if answer.keys() == {"decision", "target"} and isinstance(answer["target"], str):
        page = answer["target"]
    elif answer.keys() == {"decision", "option"} and type(answer["option"]) is int:
        options = conversation_options(row["history"])
        position = answer["option"]
        if not 1 <= position <= len(options):
            return invalid, None
        page = options[position - 1]["page"]
    else:
        return invalid, None
    matches = [name for name in row["candidates"] if catalog[name]["to"] == page]
    if len(matches) != 1:
        return {"decision": "no_match"}, page
    return {"decision": "run", "skill": matches[0]}, page
