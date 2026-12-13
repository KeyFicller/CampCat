"""Point explicit ordinal references at the text of an assistant's offered option."""
import re


FIRST = re.compile(r"第[一1](?:个|项|件|类|份|处|种|栏|页|条|部分)|前(?:者|一个|一项|一件|一类|一份|一处|一种|一页|一栏|面(?:提|那)|头)|先说的|先提的|最初那")
SECOND = re.compile(r"第[二2](?:个|项|件|类|份|处|种|栏|页|条|部分)|后(?:者|一个|一项|一件|一类|一份|一处|一种|一页|一栏|面(?:提|那)|头)|后说的|后提的|最后那")
ACT = re.compile(r"打开|翻|显示|调出|选|看|带我|我要|我想|我去|执行|给我|帮我|替我|切|停在|调到|做|完成|处理|操作|确认|我同意|交给你|你来|我用|先弄")
DEFER = re.compile(
    r"(?:先)?(?:别|不用|不要|不必)(?:做|选|点|跑|去|打开|开|切|执行|进)|(?:不要|不想|拒绝)(?:帮我|替我|让你)?(?:执行|操作|选|打开|切换|点|进)"
    r"|暂(?:停|缓|时不)|(?:只是|只想|先)(?:问|听|讲|了解)|撤回|取消|等我(?:确认|授权)"
    r"|退(?:回|掉)|免费才|仅免费|只(?:要|做|能|许|允许)免费|不要扣|不(?:准|许)(?:花|扣)|别(?:花|扣)"
    r"|(?:怎么|如何|多少钱|会不会|多少资源|解释一下)|先讲|只解释|不希望你动|本人没有委托|我也不做|没答应|我只接受免费"
    r"|复述|转述|只(?:是)?引用|只(?:是)?在念"
)
LEAD = re.compile(
    r"^(?:前面提到|刚才提过|两项分别是|两个清单是|两项是|这两项是|可选的是|"
    r"这两个入口分别负责|两个可办的目标是|另一个可办项目是|一项是|另一项是|第[一二12](?:个|项|件|处|组|类)是|(?:前|后)一项|"
    r"当前想检查的是|操作可以止于|另一个选择是)\s*"
)
TRAIL = re.compile(r"[，,；;](?:都能选|都可以|都能打开|也都可以|任选其一|你希望.+|你想.+|你选.+)$")
CONNECTOR = r"(?:或者|还是|又或者|再就是|再者是|也可(?:以)?|另一个(?:是|入口|选择)|另一项(?:是)?|以及|另有|(?<!参)与|和|或是|或)"
COMMA = r"[，,]\s*"
VIEW = re.compile(
    r"只(?:需要|想|用|要)?(?:先)?(?:到|进|开|显示|浏览|看)|改成就看看|停在|就(?:不要再碰|停|好)"
    r"|(?:抽的动作|操作键|单次按钮|后续按钮).{0,6}(?:我|玩家).{0,6}(?:决定|操作|点)"
    r"|(?:到|进|开|显示|调出).{0,15}(?:就由我|由我|我自己|我亲自|我决定|可以停住)"
    r"|先做打开|止于"
)
VIEW_TARGET = re.compile(r"(?:页|屏|界面|菜单|列表|清单|目录|栏目|名册|档位|入口|大厅|主页|图鉴|图谱|报告|卡册|图册)")
WHOLE_STOP = re.compile(r"撤回|取消|原地停|暂(?:停|时不要)|先别(?:打开|开|切|进|动)|禁止操作|不(?:要|想)(?:你|帮我)?(?:打开|开|切|进)|只(?:是)?问|\?")
AUTHORIZED_ACTION = re.compile(r"(?:替我|帮我|你再|继续|再给我|确认)(?:实际|直接|现在)?(?:抽|招|单招)|(?:进去|到页).{0,10}(?:再抽|再招)")
QUOTED = re.compile(r"[「『“]([^」』”]{4,48})[」』”]")
QUOTED_TARGET = re.compile(r"(?:对应的|说的|提到的|提过的|叫作|名为).{0,20}(?:选项|那项|那一项)|(?:处理|选|打开|做).{0,12}[「『“]")
DEFERRED_OPTION = re.compile(r"(?:的事)?(?:以后|待会|晚点|稍后)(?:管|再说|再看|再做|再决定)")


def clean(span):
    text = LEAD.sub("", span.strip(" ，,。；;：:？?")).strip()
    return re.sub(r"是第[一二12](?:个|项|处|类|件)$", "", text).strip()


def two_options(text):
    text = TRAIL.sub("", text.strip(" 。？?"))
    text = re.sub(r"^(?:有两个(?:选项|入口)|你有两种选择|现在有两项|两个(?:选项|入口))\s*[：:]\s*", "", text)
    for pattern in (r"[；;]\s*", COMMA + CONNECTOR + r"\s*", COMMA, r"、", CONNECTOR):
        parts = [clean(piece) for piece in re.split(pattern, text) if clean(piece)]
        if len(parts) == 2 and all(len(part) >= 3 for part in parts):
            return parts
    return None


def resolve(history):
    """Return an explicitly chosen option as a standalone request."""
    if len(history) < 2 or history[-2]["role"] != "assistant" or history[-1]["role"] != "user":
        return None
    request = history[-1]["text"]
    if not ACT.search(request) or DEFER.search(request):
        return None
    quoted = QUOTED.findall(request)
    if len(quoted) == 1 and QUOTED_TARGET.search(request):
        return f"请帮我完成这个选项：{quoted[0]}。"
    active = "，".join(part for part in re.split(COMMA, request) if not DEFERRED_OPTION.search(part))
    first, second = bool(FIRST.search(active)), bool(SECOND.search(active))
    if first == second:
        return None
    options = two_options(history[-2]["text"][-120:])
    if options is None:
        return None
    return f"请帮我完成这个选项：{options[int(second)]}。"


def navigation_only(request, resolved=None):
    """Recognize explicit instructions to stop at a named page."""
    return bool(VIEW.search(request) and VIEW_TARGET.search(request + (resolved or ""))
                and not WHOLE_STOP.search(request) and not AUTHORIZED_ACTION.search(request))


def focus_request(request):
    """Preserve an explicitly requested operation after a rejected first option."""
    matched = re.fullmatch(r"不(?:看|开|读|查)[^，,]{2,12}[，,]\s*(.{4,35})", request)
    if matched and re.search(r"执行|做掉|实际|来一下|来一回|来一发", matched[1]) and not DEFER.search(matched[1]):
        return matched[1]
    return None
