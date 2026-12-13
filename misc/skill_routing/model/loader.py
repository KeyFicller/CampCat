"""Load MLX weights for SFT, base export and reward training."""
import json


def load_model(path, *, return_config=False):
    from mlx_lm import load

    return load(str(path), return_config=return_config)


def load_policy(path, adapter, seed):
    import mlx.core as mx
    from mlx_lm.tuner.utils import linear_to_lora_layers

    mx.random.seed(seed)
    if mx.metal.is_available():
        mx.set_wired_limit(mx.device_info()["max_recommended_working_set_size"])
        mx.set_cache_limit(1024 * 1024 * 1024)
    model, tokenizer = load_model(path)
    config = json.loads((adapter.parent / "adapter_config.json").read_text())
    model.freeze()
    linear_to_lora_layers(model, config["num_layers"], config["lora_parameters"])
    model.load_weights(str(adapter), strict=False)
    model.train()
    return model, tokenizer, config
