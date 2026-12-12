"""Export the evaluated linear classifier and its prompt rules for the Android APK."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct

import numpy as np

from evaluate_terminal_reward import JSON_EXAMPLES, JSON_RULES
from terminal_acceptance_head import ACTIONS, DEFINITIONS, NAVIGATION
import terminal_reference as reference
from terminal_reward import ROOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("head", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    results = json.loads((ROOT / "terminal-reference-results.json").read_text())
    if sha256(args.head.read_bytes()).hexdigest() != results["head_sha256"]:
        raise ValueError("Expected the exact classifier verified on the final holdout")
    if sha256(Path(reference.__file__).read_bytes()).hexdigest() != results["reference_sha256"]:
        raise ValueError("Expected the same reference rules used in the final holdout")
    with np.load(args.head, allow_pickle=False) as head:
        mean, weights = head["mean"], head["weights"]
        if mean.shape != (2, 2048) or weights.shape != (4096, len(ACTIONS)) or head["actions"].tolist() != ACTIONS:
            raise ValueError("The classifier does not match the Qwen3-1.7B skill catalog")
    pattern_names = (
        "FIRST", "SECOND", "ACT", "DEFER", "LEAD", "TRAIL", "CONNECTOR", "COMMA",
        "VIEW", "VIEW_TARGET", "WHOLE_STOP", "AUTHORIZED_ACTION", "QUOTED", "QUOTED_TARGET", "DEFERRED_OPTION",
    )
    patterns = {name: getattr(reference, name) for name in pattern_names}
    metadata = {
        "modelSha256": results["inference"]["model_sha256"],
        "actions": ACTIONS,
        "navigation": sorted(ACTIONS[index] for index in NAVIGATION),
        "instructions": JSON_RULES + JSON_EXAMPLES,
        "definitions": DEFINITIONS,
        "patterns": {name: value if isinstance(value, str) else value.pattern for name, value in patterns.items()},
    }
    encoded = json.dumps(metadata, ensure_ascii=False, separators=(",", ":")).encode()
    bundle = (b"CCHEAD01" + struct.pack("<I", len(encoded)) + encoded
              + mean.astype("<f4").tobytes() + weights.astype("<f4").tobytes())
    with args.output.open("xb") as stream:
        stream.write(bundle)
    print(f"{sha256(bundle).hexdigest()}  {args.output}")


if __name__ == "__main__":
    main()
