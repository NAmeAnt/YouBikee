import requests
import time
import math
from core.models import Station
from utils.tdx_manager import TDXDataManager, safe_print
from utils.metadata import TaiwanMetadata

class TDXService:
    def __init__(self, client_id=None, client_secret=None):
        self.client_id = client_id
        self.client_secret = client_secret
        self.access_token = None
        self.token_expires = 0
        self.cache_manager = TDXDataManager()

    def _get_token(self):
        if time.time() < self.token_expires:
            return self.access_token

        if not self.client_id or not self.client_secret:
            return None

        auth_url = "https://tdx.transportdata.tw/auth/realms/TDXConnect/protocol/openid-connect/token"
        headers = {"content-type": "application/x-www-form-urlencoded"}
        data = {
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_secret": self.client_secret
        }
        
        try:
            response = requests.post(auth_url, headers=headers, data=data, timeout=15)
            if response.status_code != 200:
                return None
                
            res_data = response.json()
            self.access_token = res_data.get("access_token")
            self.token_expires = time.time() + res_data.get("expires_in", 3600) - 60
            return self.access_token
        except Exception:
            return None

    def _city_info(self, city_code):
        return TaiwanMetadata.CITIES.get(city_code)

    def _display_name(self, city_code):
        city_info = self._city_info(city_code)
        return city_info.display_name if city_info and city_info.display_name else city_code

    def _api_city(self, city_code):
        city_info = self._city_info(city_code)
        return city_info.api_city if city_info and city_info.api_city else city_code

    def fetch_stations(self, city="Taipei", district_list=None):
        city_code = city
        display_name = self._display_name(city_code)
        api_city = self._api_city(city_code)

        cached = self.cache_manager.load_cached_data(city_code, display_name)
        if cached is not None:
            return self._process_combined_data(cached, city_code)

        token = self._get_token()
        if not token:
            safe_print(f"警告: 本地快取不存在且線上同步失敗: {display_name}")
            return []

        headers = {"authorization": f"Bearer {token}"}
        try:
            info_url = f"https://tdx.transportdata.tw/api/basic/v2/Bike/Station/City/{api_city}?%24format=JSON"
            avail_url = f"https://tdx.transportdata.tw/api/basic/v2/Bike/Availability/City/{api_city}?%24format=JSON"

            info_res = requests.get(info_url, headers=headers, timeout=15)
            avail_res = requests.get(avail_url, headers=headers, timeout=15)

            if info_res.status_code != 200 or avail_res.status_code != 200:
                safe_print(
                    f"警告: 本地快取不存在且線上同步失敗: {display_name} "
                    f"(HTTP {info_res.status_code}/{avail_res.status_code})"
                )
                return []

            info_data = info_res.json()
            avail_data = avail_res.json()

            combined_data = self._merge_raw_data(city_code, info_data, avail_data)

            if self.cache_manager.validate_tdx_data(combined_data):
                self.cache_manager.save_to_cache(city_code, combined_data, display_name)
                safe_print(f"同步完成: {display_name}")
                return self._process_combined_data(combined_data, city_code)

            safe_print(f"警告: 本地快取不存在且線上同步失敗: {display_name} (資料驗證失敗)")
            return []

        except Exception as e:
            safe_print(f"警告: 本地快取不存在且線上同步失敗: {display_name} ({e})")
            return []

    def _localized_text(self, value, default=""):
        if isinstance(value, dict):
            return value.get("Zh_tw") or value.get("En") or default
        return value or default

    def _strip_district_suffix(self, value):
        text = str(value or "").strip()
        for suffix in ("District", "City", "Township", "Town", "區", "市", "鎮", "鄉"):
            if text.endswith(suffix):
                return text[:-len(suffix)].strip()
        return text

    def _district_terms(self, city, district):
        terms = {district}
        stripped = self._strip_district_suffix(district)
        if len(stripped) > 1:
            terms.add(stripped)

        center = TaiwanMetadata.DISTRICT_COORDS.get(city, {}).get(district)
        if center:
            for alias, alias_center in TaiwanMetadata.DISTRICT_COORDS.get(city, {}).items():
                if alias == TaiwanMetadata.ALL_DISTRICTS_LABEL or tuple(alias_center) != tuple(center):
                    continue
                terms.add(alias)
                alias_stripped = self._strip_district_suffix(alias)
                if len(alias_stripped) > 1:
                    terms.add(alias_stripped)
        return terms

    def _nearest_district_by_position(self, city, lat, lng):
        if lat in (None, 0) or lng in (None, 0):
            return ""

        city_info = TaiwanMetadata.CITIES.get(city)
        if not city_info:
            return ""

        try:
            lat = float(lat)
            lng = float(lng)
        except (TypeError, ValueError):
            return ""

        best_district = ""
        best_distance = float("inf")
        lng_scale = math.cos(math.radians(lat))
        for district in city_info.districts:
            center = TaiwanMetadata.DISTRICT_COORDS.get(city, {}).get(district)
            if not center:
                continue
            d_lat = lat - center[0]
            d_lng = (lng - center[1]) * lng_scale
            distance = d_lat * d_lat + d_lng * d_lng
            if distance < best_distance:
                best_distance = distance
                best_district = district

        return best_district

    def _infer_district(self, city, station_name="", address="", lat=None, lng=None, raw_area=""):
        if raw_area:
            return raw_area

        city_info = TaiwanMetadata.CITIES.get(city)
        if not city_info:
            return ""

        text = " ".join(str(part) for part in (station_name, address) if part)
        text_lower = text.lower()
        for district in city_info.districts:
            for term in self._district_terms(city, district):
                if term and (term in text or term.lower() in text_lower):
                    return district

        return self._nearest_district_by_position(city, lat, lng)

    def _merge_raw_data(self, city, info_list, avail_list):
        """
        Combines Station Info and Availability into a unified flat dictionary list.
        """
        avail_dict = {a['StationUID']: a for a in avail_list}
        combined = []
        for info in info_list:
            uid = info['StationUID']
            if uid in avail_dict:
                avail = avail_dict[uid]
                station_name = self._localized_text(info.get('StationName'), uid)
                station_name_en = info.get('StationName', {}).get('En', "") if isinstance(info.get('StationName'), dict) else ""
                station_address = self._localized_text(info.get('StationAddress'), "")
                station_address_en = info.get('StationAddress', {}).get('En', "") if isinstance(info.get('StationAddress'), dict) else ""
                lat = info.get('StationPosition', {}).get('PositionLat', 0)
                lng = info.get('StationPosition', {}).get('PositionLon', 0)
                raw_area = info.get('sarea', '') or info.get('District', '') or info.get('TownName', '')
                district = self._infer_district(city, station_name, station_address, lat, lng, raw_area)
                merged = {
                    "StationUID": uid,
                    "StationID": info.get('StationID', avail.get('StationID', '')),
                    "StationName": station_name,
                    "StationNameEn": station_name_en,
                    "StationAddress": station_address,
                    "StationAddressEn": station_address_en,
                    "PositionLat": lat,
                    "PositionLon": lng,
                    "BikesCapacity": info.get('BikesCapacity', 0),
                    "AvailableRentBikes": avail.get('AvailableRentBikes', 0),
                    "AvailableReturnBikes": avail.get('AvailableReturnBikes', 0),
                    "UpdateTime": avail.get('UpdateTime', ""),
                    "ServiceStatus": avail.get('ServiceStatus', 1),
                    "ServiceType": avail.get('ServiceType', info.get('ServiceType')),
                    "AvailableRentBikesDetail": avail.get('AvailableRentBikesDetail', {}),
                    "sarea": district,
                    "District": district
                }
                combined.append(merged)
        return combined

    def _process_combined_data(self, combined_list, city=None):
        """
        Instantiates Station models from the validated JSON cache.
        """
        stations = []
        for item in combined_list:
            district = (
                item.get('District')
                or item.get('sarea')
                or self._infer_district(
                    city,
                    item.get('StationName', ''),
                    item.get('StationAddress', ''),
                    item.get('PositionLat'),
                    item.get('PositionLon')
                )
            )
            s = Station(
                station_id=item['StationUID'],
                name=item['StationName'],
                lat=item['PositionLat'],
                lng=item['PositionLon'],
                capacity=item['BikesCapacity'],
                current_bikes=item.get('AvailableRentBikes', 0),
                service_status=item.get('ServiceStatus', 1),
                district=district
            )
            s.calculate_urgency()
            stations.append(s)
        return stations

    def _fallback_to_cache_or_empty(self, city, district_list):
        """
        Failsafe mechanism: Tries disk cache first. If both cache and online
        data are unavailable, return an empty list.
        """
        display_name = self._display_name(city)
        cached = self.cache_manager.load_cached_data(city, display_name)
        if cached is not None:
            return self._process_combined_data(cached, city)
        safe_print(f"警告: 本地快取不存在且線上同步失敗: {display_name}")
        return []

