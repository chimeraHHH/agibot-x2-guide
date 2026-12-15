"""Pure catalog checks shared by the desk simulator and the robot process."""

from datetime import date, datetime, timedelta, timezone


def current(item, today=None):
    local_day = today or datetime.now(timezone(timedelta(hours=8))).date()
    return date.fromisoformat(item["valid_until"]) >= local_day


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def strings(values):
    return isinstance(values, list) and all(isinstance(i, str) and i.strip() for i in values)


def text_fields(obj, names):
    for name in names.split():
        require(isinstance(obj[name], str) and obj[name].strip(), f"{name} 必须为非空文本")


def check_goods(cat, faq, pts, *, stock_flag):
    text_fields(cat, "version stock_source stock_as_of")
    datetime.fromisoformat(cat["stock_as_of"])
    text_fields(faq, "version")
    for part, field in [(cat, "sku"), (faq, "id")]:
        require(isinstance(part["items"], list) and part["items"], "空数据表")
        ids = {i[field].casefold() for i in part["items"]}
        require(len(ids) == len(part["items"]), f"{field} 重复")
    for g in cat["items"]:
        text_fields(g, "sku name color category fit feature valid_until")
        require(type(g["price"]) is int and 0 < g["price"] <= 100000, "价格应为正整数元")
        require(
            g["point"] in pts and g["stock"] in (stock_flag, "unknown", "sold_out"),
            "货位或库存无效",
        )
        require(strings(g["tags"]) and strings(g["sizes"]), "标签或尺码须为文本列表")
        date.fromisoformat(g["valid_until"])
    keys = set()
    for item in faq["items"]:
        text_fields(item, "id answer")
        require(strings(item["keys"]) and item["keys"], "问法缺失")
        if "route" in item:
            text_fields(item, "route")
        if "options" in item:
            require(
                isinstance(item["options"], list) and len(item["options"]) >= 2,
                "请提供多个同名目的地",
            )
            for choice in item["options"]:
                text_fields(choice, "name route")
                require(strings(choice["keys"]) and choice["keys"], "方向词缺失")
        for word in item["keys"]:
            require(word.casefold() not in keys, "问法冲突")
            keys.add(word.casefold())
