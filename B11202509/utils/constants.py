# YouBike Routing Optimization System - Constants
# UI Constants
WINDOW_TITLE = "Hệ thống Tối ưu hóa Điều phối YouBike (MVP)"
WINDOW_SIZE = "1200x800"
CONTROL_PANEL_WIDTH = 350

# UI Labels (Vietnamese)
LBL_CONTROL_PANEL = "Bảng Điều khiển"
LBL_REGION_SELECT = "Chọn Khu vực"
LBL_FLEET_CONFIG = "Cấu hình Đội xe (Sức tải)"
LBL_FLEET_UNIT = "Đơn vị: chiếc (cách nhau bởi dấu phẩy)"
LBL_FETCH_DATA = "Lấy Dữ liệu TDX"
LBL_OPTIMIZE = "Tối ưu hóa Lộ trình"
LBL_CLEAR_MAP = "Xóa Bản đồ"
LBL_LOGS = "Nhật ký Hệ thống"
LBL_VEHICLE_SELECT = "Hiển thị Xe"
LBL_ALL_VEHICLES = "Tất cả"

# Region Coordinates (lat, lon)

# Region Coordinates (lat, lon)
REGION_COORDS = {
    "Taipei": (25.0330, 121.5654),
    "NewTaipei": (25.0120, 121.4657),
    "Taoyuan": (24.9936, 121.3010),
    "Taichung": (24.1477, 120.6736),
    "Tainan": (22.9997, 120.2270),
    "Kaohsiung": (22.6273, 120.3014),
    "Hsinchu": (24.8138, 120.9675)
}

# Map Constants
DEFAULT_LAT = 25.0330  # Taipei City
DEFAULT_LON = 121.5654
DEFAULT_ZOOM = 13

# Station Classification Colors
COLOR_OVERFLOW = "purple"  # > 80%
COLOR_HUNGRY = "red"      # < 20%
COLOR_SAFE = "gray"       # 40% - 60%
COLOR_UNKNOWN = "black"

# Demand Logic Notation (FIXED)
# demand > 0 : lacks bikes (deliver)
# demand < 0 : overflow (pickup)

# Refresh Constants
AUTO_REFRESH_INTERVAL = 300000  # 5 minutes in ms
