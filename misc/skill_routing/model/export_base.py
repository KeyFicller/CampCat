"""Export the same MLX parameter layout without applying a LoRA adapter."""
import argparse
from pathlib import Path

from .loader import load_model
from mlx_lm.utils import save


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    source = str(args.model)
    model, tokenizer, config = load_model(source, return_config=True)
    save(args.output, source, model, tokenizer, config, donate_model=False)


if __name__ == "__main__":
    main()
