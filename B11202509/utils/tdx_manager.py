import json
import os
import sys
from datetime import datetime
import threading


def safe_print(message):
    try:
        print(message)
    except UnicodeEncodeError:
        encoding = sys.stdout.encoding or "utf-8"
        safe_message = str(message).encode(encoding, errors="backslashreplace").decode(encoding, errors="replace")
        print(safe_message)


class TDXDataManager:
    """
    Data validation and cache layer.

    Cache filenames are intentionally based on city_code only, for example:
    data/cache/HsinchuCounty.json
    """
    _lock = threading.Lock()

    def __init__(self, cache_dir="data/cache"):
        self.cache_dir = cache_dir
        os.makedirs(self.cache_dir, exist_ok=True)

    def cache_filename(self, city_code):
        return f"{city_code}.json"

    def cache_path(self, city_code):
        return os.path.join(self.cache_dir, self.cache_filename(city_code))

    def legacy_cache_path(self, city_code):
        return os.path.join(self.cache_dir, f"{city_code}_cache.json")

    def validate_tdx_data(self, raw_data) -> bool:
        if raw_data is None or not isinstance(raw_data, list):
            safe_print("資料驗證錯誤: 資料格式無效（應為列表）。")
            return False

        if len(raw_data) == 0:
            return True

        sample = raw_data[0]
        required_fields = ["StationUID", "AvailableRentBikes", "AvailableReturnBikes", "UpdateTime"]

        for field in required_fields:
            if field not in sample:
                safe_print(f"資料驗證錯誤: TDX API 缺少核心欄位 '{field}'。")
                return False

        safe_print("資料驗證成功: TDX API 結構正確。")
        return True

    def save_to_cache(self, city_code, valid_data, display_name=None):
        cache_path = self.cache_path(city_code)
        cache_payload = {
            "metadata": {
                "last_sync_timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "total_stations": len(valid_data),
                "data_source": "TDX Production Live API",
                "city_code": city_code,
                "display_name": display_name or city_code,
                "cache_filename": self.cache_filename(city_code),
            },
            "data": valid_data,
        }

        with self._lock:
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump(cache_payload, f, ensure_ascii=False, indent=2)
        safe_print(f"本地快取已更新: {cache_path}")

    def load_cached_data(self, city_code, display_name=None):
        cache_path = self.cache_path(city_code)
        legacy_path = self.legacy_cache_path(city_code)
        used_legacy_cache = False

        if not os.path.exists(cache_path):
            if os.path.exists(legacy_path):
                cache_path = legacy_path
                used_legacy_cache = True
            else:
                safe_print(f"本地快取不存在，改用線上同步: {display_name or city_code}")
                return None

        with self._lock:
            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    cache_file = json.load(f)
                timestamp = cache_file.get("metadata", {}).get("last_sync_timestamp", "未知")
                safe_print(f"已成功讀取 {city_code} 本地快取 - 同步時間: {timestamp}")
                data = cache_file["data"]
            except Exception as e:
                safe_print(f"讀取快取失敗 {city_code}: {e}")
                return None

        if used_legacy_cache:
            self.save_to_cache(city_code, data, display_name)

        return data
