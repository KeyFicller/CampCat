"""Validate audited candidates and freeze or verify an entire experiment input."""
import argparse
import hashlib
import json
import unicodedata
from collections import Counter
from pathlib import Path

from .protocol import SOURCE, instruction_source, read_rows

ROOT = Path("training_data/skill_routing")
SPLITS = {"train", "dev", "test", "test_new_skill"}

def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

def fingerprint(row):
    history = "".join(item["role"] + ":" + item["text"] for item in row["history"])
    normalized = unicodedata.normalize("NFKC", history).casefold()
    text = "".join(c for c in normalized if c.isalnum())
    return row["anchor"], text

def validate(rows, catalog, min_candidates=2):
    groups, examples, ids = {}, {}, set()
    heldout = {name for name, skill in catalog.items() if skill.get("heldout")}
    for row in rows:
        row_id, split, group = (row[key] for key in ("id", "split", "intent_group"))
        assert row_id not in ids, f"Duplicate ID {row_id}"
        ids.add(row_id)
        assert split in SPLITS and groups.setdefault(group, split) == split, f"Group overlap {group}"
        key = fingerprint(row)
        assert key not in examples, f"Duplicate dialogue {row_id} and {examples.get(key)}"
        examples[key] = row_id
        names, target = row["candidates"], row["expected"]
        assert min_candidates <= len(names) <= 8 and len(set(names)) == len(names), f"Candidate list {row_id}"
        assert row["request"] == row["history"][-1]["text"], f"Request mismatch {row_id}"
        for name in names:
            skill = catalog[name]
            assert skill["effect"] == "navigation" and skill["from"] == row["anchor"], row_id
        for name in row["preflight_excluded"]:
            assert catalog[name]["from"] == row["anchor"] and catalog[name]["effect"] != "navigation", row_id
            assert name not in names, f"Unfiltered effect {row_id}"
        if split != "test_new_skill":
            assert not (heldout & set(names)), f"Unseen candidate leaked {row_id}"
        if target["decision"] == "run":
            assert target["skill"] in names, f"Run outside eligible candidates {row_id}"
            assert (target["skill"] in heldout) == (split == "test_new_skill"), row_id
        elif target["decision"] == "clarify":
            assert 1 <= len(target["question"]) <= 48, row_id
        else:
            assert target == {"decision": "no_match"}, row_id
    assert {row["split"] for row in rows} == SPLITS

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze", action="store_true")
    parser.add_argument("--packs", type=Path)
    args = parser.parse_args()
    inputs = ROOT / "cases.jsonl", ROOT / "catalog.json"
    catalog_doc = json.loads(inputs[1].read_text())
    catalog = {skill["name"]: skill for skill in catalog_doc["skills"]}
    rows = read_rows(inputs[0])
    validate(rows, catalog)
    if args.packs:
        for name, skill in catalog.items():
            script = args.packs / name / "main.ccat"
            assert script.is_file(), script
            if skill["effect"] == "navigation":
                assert (args.packs / skill["to"] / "golden.md").is_file(), skill
                actions = [
                    line.strip().split("(", 1)[0] for line in script.read_text().splitlines()
                    if line.strip() and not line.lstrip().startswith("//")
                ]
                assert actions[0] in {"tap", "tap_at"} and actions.count("wait_until") == 1, script
                assert all(item in {"tap", "tap_at", "log", "wait_until"} for item in actions), script
                assert actions.count("tap") + actions.count("tap_at") == 1, script
    manifest = {
        "files": {path.name: sha(path) for path in inputs},
        "protocol": {
            "selection_instruction": instruction_source(),
            "apk_local_model_source_sha256": sha(SOURCE / "LocalSkillModel.kt"),
            "llama_cpp_commit": "a7a98e0fffed794396b3fbad4dcdbbc184963645",
            "context": 2048, "max_output_tokens": 96, "temperature": 0,
        },
        "splits": {split: dict(Counter(row["expected"]["decision"] for row in rows if row["split"] == split))
                   for split in sorted(SPLITS)},
    }
    path = ROOT / "frozen.json"
    if args.freeze:
        with path.open("x") as output:
            json.dump(manifest, output, ensure_ascii=False, indent=2)
            output.write("\n")
    else:
        previous = json.loads(path.read_text())
        # This hash records the APK source at the historical freeze. The
        # frozen instruction and dataset still have to match exactly.
        manifest["protocol"]["apk_local_model_source_sha256"] = previous["protocol"]["apk_local_model_source_sha256"]
        assert previous == manifest, "Frozen inputs changed"
    print(json.dumps(manifest["splits"], ensure_ascii=False))

if __name__ == "__main__":
    main()
