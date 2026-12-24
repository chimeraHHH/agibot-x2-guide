"""生成 docs/机器人/店方资料模板.xlsx。只在开发电脑上用，需要 openpyxl。

python3 tools/make_template.py
下拉选项取自程序自己的词表和点位模板，改了词表后重新生成一次。
"""

import json
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter as col
from openpyxl.worksheet.datavalidation import DataValidation

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pc2.brain import lexicon as L  # noqa: E402

OUT = ROOT / "docs/机器人/店方资料模板.xlsx"
FONT = "微软雅黑"
INK, SOFT, LINE = "1F1F1F", "6B6B6B", "D9D9D9"
NEED, MAYBE, NOTE, SAMPLE, MISS, TWICE = "1F3A5F", "E8ECF1", "F7F7F7", "F3F7FC", "F8D7DA", "FFE8C2"
TEXT = {"款号", "尺码库存", "尺码", "编号", "开始", "结束", "有效期至", "营业时间", "开放时间", "搭配款号"}
LAST = 1500  # 校验和统计覆盖到这一行

points = json.loads((ROOT / "pc2/site_template.json").read_text(encoding="utf8"))["points"]
AREAS = [p["name"] for p in points.values() if p.get("kind") not in ("way", "home")]
KINDS = [k for g in L.CATEGORY.values() for k in g]
LISTS = {
    "品类": list(dict.fromkeys(KINDS)), "货位和点位": AREAS, "是否": ["是", "否"], "优惠方式": ["减", "折"],
    "业态": ["饮品", "餐饮", "咖啡", "甜品", "服装", "鞋包", "美妆", "饰品", "超市", "影院", "儿童", "其他"],
}
# 表：[(列名, 必填, 宽度, 填写说明, 示例, 下拉)]
TABLES = {
    "商品": [
        ("款号", 1, 15, "必填。和吊牌一致，不能重复。同款不同颜色分两行，款号后面加颜色", "A1023-驼色", ""),
        ("名称", 1, 24, "必填。带上颜色，机器人就这么念", "驼色双面呢大衣", ""),
        ("品类", 1, 11, "必填。从下拉里选最接近的", "大衣", "品类"),
        ("价格", 1, 9, "必填。吊牌价，整数元", 1899, ""),
        ("活动价", 0, 9, "现在卖多少。没有活动就空着", 1599, ""),
        ("颜色", 0, 12, "一个或几个，空格隔开", "驼色", ""),
        ("尺码库存", 0, 22, "强烈建议填。尺码:件数，空格隔开；没货填 0。包和配饰写 均码:3", "S:2 M:3 L:1 XL:0", ""),
        ("材质", 0, 20, "照水洗标写", "羊毛80% 羊绒10%", ""),
        ("版型", 0, 14, f"例如 {' '.join(list(L.FIT)[:6])}", "直筒 中长款", ""),
        ("季节", 0, 10, "春 夏 秋 冬", "秋冬", ""),
        ("场合", 0, 18, f"例如 {' '.join(list(L.OCCASION)[:8])}", "通勤 见长辈", ""),
        ("风格", 0, 14, f"例如 {' '.join(list(L.STYLE)[:6])}", "简约 高级", ""),
        ("特点", 0, 18, "例如 显瘦 显高 显白 保暖 轻便 好打理", "保暖 显高", ""),
        ("卖点", 0, 42, "一两句话，像店员介绍那样写。机器人会原样念", "双面呢手工缝制，轻又暖，翻领加腰带，系上有腰身", ""),
        ("洗护", 0, 18, "照水洗标写", "建议干洗，挂放", ""),
        ("货位", 0, 13, "摆在哪个区。空着就按品类推断", "外套区", "货位和点位"),
        ("别名", 0, 20, "顾客可能怎么叫它，空格隔开。不要写“大衣”这种统称", "双面呢 翻领大衣", ""),
        ("主推", 0, 8, "0 到 5，越大越先推荐", 5, ""),
        ("上架", 0, 8, "不卖了填 否", "是", "是否"),
        ("搭配款号", 0, 26, "店员平时怎么配，填款号，空格隔开", "A2031 C1102", ""),
    ],
    "问答": [
        ("主题", 1, 14, "必填。不能重复", "营业时间", ""),
        ("问法", 1, 42, "必填。顾客会怎么问，用 | 隔开", "几点开门|几点关门|营业到几点", ""),
        ("回答", 1, 60, "必填。写成机器人要说的话，一两句", "本店营业时间是早上十点到晚上十点。", ""),
        ("带到点位", 0, 13, "需要带过去的话，选一个区", "", "货位和点位"),
        ("后续", 0, 20, "要转店员的写 转人工:原因", "转人工:退换货咨询", ""),
        ("已核实", 0, 9, "店长确认过填 是。填否会加一句“以店员答复为准”", "是", "是否"),
        ("有效期至", 0, 13, "例如 2027-02-28，长期有效就空着", "", ""),
        ("备注", 0, 40, "给自己看的，机器人不会说", "", ""),
    ],
    "设施": [
        ("名称", 1, 14, "必填", "卫生间", ""),
        ("别名", 0, 24, "顾客可能怎么叫，空格隔开", "洗手间 厕所", ""),
        ("位置说明", 1, 56, "必填。从本店门口开始说怎么走，请实地走一遍再写", "出店门右转，沿走廊走到尽头", ""),
        ("带到点位", 0, 13, "机器人不出店，一般选“店门口”", "店门口", "货位和点位"),
        ("开放时间", 0, 18, "", "同商场营业时间", ""),
        ("已核实", 0, 9, "实地确认过填 是", "是", "是否"),
        ("备注", 0, 34, "给自己看的", "", ""),
    ],
    "商户": [
        ("名称", 1, 20, "必填", "某某奶茶", ""),
        ("别名", 0, 24, "空格隔开", "奶茶店", ""),
        ("业态", 0, 10, "从下拉里选", "饮品", "业态"),
        ("楼层", 0, 9, "", "一楼", ""),
        ("位置说明", 1, 46, "必填。从本店门口开始说", "出店门正对面", ""),
        ("营业时间", 0, 16, "", "10点到22点", ""),
        ("招牌", 0, 22, "一两样", "果茶", ""),
        ("优惠", 0, 26, "和本店有联动优惠才填", "", ""),
        ("带到点位", 0, 13, "一般选“店门口”", "店门口", "货位和点位"),
        ("已核实", 0, 9, "", "是", "是否"),
        ("备注", 0, 34, "给自己看的", "", ""),
    ],
    "活动": [
        ("编号", 1, 12, "必填。字母加数字，不能重复", "NEW50", ""),
        ("名称", 1, 20, "必填", "机器人见面礼", ""),
        ("说明", 1, 42, "必填。写清条件，机器人会原样念", "满500元减50元，当天有效", ""),
        ("适用", 0, 22, "品类、大类或款号，空格隔开；全场就写 全场", "全场", ""),
        ("门槛", 0, 9, "满多少元，没有填 0", 500, ""),
        ("优惠方式", 0, 10, "减 或 折", "减", "优惠方式"),
        ("优惠值", 0, 9, "减多少元；九折填 9", 50, ""),
        ("开始", 0, 13, "例如 2027-01-11", "2027-01-11", ""),
        ("结束", 0, 13, "", "2027-02-28", ""),
        ("每日张数", 0, 10, "每天最多发几张，不限填 0", 100, ""),
        ("已核实", 0, 9, "店长确认过填 是，否则机器人不主动发", "是", "是否"),
        ("备注", 0, 30, "", "", ""),
    ],
    "读法": [
        ("词", 1, 26, "必填。英文或容易念错的词", "ANNA ABIGAL", ""),
        ("读法", 1, 26, "必填。用同音的中文写", "安娜艾比盖尔", ""),
        ("备注", 0, 46, "", "", ""),
    ],
    "库存": [
        ("款号", 1, 18, "和商品表一致。商品表里填过尺码库存的，可以不用这张", "A1023-驼色", ""),
        ("尺码", 1, 10, "S M L 36 37 均码", "M", ""),
        ("件数", 1, 10, "没货填 0", 3, ""),
        ("备注", 0, 40, "", "", ""),
    ],
}
ASK = "店长确认后改成“是”"
WEB = "公开网页查到，请核实。"
PRESET = {
    "问答": [
        ("营业时间", "几点开门|几点关门|营业时间|营业到几点|开到几点", "", "", "", "否", "", f"{WEB}网上写的是商场 10:00 到 22:00"),
        ("品牌介绍", "你们是什么牌子|什么品牌|品牌介绍|这是什么店|你们店卖什么", "", "", "", "否", "", "两三句话：什么风格、适合谁、有什么特别"),
        ("新品", "有什么新款|新品|最近上了什么", "", "", "", "否", "", ""),
        ("退换货", "退换货|能退吗|可以退货吗|七天无理由|退换政策", "", "收银台", "转人工:退换货咨询", "否", "", "写清几天内、什么条件、特价款能不能退"),
        ("会员", "会员|办会员|积分|会员卡", "", "收银台", "转人工:会员办理", "否", "", ""),
        ("付款方式", "怎么付款|支付方式|能刷卡吗|可以用微信吗|支付宝|怎么支付", "", "收银台", "", "否", "", "机器人只会请顾客到收银台付，不经手钱款"),
        ("发票", "开发票|发票", "", "收银台", "", "否", "", ""),
        ("试穿", "可以试穿吗|能试几件|试衣间要排队吗", "", "试衣间", "", "否", "", "有没有件数限制、贴身衣物能不能试"),
        ("修改裤脚", "改裤脚|裤子太长|能改吗|改衣服|改尺寸", "", "", "转人工:改衣", "否", "", ""),
        ("预留调货", "预留|留一件|调货|别的店有吗|缺货登记", "", "", "转人工:调货登记", "否", "", ""),
        ("包装", "礼盒|礼品包装|包装", "", "收银台", "", "否", "", ""),
        ("网购", "网上能买吗|有没有网店|淘宝有吗|线上同价吗", "", "", "", "否", "", "没有线上店也请写明"),
        ("拍照", "可以拍照吗|能拍照吗", "", "", "", "否", "", "试衣间附近不能拍，建议写上"),
        ("宠物", "带狗|宠物|带猫", "", "", "", "否", "", ""),
        ("隐私", "你在录音吗|会录像吗|隐私|摄像头", "我只在本机处理您说的话来回答问题，不做人脸识别，也不保存照片。", "", "", "是", "", "程序就是这样做的，一般不用改"),
    ],
    "设施": [
        ("卫生间", "洗手间 厕所", "", "店门口", "", "否", "实地走一遍再写"), ("母婴室", "", "", "店门口", "", "否", ""), ("电梯", "直梯", "", "店门口", "", "否", ""),
        ("扶梯", "", "", "店门口", "", "否", ""), ("服务台", "客服台", "", "店门口", "", "否", ""),
        ("停车场", "地库 车库", "", "店门口", "", "否", "怎么收费、买东西能不能减免，请一并写进位置说明"),
        ("地铁", "", "", "店门口", "", "否", f"{WEB}网上写的是地铁 5 号线三角路站 C 口"), ("餐饮", "", "", "店门口", "", "否", "在几楼，怎么上去"),
        ("充电宝", "", "", "店门口", "", "否", ""), ("出口", "", "", "店门口", "", "否", "最近的出入口"),
    ],
    "商户": [
        ("喜茶", "HEYTEA 喜茶店", "饮品", "一楼", "", "", "", "", "店门口", "否", "照片里在本店对面，请写清怎么走"),
        ("URBAN REVIVO", "UR 优二", "服装", "一楼", "", "", "", "", "店门口", "否", "照片里在本店对面，请写清怎么走"),
    ],
    "读法": [
        ("ANNA ABIGAL", "安娜艾比盖尔", "暂用的读法，请店方确认品牌平时怎么念"),
        ("HEYTEA", "喜茶", ""), ("URBAN REVIVO", "优二", ""), ("UR", "优二", ""),
    ],
}

thin = Border(*[Side(style="thin", color=LINE)] * 4)
wrap = Alignment(wrap_text=True, vertical="center")


def font(**kw):
    return Font(name=FONT, **{"size": 10, "color": INK, **kw})


def fill(c):
    return PatternFill("solid", start_color=c, end_color=c)


def table(ws, name, cols):
    for i, (title, need, width, note, sample, pick) in enumerate(cols, 1):
        ws.column_dimensions[col(i)].width = width
        if title in TEXT:  # “38:1”不设成文本会被表格软件当成时间，日期会变成一串数字
            ws.column_dimensions[col(i)].number_format = "@"
        a, b, c = ws.cell(1, i, title), ws.cell(2, i, note), ws.cell(3, i, sample)
        a.font, a.fill = font(bold=True, color="FFFFFF" if need else INK), fill(NEED if need else MAYBE)
        b.font, b.fill = font(size=9, color=SOFT), fill(NOTE)
        c.font, c.fill = font(color="3D6A9E", italic=True), fill(SAMPLE)
        for x in (a, b, c):
            x.alignment, x.border = wrap, thin
        if pick:
            at = list(LISTS).index(pick) + 1
            dv = DataValidation(type="list", formula1=f"选项!${col(at)}$2:${col(at)}${len(LISTS[pick]) + 1}", allow_blank=True, showErrorMessage=False)
            ws.add_data_validation(dv)
            dv.add(f"{col(i)}4:{col(i)}{LAST}")
        if need:
            ws.conditional_formatting.add(f"{col(i)}4:{col(i)}{LAST}", FormulaRule(formula=[f'AND(COUNTA($A4:${col(len(cols))}4)>0,LEN({col(i)}4)=0)'], fill=fill(MISS)))
    # 第一格以 # 开头的行，程序不会读
    ws["A2"], ws["A3"] = "# " + str(ws["A2"].value), "# 示例 " + str(ws["A3"].value)
    ws.row_dimensions[1].height, ws.row_dimensions[2].height, ws.row_dimensions[3].height = 24, 68, 32
    for r, row in enumerate(PRESET.get(name, []), 4):
        for i, v in enumerate(row, 1):
            ws.cell(r, i, v or None)
    for r in range(4, 60):
        for i in range(1, len(cols) + 1):
            x = ws.cell(r, i)
            x.font, x.alignment, x.border = font(), wrap, thin
            if cols[i - 1][0] in TEXT:
                x.number_format = "@"
    if name in ("商品", "活动", "问答"):
        ws.conditional_formatting.add(f"A4:A{LAST}", FormulaRule(formula=[f"AND(LEN($A4)>0,COUNTIF($A$4:$A${LAST},$A4)>1)"], fill=fill(TWICE)))
    ws.freeze_panes = "C4" if name in ("商品",) else "B4"
    ws.sheet_view.zoomScale = 100
    ws.print_title_rows, ws.page_setup.orientation, ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = "1:1", "landscape", 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True


def cover(ws):
    ws.sheet_view.showGridLines = False
    for c, w in zip("ABCDEF", (3, 16, 13, 13, 13, 62)):
        ws.column_dimensions[c].width = w
    ws["B2"], ws["B2"].font = "店方资料表", font(size=18, bold=True)
    ws["B3"], ws["B3"].font = "机器人说出口的每个价格、尺码、库存、时间和位置都只从这里取。没填的它会说不清楚，并请店员来。", font(color=SOFT)
    ws["B5"], ws["B5"].font = "怎么填", font(size=12, bold=True)
    steps = (
        "从“商品”表开始。每张表前三行是表头、说明和示例，请从第 4 行往下填，不要改表头。",
        "深蓝表头是必填，浅灰是选填。漏填的格子变红，重复的编号变橙。",
        "收银系统能导出商品表的话，不用重新录：把导出的表另存为“商品.csv”，货号、品名、吊牌价、售价、尺码、数量这些表头程序都认得。",
        "“已核实”只有店长确认过才填“是”。没核实的，机器人会补一句“以店员答复为准”。",
        "填好另存为“店方资料.xlsx”，在店员台“更多 → 店方资料”上传。程序会先检查、列出问题，点“启用”后才生效，旧的可以随时换回来。",
        "营业期间每天只改库存：导出款号、尺码、数量三列，存成“库存.csv”上传就行，其他内容不变。",
    )
    for n, t in enumerate(steps, 6):
        ws.merge_cells(start_row=n, start_column=2, end_row=n, end_column=6)
        ws.cell(n, 2, f"{n - 5}. {t}").font, ws.cell(n, 2).alignment = font(), wrap
        ws.row_dimensions[n].height = 32
    ws["B13"], ws["B13"].font = "填写进度", font(size=12, bold=True)
    for i, t in enumerate(("表", "已填", "还缺必填", "待核实", "营业前至少要有"), 2):
        x = ws.cell(14, i, t)
        x.font, x.fill, x.alignment, x.border = font(bold=True, color="FFFFFF"), fill(NEED), wrap, thin
    least = {
        "商品": "主推的 30 到 50 款，价格和尺码库存齐全", "问答": "营业时间、退换货、付款方式、会员", "设施": "卫生间、电梯、停车场、地铁",
        "商户": "对面和隔壁的两三家，喝东西吃东西的优先", "活动": "至少一个能在机器人这里领的活动，用来统计带来的成交", "读法": "品牌名必须确认", "库存": "用收银系统导出时才需要",
    }
    for r, (name, cols) in enumerate(TABLES.items(), 15):
        rng = lambda i: f"{name}!${col(i)}$4:${col(i)}${LAST}"  # noqa: E731
        must = [i for i, c in enumerate(cols, 1) if c[1]]
        ok = next((i for i, c in enumerate(cols, 1) if c[0] == "已核实"), 0)
        lack = "+".join(f'COUNTIFS({rng(1)},"<>",{rng(i)},"")' for i in must[1:])
        row = (name, f"=COUNTA({rng(1)})", f"={lack}", f'=COUNTA({rng(1)})-COUNTIFS({rng(1)},"<>",{rng(ok)},"是")' if ok else "—", least[name])
        for i, v in enumerate(row, 2):
            x = ws.cell(r, i, v)
            x.font, x.border, x.alignment = font(bold=i == 2), thin, Alignment(horizontal="left" if i in (2, 6) else "center", vertical="center", wrap_text=True)
        ws.row_dimensions[r].height = 22
    ws.conditional_formatting.add("D15:D21", FormulaRule(formula=["D15>0"], fill=fill(MISS)))
    ws.page_setup.orientation, ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = "landscape", 1, 1
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws["B23"], ws["B23"].font = "这份表含价格和库存，只在店方和参赛队之间传，不要上传到公开的地方。", font(color=SOFT)


def main():
    wb = Workbook()
    cover(wb.active)
    wb.active.title = "填写说明"
    for name, cols in TABLES.items():
        table(wb.create_sheet(name), name, cols)
    ws = wb.create_sheet("选项")
    for i, (title, items) in enumerate(LISTS.items(), 1):
        ws.column_dimensions[col(i)].width = 16
        ws.cell(1, i, title).font = font(bold=True)
        for r, v in enumerate(items, 2):
            ws.cell(r, i, v).font = font()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    wb.save(OUT)
    print(OUT)


if __name__ == "__main__":
    main()
