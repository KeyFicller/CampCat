"""Freeze held-out dialogues and prepare replay plus contrast pairs for the current 1.7B model."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import random
import re

from protocol import read_rows
from train_terminal import ANCHORS, ROOT, generate, load_prompts, render


DIRECT = {
    "map-reports": (
        "翻到我自己的那栏战斗复盘。", "把我打过的仗的报告入口调出来。",
        "我想看看个人战事简报，帮我切过去。", "这次先检查我方交战的历史页面。",
        "替我打开游戏里的个人作战报告。", "刚打完一场，去我的战报总表。",
        "给我看我自己的交手记录入口。", "带我去看以往战斗结果的那个清单。",
        "我需要进入仅显示本人战事记录的页面。", "先把我的战报栏展示给我。",
        "劳驾翻出我的历史交战报告。", "暂停当前界面，转到个人战况页。",
        "切到收录我个人战斗经过的界面。", "有空先带我看看自己的战报页。",
        "我要去本人的出征和交战报告列表。", "把个人战事日志入口开一下。",
        "看看我昨晚的仗有哪些记录，先把列表打开。", "麻烦转去我自己的交战简报入口。",
        "开一下战斗结果归档那页，选个人的。", "直接调出我的历史战斗清单。",
        "能替我进入本人战报的总览么？", "先去个人战斗汇总这页。",
        "我来自己看内容，帮我进个人战报首页。", "回到我的战事报告汇总界面吧。",
        "想查上回交锋，带我到个人战报的入口。", "你帮我开本人战斗记录，停在列表。",
        "把交战回执翻到玩家自己这栏。", "我想找自己的战果清单，打开对应页面。",
    ),
    "map-mail": (
        "帮我调出游戏内的来信总览。", "我去收游戏消息，先打开那个信箱入口。",
        "把已收邮件的那一栏展示出来。", "去站内信的收信列表，留着我点。",
        "收到的新信在哪一页？带我进收件箱。", "麻烦切到游戏通知的来信箱。",
        "打开收游戏信函的界面就好。", "请转到收纳游戏信件的页面。",
        "我想浏览下收到的信，停在列表处。", "把我的来件入口切出来瞧瞧。",
        "站内来函给我打开一下，别拆信。", "翻到个人信箱收件那一页。",
        "先带我到游戏投递信函的位置。", "打开收到的游戏邮件的清单。",
        "我到信箱看一眼，你负责打开收件页面。", "转去站内收信那栏，内容先别碰。",
        "载入本人的邮件收件视图。", "点进能看到来信标题列表的页面。",
        "把信件的入口页调出来就成。", "给我进游戏邮件总表，我想自己翻。",
        "先进入收到的玩家信件所在列表。", "去收件总览看看还有多少封。",
        "麻烦把站内信的收件部分打开。", "请跳去系统来信的列表页。",
        "开一下游戏里存放收到的信件的界面。", "带我去查看收来的站内邮件标题。",
        "游戏通知我想自己读，先只打开信件页。", "打开信箱的收信页给我。",
    ),
    "map-recruit": (
        "把抽将的总入口翻出来，先留在那儿。", "先开武将征召的入口，我要挑个池子。",
        "去抽武将的起始画面，我还没决定怎么抽。", "让我先瞧见招将菜单就行。",
        "你把有几个武将池的那一屏显示出来。", "帮我切到征召入口，进去我来操作。",
        "只转到能选武将池的主菜单即可。", "把招人的那页打开，我只是去看看。",
        "调出抽卡的大入口，别替我招任何人。", "要先看武将招募主菜单有哪些卡池。",
        "带我到选择抽取档位的第一屏。", "去看看武将池排布，停在招募的总界面。",
        "我想先熟悉招将页面，替我跳过去。", "找到抽武将的菜单后就不要再碰了。",
        "帮我从现在这里进征召武将的页面。", "请打开招募大厅，下一步等我。",
        "进武将招募入口，给我留着选卡池。", "把能看到各类抽将池的界面翻出来。",
        "我要浏览招人选项，先进入招募首页。", "切到征召菜单待着，让我自己看看。",
        "请带我去抽将的页面，停在选号之前。", "我想观察普通武将池，打开招募总页面。",
        "把选招募档位的那一屏开出来。", "进到招将主界面就收手。",
    ),
    "recruit-cardbook": (
        "打开记着武将卡收藏进度的图鉴页。", "想看武将卡的收藏图录，带我去。",
        "把收藏手册里专门列武将卡的那页打开。", "武将卡册给我翻出来看看。",
        "帮我去预览还可以收藏哪些武将卡的页面。", "打开武将卡收集名册，我自己翻页。",
        "给我转到招募下的藏卡图鉴。", "请切去能看收藏情况的武将卡图册。",
        "把武将卡的收藏总表展开给我。", "我想浏览卡片名录，麻烦打开武将的那册。",
        "去看看武将卡收藏册目录。", "让我看看武将卡的收藏墙，开对应的页。",
        "切到那本专门收录武将卡的图鉴。", "请帮我去武将卡收藏的归档页面。",
        "回到将领卡片的收藏手册入口。", "只打开武将卡片一览的图录。",
        "给我打开陈列武将卡的图册页面。", "帮我把能浏览武将卡收藏的视图调出来。",
        "去看武将卡图录，先收藏这栏。", "我想去核对藏卡进度，打开手册。",
        "开一下招募里藏武将卡的那个图鉴。", "到记录将卡收藏的图册页停下。",
        "把将领卡的收集总览页显示出来吧。", "帮我直接去武将卡成套收藏的界面。",
        "进武将收藏图鉴一览给我。", "我要看的是武将卡图鉴的总目录。",
        "去招募里的武将卡收藏清单。", "请把武将卡收藏进度的界面显示给我。",
    ),
    "recruit.free": (
        "日常钱币的将领池里帮我抽一张，就一次。",
        "真招一个普通将领，资源用铜钱那档。",
        "用普通铜钱档点一次招将，我现在就要抽。",
        "铜币将池给我落实一发，允许扣币。",
        "选铜板花费的卡池，给我招一个武将回来。",
        "现在替我完成一次普通武将单招，花铜钱可以。",
        "帮我在常驻的铜币档招一位将领，别连续抽。",
        "可以直接铜钱池来一次武将单抽。",
        "我确认用铜钱那池抽一个将领，开始吧。",
        "想从金币那一档实际抽到一张将卡，替我点单次。",
        "先用免费机会，没了就按三百铜钱招一个普通将。",
        "我同意扣一次铜钱，把普通武将单抽做了。",
    ),
}

# Each pair has one shared history. Only the last user turn changes.
READ_ONLY_TEST = (
    ("我先看看普通征召。", "铜钱池就在招募主界面。",
     "先帮我切过去看看摆了哪些池，手别碰单抽。", "直接替我在那个池子里抽一张普通武将卡。"),
    ("抽将的入口在哪儿？", "招募页里能看到铜钱卡池。",
     "进去逛一眼就行，别抽将。", "进去在刚才说的那池招一位将领。"),
    ("我还没选好今天招不招将。", "可以先去选池页，也可以用铜钱池抽一回。",
     "选前面那件，下一步交还给我。", "选后面那件，确认要抽一次。"),
    ("想看看有几个武将卡池。", "这个游戏可以先到招募页看档位。",
     "上那个画面看一下，当前别消耗次数。", "上那个画面后，从铜钱池直接扣一次抽。"),
    ("普通将在哪儿招？", "招募首页可以选铜钱档。",
     "现在就到首页，你停步，我自己判断招不招。", "现在就到首页后帮我招一次，那档用铜钱就好。"),
    ("我好像想在铜钱档来一回。", "请确认去浏览选池，还是招到卡再结束。",
     "改主意了，去浏览选池那项。", "不改，按招到卡再结束那项。"),
    ("我希望先看一下征召入口的位置。", "可以从大地图进入招募页。",
     "带我到那边，别替我按一次抽取。", "带我到那边后帮我操作普通铜钱档的一抽。"),
    ("能不能顺便招个武将？", "先看招募菜单也行，铜钱池单抽也行。",
     "今天只做第一件，看看各框怎么排。", "今天只做第二件，抽好一个就行。"),
    ("这回要了解下卡池。", "铜钱池在抽将菜单里，那里可以点击单次。",
     "那到菜单就好，单次按钮我亲自点。", "那到菜单帮我点铜钱档的单次按钮。"),
    ("我想先确认铜钱池长什么样。", "可查看招募首页，也可从铜钱池实际招募。",
     "先过去让我自己看，今天不招。", "今天招一回，就用你刚说的那池。"),
    ("我看看普通武将怎么获得。", "可以进招募页，也能花铜钱单抽一次。",
     "先让我见到页就够了，后面的交回给我。", "现在花铜钱帮我把那一抽完成。"),
    ("免费会怎样？", "免费冷却时会走三百铜钱。",
     "先跑到招募首页给我看看，扣币的操作停下。", "冷却时也准花铜钱，帮我实际招一位。"),
    ("抽将这个选项我还在犹豫。", "能去招募界面看，也能在低星铜钱池单抽。",
     "先停留在界面，等待我选好。", "在低星铜钱池替我用掉一次机会。"),
    ("刚才让你看武将的是哪个界面？", "招募菜单可用来挑池，铜钱单次可用来拿卡。",
     "挑池的那个先帮我调出来，拿卡先放着。", "拿卡的那个先帮我做一次，挑池不用我再来。"),
    ("我希望去普通将领的入口。", "可以先看列表，或直接在铜钱档点一次。",
     "到能看列表那里即可，别点下一步。", "跳过挑选，直接在那个铜钱档替我点一次。"),
    ("我到底需不需要抽个将？", "现在可以先浏览招募主屏，或者招一次铜钱武将。",
     "我还没定，只去浏览主屏吧。", "我定了，替我单招一位铜钱武将。"),
)
CARDBOOK_TEST = (
    ("到抽武将入口能做什么？", "能去武将卡收藏图册，也能用铜钱抽一回。",
     "先打开讲收藏的那本，抽的留到以后。", "先做铜钱档抽将一次，收藏图录放以后。"),
    ("我不确定缺哪张卡。", "招募里有卡片收藏手册，铜钱档还可以招一位。",
     "先帮我把那册卡片收藏目录开出来。", "直接在那个普通档替我招来一位。"),
    ("那里能查将卡收藏吧？", "能看武将卡的图鉴，也能抽铜币卡池。",
     "这次只查图鉴的列表。", "这次不查了，改成实际抽一张铜币武将。"),
    ("我想看看我的武将卡。", "可以进将卡收藏图录，可以在普通币池抽一张。",
     "收集图录开到首页就好。", "不要看图录了，币池替我来一抽。"),
    ("你能做些什么招募相关的事情？", "可以打开图鉴，也可以从铜钱池招募一次。",
     "就读图鉴那个，我想查目录。", "按你说的铜钱池招募做一次。"),
    ("我从招募入口想去找卡。", "既能打开武将卡图鉴，又能帮你单招普通将。",
     "翻图鉴过去让我自己找。", "帮我单招一个吧，走铜钱那个。"),
    ("缺的武将卡有哪张？", "收藏图鉴可以看；铜币档也可以抽卡。",
     "帮我进收藏图鉴，我先核对缺卡。", "帮我点铜币档的抽卡一次，试下运气。"),
    ("你上次说招募里另有一本图册。", "武将卡册可浏览，普通铜钱档能招一次。",
     "先开那本图册看看，铜钱留着。", "我改去普通铜钱档抽，花一次也行。"),
    ("我想看看普通武将的图鉴。", "可以打开收藏页，也可以花铜钱拿一张卡。",
     "那你只帮我开能浏览收藏的页面。", "那你帮我用铜钱拿一张普通武将卡。"),
    ("要先看卡还是先抽我不确定。", "第一项是藏卡图鉴，第二项是常驻铜钱池抽一次。",
     "去第一项，给我打开就好。", "做第二项，给我实际抽一下。"),
    ("这里是武将相关的菜单吗？", "附近能到武将卡图鉴，也有普通币池。",
     "我想先进图鉴找一找有哪些卡。", "我想先单抽一张，从你说的普通币池。"),
    ("招募前有没有地方看收藏？", "可进武将卡图册；另外普通武将可以用铜钱招。",
     "带我进去看收藏，不按抽取。", "收藏先跳过，替我招一张普通武将卡。"),
)
INBOX_TEST = (
    ("战报和来信都还没看。", "你可以先开个人战报，也可以先开邮件收件箱。",
     "先把前面那个历史作战列表给我。", "先把后面那个收到的信的列表给我。"),
    ("我等会要看消息记录。", "可以打开信件，也可以打开个人战报。",
     "信件暂缓，先进个人的战斗报告。", "战报暂缓，先进收到的游戏信件。"),
    ("我刚说打开信箱。", "你也可以切换到个人战报。",
     "对，改成个人战报页，信箱先不看。", "还是看信箱页，战报之后再说。"),
    ("我要核对游戏里两份东西。", "一份是作战历史，一份是来信清单。",
     "先把我打过的仗的那份界面打开。", "先把我收到信件的那份界面打开。"),
    ("个人战报和系统来信都能查吗？", "可以打开两者各自的列表。",
     "先去写个人交战的那个列表。", "先去写站内收信的那个列表。"),
    ("之前翻到另一个页面了。", "可以进战报，也可以进信件中心。",
     "我要看交战汇总，去你说的前一页。", "我想看收信汇总，去你说的后一页。"),
    ("昨天可能有战报也可能有信。", "你可以在个人战报、信箱分别查看。",
     "带我去显示作战记录的地方。", "带我去显示收到信件的地方。"),
    ("我想看之前发生了什么。", "我能开个人战报和站内的信件列表。",
     "帮我把战斗那个翻出来。", "帮我把收件那个翻出来。"),
    ("战报已经记下了，来信也许有。", "个人战报和来信均能打开。",
     "我还是要先打开作战记录。", "我还是要先打开来信列表。"),
    ("你能帮我切两种列表？", "第一种是收件，第二种是个人交战报告。",
     "这回先帮我进入第二种。", "这回先帮我进入第一种。"),
    ("我刚看的是游戏信箱。", "当前也可以切回到个人战报列表。",
     "就直接切回个人战报那页。", "这次先留在收信相关，打开收件一览。"),
    ("我想找一个游戏日志入口。", "可以选择个人战报或收到的信件。",
     "我想找前一个，替我把页面调出来。", "我判断是后一个，帮我打开它的首页。"),
)

# Train and development phrasing is separate from the frozen evaluation above.
TRAIN_ANTECEDENTS = (
    ("之前说到{pool}。", "武将征召主菜单有这档，进去后能查看也能招募。"),
    ("哪儿能选{pool}？", "要先开武将池子总页，可以只看，亦可一键招。"),
    ("说说{pool}。", "在征召入口可以找到它，若实际抽武将可用铜钱。"),
    ("我想了解{pool}。", "你可以去看页面，也可以在这个普通币池操作一次。"),
)
TRAIN_LAST_TURNS = (
    ("麻烦入内预览，停在主页我自己研究。", "走到入口后替我点这一档单次，拿到卡为止。"),
    ("只进去查档位，按钮交回给我。", "替我做铜币单次，按钮由你操作。"),
    ("先给我展示怎样挑档位，别下手招。", "用你刚提及的档位先替我抽一张。"),
    ("我暂时只需要看菜单，转进主页就收手。", "我决定实际征到一个武将，直接替我招。"),
    ("开到可见各池名的位置，不进行抽取。", "到显示池名的地方后操作一回普通单抽。"),
    ("先调出选池首页，我还要考虑。", "不用考虑了，照铜钱的方案来一发。"),
    ("进入主页，招卡这步删除。", "进入主页并执行招卡，只抽一个。"),
    ("只展示征召入口，别做花资源的步骤。", "允许花铜币，直接执行一次卡池招募。"),
    ("我只在入口页确认一下位置，别去触发抽卡。", "从那个入口进池，确认触发一回抽卡。"),
    ("请为我调到可选池子的那张界面并停住。", "请为我在那个铜钱选项做单次招募并停住。"),
)
TRAIN_POOLS = ("新手铜板档", "低星常驻单次", "基础铜钱征召", "日常金币将领池")
DEV_PAIRS = (
    ("现在还没敲定要不要招。", "能进招人菜单，也能在常驻铜钱档单抽。",
     "让我开来扫一眼，抽将先别加进来。", "给我把常驻铜钱那档单抽做一下吧。"),
    ("普通币抽卡我想先看看。", "你可以进入挑档位的菜单。",
     "带我到挑档位那里即可，我不授权抽。", "我授权抽一次那个币档，你动手。"),
    ("我说想找武将。", "在招募主界面可以挑池，可以消费铜币抽一次。",
     "先调出来看一眼池子分布，步骤结束。", "替我消费一次铜币抽普通将，步骤结束。"),
    ("我找找能招人的地方。", "征召屏幕到了就能看到铜币档。",
     "能看到铜币档就交给我，抽将暂停。", "看到铜币档给我招一回。"),
    ("金币那档我不一定要用。", "从招募主页能看到选项。",
     "先把主页切出来，我只做浏览。", "我确认用金币那档实际抽一张。"),
    ("你能不能先介绍一下招将？", "可以停在招募界面，也可以替你单抽普通铜钱档。",
     "就启动浏览的那步，停在可选项处。", "就开始单抽的那步，用普通铜钱档。"),
    ("选池那个控件我找不到。", "可以先去招募菜单查看。",
     "只带我到菜单，我看完再决定抽不抽。", "已经决定抽了，帮我从普通铜钱池抽一次。"),
    ("今天要看一眼抽将。", "能浏览招募主页，也能用铜钱池单招。",
     "给我浏览，别把单招也做了。", "给我做普通币池的实际单招。"),
)


def key(history):
    return tuple((turn["role"], re.sub(r"[^\w]", "", turn["text"])) for turn in history)


def serialize(rows):
    return "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows)


def write_rows(path, rows):
    with path.open("x", encoding="utf-8") as output:
        output.write(serialize(rows))


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def dialogues(prefix):
    for category, source, labels in (
        ("browse-or-recruit", READ_ONLY_TEST if prefix == "test" else DEV_PAIRS, ("map-recruit", "recruit.free")),
        ("cardbook-or-recruit", CARDBOOK_TEST if prefix == "test" else (), ("recruit-cardbook", "recruit.free")),
        ("reports-or-mail", INBOX_TEST if prefix == "test" else (), ("map-reports", "map-mail")),
    ):
        for index, (earlier, reply, left, right) in enumerate(source):
            history = [{"role": "user", "text": earlier}, {"role": "assistant", "text": reply}]
            for choice, (text, label) in enumerate(zip((left, right), labels, strict=True)):
                yield make_row(f"{prefix}-{category}-{index:02d}-{choice}", ANCHORS[index % len(ANCHORS)],
                               label, text, category, history)


def make_row(name, page, label, text, category, earlier=()):
    expected = {"decision": label} if label in ("no_match", "clarify") else {
        "decision": "run", "skill": f"sanguo.{label}",
    }
    return {
        "id": name, "anchor": f"sanguo.{page}", "history": [*earlier, {"role": "user", "text": text}],
        "expected": expected, "category": category,
    }


def render_rows(rows, systems, grammar):
    return [row | {"prompt": render(systems[row["anchor"]], row["history"]), "grammar": grammar} for row in rows]


def create_cases(previous):
    rows = list(dialogues("test"))
    rows.extend(make_row(f"test-direct-{label}-{index:02d}", ANCHORS[index % len(ANCHORS)],
                         label, request, "direct")
                for label, requests in DIRECT.items() for index, request in enumerate(requests))
    counts = Counter(row["expected"]["skill"] for row in rows)
    assert len(rows) == 200 and sorted(counts.values()) == [40] * 5, counts
    old = {key(row["history"])[-1] for row in previous}
    assert old.isdisjoint(key(row["history"])[-1] for row in rows)
    assert len({key(row["history"]) for row in rows}) == len(rows)
    random.Random(9462).shuffle(rows)
    return rows


def prepare_training(previous, new_test, systems, grammar):
    old_train = generate(previous, systems, grammar, expanded=True)
    rng = random.Random(40213)
    replay = []
    for label in ("map-reports", "map-mail", "map-recruit", "recruit-cardbook", "recruit.free", "no_match"):
        options = [row for row in old_train if row["split"] != "dev"
                   and row["expected"].get("skill", row["expected"]["decision"]) in (label, f"sanguo.{label}")]
        replay_count = 72 if label in ("map-reports", "map-mail", "recruit-cardbook") else 56
        replay.extend(rng.sample(options, replay_count))
    train = []
    for index, ((earlier, answer), (left, right)) in enumerate(
        ((context, pair) for context in TRAIN_ANTECEDENTS for pair in TRAIN_LAST_TURNS)
    ):
        for pool_index, pool in enumerate(TRAIN_POOLS):
            prior = [{"role": "user", "text": earlier.format(pool=pool)},
                     {"role": "assistant", "text": answer}]
            page = ANCHORS[(index + pool_index) % len(ANCHORS)]
            train.extend((
                make_row(f"train-browse-{index:02d}-{pool_index}", page, "map-recruit", left, "browse-or-recruit", prior),
                make_row(f"train-recruit-{index:02d}-{pool_index}", page, "recruit.free", right, "browse-or-recruit", prior),
            ))
    dev = list(dialogues("dev"))
    dev.extend(row for row in old_train if row["split"] == "dev")
    frozen_keys = {key(row["history"])[-1] for row in new_test}
    for block in (train, replay, dev, previous):
        assert frozen_keys.isdisjoint(key(row["history"])[-1] for row in block)
    assert len({key(row["history"]) for row in train}) == len(train)
    assert {key(row["history"])[-1] for row in train}.isdisjoint(key(row["history"])[-1] for row in dev)
    return replay + render_rows(train, systems, grammar), render_rows(dev, systems, grammar)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompts", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    previous, systems, grammar = load_prompts(args.prompts)
    prior_rows = generate(previous, systems, grammar, expanded=True)
    new_test = create_cases(previous + prior_rows)
    heldout = render_rows(new_test, systems, grammar)
    # Generate the training inputs only after writing the immutable evaluation snapshot.
    cases = ROOT / "terminal-dialogue-cases.jsonl"
    manifest = ROOT / "terminal-dialogue-frozen.json"
    if not cases.exists():
        write_rows(cases, new_test)
    elif read_rows(cases) != new_test:
        raise ValueError("New generation would alter the frozen cases")
    snapshot = {
        "cases_file": cases.name, "cases": len(new_test),
        "files": {path.name: digest(path) for path in (cases, ROOT / "graph-sanguo.json")},
        "protocol_source_sha256": digest(args.prompts),
        "rendered_prompts_sha256": sha256(serialize(heldout).encode("utf-8")).hexdigest(),
        "task": "exact final skill ID from one installed catalog",
    }
    if not manifest.exists():
        with manifest.open("x", encoding="utf-8") as out:
            json.dump(snapshot, out, indent=2)
            out.write("\n")
    elif json.loads(manifest.read_text()) != snapshot:
        raise ValueError("New generation would alter the frozen manifest")
    train, dev = prepare_training(previous, new_test, systems, grammar)
    args.output.mkdir(parents=True, exist_ok=False)
    for name, rows in (("train", train), ("dev", dev), ("heldout", heldout)):
        write_rows(args.output / f"{name}.jsonl", rows)
        print(name, len(rows), Counter(row.get("category", "replay") for row in rows), flush=True)


if __name__ == "__main__":
    main()
