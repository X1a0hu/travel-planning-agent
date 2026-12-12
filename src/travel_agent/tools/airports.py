"""国内主要城市到 IATA 机场三字码映射表（修复旧版错别字并补齐常见旅游城市）。"""

from __future__ import annotations

CITY_TO_AIRPORT_CODE: dict[str, str] = {
    # 直辖市与华东
    "北京": "PEK",
    "上海": "SHA",
    "天津": "TSN",
    "重庆": "CKG",
    "杭州": "HGH",
    "南京": "NKG",
    "苏州": "WUX",  # 苏州无民航主机场，常规就近用苏南硕放/上海
    "无锡": "WUX",
    "常州": "CZX",
    "南通": "NTG",
    "扬州": "YTY",
    "徐州": "XUZ",
    "连云港": "LYG",
    "盐城": "YNZ",
    "宁波": "NGB",
    "温州": "WNZ",
    "义乌": "YIW",
    "舟山": "HSN",
    "合肥": "HFE",
    "黄山": "TXN",
    "芜湖": "WHA",
    "福州": "FOC",
    "厦门": "XMN",
    "泉州": "JJN",
    "武夷山": "WUS",
    "南昌": "KHN",
    "景德镇": "JDZ",
    "济南": "TNA",
    "青岛": "TAO",
    "烟台": "YNT",
    "威海": "WEH",
    "临沂": "LYI",
    # 华南与华中
    "广州": "CAN",
    "深圳": "SZX",
    "珠海": "ZUH",
    "揭阳": "SWA",
    "汕头": "SWA",
    "湛江": "ZHA",
    "南宁": "NNG",
    "桂林": "KWL",
    "北海": "BHY",
    "海口": "HAK",
    "三亚": "SYX",
    "武汉": "WUH",
    "宜昌": "YIH",
    "恩施": "ENH",
    "长沙": "CSX",
    "张家界": "DYG",
    "郑州": "CGO",
    "洛阳": "LYA",
    # 西南
    "成都": "CTU",
    "绵阳": "MIG",
    "九寨沟": "JZH",
    "稻城": "DCY",
    "昆明": "KMG",
    "丽江": "LJG",
    "大理": "DLU",
    "西双版纳": "JHG",
    "香格里拉": "DIG",
    "腾冲": "TCZ",
    "贵阳": "KWE",
    "遵义": "ZYI",
    "拉萨": "LXA",
    "林芝": "LZY",
    # 西北
    "西安": "XIY",
    "兰州": "LHW",
    "敦煌": "DNH",
    "嘉峪关": "JGN",
    "西宁": "XNN",
    "银川": "INC",
    "乌鲁木齐": "URC",
    "喀什": "KHG",
    "伊宁": "YIN",
    "阿勒泰": "AAT",
    "和田": "HTN",
    # 华北与东北
    "石家庄": "SJW",
    "唐山": "TVS",
    "秦皇岛": "BPE",
    "太原": "TYN",
    "大同": "DAT",
    "呼和浩特": "HET",
    "包头": "BAV",
    "海拉尔": "HLD",
    "呼伦贝尔": "HLD",
    "鄂尔多斯": "DSN",
    "沈阳": "SHE",
    "大连": "DLC",
    "丹东": "DDG",
    "长春": "CGQ",
    "延吉": "YNJ",
    "长白山": "NBS",
    "哈尔滨": "HRB",
    "齐齐哈尔": "NDG",
    "牡丹江": "MDG",
    "漠河": "OHE",
    # 港澳台
    "香港": "HKG",
    "澳门": "MFM",
    "台北": "TPE",
}


def resolve_airport_code(city_or_code: str) -> str | None:
    """将城市名或三字码标准化为 3 位大写 IATA 机场代码；无法解析时返回 None。"""
    cleaned = (city_or_code or "").strip()
    if not cleaned:
        return None

    # 已经是 3 位英文字母三字码
    if len(cleaned) == 3 and cleaned.isascii() and cleaned.isalpha():
        return cleaned.upper()

    # 去掉常见后缀后再查表
    normalized = cleaned
    for suffix in ("市", "国际机场", "机场", "地区"):
        if normalized.endswith(suffix) and len(normalized) > len(suffix):
            normalized = normalized[: -len(suffix)]

    if normalized in CITY_TO_AIRPORT_CODE:
        return CITY_TO_AIRPORT_CODE[normalized]

    # 容错前缀匹配（如 "上海虹桥" -> "上海"）
    for city, code in CITY_TO_AIRPORT_CODE.items():
        if normalized.startswith(city):
            return code

    return None
