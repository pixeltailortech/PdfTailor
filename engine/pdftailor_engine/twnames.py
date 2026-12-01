"""Taiwanese name statistics for telling a personal name from an ordinary word.

Sources and how much to trust them:

* Surnames 1–20 with counts, the five most common compound surnames with counts, the
  most common given names overall and per birth decade, and the most common one-character
  given names: 內政部《全國姓名統計分析》(資料日期 107年6月30日). The 112 edition keeps the
  same top ten (陳 林 黃 張 李 王 吳 劉 蔡 楊) and the same leading names (家豪, 淑芬).
* Surnames 21–100: the report gives only group totals (ranks 21–30 together 2,257,729
  people, 91–100 together 188,750), so the order here is the commonly published one and
  each count is interpolated on a power law between rank 20 and rank 100. Good enough for a
  weight; not a statistic to quote.
* Given-name characters: no official table exists. The tiers below come from the
  report's name lists plus common naming practice; they rank characters, nothing more.

Everything here is a prior for :func:`pii.name_score`; a label such as "立約人：" always
outweighs it.
"""

from __future__ import annotations

import math

# --------------------------------------------------------------------------- surnames
_TOP20 = [
    ("陳", 2627995), ("林", 1960443), ("黃", 1426788), ("張", 1242595), ("李", 1208829),
    ("王", 967622), ("吳", 952464), ("劉", 743179), ("蔡", 686717), ("楊", 626244),
    ("許", 548474), ("鄭", 443702), ("謝", 414923), ("洪", 353854), ("郭", 351979),
    ("邱", 343784), ("曾", 338779), ("廖", 316264), ("賴", 311106), ("徐", 296675),
]
_RANK_21_100 = (
    "周葉蘇莊呂江何蕭羅高潘簡朱鍾游彭詹胡施沈余盧梁趙顏柯翁魏孫戴范方宋鄧杜傅侯曹薛丁卓阮馬董溫唐藍石蔣古紀姚連馮歐程湯田康姜白汪鄒尤巫鐘黎涂龔嚴韓袁金童陸夏柳凃邵錢"
)
# other single surnames seen in Taiwan (rank > 100); a small weight each
_RARE = "伍倪于譚駱熊任甘秦顧毛章史官萬俞雷粘饒闕凌崔尹孔辛武辜陶段龍韋葛池孟褚殷麥賀賈莫文管關向包丘梅華利裴樊房全佘左花鄞鮑耿成符鄔明植邢屠祝湛冷郝喬卜邴麻鄺温易祁步承仇聶竇岳舒單焦齊尚樂常諸殷桂談萬隋苗區"
COMPOUND = {
    "張簡": 9059, "歐陽": 7860, "范姜": 4300, "周黃": 590, "江謝": 523,
    "司徒": 300, "上官": 300, "端木": 100, "皇甫": 100, "翁林": 100, "張廖": 300, "簡廖": 100,
    "司馬": 100, "諸葛": 100, "夏侯": 50, "公孫": 50, "慕容": 50, "長孫": 50, "宇文": 50, "尉遲": 50, "東方": 50,
}


def _surname_counts() -> dict[str, float]:
    counts: dict[str, float] = dict(_TOP20)
    k = math.log(_TOP20[-1][1] / 17000.0) / math.log(100 / 20)  # rank 100 ≈ 17,000 people
    for i, ch in enumerate(_RANK_21_100):
        r = 21 + i
        counts.setdefault(ch, _TOP20[-1][1] * (r / 20) ** (-k))
    counts.setdefault("温", counts.get("溫", 60000.0))
    for ch in _RARE:
        counts.setdefault(ch, 4000.0)
    return counts


SURNAME_COUNT = _surname_counts()
_TOP = math.log10(_TOP20[0][1])


def surname_weight(s: str) -> float:
    """0.35 (a rare surname) … 1.0 (陳)."""
    n = COMPOUND.get(s) if len(s) == 2 else SURNAME_COUNT.get(s)
    if not n:
        return 0.0
    if len(s) == 2:
        return 0.75 if n >= 1000 else 0.6
    return 0.35 + 0.65 * max(0.0, (math.log10(n) - 3.5) / (_TOP - 3.5))


# --------------------------------------------------------------------------- given names
TOP_GIVEN = set(
    # overall (107 report)
    "家豪 志明 俊傑 建宏 俊宏 志豪 志偉 文雄 承翰 冠宇 淑芬 淑惠 美玲 雅婷 美惠 麗華 淑娟 淑貞 怡君 淑華 "
    # per birth decade
    "金水 金龍 金生 秀英 玉蘭 玉英 正雄 武雄 秀琴 美玉 進財 榮華 秀美 志成 雅惠 雅雯 冠廷 怡婷 承恩 宜蓁 欣妤 詩涵 "
    "宥廷 品睿 詠晴 子晴 品妍 恩碩 子睿 苡菲 雨霏 "
    # repeated names (112 report)
    "婷婷 玲玲 莉莉 彬彬 安安 明明".split()
)

# characters seen again and again in given names
TIER_A = set(
    "淑美芬惠玲雅婷怡君麗華娟貞秀英玉蘭琴珍鳳霞珠月春梅雪敏靜慧佩欣宜筱萱婕涵瑜琪瑄蓁妤晴妍菲霏詠"
    "家豪志明俊傑建宏偉文雄承翰冠宇廷恩碩睿宥品柏哲翔軒凱瑋銘鴻輝智勇信義仁德龍金水生成正武進財榮"
    "國民福祥順昌興盛彥均庭豐弘泰嘉佳亭如萍蓉儀穎琳芳莉莎璇"
)
TIER_B = set(
    "安平和清華光東西南北中山海天日星雲風雨晨曦陽朝暉耀燦煌炎焱森林木松柏楓桐樺梓楠杰彬斌毅靖威皓浩"
    "宗祖嘉凱楷杰傳承紹繼振振廣揚揚威輝煒鈞鋒銳錦鑫鈺銓錫寶珮瑩瑤瑋琦琬琰瑞璋瓊環蕙蘋芸芷茹莛菁萱蕾薇"
    "心思念意慈愛悅怡恬惟慶憲懿婉婧娟嫻姿姍妮娜婭媛媚嬌彤彩影茵蔚蔓蘊曉晏晉昕昀昱旻昊昇晟暐曜宸寧寬容"
    "賢達遠迪逸道遙達鈞聖博瀚澤源淳潔澄濤漢沛泓洋涓淵渝湘溱潤澔浚峰嶸崇岳嵐峻巖祐祺禎禮福祥穗秋稚"
    "立竣竹筠箴紀純紘維綺綾緯縈翊翠羽翰聰育致臻興舜芃苓茜荃莉莊萌葳蓓蓮蔡貞賓贇軍軒輔辰迎通銘錚鎮長"
    "雯霖霓青韻頌顥飛馨駿鵬鶴麒麟中仲伯侑俞俐倫偉傑儒允元兆先克全八其典凡凱勳勤千卉南卿友君吟呈"
    "唯啟善喬嘉堅堯塘士壬夢天奇奕妃妙威娥娸婉婕嫣子孟季宛宏宜宣宥家容寶尚尹崙川州巧師帆希庚康弦彥"
    "征徨德忠志恆恩悌惠慎懷承抒振捷敬文斐新旭昆昌明映春昭晃晴景智暄書曼朋朗本杉杏東松柔柳株格桂"
)
# characters that are almost never part of a given name (function words, units, places, office words)
NOT_NAME = set(
    "的了是在有不這個們為到說要會就也和與及或於之其而但所以此等該本各每號樓路街巷弄市縣區鄉鎮里村"
    "年月日時分秒元第條款項頁表份件次員部局處科課室組司署院府廳廠店館所校系班隊群會社公私營業務"
    "請您我你他她它啊嗎呢吧呀喔哦嗯被讓把給從向對由經已將並且若如則即乃仍又再更最很太都還只"
    "上下內外前後左右旁間裡中邊頭尾半全共總計約餘多少幾些兩三四五六七八九十百千萬億零○"
)

# two-character words that begin with a surname character (so "林業" is not Mr Lin)
COMMON_WORDS = set(
    "林業 林木 林地 林務 林園 陳列 陳述 陳情 陳設 陳舊 張貼 張開 張力 張數 李子 王牌 王國 王子 王者 黃金 黃色 黃昏 吳郭 劉海 楊柳 "
    "許多 許可 許久 鄭重 謝謝 謝意 謝絕 洪水 曾經 曾是 賴以 周年 周末 周邊 周遭 周全 周到 周知 周轉 徐徐 蘇打 葉子 葉片 莊園 莊重 莊嚴 "
    "江河 江湖 何時 何處 何謂 何況 何必 何種 何人 蕭條 羅列 羅馬 高雄 高中 高級 高度 高等 高速 高層 高達 高於 高峰 高價 高溫 高興 高山 "
    "簡單 簡易 簡稱 簡報 簡介 簡化 簡訊 簡要 簡直 朱紅 游泳 游客 游離 彭湃 胡說 胡亂 施工 施行 施打 施作 施政 施肥 沈默 沈重 沈澱 "
    "梁柱 顏色 顏料 方面 方式 方法 方案 方向 方便 方能 方可 方針 方位 孫子 戴上 宋朝 杜絕 丁點 石油 石頭 石材 古代 古蹟 古老 "
    "程序 程度 程式 湯匙 田地 田園 康復 白色 白天 白話 汪洋 尤其 尤為 黎明 嚴重 嚴格 嚴禁 嚴謹 嚴肅 韓國 金額 金融 金錢 金屬 金門 "
    "童年 陸地 陸續 陸軍 夏天 夏季 錢包 史上 毛巾 章程 萬元 雷射 段落 文件 文字 文化 文書 包括 包含 向來 管理 關於 關係 房屋 全部 "
    "全國 左右 花費 明年 明天 明確 成立 成本 成為 成果 成功 成員 易於 任何 任務 任職 甘願 秦朝 顧客 顧問 官方 余額 余地 "
    "葛藤 孟子 殷切 賀卡 莫非 管道 包裝 利用 利息 利益 華人 華語 房間 全額 符合 祝福 冷氣 喬遷 卜卦 麻煩 易經 齊全 常常 常用 "
    "單位 單獨 焦點 尚未 樂觀 談話 區域 連續 連結 連同 連絡 歐洲 歐元 唐朝 藍色 紀錄 紀念 紀律 馬上 馬路 董事 卓越 "
    "阮囊 侯爵 鍾愛 余下 盧比 趙國 魏晉 范圍 溫度 溫暖 溫馨 溫和 唐突 古典 康樂 鄒族 巫師 鐘頭 "
    "鐘錶 涂改 金牌 童話 柳橙 邵族 錢幣 羅東 洪荒 曾孫 賴床 徐州 葉綠 莊家 江南 何者 蘇聯 "
    "高手 高鐵 張家 林口 陳年 黃牛 王八 吳哥 楊梅 許諾 鄭州 謝絕".split()
)


def given_weight(ch: str) -> float:
    if ch in NOT_NAME:
        return 0.0
    if ch in TIER_A:
        return 1.0
    if ch in TIER_B:
        return 0.75
    return 0.35
