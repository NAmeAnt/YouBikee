import json
import os
from dataclasses import dataclass
from typing import Dict, List, Tuple


@dataclass
class CityInfo:
    name_zh: str
    coords: Tuple[float, float]
    districts: List[str]
    default_zoom: int
    city_code: str = ""
    display_name: str = ""
    api_city: str = ""
    cache_filename: str = ""


class TaiwanMetadata:
    """
    Single-source Taiwan UI metadata loader.

    data/taiwan_regions.json contains administrative city/district names plus
    map center/default zoom/known district coordinates. YouBike station
    availability is still determined by TDX station data, not by this metadata.
    """
    DATA: Dict = {}
    CITY_NAMES: Dict[str, str] = {}
    CITIES: Dict[str, CityInfo] = {}
    DISTRICT_COORDS: Dict[str, Dict[str, Tuple[float, float]]] = {}

    ALL_DISTRICTS_LABEL = "[ 顯示所有行政區 ]"
    DEFAULT_CENTER = (23.7, 120.9)
    DISTRICT_NAME_ALIASES = {
        "Taipei": {
            "Da'an": "大安區", "Xinyi": "信義區", "Zhongzheng": "中正區", "Zhongshan": "中山區",
            "Wanhua": "萬華區", "Datong": "大同區", "Songshan": "松山區", "Neihu": "內湖區",
            "Nangang": "南港區", "Shilin": "士林區", "Beitou (Guandu)": "北投區", "Wenshan": "文山區"
        },
        "NewTaipei": {
            "Banqiao": "板橋區", "Sanchong": "三重區", "Zhonghe": "中和區", "Yonghe": "永和區",
            "Xinzhuang": "新莊區", "Xindian": "新店區", "Tucheng": "土城區", "Luzhou": "蘆洲區",
            "Xizhi": "汐止區", "Shulin": "樹林區", "Tamsui": "淡水區", "Linkou": "林口區",
            "Wugu": "五股區", "Taishan": "泰山區", "Bali": "八里區"
        },
        "Taoyuan": {
            "Taoyuan": "桃園區", "Zhongli": "中壢區", "Bade": "八德區", "Guishan": "龜山區",
            "Pingzhen": "平鎮區", "Yangmei": "楊梅區", "Luzhu": "蘆竹區", "Longtan": "龍潭區",
            "Daxi": "大溪區"
        },
        "Taichung": {
            "Central District": "中區", "East District": "東區", "South District": "南區",
            "West District": "西區", "North District": "北區", "Xitun": "西屯區", "Nantun": "南屯區",
            "Beitun": "北屯區", "Fengyuan": "豐原區", "Dali": "大里區", "Taiping": "太平區"
        },
        "Tainan": {
            "West Central": "中西區", "East District": "東區", "South District": "南區",
            "North District": "北區", "Anping": "安平區", "Annan": "安南區",
            "Yongkang": "永康區", "Shanhua": "善化區"
        },
        "Kaohsiung": {
            "Sanmin": "三民區", "Gushan": "鼓山區", "Zuoying": "左營區", "Nanzih": "楠梓區",
            "Lingya": "苓雅區", "Qianzhen": "前鎮區", "Xiaogang": "小港區", "Fengshan": "鳳山區",
            "Xinxing": "新興區", "Qianjin": "前金區"
        },
        "Keelung": {
            "Zhongzheng": "中正區", "Ren'ai": "仁愛區", "Xinyi": "信義區", "Qidu": "七堵區",
            "Nuannuan": "暖暖區", "Zhongshan": "中山區", "Anle": "安樂區"
        },
        "Hsinchu": {"East District": "東區", "North District": "北區", "Xiangshan": "香山區"},
        "Chiayi": {"East District": "東區", "West District": "西區"},
        "HsinchuCounty": {
            "Zhubei City": "竹北市", "Zhudong": "竹東鎮", "Xinpu": "新埔鎮",
            "Guansi": "關西鎮", "Hukou": "湖口鄉", "Xinfeng": "新豐鄉", "Baoshan": "寶山鄉"
        },
        "Miaoli": {
            "Miaoli City": "苗栗市", "Toufen City": "頭份市", "Zhunan": "竹南鎮",
            "Houlong": "後龍鎮", "Tongxiao": "通霄鎮", "Yuanli": "苑裡鎮"
        },
        "Changhua": {
            "Changhua City": "彰化市", "Yuanlin City": "員林市", "Lukang": "鹿港鎮",
            "Hemei": "和美鎮", "Beidou": "北斗鎮"
        },
        "Nantou": {
            "Nantou City": "南投市", "Puli": "埔里鎮", "Caotun": "草屯鎮",
            "Zhushan": "竹山鎮", "Jiji": "集集鎮"
        },
        "Yunlin": {
            "Douliu City": "斗六市", "Dounan": "斗南鎮", "Huwei": "虎尾鎮",
            "Xiluo": "西螺鎮", "Tuku": "土庫鎮", "Beigang": "北港鎮"
        },
        "ChiayiCounty": {
            "Taibao City": "太保市", "Puzi City": "朴子市", "Budai": "布袋鎮",
            "Dalin": "大林鎮", "Minxiong": "民雄鄉"
        },
        "Pingtung": {
            "Pingtung City": "屏東市", "Chaozhou": "潮州鎮", "Donggang": "東港鎮",
            "Hengchun": "恆春鎮", "Liuqiu": "琉球鄉"
        },
        "Yilan": {
            "Yilan City": "宜蘭市", "Luodong": "羅東鎮", "Su'ao": "蘇澳鎮",
            "Toucheng": "頭城鎮", "Jiaooxi": "礁溪鄉"
        },
        "Hualien": {
            "Hualien City": "花蓮市", "Fenglin": "鳳林鎮", "Yuli": "玉里鎮",
            "Ji'an": "吉安鄉", "Xiulin": "秀林鄉"
        },
        "Taitung": {
            "Taitung City": "臺東市", "Chenggong": "成功鎮", "Guanshan": "關山鎮",
            "Lüdao": "綠島鄉", "Lanyu": "蘭嶼鄉"
        },
        "Penghu": {"Magong City": "馬公市", "Huxi": "湖西鄉", "Baisha": "白沙鄉", "Xiyu": "西嶼鄉"},
        "Kinmen": {"Jincheng": "金城鎮", "Jinhu": "金湖鎮", "Jinsha": "金沙鎮", "Jinning": "金寧鄉", "Lieyu": "烈嶼鄉"},
        "Lienchiang": {"Nangan": "南竿鄉", "Beigan": "北竿鄉", "Juguang": "莒光鄉", "Dongyin": "東引鄉"}
    }

    @classmethod
    def _load_json(cls, path: str) -> Dict:
        if not os.path.exists(path):
            return {}
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    @classmethod
    def _legacy_city_id(cls, city_key: str) -> str:
        return city_key.replace(" City", "").replace(" County", "").replace(" ", "")

    @classmethod
    def _display_district_name(cls, city_id: str, coord_name: str, district_names: set) -> str:
        if coord_name in district_names:
            return coord_name

        alias = cls.DISTRICT_NAME_ALIASES.get(city_id, {}).get(coord_name)
        if alias in district_names:
            return alias

        return coord_name

    @classmethod
    def load_metadata(cls):
        region_path = os.path.join("data", "taiwan_regions.json")

        try:
            cls.DATA = cls._load_json(region_path)

            cls.CITIES.clear()
            cls.CITY_NAMES.clear()
            cls.DISTRICT_COORDS.clear()

            cities = cls.DATA.get("cities")
            if cities:
                cls._load_merged_schema(cities)
            else:
                cls._load_legacy_schema(cls.DATA)

        except Exception as e:
            print(f"CRITICAL: Metadata Initialization Failed: {e}")

    @classmethod
    def _load_merged_schema(cls, cities: Dict):
        for city_id, info in cities.items():
            center = tuple(info.get("center", cls.DEFAULT_CENTER))
            default_zoom = int(info.get("default_zoom", 11))

            cls.CITIES[city_id] = CityInfo(
                name_zh=info.get("name_zh", city_id),
                coords=center,
                districts=list(info.get("districts", [])),
                default_zoom=default_zoom,
                city_code=city_id,
                display_name=info.get("name_zh", city_id),
                api_city=info.get("tdx_city") or info.get("api_city") or city_id,
                cache_filename=info.get("cache_filename") or f"{city_id}.json"
            )
            cls.CITY_NAMES[city_id] = info.get("name_en", city_id)

            district_names = set(info.get("districts", []))
            cls.DISTRICT_COORDS[city_id] = {}
            for district_name, district_coords in info.get("district_coords", {}).items():
                display_name = cls._display_district_name(city_id, district_name, district_names)
                cls.DISTRICT_COORDS[city_id][display_name] = tuple(district_coords)
                if display_name != district_name:
                    cls.DISTRICT_COORDS[city_id][district_name] = tuple(district_coords)
            cls.DISTRICT_COORDS[city_id][cls.ALL_DISTRICTS_LABEL] = center

    @classmethod
    def _load_legacy_schema(cls, data: Dict):
        for city_key, info in data.items():
            city_id = cls._legacy_city_id(city_key)
            center = tuple(info.get("center", cls.DEFAULT_CENTER))

            cls.CITIES[city_id] = CityInfo(
                name_zh=city_key,
                coords=center,
                districts=list(info.get("districts", {}).keys()),
                default_zoom=int(info.get("default_zoom", 11)),
                city_code=city_id,
                display_name=city_key,
                api_city=city_id,
                cache_filename=f"{city_id}.json"
            )
            cls.CITY_NAMES[city_id] = city_key

            cls.DISTRICT_COORDS[city_id] = {
                district_name: tuple(district_coords)
                for district_name, district_coords in info.get("districts", {}).items()
            }
            cls.DISTRICT_COORDS[city_id][cls.ALL_DISTRICTS_LABEL] = center

    @classmethod
    def get_districts(cls, city_id: str) -> List[str]:
        info = cls.CITIES.get(city_id)
        if not info:
            return [cls.ALL_DISTRICTS_LABEL]
        return [cls.ALL_DISTRICTS_LABEL] + info.districts.copy()

    @classmethod
    def get_city_display_list(cls) -> List[str]:
        return [f"{city_id} | {info.name_zh}" for city_id, info in cls.CITIES.items()]


TaiwanMetadata.load_metadata()
