import requests
import time
import random
from utils.constants import COLOR_OVERFLOW, COLOR_HUNGRY, COLOR_SAFE, COLOR_UNKNOWN

class TDXClient:
    def __init__(self, client_id=None, client_secret=None):
        self.client_id = client_id
        self.client_secret = client_secret
        self.access_token = None
        self.token_expires = 0

    def get_token(self):
        if time.time() < self.token_expires:
            return self.access_token

        auth_url = "https://tdx.transportdata.tw/auth/realms/TDXConnect/protocol/openid-connect/token"
        data = {
            "content-type": "application/x-www-form-urlencoded",
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_secret": self.client_secret
        }
        
        try:
            response = requests.post(auth_url, data=data)
            response.raise_for_status()
            res_data = response.json()
            self.access_token = res_data.get("access_token")
            self.token_expires = time.time() + res_data.get("expires_in", 3600) - 60
            return self.access_token
        except Exception as e:
            print(f"Error getting TDX token: {e}")
            return None

    def fetch_station_data(self, city="Taipei"):
        # For MVP, we combine Station and Availability
        token = self.get_token()
        data = []
        if not token:
            data = self.get_mock_data(city)
        else:
            headers = {"authorization": f"Bearer {token}"}
            try:
                # Station Info
                info_url = f"https://tdx.transportdata.tw/api/basic/v2/Bike/Station/City/{city}"
                # Availability Info
                avail_url = f"https://tdx.transportdata.tw/api/basic/v2/Bike/Availability/City/{city}"
                
                info_res = requests.get(info_url, headers=headers)
                avail_res = requests.get(avail_url, headers=headers)
                
                info_res.raise_for_status()
                avail_res.raise_for_status()
                
                data = self._merge_data(info_res.json(), avail_res.json())
            except Exception as e:
                print(f"Error fetching TDX data: {e}")
                data = self.get_mock_data(city)
        
        # Save raw data to file for user auditing
        import json
        with open("debug_raw_data.json", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
            
        return data

    def _merge_data(self, info_list, avail_list):
        # Create a dict for quick lookup
        avail_dict = {a['StationUID']: a for a in avail_list}
        merged = []
        for info in info_list:
            uid = info['StationUID']
            if uid in avail_dict:
                avail = avail_dict[uid]
                merged.append({
                    "uid": uid,
                    "name": info['StationName']['Zh_tw'],
                    "lat": info['StationPosition']['PositionLat'],
                    "lon": info['StationPosition']['PositionLon'],
                    "capacity": info['BikesCapacity'],
                    "available_bikes": avail['AvailableReturnBikes'],
                    "available_spaces": avail['AvailableRentBikes'] # Note: TDX field naming can be confusing
                })
        return merged

    def get_mock_data(self, city="Taipei"):
        # Fallback for when no API key is provided or API fails
        from utils.constants import REGION_COORDS
        base_lat, base_lon = REGION_COORDS.get(city, (25.0330, 121.5654))
        
        stations = []
        # Generate 6-10 random stations around the center
        num_stations = random.randint(6, 10)
        
        for i in range(num_stations):
            # Random offset within ~1.5km
            offset_lat = random.uniform(-0.015, 0.015)
            offset_lon = random.uniform(-0.015, 0.015)
            capacity = random.choice([20, 30, 40, 50, 60])
            
            # Randomly distribute demand
            # Hungry, Overflow, or Safe
            rand_type = random.random()
            if rand_type < 0.4: # Hungry
                available = random.randint(0, int(capacity * 0.15))
            elif rand_type < 0.8: # Overflow
                available = random.randint(int(capacity * 0.85), capacity)
            else: # Safe
                available = random.randint(int(capacity * 0.45), int(capacity * 0.55))
            
            stations.append({
                "uid": f"MOCK_{city}_{i:03d}",
                "name": f"{city} 站點 {i+1}",
                "lat": base_lat + offset_lat,
                "lon": base_lon + offset_lon,
                "capacity": capacity,
                "available_bikes": available,
                "available_spaces": capacity - available
            })
        return stations
