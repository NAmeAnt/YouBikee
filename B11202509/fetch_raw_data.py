import requests
import json
import time

# TDX Credentials (Replace with your actual keys if available)
CLIENT_ID = None 
CLIENT_SECRET = None

def get_token():
    if not CLIENT_ID or not CLIENT_SECRET:
        return None
    auth_url = "https://tdx.transportdata.tw/auth/realms/TDXConnect/protocol/openid-connect/token"
    data = {
        "content-type": "application/x-www-form-urlencoded",
        "grant_type": "client_credentials",
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET
    }
    try:
        response = requests.post(auth_url, data=data)
        response.raise_for_status()
        return response.json().get("access_token")
    except:
        return None

def fetch_raw_data(city="Taipei"):
    token = get_token()
    if not token:
        print("No API keys found. Generating Mock Data for Audit...")
        return [
            {"StationUID": "MOCK_001", "StationName": "台北101", "BikesCapacity": 30, "AvailableReturnBikes": 28},
            {"StationUID": "MOCK_002", "StationName": "信義區公所", "BikesCapacity": 20, "AvailableReturnBikes": 2},
            {"StationUID": "MOCK_003", "StationName": "國父紀念館", "BikesCapacity": 40, "AvailableReturnBikes": 20},
            {"StationUID": "MOCK_004", "StationName": "台北市政府", "BikesCapacity": 50, "AvailableReturnBikes": 45},
            {"StationUID": "MOCK_005", "StationName": "松山文創園區", "BikesCapacity": 25, "AvailableReturnBikes": 3},
            {"StationUID": "MOCK_006", "StationName": "捷運市政府站", "BikesCapacity": 60, "AvailableReturnBikes": 30},
        ]

    headers = {"authorization": f"Bearer {token}"}
    try:
        info_url = f"https://tdx.transportdata.tw/api/basic/v2/Bike/Station/City/{city}"
        avail_url = f"https://tdx.transportdata.tw/api/basic/v2/Bike/Availability/City/{city}"
        info_res = requests.get(info_url, headers=headers).json()
        avail_res = requests.get(avail_url, headers=headers).json()
        
        avail_dict = {a['StationUID']: a for a in avail_res}
        merged = []
        for info in info_res:
            uid = info['StationUID']
            if uid in avail_dict:
                merged.append({
                    "StationUID": uid,
                    "StationName": info['StationName']['Zh_tw'],
                    "BikesCapacity": info['BikesCapacity'],
                    "AvailableReturnBikes": avail_dict[uid]['AvailableReturnBikes']
                })
        return merged
    except Exception as e:
        print(f"Error: {e}")
        return []

def save_to_txt(data):
    with open("tdx_raw_data.txt", "w", encoding="utf-8") as f:
        f.write("=== YouBike 站點原始資料稽核表 ===\n")
        f.write(f"輸出時間: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n")
        f.write(f"{'UID':<15} {'站點名稱':<20} {'總容量':<10} {'現有車輛':<10} {'佔用率':<10} {'預期分類':<10}\n")
        f.write("-" * 80 + "\n")
        
        for s in data:
            cap = s['BikesCapacity']
            avail = s['AvailableReturnBikes']
            ratio = avail / cap if cap > 0 else 0
            
            rank = "正常 (Safe)"
            if ratio > 0.8: rank = "爆車 (Overflow)"
            elif ratio < 0.2: rank = "缺車 (Hungry)"
            
            ratio_str = f"{ratio:.2%}"
            f.write(f"{s['StationUID']:<15} {s['StationName']:<20} {cap:<10} {avail:<10} {ratio_str:<10} {rank:<10}\n")
    
    print("檔案已生成: tdx_raw_data.txt")

if __name__ == "__main__":
    data = fetch_raw_data()
    save_to_txt(data)
