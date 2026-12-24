"""意思匹配：规则没听懂，或者只凭一个词猜的时候，把顾客的话和例句比意思。

用的是 24 MB 的中文句向量模型（BAAI/bge-small-zh-v1.5），全在机器人上跑，一句几毫秒。
它只回答“顾客想办什么事”，不产生任何回答内容；价格、库存、位置照样只查店方资料。
模型没装好时这一层自动停用，其余照常。
"""

from __future__ import annotations

import re
from collections import namedtuple
from pathlib import Path

from . import lexicon as L
from .text import clean

HERE = Path(__file__).parent
Hit = namedtuple("Hit", "label score margin near")  # 意思、像的程度、比第二名多多少、最像的例句
_WORD = re.compile(r"[a-z]+|\d+|[^\sa-z\d]")


def rows(name) -> list[tuple[str, str]]:
    """表格每行两列，用制表符隔开。"""
    lines = (HERE / name).read_text(encoding="utf8").splitlines()
    return [tuple(x.split("\t", 1)) for x in lines if x.strip() and not x.startswith("#")]


CHAT = [(q.split("|"), a) for q, a in rows("chat.tsv")]


class Model:
    """句子 → 单位向量。分词按中文 BERT 的规则：汉字逐字，英文和数字取最长词片。"""

    def __init__(self, folder):
        import numpy as np
        import onnxruntime as ort

        self.np = np
        words = (Path(folder) / "vocab.txt").read_text(encoding="utf8").split("\n")
        self.vocab = {w: i for i, w in enumerate(words) if w}
        o = ort.SessionOptions()
        o.intra_op_num_threads, o.inter_op_num_threads, o.log_severity_level = 2, 1, 3
        self.net = ort.InferenceSession(str(Path(folder) / "model.onnx"), o, providers=["CPUExecutionProvider"])
        self.cache: dict[str, object] = {}

    def ids(self, text):
        out = [self.vocab["[CLS]"]]
        for w in _WORD.findall(text.casefold()):
            i = 0
            while i < len(w):
                piece = next((p for j in range(len(w), i, -1) if (p := ("##" if i else "") + w[i:j]) in self.vocab), None)
                if piece is None:
                    out.append(self.vocab["[UNK]"])
                    break
                out.append(self.vocab[piece])
                i += len(piece) - (2 if i else 0)
        return out[:63] + [self.vocab["[SEP]"]]

    def encode(self, texts):
        np, out = self.np, []
        for k in range(0, len(texts), 32):
            ids = [self.ids(t) for t in texts[k : k + 32]]
            a = np.zeros((len(ids), max(map(len, ids))), np.int64)
            mask = np.zeros_like(a)
            for r, x in enumerate(ids):
                a[r, : len(x)], mask[r, : len(x)] = x, 1
            y = self.net.run(None, {"input_ids": a, "attention_mask": mask, "token_type_ids": np.zeros_like(a)})[0][:, 0]
            out.append(y / np.linalg.norm(y, axis=1, keepdims=True))
        return np.concatenate(out)

    def remember(self, texts):
        """例句只算一次，店方改资料后只算新增的几句。"""
        new = [t for t in dict.fromkeys(texts) if t not in self.cache]
        if new:
            self.cache.update(zip(new, self.encode(new)))
        return self.np.stack([self.cache[t] for t in texts])


# 规则只凭一个词猜出来的意图，以及只算“偏好”的条件；语义说得更明白时让位
_LOOSE = {"recommend", "intro", "more", "where", "cheaper", "praise", "ack", "sing", "dance"}
_SOFT = {"said", "sizes", "occasion", "style", "effect", "warm", "season", "fit", "feature", "material", "whom", "color", "narrow", "no_color", "no_style", "no_material", "no_fit"}
_SHOP = {"recommend", "match", "size", "material", "fitting", "tour", "coupon", "price", "compare", "care"}
_TASTE = {"material", "color", "occasion", "style", "effect", "warm", "whom"}
_ALOUD = {"旁人", "闲聊", "outside"}
_TALK = _ALOUD | {"repeat", "thanks", "bye", "who", "help", "weather", "time", "joke", "photo", "wait"}
_COSTLY = {"staff", "issue", "lost", "bye"}  # 会惊动店员或结束接待，要更有把握
_WEAR = re.compile(r"买|衣|穿|款|码|颜色|色|搭|试|鞋|包|裙|裤|送|礼|推荐")
_WANT = re.compile(r"卖得|最火|值得|[搞整弄来找]一?[件条双个套]|推荐|(?:想|要|打算|准备|考虑)(?:要|买|看|找|挑|选|入|换|备|添)|帮我(?:挑|选|找|拿)|给我(?:挑|选|找|拿)|^(?:来|找|挑|选|看)|拿个?主意")
_SEEK = re.compile(r"需要|看看|看一下|有没有|有什么|有哪些|有冇得")
_ANY = re.compile(r"的(?:都|还)?有(?:没有|吗|么|冇|几款|哪些)$")
_ASKS = re.compile(r"(?:这层|楼上|楼下|商场|附近|旁边|周围).{0,3}有|在哪|哪里有|哪有|怎么走|往哪|去哪|几楼")
# 说法接近、处理起来也一样的意思算一家，比“领先多少”时不和自家人比
_KIN = {"问答:付款": "pay", "issue:服务": "staff", "hazard": "emergency", "help": "who", "地点:设施:餐饮": "merchant", "地点:设施:饮品": "merchant", "weather": "闲聊", "joke": "闲聊", "photo": "闲聊", "who": "闲聊"}


def kin(label) -> str:
    kind = label.split(":")[0]
    return next((v for k, v in _KIN.items() if label.startswith(k)), "闲聊" if kind == "闲聊" else "merchant" if label.startswith("地点:商户") else label)


class Bank:
    """一份店方资料对应的全部例句。"""

    def __init__(self, model, kb):
        self.model, self.nlu, np = model, kb.nlu, model.np
        pairs = examples(kb)
        self.say = [t for _, t in pairs]
        self.vec = model.remember(self.say)
        self.labels = list(dict.fromkeys(k for k, _ in pairs))
        self.where = [np.array([i for i, (k, _) in enumerate(pairs) if k == name]) for name in self.labels]
        # 例句上再解一个线性打分头（岭回归闭式解，几十毫秒）：最近的例句看“像哪一句”，它看“像哪一类”
        kind = np.zeros((len(pairs), len(self.labels)))
        for j, at in enumerate(self.where):
            kind[at, j] = 1.0
        w = 1 / np.sqrt(kind.sum(0)[kind.argmax(1)] + 5)[:, None]
        a = self.vec * w
        self.head = np.linalg.solve(a.T @ a + 0.01 * np.eye(a.shape[1]), a.T @ (kind * w))

    def match(self, text) -> Hit | None:
        text = clean(text)
        if len(text) < 2:
            return None
        v = self.model.encode([text])[0]
        sim, whole, scored = self.vec @ v, v @ self.head, []
        for name, at, g in zip(self.labels, self.where, whole.tolist()):
            top = sorted(sim[at].tolist(), reverse=True)[:3]
            rest = top[1:] or [top[0] - 0.06]
            scored.append((0.7 * (0.7 * top[0] + 0.3 * sum(rest) / len(rest)) + 0.3 * g, name))
        scored.sort(reverse=True)
        best, label = scored[0]
        second = next((v for v, name in scored if kin(name) != kin(label)), 0.0)
        at = self.where[self.labels.index(label)]
        return Hit(label, round(best, 3), round(best - second, 3), self.say[int(at[sim[at].argmax()])])

    def settle(self, m, asked=False, busy=False, fresh=False):
        """规则和语义一起定夺，直接改 m。

        asked：机器人刚问了问题；busy：已经在聊具体的款；fresh：还没开始接待，听到的可能是路人在说话，从严。
        规则没听懂：语义够像就采用。规则只凭一两个词猜，或者整句话只解释了一小半：语义说的是另一回事、
        把握又够，就听语义的；整句话和买东西无关就不当真。规则手里有硬证据时不动，见 _outranked。
        """
        text = m.text
        if len(text) < 3 or m.english or m.yes or m.no or m.dontcare or m.soft or m.ordinal or m.has("praise") and text.startswith("你"):
            return
        goods = "category" in m.slots
        loose = _LOOSE | (set() if goods or m.skus or m.ref or busy else {"price", "stock"})  # 没说是什么东西，光有“多少钱”不算数
        firm = m.skus or m.ref or m.places or m.topics or set(m.intents) - loose or set(m.slots) - _SOFT - {"category"}
        h = m.hit = self.match(text)
        if not h:
            return
        kind, sure = h.label.split(":")[0], h.score + h.margin
        if kind in m.intents or kind == "size" and set(m.slots) & {"waist", "foot", "body"} or _outranked(m, kind, sure):
            return  # 两边说的是一回事，或者规则的证据更硬
        weak, clear = not m.empty, goods or m.has("recommend") and set(m.slots) & _TASTE
        if firm:
            known = len(self.nlu.explained(text)) / len(text)
            need = BARS["part"] if known < 0.3 else BARS["half"] if known < 0.7 else BARS["most"]
            need += 0.06 * (asked or busy)
        elif asked and len(text) <= 6:
            need = BARS["short"]
        else:
            need = BARS["goods" if clear else "weak" if weak else "none"]
        need = max(need, BARS["alarm"] if kind in ("emergency", "hazard") else BARS["costly"] if kind in _COSTLY else 0)
        if sure >= need + 0.04 * fresh and h.score >= 0.5:
            _become(m, h.label)
            if kind in ("emergency", "hazard") and sure < 0.76:
                m.intents = ["worry"]  # 像是出事了但没把握：先请店员留意，再问一句
        elif weak and not (firm or clear or asked or m.has("praise") and len(self.nlu.explained(text)) >= 0.7 * len(text)):
            if busy or _ASKS.search(text):
                idle = kind in _ALOUD and sure >= 0.58
            else:
                idle = not _WEAR.search(text) and not (kind in _SHOP and sure >= 0.55)
            if idle:  # 只是碰巧带了一个词，整句话和买东西无关
                m.intents, m.slots = [], {}


# 把握 = 像的程度 + 比第二种意思领先多少，够线才采用；还没开始接待时再高 0.04。
# 分数线用开发语料和公开闲谈语料调的，见《自测与压测报告》
BARS = {
    "none": 0.58,  # 规则什么也没听出来
    "weak": 0.60,  # 规则凭一个词猜
    "goods": 0.62,  # 话里有品类
    "costly": 0.64,  # 会惊动店员或结束接待
    "alarm": 0.60,  # 像是出事了：低于 0.76 时只问一句、请店员留意，不直接喊人
    "short": 0.85,  # 刚问了问题，回答又很短
    "part": 0.58,  # 规则有结论，但只解释了不到三成的字
    "half": 0.62,  # 解释了三成到七成
    "most": 0.88,  # 解释了七成以上
}


def _outranked(m, kind, sure) -> bool:
    """规则手里的证据比语义硬，语义说成 kind 时不算数。都是拿语料对照出来的真实误判。"""
    goods = bool(m.slots.get("category") or m.skus)
    if m.has("emergency", "hazard", "bump", "stop", "louder", "quieter") or m.has("lost") and kind != "issue":
        return True
    if kind == "order":
        return sure < 0.85  # 下单宁可再问一句
    if kind in _SHOP and (m.topics or "issue" in m.slots):
        return sure < 0.75  # 说的是退换、投诉这类事，不是在挑衣服
    if kind in _TALK:  # 聊天的意思压不过明确的意图
        return bool(set(m.intents) - _LOOSE or m.places or m.skus or goods)
    if (goods or m.places) and kind in ("not_ours", "merchant", "other_store", "地点") or kind == "size" and "fit" in m.slots or kind == "material" and "feature" in m.slots:
        return True
    if m.has("guide", "where") and (goods or m.places):
        return kind in ("tour", "merchant", "price") or kind == "lost" and sure < 0.75
    if goods and m.has("order", "stock", "size_range", "match", "compare", "fitting") and kind in ("size", "price", "tour", "recommend", "material", "match"):
        return True
    if kind == "price" and (m.has("cheaper", "coupon", "pricier") or "budget" in m.slots or "预算" in m.text):
        return True
    if kind == "size" and m.has("match", "compare", "recommend", "fitting"):
        return True
    return (goods or m.has("recommend")) and _seeking(m)


def _seeking(m) -> bool:
    """明说了要买、要看什么样的：这是最普通的购物话，语义不许插手（实测它会把“推荐两双鞋”当成投诉）。"""
    if _WANT.search(m.text) or _ANY.search(m.text) or m.has("recommend") and re.search(r"怎么穿|穿(?:什么|哪[个种]|啥)", m.text):
        return True
    x = _SEEK.search(m.text)  # “有没有好看的包”算，“西装里面有没有内衬”不算
    return bool(x and (set(m.slots) & (_TASTE | {"budget", "size", "feature"}) or any(w in m.text[x.end() :] for w in m.slots.get("said", ()))))


def _become(m, label):
    """把语义给出的意思写回去，后面的流程不用区分是规则还是语义听懂的。"""
    kind, _, rest = label.partition(":")
    m.topics, m.places = [], []
    m.slots.pop("issue", None)
    if kind == "recommend":
        m.intents = [*m.intents, "recommend"] if "recommend" not in m.intents else m.intents
        return
    m.intents = []
    if kind not in _SHOP and kind not in ("lost", "issue", "问答", "stock", "order"):
        m.slots = {}
    if kind == "issue":
        m.slots["issue"] = (rest, "")
    elif kind == "问答":
        m.topics = [rest]
    elif kind == "没资料":
        m.intents, m.about = ["no_fact"], rest
    elif kind == "地点":
        m.intents, m.places = ["where"], [rest]
    elif kind == "闲聊":
        m.intents, m.about = ["chat"], rest
    else:
        m.intents = ["aside" if kind == "旁人" else kind]


def examples(kb) -> list[tuple[str, str]]:
    """[(意思, 例句)]。“问答:退换”这类只在店方填了对应主题时才指向那条答案。"""
    out = []
    for label, says in rows("sense.tsv"):
        kind, _, word = label.partition(":")
        if kind == "问答":
            key = next((k for k in kb.faqs if word in k), None)
            label = f"问答:{key}" if key else f"没资料:{word}"
        elif kind == "设施":
            label = "地点:" + next((pid for pid, _ in kb.places if pid.endswith(":" + word)), "未知:" + word)
        out += [(label, clean(s)) for s in says.split("|")]
    out += [(f"闲聊:{n}", clean(q)) for n, (says, _) in enumerate(CHAT) for q in says]
    out += [("hours" if "营业" in f.key else f"问答:{f.key}", clean(n)) for f in kb.faqs.values() for n in f.names if len(n) >= 3]
    out += [("地点:" + pid, clean(names[0]) + "在哪里") for pid, names in kb.places if ":" in pid and names and pid.split(":")[1] in L.FACILITY]
    return list(dict.fromkeys(out))


_model: Model | None = None


def open(folder) -> str:
    """载入模型。成功返回空字符串，否则返回原因；失败只是少了这一层，不影响别的。"""
    global _model
    try:
        _model = Model(folder)
        _model.encode(["你好"])
        return ""
    except Exception as e:  # 文件缺失、校验不对、运行库版本不合，都按没装处理
        _model = None
        return f"{type(e).__name__}：{e}"


def bank(kb) -> Bank | None:
    return Bank(_model, kb) if _model else None
