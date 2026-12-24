"""一句话 → 意图 + 条件 + 指代。规则可读、可测，不生成任何事实。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import lexicon as L
from .dialect import to_mandarin
from .fuzzy import Corrector
from .text import CN, NUM, clean, count, money, number

# 意图规则。先后顺序只影响同类冲突的取舍，见 Understanding.has
_INTENT = {
    "emergency": r"救命|着火|起火|冒烟|有人(?:晕倒|摔倒|摔跤|滑倒|跌倒|跶倒|受伤|昏倒)|(?:孩子|小孩|老人|女儿|儿子)(?:不见|走丢|走失|找不到|丢)了?|报警|叫救护车|打120",
    "hazard": r"(?:地|地上|地面|地板|地砖|过道|门口|这里|那里|这边|那边).{0,4}(?:有水|有油|积水|湿滑|好滑|很滑|太滑|蛮滑|几滑|湿了|有(?:碎)?玻璃)|漏水|漏电|触电|电线.{0,4}(?:露|断|掉)|玻璃.{0,4}(?:碎|裂|炸)|碎玻璃|(?:架子|衣架|货架|展台|灯|天花板|牌子|招牌|模特|柜子|镜子).{0,4}(?:倒了|要倒|快倒|掉下来|要掉|快掉|塌)|水.{0,2}(?:洒|泼|漫)|(?:洒|泼).{0,4}水|(?:踩到|踩了).{0,3}水|东西(?:倒了|掉下来)|有.{0,3}(?:钉子|玻璃渣|碎片)",
    "stop": r"^(?:快)?(?:停|停下|停一下|停下来|停停|停止|别动|别走|别走了|站住|不要走|不要动|不要走了|先停|先别走|先停一下|stop)$|停一下|停下来|^等一下(?:我|停)?$|^等等(?:我|我们)?$|^(?:你)?等(?:等|一下)?(?:我|我们)(?:一下)?$|太快了|走慢点|慢一?点走|^慢点$|跟不上",
    "go_on": r"^(?:好了?|可以了?|行了?|那|那就|我们|咱们|来)*(?:继续|接着|往前)(?:往前)?(?:走|带路|带|前进|出发)?(?:吧|啊|呀|了|嘛)?$|^(?:继续|接着|继续走|接着走|好了走|可以走了|走吧|继续带路|我来了|跟上了|我跟上了|继续吧|出发|出发吧|好了继续)$|继续带路|接着带",
    "cancel_guide": r"不去了|别带了|不用带|不用你带|不用送|取消带路|不走了|换个地方|不想去",
    "repeat": r"再说一[遍次]|再讲一[遍次]|没有?听(?:清|到|见)|(?:说|讲)慢一?[点些]|慢一?[点些](?:说|讲)|重复一[遍下]|刚才说(?:的)?什么|你说什么|啥意思|刚(?:才|刚)说(?:的)?(?:什么|啥)|你说(?:的)?(?:什么|啥)|说的(?:什么|啥)|没有?听(?:懂|明白)",
    "louder": r"大声|声音大|大点声|声音太小|听不见|听不清楚",
    "quieter": r"小声|声音小|小点声|太吵|声音太大",
    "staff": r"^(?:你|那|好的?|行)*(?:就)?(?:帮我)?叫(?:一下|来|人|下)?(?:吧)?$|(?:叫|喊|找|联系|请|让|帮我叫|呼叫)(?:一?下|一?个|一?位|你们)?(?:的)?(?:店员|人工|服务员|导购员|导购|营业员|工作人员|店长|经理|真人|活人|人来|人过来|人帮)|转人工|人工服务|人工客服|(?:店员|导购|服务员)(?:在哪|呢|在不在|来一下|过来)|有没有(?:店员|人在|工作人员)|(?:叫|喊|找|派|来)(?:一?个|几个|你们)?(?:的)?(?:个)?人(?:过)?来|人来一下",
    "bump": r"(?:撞|压|踩|碰|夹|打)(?:到|了|着|上)(?:了)?(?:我|人|他|她|脚|手|孩子|小孩)",
    "merchant": r"(?:对面|隔壁|旁边|附近)(?:的|那|这)?(?:个|家|几家|些)?(?:店|商户|门店|是什么店)|有(?:哪些|什么|几家)(?:店|商户|品牌|别的店)|附近有什么(?:店|好逛|好玩)",
    "bye": r"再见|拜拜|^(?:我)?走了$|不逛了|先走了|下次再来|回头见|不打扰了",
    "thanks": r"谢谢|多谢|感谢|辛苦了|麻烦你了|谢了",
    "who": r"你是谁|你叫什么|你是(?:什么|哪个|个?机器人|真人|人)|你多大|你几岁|谁(?:做|造|生产)的你|你是男|你是女|你从哪",
    "help": r"你(?:都)?能(?:帮我|帮我们|给我)?(?:做什么|干什么|干嘛|帮什么|做些什么|做哪些)|你会(?:什么|做什么|干什么|干嘛)|有什么功能|你可以(?:做什么|干什么|帮我什么)|怎么用你|你有什么用|你(?:都)?(?:能|会|可以).{0,4}(?:做|干|帮).{0,4}(?:什么|啥|哪些|嘛)|你(?:都)?会(?:些)?(?:什么|啥)",
    "hours": r"几点(?:开门|关门|营业|下班|打烊|开始营业|结束营业|闭店|开|关)|营业时间|营业到|开到几点|什么时候(?:开门|关门|营业|下班|打烊)|还营业|开门时间|关门时间|开门了?没",
    "price": r"多少钱|什么价|价格|价钱|怎么卖|贵不贵|多少块|卖多少|标价|原价|几块|单价|多少元",
    "stock": r"有货|还有(?:没有|吗|货|多少|几)|库存|缺货|断码|现货|剩(?:多少|几)|有没有(?=[smlx\d]|大码|小码|中码|加大|别的码|其他码|别的颜色|其他颜色)|没有.{0,5}(?:码|号)|有(?=[smlx]{1,3}(?:码|号)|\d{2}码|大码|小码|中码)|有别的(?:码|颜色)|有其他(?:码|颜色)|有几件|有几双|调货",
    "size": r"穿(?:什么|多大|几|哪个)(?:码|号|尺)|多大码|什么码|哪个码|什么尺码|哪个尺码|尺码(?:怎么|准|偏|表|建议|推荐)|选(?:什么|哪个)(?:码|号)|偏大|偏小|合不合身|码数",
    "material": r"什么(?:料子|材质|面料|料|皮|做的|成分)|材质|面料|成分|料子|是不是(?:真皮|羊绒|纯棉|羊毛)|是(?:真皮|羊绒|纯棉|羊毛|牛皮|羊皮)(?:的)?吗|含绒量|里面是什么|含.{0,3}(?:羊绒|羊毛|棉|真丝|绒)|多少(?:羊绒|羊毛)|百分之(?:多少|几)",
    "care": r"怎么洗|能(?:机洗|水洗|干洗)|洗护|怎么保养|怎么打理|会不会(?:起球|掉色|掉毛|缩水|变形)|(?:起球|掉色|掉毛|缩水|变形)吗|容易(?:起球|掉色|掉毛|皱)|可以机洗吗|缩不缩水|掉不掉(?:色|毛)|起不起球|能不能(?:机洗|水洗|干洗|用洗衣机)|洗了.{0,3}(?:缩|掉|变)|好不好洗|好洗吗|要干洗吗",
    "why": r"为什么(?:推荐|选|是)|推荐理由|理由是什么|凭什么推荐|好在哪",
    "compare": r"^比较|(?:帮我|给我|想|来|做个|再)比较|比较(?=一下|下|哪|这|那|两|看)|对比|比一[比下]|哪(?:个|件|款|双|条|种)(?:更|好|比较|合适|划算|便宜|贵|值|暖|显|适合|保暖|好看|实用|耐|百搭|舒服|.{1,4}一[点些])|区别|有什么不同|有什么不一样|差别|选哪(?:个|件|款|双|条)|买哪(?:个|件|款|双|条)|哪个更|(?:这|那)两(?:件|款|个|双|条)",
    "match": r"搭配|配什么|搭什么|怎么搭|再搭|再配|搭一|配一(?!下)|一整?套|一身|配(?:个|条|双|件|只)|搭(?:个|条|双|件|只)|搭得?上|能搭|百搭吗|配起来|搭哪|配哪|(?:上面|下面|里面|外面|里头|下身|上身)(?:穿|搭|配)(?:什么|啥|哪)",
    "style_test": r"测(?:一)?测|测.{0,4}风格|风格测试|测试风格|适合什么风格|什么风格适合|我(?:适合|该穿)(?:穿)?什么|测试一下|玩(?:一?个|一下|一玩)?(?:游戏|测试)|互动|穿搭测试",
    "coupon": r"优惠|打折|折扣|几折|优惠券|领券|代金券|满减|会员|积分|搞活动|有(?:什么)?活动|促销|便宜[一]?[点些]|能不能便宜|少一?点|赠品|送什么|有(?:没有)?券|礼品|红包|领.{0,3}券|满(?:多少|几百)|减多少|什么活动|活动(?:没|吗|么)",
    "fitting": r"(?<![面测考])试(?:一?下|一试|试|穿|衣|一件|这件|那件|一双|这双)|能试吗|可以试吗|想试|能不能试|穿一下看|上身看看|更衣",
    "paid": r"(?:付|支付|扫|交|给)(?:好|完|过)(?:钱|款)?了|已经?付(?:款|钱)|钱付了|付款成功|付清了",
    "pay": r"结账|买单|付款|付钱|在哪(?:里)?付|怎么付|支付|刷卡|微信付|支付宝|扫码付|收银",
    "order": r"就(?:买|要|拿)(?:这|那)(?:些|几|两|三)|^(?:我)?(?:就|都)?(?:要|买|拿|来)(?:这|那|它|他|了|下)|就要(?:这|那|它|他|第)|就(?:这|那)(?:件|个|款|双|条|只|套)(?:了|吧|$)|(?:这|那)(?:件|个|款|双|条|只|套)(?:我)?(?:要了|买了|拿了|我要|我买)|(?:我)?都(?:要|买|拿)了?$|下单|帮我(?:拿|包|装|开)(?:起来|一|这|那|两|单|上)|给我(?:拿|包|来|开)(?:一|这|那|两|单|起来|上)|包起来|来一(?:件|双|条|个|套)|要(?:了|一件|一双|一条|一个|一套|两件|两双|两条|两个|三)|定(?:这|那|一|了)|加(?:一|两|个|件|上这|上那|购物车)|加购|再(?:要|拿|来|加)(?:一|两|个|件|双|条)",
    "remove": r"把.{1,8}(?:去掉|删掉|删了|拿掉|取消)|(?:去掉|删掉|删了|不要(?:了)?|取消|退掉|拿掉)(?:那|这|第|刚才|最后|一)|(?:那|这|第.)(?:件|个|款|双|条|只)(?:不要|去掉|取消|删)|(?:不要|去掉|取消|删掉)(?:大衣|外套|鞋|包|裙|裤|毛衣|围巾|衬衫)",
    "change": r"^(?:有没有|想要|能不能)?换(?:个|一个|种|一种|别的|其他)?(?:的)?颜色|(?:换成|改成|换个|改为|换一个|换大|换小|改一下|换到)(?:.{0,3})(?:码|号|色|颜色|大|小|\d)|换(?:大|小)一?(?:码|号)|(?:大|小)一(?:码|号)|数量改|(?:改成|改为|换成|变成)[一两二三四五六七八九\d](?:件|双|个|条)",
    "cancel_order": r"取消(?:订单|下单|掉订单)|订单(?:取消|不要)|不买了|不想买了|先不买|都不要了|全部不要",
    "order_status": r"(?:我的)?(?:订单|单子|东西|衣服)(?:怎么样|到哪|好了|呢|状态|准备好)|取货码|取货|怎么拿|什么时候(?:能)?拿到|去哪里?拿|在哪(?:里)?拿货",
    "recommend": r"推荐|想买|想看看?|想要|想找|帮我(?:挑|选|找|看)|给我(?:挑|选|找|推荐|看)|有(?:没有|什么)(?!券|活动|优惠|功能|店员|人在|工作|不同|不一样|区别)|看看|看一下|看下|挑(?:一|个|件|双)|选(?:一|件|双|条)|买(?:一|件|双|条|个|点|衣|鞋|包|裙|裤|什么)|需要(?:一|件|双|买)|新款|爆款|热卖|卖得好|主推|流行|送礼|送给|送(?:妈|女|老|朋|闺|对)|(?:买|挑|选)(?:来|给)?送|合适的|适合|穿(?:什么|哪个|哪件|啥)(?!码|号|尺)|怎么穿|买什么|送什么好",
    "more": r"还有别的|换一批|别的(?:吗|款)|其他款|换(?:一|个|几)(?:件|款|双|条|批|个)|再(?:看|推荐)(?:别的|几|一|点|看)|都不喜欢|不喜欢|不好看|还有吗|下一(?:个|款|件)|没有喜欢",
    "cheaper": r"(?:有没有|有|想要|来个|换个|看看)?(?:更|再|还有)?便宜(?:[一]?[点些])?的|太贵|贵了|有点贵|更便宜|降点预算|平价|实惠|性价比",
    "pricier": r"贵一点的|更好的|高档一点|档次高|更贵的|好一点的",
    "tour": r"逛一圈|带我(?:逛|参观|转|看看|随便)|(?:逛|转)(?:逛|转|一转|一下)|参观|怎么逛|(?:逛|参观)路线|路线推荐|推荐(?:.{0,3})路线|都有(?:什么|哪些)(?:区|东西|区域)|店里(?:有什么|都有|有哪些)|介绍(?:一下)?(?:你们)?(?:店|这家店|店里|门店|品牌)|几个区|分几个",
    "guide": r"带(?:我|我们|她|他|路|个路)(?:去|过去|到|走|看|$)|(?:带|领|引)(?:我|我们|下|个)?路|领(?:我|我们)|带(?:我|我们)去|送我(?:去|到)|陪我(?:去|到)|跟(?:着)?你(?:走|去)|带过去|带我$|你带|引导|导航",
    "where": r"在哪|(?:放|搁|摆|挂)哪|哪里|哪儿|怎么走|怎么去|怎么过去|位置|往哪|多远|几楼|哪个(?:位置|方向|区|楼)|哪边|找不到|有没有(?=卫生间|电梯|厕所|母婴|停车|超市|试衣)|附近(?:有|哪)|去(?=卫生间|厕所|试衣|收银|鞋|包|门口|入口|休息)",
    "intro": r"(?:好看|漂亮)(?:吗|么|不)|好不好看|显(?:老|黑|胖|矮|土)(?:吗|么|不)|介绍|讲讲|说说|讲一下|说一下|特点|有什么特别|卖点|亮点|怎么样|好不好|什么(?:牌子|款式)|详细|了解一下",
    "photo": r"合影|合照|拍照|自拍|拍个照|比个心|比心|摆个姿势|合.{0,2}(?:影|照)|拍.{0,3}照|照个相|照张相",
    "wave": r"挥(?:个|一下)?手|招(?:个|一下)?手|打个招呼",
    "shake": r"握(?:个|一下)?手",
    "clap": r"击(?:个)?掌|鼓(?:个)?掌",
    "dance": r"跳(?:个|一?支|一下)?舞|扭一扭",
    "sing": r"唱(?:个|首|一首)?歌",
    "joke": r"笑话|讲个故事|逗我|好无聊|聊聊天",
    "weather": r"天气|下雨|外面冷|多少度|气温|温度多少",
    "time": r"现在几点|几点了|今天(?:几号|星期几|周几|是什么日子)|什么时间了",
    "dialect": r"武汉话|方言|听得懂",
    "praise": r"(?:你)?(?:真|好|太)(?:棒|厉害|聪明|可爱|好玩|酷|有意思)|不错嘛|喜欢你",
    "ack": r"^(?:好|好的|行|嗯|哦|噢)?(?:我)?(?:知道|明白|了解|晓得|清楚|懂|记住)(?:了|啦)?(?:谢谢|多谢)?$",
    "wait": r"我(?:先|再)?(?:想想|考虑|看看再说|随便看看)|随便看看|自己看看|先看看|不着急|再看看",
    "wifi": r"wifi|无线网|网络密码|上网",
    "greet": r"^(?:你好|您好|嗨|哈喽|哈啰|hello|hi|hey|早上好|上午好|中午好|下午好|晚上好|在吗|在不在|有人吗|机器人|小姐姐)+(?:机器人|啊|呀|吗|小.{1,2})?$|^(?:你好|您好|嗨|hello)",
}
_INTENT = {k: re.compile(v) for k, v in _INTENT.items()}
_SAFETY = ("emergency", "hazard", "bump", "stop")  # 事关安全的说法，纠错前后的文字都要看
_NUMERAL = re.compile(NUM)

_YES = re.compile(r"^(?:好|好的|好呀|好啊|好吧|可以|可以的|行|行吧|行啊|对|对的|对呀|是|是的|是啊|嗯|嗯嗯|恩|要|要的|要啊|确认|确定|没错|没问题|走|走吧|带路吧|带路|带我去|带我去吧|去吧|去|就这样|就这样吧|ok|okay|yes|当然|需要|麻烦你|麻烦了|那好|那行|好的好的|好好好|可以可以|好谢谢|好的谢谢|谢谢好的|请带路|出发|就去那|就它|就这个|下单吧|确认下单|好的没问题|要得|中|很好|挺好|没有问题)+(?:你|您|了|的|吧|啊|呀|谢谢|麻烦你|带路|带我去)*$")
# 句首或句尾一两个字没听清，剩下的明显是答应。只在机器人刚问过“要不要带路”时才当真，下单不认
_NOT = "不别莫没勿甭非先等停慢算再吗呢妈爸婆公娃宝他她下改回后还"
_SOFT = re.compile(rf"^(?!.*[你您]走)(?:[^{_NOT}]{{1,3}}(?:走吧|走啊|走起|走嘛|出发吧?|带路吧?|带我去吧?|去吧|可以|可以的|好的|要得)|(?:好的|可以|要得|走吧)[^{_NOT}嘛]{{1,2}})$")
_NO = re.compile(r"^(?:不要|不用|不了|算了|不需要|不是|不对|不想|先不|不必|不|不行|不好|否|no|不用了|不要了|不去|不去了|先不用|不买|没有|没有了|暂时不用|不用谢谢|谢谢不用|不确定|再说吧|不可以|不想要)+(?:了|吧|啊|谢谢|谢谢你)*$")
_DONTCARE = re.compile(r"都可以|都行|随便|无所谓|不限|不挑|没要求|没有要求|不清楚|不知道|看着办|你推荐|你定|没想好|预算不限|不在乎|都喜欢")
_NOBUDGET = re.compile(r"(?:预算|价格|钱|价位)(?:不限|无所谓|不是问题|没关系|都行|随便|没限制)|不差钱")

_NUMS = "一二三四五六七八九十"
_ORDINAL = re.compile(rf"第([{_NUMS}\d])(?:件|款|个|双|条|只|套|种|位)?|([12])号")
_LAST = re.compile(r"最后(?:一|那)?(?:件|款|个|双|条)?")
_CHEAP_REF = re.compile(r"便宜(?:一?点)?的?那(?:件|款|个|双|条)|(?:更|最)?便宜的(?:那|就|吧|$)|价格低的")
_DEAR_REF = re.compile(r"贵(?:一?点)?的?那(?:件|款|个|双|条)|(?:更|最)贵的")
_OTHER = re.compile(r"另(?:外)?(?:的)?(?:一|那)?(?:件|款|个|双|条|只)|旁边(?:那|的)(?:件|款|个|双|条|只)?|还有一(?:件|款|个|双|条)呢")
_THIS = re.compile(r"(?:这|那|刚才|刚刚|上面)(?:的)?(?:件|款|个|双|条|只|套|一件|一款|一双)|它|这(?:衣服|鞋|包|裙子|裤子|大衣|外套)")

_SIZE_LETTER = re.compile(r"(?<![a-z0-9])(xxl|2xl|xl|xs|s|m|l)(?=码|号|的|有|吗|$|[^a-z0-9])")
_SIZE_WORD = re.compile(r"(加加大|特大|加大|加小|特小|大|中|小|均|单)(?:码|号)")
_SIZE_NUM = re.compile(rf"(3[3-9]|4[0-4]|三十[三四五六七八九]|四十[一二三四]?|(?<![一二三四五六七八九十百千万第])三[三四五六七八九](?=码|号|的|$))(?=码|号|的|吗|$)|(?<![\d])(155|160|165|170|175)(?=码|号|/)")
_SIZE_CN = {"加加大": "XXL", "特大": "XL", "加大": "XL", "大": "L", "中": "M", "小": "S", "加小": "XS", "特小": "XS", "均": "均码", "单": "均码"}
_SIZE_CLOTH = {"155": "S", "160": "M", "165": "L", "170": "XL", "175": "XXL"}
_BODY = re.compile(rf"(?:一米|1米|1\.)[{CN}\d|]+|(?:身高|个子)?1[4-9]\d(?:公分|厘米|cm|\|?\d{{2,3}}(?:斤|公斤|kg))?|{NUM}(?:公斤|千克|kg|斤)")
_QTY = re.compile(rf"([一两二三四五六七八九十\d])(件|双|条|个|只|套|顶)(?!码|号|月|人|小时|区|颜色|色|问题|地方)")

_SINGLE = {
    # 单字词的上下文限制，避免“包起来、面包、明白、天黑”误中
    "包": re.compile(r"(?<![面打红荷钱书承表背我帮])包(?!起|子(?!里)|邮|含|括|装|退|换|您|你|好|了|我)"),
    "鞋": re.compile(r"鞋"),
    "黑": re.compile(r"(?<![天抹])黑(?!暗|夜|了)"),
    "白": re.compile(r"(?<![明告空表坦])白(?!天|送|来|领|跑|搭)"),
    "灰": re.compile(r"(?<![石])灰(?!尘|心)"),
    "驼": re.compile(r"驼(?!背|鸟)"),
    "棕": re.compile(r"棕(?!榈)"),
    "红": re.compile(r"(?<![网])红(?!包|绿灯|薯)"),
    "粉": re.compile(r"(?<![奶面])粉(?!丝|底|饼)"),
    "绿": re.compile(r"绿(?!植|灯|化)"),
    "蓝": re.compile(r"蓝(?!牙)"),
    "黄": re.compile(r"黄(?!金|昏)"),
    "橘": re.compile(r"橘(?!子)"),
    "橙": re.compile(r"橙(?!汁|子)"),
    "紫": re.compile(r"紫"),
    "貂": re.compile(r"貂"),
    "潮": re.compile(r"(?:很|比较|更)潮|潮的|潮流"),
    "酷": re.compile(r"(?:很|比较|更|要)酷|酷的|酷一点"),
    "饿": re.compile(r"饿"),
    "丢": re.compile(r"丢"),
}
_NEG = re.compile(r"(?:不要|不想要|不喜欢|不想看|不想买|不看|不买|不去|不能是|除了|别|不穿|不是|讨厌|排除)(?:太|是|那种|带|看|去)?$")


@dataclass
class Meaning:
    raw: str
    text: str
    dialect: int = 0
    fixes: list = field(default_factory=list)
    intents: list = field(default_factory=list)
    slots: dict = field(default_factory=dict)
    skus: list = field(default_factory=list)
    places: list = field(default_factory=list)
    topics: list = field(default_factory=list)
    ordinal: int | None = None  # 从 1 开始；-1 表示最后一款
    ref: str | None = None  # cheap / dear / this / other
    qty: int | None = None
    yes: bool = False
    soft: bool = False  # 没听全，但像是答应
    no: bool = False
    dontcare: bool = False
    english: bool = False

    def has(self, *names) -> bool:
        return any(n in self.intents for n in names)

    @property
    def empty(self) -> bool:
        return not (self.intents or self.slots or self.skus or self.places or self.topics or self.yes or self.no or self.dontcare or self.ordinal or self.ref)


class Scanner:
    """最长匹配的词表扫描。"""

    def __init__(self, table: dict):
        self.table = table
        self.longest = max((len(w) for w in table), default=1)

    def scan(self, text: str) -> list[tuple[int, int, str, str]]:
        hits, i = [], 0
        while i < len(text):
            for size in range(min(self.longest, len(text) - i), 0, -1):
                w = text[i : i + size]
                if w in self.table and self._ok(w, text, i):
                    hits.append((i, i + size, w, self.table[w]))
                    i += size
                    break
            else:
                i += 1
        return hits

    @staticmethod
    def _ok(word, text, i):
        rule = _SINGLE.get(word)
        if rule:
            return any(m.start() <= i < m.end() for m in rule.finditer(text))
        if re.fullmatch(r"[a-z0-9\s]+", word):
            left, right = text[i - 1 : i], text[i + len(word) : i + len(word) + 1]
            return not (left and re.match(r"[a-z0-9]", left)) and not (right and re.match(r"[a-z0-9]", right))
        return True


def _tag_hits(scanner, text, spans=None):
    good, bad = [], []
    for a, b, _, key in scanner.scan(text):
        if spans is not None:
            spans.append((a, b))
        (bad if _NEG.search(text[max(0, a - 6) : a]) else good).append(key)
    return list(dict.fromkeys(good)), list(dict.fromkeys(bad))


class NLU:
    def __init__(self, items=(), places=(), topics=(), extra_categories=(), hints=()):
        """items: [(sku, [别名])]；places: [(id, [别名])]；topics: [(id, [问法])]。"""
        cats = dict(L.CATEGORY_WORD)
        for c in extra_categories:
            cats.setdefault(c.casefold(), c)
        self.cat = Scanner(cats)
        self.color = Scanner(L.COLOR_WORD)
        self.tags = {k: Scanner(v) for k, v in {
            "fit": L.FIT_WORD, "effect": L.EFFECT_WORD, "material": L.MATERIAL_WORD, "occasion": L.OCCASION_WORD,
            "style": L.STYLE_WORD, "season": L.SEASON_WORD, "warm": L.WARM_WORD, "feature": L.FEATURE_WORD, "whom": L.WHOM_WORD,
        }.items()}
        place_words = {}
        for pid, names in places:
            for n in names:
                if n:
                    place_words[clean(n)] = pid
        self.place = Scanner(place_words)
        self.item_words = {}
        for sku, names in items:
            for n in names:
                n = clean(n)
                if len(n) >= 2:
                    self.item_words.setdefault(n, []).append(sku)
        self.item = Scanner({w: w for w in self.item_words})
        self.topic_words = {}
        for tid, names in topics:
            for n in names:
                n = clean(n)
                if len(n) >= 2:
                    self.topic_words.setdefault(n, tid)
        self.topic = Scanner(self.topic_words)
        self.hints = [(re.compile(p), tid) for p, tid in hints]  # 店方没写全的常见问法
        terms = {w for w in (*cats, *L.COLOR_WORD, *place_words, *self.item_words, *L.MATERIAL_WORD, *L.OCCASION_WORD) if len(w) >= 2}
        terms |= {"试衣间", "收银台", "尺码", "优惠券", "店员", "材质", "面料", "羊羔毛"}
        self.corrector = Corrector(terms)

    def parse(self, raw: str) -> Meaning:
        text = clean(raw)
        text = _letters(text)
        text, hits = to_mandarin(text)
        plain = text
        text, fixes = self.corrector.fix(text)
        m = Meaning(raw=raw, text=text, dialect=hits, fixes=fixes)
        if not text:
            return m
        m.english = len(re.findall(r"[a-z]", text)) > max(6, len(text) * 0.6)
        m.yes, m.no = bool(_YES.match(text)), bool(_NO.match(text))
        m.dontcare = bool(_DONTCARE.search(text))
        self._entities(m, text)
        m.intents = [k for k, p in _INTENT.items() if p.search(text) or (k in _SAFETY and p.search(plain))]
        self._refine(m, text)
        m.soft = m.empty and bool(_SOFT.match(text))
        return m

    def explained(self, text: str) -> set:
        """整理后的文本里，哪些位置的字是听得懂的词。供识别结果仲裁。"""
        got = set()
        for s in (self.item, self.place, self.topic, self.cat, self.color, *self.tags.values()):
            for a, b, *_ in s.scan(text):
                got.update(range(a, b))
        for p in (*_INTENT.values(), _YES, _SOFT, _NO, _DONTCARE, _ORDINAL, _SIZE_LETTER, _NUMERAL):
            for x in p.finditer(text):
                got.update(range(*x.span()))
        return got

    def _entities(self, m, text):
        s = m.slots
        item_hits = self.item.scan(text)
        if item_hits:
            best = max(item_hits, key=lambda h: h[1] - h[0])
            for h in item_hits:
                if h[1] - h[0] >= min(3, best[1] - best[0]):
                    m.skus += [k for k in self.item_words[h[2]] if k not in m.skus]
        m.places = list(dict.fromkeys(h[3] for h in self.place.scan(text)))
        m.topics = list(dict.fromkeys(h[3] for h in sorted(self.topic.scan(text), key=lambda h: h[0] - h[1])))
        m.topics += [t for p, t in self.hints if t not in m.topics and p.search(text)]
        said = [h[2] for h in self.cat.scan(text)]
        narrow = [w for w in said if w in L.NARROW]
        if said:
            s["said"] = said
        if narrow:
            s["narrow"] = narrow
        good, bad = _tag_hits(self.cat, text)
        # 同一大类里既说了细类又说了泛称时，以细类为准
        good = [c for c in good if not (c in L.CATEGORY and any(L.group_of(o) == c and o != c for o in good))]
        if good:
            s["category"] = good
        if bad:
            s["no_category"] = bad
        good, bad = _tag_hits(self.color, text)
        if good:
            s["color"] = good
        if bad:
            s["no_color"] = bad
        for key, scanner in self.tags.items():
            good, bad = _tag_hits(scanner, text)
            if good:
                s[key] = good
            if bad and key in ("style", "material", "fit"):
                s["no_" + key] = bad
        if s.get("whom") == ["朋友"] and not re.search(r"送|给|替|礼物|帮", text):
            s.pop("whom")  # “同学婚礼、同事聚会”不是买给对方
        budget = money(_BODY.sub("", text) if re.search(r"斤|kg|米|身高", text) else text)
        if budget:
            s["budget"] = budget
        elif _NOBUDGET.search(text):
            s["budget"] = {}
        issue = _issue(text)
        if issue:
            s["issue"] = issue
        size = _size(text)
        if size:
            s["size"] = size
            t = _BODY.sub("", text) if re.search(r"身高|体重|斤|kg", text) else text
            s["sizes"] = list(dict.fromkeys([size, *[x[1].upper() for x in _SIZE_LETTER.finditer(t)], *[str(number(x[1])) for x in _SIZE_NUM.finditer(t) if x[1]]]))
        body = _body(text)
        if body:
            s["body"] = body
        o = _ORDINAL.search(text)
        if o:
            v = o[1] or o[2]
            m.ordinal = int(v) if v.isdigit() else _NUMS.index(v) + 1
        elif _LAST.search(text):
            m.ordinal = -1
        if _CHEAP_REF.search(text):
            m.ref = "cheap"
        elif _DEAR_REF.search(text):
            m.ref = "dear"
        elif _OTHER.search(text):
            m.ref = "other"
        elif _THIS.search(text):
            m.ref = "this"
        rest = _ORDINAL.sub("", text)
        q = _QTY.search(rest)
        if q and not re.search(rf"(?:这|那|哪|看|搭|配|推荐|挑|选|几){q[1]}", rest):
            m.qty = count(q[1])

    def _refine(self, m, text):
        it = m.intents

        def drop(*names):
            for n in names:
                if n in it:
                    it.remove(n)

        s = m.slots
        if m.skus and m.qty and not it and not re.search(r"吗|么|多少|几|够|行|哪|想|看", text):
            it.append("order")  # “驼色大衣M码一件”，报了款名和件数就是要买
        if m.skus and re.search(r"就要|我要(?!看|试|问)|要买|^买|拿一|来一|要了|再加|再要|再拿|加上", text) and not re.search(r"吗|么|多少|看看|哪", text):
            drop("recommend")
            if "order" not in it:
                it.append("order")
        if m.has("praise") and text.startswith("你") and not s.get("category"):
            s.pop("style", None)
            drop("recommend")
        if m.has("bump"):
            drop("order", "recommend")
        if m.has("where") and m.has("recommend") and (m.places and not s.get("category")):
            drop("recommend")
        if m.places and m.has("recommend") and not (s.get("category") or m.skus) and re.search(r"有没有|有吗|有$", text):
            drop("recommend", "stock")  # “换尿布的地方有没有”是在问路
            if "where" not in it:
                it.append("where")
        if m.has("hours"):
            drop("time")
        if m.has("paid"):
            drop("pay", "order")
        if m.has("cancel_order", "remove", "change"):
            drop("order", "recommend", "more", "stock")
        if m.has("more") and re.search(r"还有(?:别的|其他)", text):
            drop("stock")
        if m.has("coupon") and re.search(r"便宜[一]?[点些]的|太贵|有点贵", text) and not re.search(r"优惠|打折|活动|券|折扣|会员|能不能便宜|便宜点(?:吧|吗|行|嘛)", text):
            drop("coupon")
        elif m.has("coupon", "cheaper") and re.search(r"能不能便宜|可以便宜|便宜点(?:吧|吗|行|嘛|$)|少点", text):
            drop("cheaper", "recommend")
        if m.has("compare"):
            drop("recommend", "intro", "order")
        if m.has("style_test"):
            drop("recommend", "intro")
        if m.has("tour"):
            drop("intro", "recommend")
        if m.has("guide") and re.search(r"带我看看|带我逛", text) and not m.places and not s.get("category"):
            it[:] = [i for i in it if i not in ("guide", "recommend")]
            if "tour" not in it:
                it.append("tour")
        if m.has("match"):
            drop("recommend", "intro")
        if m.has("material", "care", "size"):
            drop("recommend", "intro")
        if m.has("order_status"):
            drop("order", "intro")
        if m.has("order") and re.search(r"(?:多少钱|吗|么|怎么卖|有没有|想看|看看)$|有什么", text):
            drop("order")
        if m.has("order") and m.has("fitting") and re.search(r"试", text):
            drop("order")
        if m.has("order", "stock", "price") and m.has("recommend") and (m.ref or m.ordinal or m.skus):
            drop("recommend")
        if m.has("staff", "help", "who", "coupon") and m.has("recommend") and not s.get("category"):
            drop("recommend")
        if m.has("stop") and (m.has("recommend", "order") or len(text) > 12):
            drop("stop")
        if m.has("wait") and (s.get("category") or m.skus or re.search(r"看看(?:别的|其他|其它)", text)) and re.search(r"再看看|先看看", text):
            drop("wait")  # “再看看裙子”是要看裙子
        if m.has("wait"):
            drop("recommend", "tour")
        if m.has("pay", "coupon", "hours", "photo", "wifi"):
            drop("intro")
        if m.has("weather", "time", "who", "help", "joke", "sing", "dance", "wifi", "praise"):
            drop("intro", "stock", "where")
        if m.yes or m.no:
            if len(text) <= 3 and "单" not in text:
                drop("order", "recommend", "guide", "go_on")


_ISSUE = {
    "设备": re.compile(r"(?:屏|灯|空调|门|锁|电梯|音响|音乐|喇叭|刷卡机|机器).{0,6}(?:坏|黑|不亮|不转|不动|打不开|关不上|卡住|没反应|漏|不响|闪)|店里太(?:热|冷|闷)"),
    "商品": re.compile(r"(?:破|坏|烂|脏|裂|断)(?:了|个洞)|有(?:一|几|好几)?个?(?:小|大|破)?(?:洞|口子|窟窿)|勾丝|抽丝|少(?:了)?(?:一|个|颗)*扣子|扣子.{0,3}(?:少|掉|松|没)|(?:脱|开|掉)(?:线|胶|皮|扣|跟|漆)|污渍|线头|破洞|瑕疵|质量(?:问题|不好|太差)|褪色|有异味|发错|拿错"),
    "服务": re.compile(r"投诉|差评|态度|爱理不理|不理(?:我|人)|没人(?:理|管|接待|搭理)|等(?:太久|好久|半天|了半天)|排.{0,4}(?:太久|好久)|服务.{0,3}(?:差|不好)|不满意"),
}


def _issue(text: str) -> tuple | None:
    """商品、设备、服务三类问题，附命中的说法。"""
    best, text = None, re.sub(r"没有?(?:什么)?问题", "", text)
    for kind, rule in _ISSUE.items():
        hit = rule.search(text)
        if hit and (best is None or len(hit[0]) > len(best[1])):
            best = (kind, hit[0])
    for kind, words in L.STAFF_KINDS.items():
        for w in words.split():
            if w in text and (best is None or len(w) > len(best[1])):
                best = (kind, w)
    return best


# 识别器在服装店语境里的固定听错法。左边那种写法在这种上下文里说不通，才改成右边
_HEARD = [
    (r"(我(?:的|个|家|屋里)?|小)牙(?=不见|丢|找不到|走丢|走失)", r"\1孩子"),
    (r"(?<=我穿的)(?:袜子|马子|马字|码字|码子)", "码"),
    (r"(?:什|怎|咱|搞|有)?[么们]是活动", "什么活动"),
    (r"[是试事]和(?=什么|我|你|哪|她|他)|[是试事]合(?=什么|我|你|哪|她|他)", "适合"),
    (r"(^|[看买找拿要])宝宝(?=在?哪|在边|怎么卖|多少钱|有没有|区|放)", r"\1包包"),
    (r"搭衣[身生声]", "搭一身"),
    (r"(?<=[看买试穿])(一?[件款]?)大(?:爷|姨|意|义|议|亿|一)(?![点些号码下])", r"\1大衣"),
    (r"(?:学|些|写|斜|谢)+区(?!房)", "鞋区"),
    (r"(?<=有)(个|点|块|一块|一点)?(?:屋子|物子|污子|雾子|污字|物资)", r"\1污渍"),
    (r"(?:弟|地|低|迪|第)(?=[零一二三四五六七八九幺]{3,4}(?![十百千]))", "d"),
]
_HEARD = [(re.compile(p), r) for p, r in _HEARD]
_NTH = re.compile(r"第([一二三四五六七八九]百(?:零[一二三四五六七八九]|[一二三四五六七八九]?十?[一二三四五六七八九]?))(?!个|位|名|天|次)")


def _letters(text: str) -> str:
    """识别器常把字母码写成汉字。“第一百一十二”多半是款号 D112。"""
    text = _NTH.sub(lambda m: f"d{number(m[1])}", text)
    for p, r in _HEARD:
        text = p.sub(r, text)
    text = re.sub(r"d([零一二三四五六七八九幺]{3,4})", lambda m: "d" + "".join(str("零一二三四五六七八九".find(c)) if c != "幺" else "1" for c in m[1]), text)
    text = re.sub(r"(?:爱慕|艾姆|唉母|艾母)(?=码|号)", "m", text)
    text = re.sub(r"(?:叉|x)(?:叉|x)(?:艾偶|爱偶|l|大)(?=码|号|的|$)", "xxl", text)
    text = re.sub(r"(?:叉|x)(?:艾偶|爱偶|l|大)(?=码|号|的|$)", "xl", text)
    text = re.sub(r"(?:艾偶|爱偶|哎呦|艾欧|爱欧)(?=码|号)", "l", text)
    return re.sub(r"(?:艾斯|爱死|埃斯)(?=码|号)", "s", text)


def _size(text: str) -> str | None:
    t = _BODY.sub("", text) if re.search(r"身高|体重|米|斤|公斤|kg|厘米|公分", text) else text
    m = _SIZE_LETTER.search(t)
    if m:
        return {"2xl": "XXL"}.get(m[1], m[1].upper())
    m = _SIZE_NUM.search(t)
    if m:
        if m[2]:
            return _SIZE_CLOTH[m[2]]
        n = number(m[1])
        return str(n)
    m = _SIZE_WORD.search(t)
    if m and not re.search(r"(?:换|改|再)(?:个|成|到)?(?:大|小)(?:码|号)|(?:大|小)一(?:码|号)", t):
        return _SIZE_CN[m[1]]
    return None


_GOOD_NUM = re.compile(r"[一二两三]?百(?:零?[一二三四五六七八九]?十?[一二三四五六七八九]?)|[一二三四五六七八九]?十[一二三四五六七八九]?|\d{2,3}(?:\.\d)?")
_METER = re.compile(rf"(?:一米|1米|1\.)([{CN}\d]+)")
_CM = re.compile(r"(?:身高|个子)(1[4-9]\d)|(1[4-9]\d)(?:公分|厘米|cm|的?个子|高)|(1[4-9]\d)(?=\|?(?:体重)?\d{2,3}(?:斤|公斤|kg))|(?:身高|个子)?(一百[四五六七八]十?[一二三四五六七八九]?)(?:公分|厘米)")
_KG = ("公斤", "千克", "kg")


def _weight(part: str, unit: str) -> int | None:
    if not _GOOD_NUM.fullmatch(part):
        return None
    v = number(part)
    jin = v * 2 if unit in _KG else v
    return jin if jin and 60 <= jin <= 260 else None  # 统一成斤


def _body(text: str) -> dict:
    out = {}
    m = _METER.search(text)
    if m:
        run = m[1]
        unit = next((u for u in (*_KG, "斤") if text[m.end() :].startswith(u)), None)
        for size in (2, 1):  # “一米六五一百一十斤”要拆成 165 和 110
            head, rest = run[:size], run[size:]
            v = number(head) if head and all(c not in "十百千万" for c in head) else None
            if v is None or (rest and not unit):
                continue
            jin = _weight(rest, unit) if rest else None
            if rest and jin is None:
                continue
            out["height"] = 100 + (v * 10 if len(head) == 1 else v)
            if jin:
                out["weight"] = jin
            break
        else:
            v = number(run[:1])
            if v:
                out["height"] = 100 + v * 10
    else:
        h = _CM.search(text)
        if h:
            out["height"] = number(h[1] or h[2] or h[3] or h[4])
    if not 130 <= out.get("height", 150) <= 210:
        out.pop("height")
    if "weight" not in out:
        for w in re.finditer(rf"([{CN}\d.]+)(公斤|千克|kg|斤)", text):
            jin = _weight(w[1], w[2])
            if jin:
                out["weight"] = jin
                break
        else:
            w = re.search(r"体重(\d{2,3})", text)
            if w:  # 没说单位：85 以内按公斤，否则按斤
                jin = _weight(w[1], "kg" if int(w[1]) <= 85 else "斤")
                if jin:
                    out["weight"] = jin
    return out
