import base64
import io
import os
import runpy
from pathlib import Path

from PIL import Image


SCRIPT = Path(__file__).resolve().parents[4] / "misc/data_cleaning/jev_ui_probe.py"


def test_request_contains_one_readable_image(tmp_path):
    source = tmp_path / "white-icon.png"
    image = Image.new("RGBA", (60, 32), (255, 255, 255, 0))
    image.paste("white", (20, 8, 40, 24))
    image.save(source)

    probe = runpy.run_path(str(SCRIPT))
    payload = probe["request_payload"](source, "jev-latest", "probe-instruction")

    assert payload["model"] == "jev-latest"
    question = payload["questions"]["is_ui_element"]
    assert question["type"] == "noul"
    assert question["instructions"] == "probe-instruction"
    assert "QUESTION" not in probe
    assert probe["KEEP_SCORE"] == 0.8
    assert list(payload["assets"]) == [payload["state"]["asset"]]
    asset = next(iter(payload["assets"].values()))
    assert asset["format"] == "png"
    with Image.open(io.BytesIO(base64.b64decode(asset["data_base64"]))) as prepared:
        assert prepared.size == (280, 280)
        assert prepared.mode == "RGB"
        assert prepared.getpixel((0, 0)) == (35, 49, 62)
        assert prepared.getpixel((140, 140)) == (255, 255, 255)


def test_http3_sends_key_on_stdin_and_one_post(monkeypatch):
    from subprocess import CompletedProcess

    probe = runpy.run_path(str(SCRIPT))
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        assert "test-secret" not in " ".join(map(str, args))
        assert kwargs["input"] == b"Authorization: Bearer test-secret\n"
        assert args.count("POST") == 1
        assert "--http3-only" in args
        assert str(args[-1]) == "https://openrouter.ai/api/v1/systemone"
        return CompletedProcess(args, 0, b'{"usage":{"input_tokens":123}}\n200', b'')

    monkeypatch.setattr("subprocess.run", run)
    result = probe["classify_http3"](
        "https://openrouter.ai/api/v1/systemone", "test-secret", {"assets": {}}, "curl"
    )
    assert result["usage"]["input_tokens"] == 123
    assert len(calls) == 1


def test_accuracy_counts_decided_scores_only():
    probe = runpy.run_path(str(SCRIPT))
    correct, labeled = probe["accuracy"]([
        {"label": "前景", "score": 0.9},
        {"label": "不是", "score": 0.2},
        {"label": "前景", "score": 0.4},
        {"label": "不确定", "score": 0.99},
        {"label": "不是", "error": "down"},
    ])
    assert (correct, labeled) == (2, 4)


def script_globals(probe: dict) -> dict:
    # runpy returns a copy of the namespace, so patches have to land on the
    # dict the functions actually close over.
    return probe["run_batch"].__globals__


def test_langfuse_keys_come_from_repo_env_file(tmp_path):
    probe = runpy.run_path(str(SCRIPT))
    env_file = tmp_path / ".env"
    env_file.write_text(
        'LANGFUSE_PUBLIC_KEY="pk-from-file"\n'
        "LANGFUSE_SECRET_KEY=sk-from-file\n"
        'LANGFUSE_BASE_URL="https://cloud.langfuse.com"\n',
        encoding="utf-8",
    )
    script_globals(probe)["ROOT_ENV"] = env_file
    names = probe["LANGFUSE_KEYS"]
    saved = {name: os.environ.pop(name, None) for name in names}
    try:
        probe["load_langfuse_env"]()
        assert os.environ["LANGFUSE_PUBLIC_KEY"] == "pk-from-file"
        assert os.environ["LANGFUSE_SECRET_KEY"] == "sk-from-file"
        assert os.environ["LANGFUSE_BASE_URL"] == "https://cloud.langfuse.com"
    finally:
        for name, previous in saved.items():
            if previous is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = previous


def test_batch_posts_accuracy_for_the_prompt(tmp_path):
    probe = runpy.run_path(str(SCRIPT))
    source = tmp_path / "png"
    source.mkdir()
    for name in ("keep.png", "drop.png", "miss.png", "skip.png"):
        Image.new("RGBA", (8, 8), (255, 255, 255, 255)).save(source / name)
    labels = tmp_path / "labels.tsv"
    labels.write_text(
        "number\tfile\tlabel\n"
        "1\tkeep.png\t前景\n"
        "2\tdrop.png\t不是\n"
        "3\tmiss.png\t前景\n"
        "4\tskip.png\t不确定\n",
        encoding="utf-8",
    )
    answers = iter((0.91, 0.1, 0.2, 0.3))

    def classify(endpoint, key, payload):
        assert payload["questions"]["is_ui_element"]["instructions"] == "from-langfuse"
        return {"answers": {"is_ui_element": {"noul": next(answers)}}}

    class Prompt:
        version = 4
        prompt = "from-langfuse"

    class Observation:
        trace_id = "trace-1"

        def update(self, **kwargs):
            self.output = kwargs["output"]

        def end(self):
            self.ended = True

    class Client:
        def __init__(self):
            self.observation = Observation()
            self.scores = []
            self.flushed = False

        def start_observation(self, **kwargs):
            self.started = kwargs
            return self.observation

        def create_score(self, **kwargs):
            self.scores.append(kwargs)

        def flush(self):
            self.flushed = True

    client = Client()
    prompt = Prompt()
    globs = script_globals(probe)
    globs["classify"] = classify
    globs["jev_settings"] = lambda: {
        "OPENROUTER_API_KEY": "test-key",
        "JEV_MODEL": "jev-latest",
    }
    globs["langfuse_client"] = lambda: client
    globs["fetch_prompt"] = lambda _client, label: prompt if label == "production" else None

    output = tmp_path / "out"
    summary = probe["run_batch"](source, labels, output, "production")

    assert summary["correct"] == 3
    assert summary["labeled"] == 4
    assert summary["accuracy"] == 3 / 4
    assert client.flushed
    assert client.started["prompt"] is prompt
    assert client.scores == [{
        "name": "accuracy",
        "value": 3 / 4,
        "trace_id": "trace-1",
        "data_type": "NUMERIC",
        "comment": "3/4，prompt jev-ui-foreground v4",
    }]
    assert (output / "png" / "keep.png").is_file()
    assert not (output / "png" / "drop.png").exists()
    assert not (output / "png" / "miss.png").exists()
