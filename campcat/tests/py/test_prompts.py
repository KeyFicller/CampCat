"""The two prompts. The operator never sees the script language; the scripter does."""

import agent.operator as operator
import agent.region_review as region_review
import agent.solo as solo
import agent.scripter as scripter
import prompts
from agent.region_rules import REGION_RULES


def test_prompts_have_no_unexpanded_placeholders_or_game_jargon():
    for rel in (
        "operator.md",
        "solo.md",
        "scripter.md",
        "shared/region.md",
        "shared/reply.md",
        "aux/region_review.md",
        "aux/template_rules.md",
        "aux/region_pick.md",
        "aux/template_pick.md",
        "aux/diagnoser.md",
        "aux/reflector.md",
        "aux/memorier_operator.md",
        "aux/memorier_scripter.md",
        "aux/consult.md",
    ):
        text = prompts.load(rel)
        assert text
        assert "{{include:" not in text
        assert "{{gold.ccat}}" not in text
        for game_word in ("stzb", "sanguo", "kucang", "收菜", "率土", "微信"):
            assert game_word not in text, f"{rel} still contains {game_word!r}"


def test_operator_prompt_drops_the_script_language():
    text = operator.operator_prompt()
    assert "author_script" in text
    assert "go_home" in text
    assert "原样" in text
    assert "goto(" in text
    assert "read_graph" in text
    assert "wait_until" not in text
    assert "read_script" not in text


def test_scripter_prompt_keeps_the_cheatsheet():
    text = scripter.scripter_prompt()
    assert "wait_until" in text
    assert "saved" in text
    assert "Handoff" in text
    assert "之前交接的记录只作参考" in text
    assert "只看最后这份 brief" in text
    # The graph half: the workflow that builds one, and the language it uses.
    assert "save_anchor" in text
    assert "golden.md" in text
    assert "不是 anchor id" in text
    assert "不要为了排除它而存别的界面的图" in text
    assert 'has("other.png")' not in text
    assert "goto(" in text
    assert "update_graph" not in text
    assert "save_golden" not in text
    assert "graph.json" not in text
    # Building the graph comes before scripting on it.
    assert text.index("## 图的流程") < text.index("## 脚本流程")


def test_scripter_prompt_crops_an_element_once():
    text = scripter.scripter_prompt()
    assert "只调一次 `view_crop`" in text
    assert "再收紧一点" in text
    assert "线以内就是 `save_template` 保存的内容" in text
    assert "16 像素" in text
    assert "形状由你根据控件外轮廓自己挑" in text
    assert "菱形（菱形" in text


def test_scripter_prompt_uses_a_frame_it_was_given():
    # The step that said "screenshot, so you can see the screen" was unconditional,
    # and the handoff already carries the frame numbers -- so a five-screen handoff
    # re-captured six screens and cropped one icon three times.
    text = scripter.scripter_prompt()
    assert "brief 给了帧号就用帧" in text
    assert "只有这块界面没有帧时才 `screenshot`" in text
    assert "设备留给验边" in text


def test_operator_hands_over_one_item_per_control():
    # The old wording said "one per line", so one line carried the screen, two
    # regions and the outcome in whatever shape came to mind.
    text = operator.operator_prompt()
    assert "一个控件一项" in text
    assert "照抄" in text and "box x,y wxh" in text


def test_bundle_names_are_named_once():
    # 10 `rename_script` calls in one run, 8 of them turning a Chinese name the
    # brief used into English: the convention was never written down, so the
    # scripter invented one, then re-invented it.
    text = scripter.scripter_prompt()
    assert "全小写英文" in text
    assert "`图.锚点-锚点`" in text
    assert "起好了就不要为了风格再改名" in text


def test_scripter_prompt_uses_an_action_for_same_screen_work():
    text = scripter.scripter_prompt()
    assert "{graph}.{anchor}.{action}" in text
    assert "[action of <graph> on <anchor>]" in text
    assert "同一个界面" in text
    assert "另一种模式" in text
    assert "不切分 anchor" in text
    assert text.index("{graph}.{anchor}.{action}") < text.index("## 脚本流程")


def test_operator_hands_off_at_a_new_screen_and_at_a_finished_task():
    text = operator.operator_prompt()
    # Hand off when the thing just succeeded, not after the whole tour.
    assert "在确认成功后立即调用 `author_script`" in text
    assert "一步一交" in text
    assert "返回 `unknown`" in text
    # A handoff that adds two anchors leaves the edge with no start.
    assert "连续跨过两个未知界面才交接，中间那条边就会失去已注册的起点" in text
    assert "不要攒着一起交新屏或动作" in text
    assert "每批交 2–3 条" in text
    # The goal has two halves.
    assert "上下文（不是这次要做的）" in text
    assert "在一次交接里把整张图全部做完" in text
    assert "2–3 条简单新边" in operator.author_script.args["goal"]["description"]
    # A repeatable action that wandered still belongs to the screen it started on.
    assert "暂不交跨屏的任务" in text
    assert "必须在起始界面运行产物以完成验证" in text
    # A frame whose picture was dropped is one it already saw.
    assert "不要 `go_home` 把流程重走一遍" in text
    # An action is the graph's third part, named as the scanner names it.
    assert "<graph>.<anchor>.<action>" in text
    assert "闭环操作" in text
    assert "`actions: 0`" in text


def test_prompts_freeze_existing_bundles():
    assert "包括你自己这一轮" in operator.operator_prompt()
    assert "不传就会被拒" in operator.operator_prompt()
    text = scripter.scripter_prompt()
    assert "fix: true" in text
    assert "last_error" in text
    assert "update_script` before you duplicate" not in text


def test_prompt_override_covers_only_the_operator(monkeypatch):
    untouched = scripter.scripter_prompt()
    monkeypatch.setenv("CAMPCAT_LLM_SYSTEM_PROMPT", "OVERRIDE")
    assert operator.operator_prompt() == "OVERRIDE"
    assert scripter.scripter_prompt() == untouched
    assert "OVERRIDE" not in scripter.scripter_prompt()


def test_solo_prompt_is_its_own_persona():
    # Appending a note to a persona that names eight tools leaves the model
    # reading about tools it does not have; solo gets its own text instead.
    text = solo.prompt()
    assert text.startswith(solo.SOLO_PERSONA)
    assert operator.OPERATOR_PERSONA not in text
    for gone in ("author_script", "run_script", "list_scripts", "read_graph",
                 "locate"):
        assert gone not in text
    assert "`screenshot`、`tap`、`go_home` 和 `start_emulator`" in text
    assert "单独调用" in text  # the boot blocks, so it is asked for solo
    assert "## 格式" in text  # the shared rules still ride along


def test_ordinary_prompt_still_offers_the_whole_device():
    text = operator.operator_prompt()
    assert text.startswith(operator.OPERATOR_PERSONA)
    assert solo.SOLO_PERSONA not in text
    assert "历史里还没有脚本列表时，先调 `list_scripts`" in text
    assert "不要为了这件事再截一张图" in text


def test_every_prompt_that_proposes_a_region_shares_the_rules():
    # The rules come from the redrawn samples. A copy left behind in one
    # prompt is how the proposer and the check start disagreeing about what a
    # good region is.
    assert REGION_RULES in operator.operator_prompt()
    assert REGION_RULES in solo.prompt()
    assert REGION_RULES in scripter.scripter_prompt()
    assert "宽得远超高的菱形" in region_review.REVIEW_CRITERIA["template"]


def test_the_check_is_told_not_to_measure_twice():
    # A rubber stamp is the failure worth tuning against, and so is a second
    # opinion on numbers it already has: the same crop measured twice comes out
    # two different ways, which is where a correct box got corrected anyway.
    system = region_review._review_system("template")
    assert "不要重新测量" in system
    assert "边距交给几何修正" in system
    assert "这次检查消失很久之后" in system
    # It also reviews taps, where the same advice applies.
    assert "不要重新测量" in region_review._review_system("tap")


def test_a_text_control_is_cropped_to_its_glyphs():
    # The button behind a caption changes with state; the glyphs do not. Both
    # the proposer and the check have to say so, or one pads and one trims.
    assert "先看文字边界" in REGION_RULES
    assert "文字边界。" in region_review.REVIEW_CRITERIA["template"]
    assert "文字边界。" in region_review.TEMPLATE_PICK_PROMPT


def test_scheme_1_prompt_fingerprint_and_smoke_report(monkeypatch):
    import main
    import observability

    fp = prompts.fingerprint()
    assert fp.startswith("v2-tech-spec-")
    assert len(fp.split("-")[-1]) == 7

    monkeypatch.setenv("CAMPCAT_PROMPT_LABEL", "exp-concise")
    assert prompts.fingerprint().startswith("exp-concise-")
    assert f"prompt:{prompts.fingerprint()}" in observability.prompt_tags(["mode:smoke"])
    meta = observability.prompt_metadata()
    assert meta["prompt_label"] == "exp-concise"
    assert len(meta["operator_hash"]) == 7
    assert len(meta["scripter_hash"]) == 7

    replies = list(main.handle_request({
        "type": "smoke_report",
        "id": 99,
        "passed": True,
        "turns": 1,
        "wall_seconds": 123.4,
        "anchors": 5,
        "edges": 12,
        "actions": 5,
        "verified": 17,
        "required": 17,
        "problems": [],
    }))
    assert len(replies) == 1
    assert replies[0]["ok"] is True
    assert replies[0]["text"] == prompts.fingerprint()
