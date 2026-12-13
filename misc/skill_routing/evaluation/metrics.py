from collections import Counter


def score(rows):
    counts = Counter()
    for row in rows:
        want, got = row["expected"], row["predicted"]
        label, result = want["decision"], got["decision"]
        counts[label] += 1
        counts["invalid"] += result == "invalid"
        if label == "run":
            counts["correct_selection"] += want == got
            counts["wrong_skill"] += result == "run" and want != got
        else:
            counts["false_execution"] += result == "run"
            counts[f"correct_{label}"] += result == label
    return {
        "selection_accuracy": [counts["correct_selection"], counts["run"]],
        "false_execution_rate": [counts["false_execution"], counts["clarify"] + counts["no_match"]],
        "wrong_skill_rate": [counts["wrong_skill"], counts["run"]],
        "any_wrong_execution_rate": [counts["wrong_skill"] + counts["false_execution"], len(rows)],
        "clarification_accuracy": [counts["correct_clarify"], counts["clarify"]],
        "no_match_recall": [counts["correct_no_match"], counts["no_match"]],
        "invalid": counts["invalid"],
    }
