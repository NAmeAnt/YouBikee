import tkinter as tk
from tkinter import ttk, messagebox
from ui.map_manager import MapManager
from utils.constants import (
    WINDOW_TITLE, WINDOW_SIZE, CONTROL_PANEL_WIDTH, AUTO_REFRESH_INTERVAL,
    LBL_CONTROL_PANEL, LBL_REGION_SELECT, LBL_FLEET_CONFIG, LBL_FLEET_UNIT,
    LBL_FETCH_DATA, LBL_OPTIMIZE, LBL_CLEAR_MAP, LBL_LOGS, REGION_COORDS,
    LBL_VEHICLE_SELECT, LBL_ALL_VEHICLES
)
from utils.logger import setup_logger, TkinterLogHandler

from data.fetch_tdx import TDXClient
from data.preprocess import preprocess_stations, filter_optimization_stations
from routing.haversine import create_distance_matrix
from routing.vrp_solver import VRPSolver

class Dashboard:
    def __init__(self, root):
        self.root = root
        self.root.title(WINDOW_TITLE)
        self.root.geometry(WINDOW_SIZE)
        
        self.logger = setup_logger()
        self.tdx_client = TDXClient()
        self.stations = []
        self.optimized_routes = []
        self.routing_stations = [] # To store current optimized set
        
        self._setup_layout()
        self._setup_control_panel()
        self._setup_map()
        self._setup_logging_ui()
        
        self.root.after(AUTO_REFRESH_INTERVAL, self.auto_refresh)

    def _setup_layout(self):
        self.paned_window = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        self.paned_window.pack(fill=tk.BOTH, expand=True)
        self.control_frame = ttk.Frame(self.paned_window, width=CONTROL_PANEL_WIDTH)
        self.map_frame = ttk.Frame(self.paned_window)
        self.paned_window.add(self.control_frame, weight=1)
        self.paned_window.add(self.map_frame, weight=3)

    def _setup_control_panel(self):
        ttk.Label(self.control_frame, text=LBL_CONTROL_PANEL, font=("Arial", 14, "bold")).pack(pady=10)
        
        # Region
        region_frame = ttk.LabelFrame(self.control_frame, text=LBL_REGION_SELECT)
        region_frame.pack(fill=tk.X, padx=10, pady=5)
        self.region_var = tk.StringVar()
        self.region_combo = ttk.Combobox(region_frame, textvariable=self.region_var, state="readonly")
        self.region_combo['values'] = ("Taipei", "NewTaipei", "Taoyuan", "Taichung", "Tainan", "Kaohsiung", "Hsinchu")
        self.region_combo.current(0)
        self.region_combo.pack(fill=tk.X, padx=5, pady=5)
        self.region_combo.bind("<<ComboboxSelected>>", self.on_region_change)
        
        # Fleet
        fleet_frame = ttk.LabelFrame(self.control_frame, text=LBL_FLEET_CONFIG)
        fleet_frame.pack(fill=tk.X, padx=10, pady=5)
        self.fleet_entry = ttk.Entry(fleet_frame)
        self.fleet_entry.insert(0, "15, 10, 20")
        self.fleet_entry.pack(fill=tk.X, padx=5, pady=5)
        ttk.Label(fleet_frame, text=LBL_FLEET_UNIT, font=("Arial", 8, "italic")).pack(padx=5)
        
        # Vehicle Filter (Focus Mode)
        filter_frame = ttk.LabelFrame(self.control_frame, text=LBL_VEHICLE_SELECT)
        filter_frame.pack(fill=tk.X, padx=10, pady=5)
        self.filter_var = tk.StringVar(value=LBL_ALL_VEHICLES)
        self.filter_combo = ttk.Combobox(filter_frame, textvariable=self.filter_var, state="readonly")
        self.filter_combo['values'] = (LBL_ALL_VEHICLES)
        self.filter_combo.pack(fill=tk.X, padx=5, pady=5)
        self.filter_combo.bind("<<ComboboxSelected>>", self.on_filter_change)

        # Buttons
        self.fetch_btn = ttk.Button(self.control_frame, text=LBL_FETCH_DATA, command=self.on_fetch)
        self.fetch_btn.pack(fill=tk.X, padx=10, pady=5)
        self.optimize_btn = ttk.Button(self.control_frame, text=LBL_OPTIMIZE, command=self.on_optimize)
        self.optimize_btn.pack(fill=tk.X, padx=10, pady=5)
        ttk.Button(self.control_frame, text=LBL_CLEAR_MAP, command=self.on_clear).pack(fill=tk.X, padx=10, pady=5)

    def _setup_map(self):
        self.map_manager = MapManager(self.map_frame)

    def _setup_logging_ui(self):
        log_frame = ttk.LabelFrame(self.control_frame, text=LBL_LOGS)
        log_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        self.log_text = tk.Text(log_frame, height=10, state='disabled', font=("Consolas", 9))
        self.log_text.pack(fill=tk.BOTH, expand=True)
        self.logger.addHandler(TkinterLogHandler(self.log_text))
        self.logger.info("Hệ thống đã sẵn sàng.")

    def on_region_change(self, event=None):
        region = self.region_var.get()
        self.logger.info(f"Đã chuyển sang khu vực: {region}")
        if region in REGION_COORDS:
            lat, lon = REGION_COORDS[region]
            self.map_manager.map_widget.set_position(lat, lon)
        self.on_clear()
        self.stations = []

    def on_fetch(self):
        region = self.region_var.get()
        self.logger.info(f"Đang lấy dữ liệu thời gian thực cho {region}...")
        
        if region in REGION_COORDS:
            lat, lon = REGION_COORDS[region]
            self.map_manager.map_widget.set_position(lat, lon)
            
        raw_data = self.tdx_client.fetch_station_data(city=region)
        self.stations = preprocess_stations(raw_data)
        self.logger.info(f"Đã lấy {len(self.stations)} trạm.")
        self._update_map_markers()

    def _update_map_markers(self):
        stations_to_display = [s for s in self.stations if s['status'] != "Safe"]
        self.map_manager.update_markers(stations_to_display)
        self.logger.info(f"Đã hiển thị {len(stations_to_display)} trạm cần điều phối.")

    def on_optimize(self):
        if not self.stations:
            messagebox.showwarning("Cảnh báo", "Vui lòng lấy dữ liệu trước!")
            return
        try:
            capacities = [int(x.strip()) for x in self.fleet_entry.get().split(",")]
        except ValueError:
            messagebox.showerror("Lỗi", "Định dạng sức tải đội xe không hợp lệ!")
            return

        opt_stations = filter_optimization_stations(self.stations)
        if not opt_stations:
            self.logger.info("Không có trạm nào cần điều phối.")
            return

        # Virtual Depot: Centroid of all target stations
        avg_lat = sum(s['lat'] for s in opt_stations) / len(opt_stations)
        avg_lon = sum(s['lon'] for s in opt_stations) / len(opt_stations)
        depot = {"uid": "DEPOT", "name": "Trung tâm Điều phối", "lat": avg_lat, "lon": avg_lon, "demand": 0, "color": "black", "status": "Depot"}
        
        self.routing_stations = [depot] + opt_stations
        dist_matrix = create_distance_matrix(self.routing_stations)
        
        solver = VRPSolver(self.routing_stations, capacities)
        routes = solver.solve(dist_matrix)
        
        if routes:
            self.optimized_routes = routes
            # Update filter dropdown
            v_list = [LBL_ALL_VEHICLES] + [f"Xe {r['vehicle']}" for r in routes]
            self.filter_combo['values'] = v_list
            self.filter_combo.current(0)
            
            self.logger.info(f"Đã tìm thấy {len(routes)} lộ trình tối ưu.")
            self._draw_all_routes()
        else:
            self.logger.error("Không tìm thấy giải pháp khả thi.")

    def _draw_all_routes(self, filter_id=None):
        self.map_manager.clear_overlays()
        colors = ["blue", "green", "orange", "red", "purple"]
        visited_info = {}

        for i, r in enumerate(self.optimized_routes):
            v_id = str(r['vehicle'])
            if filter_id and filter_id != v_id:
                continue
                
            color = colors[i % len(colors)]
            path = []
            self.logger.info(f"--- Danh sách nhiệm vụ Xe {v_id} (Tải trọng {r['capacity']}) ---")
            
            for seq, node_idx in enumerate(r['nodes']):
                s = self.routing_stations[node_idx]
                path.append((s['lat'], s['lon']))
                if s['uid'] != "DEPOT":
                    task = f"【Thả {s['demand']} chiếc】" if s['demand'] > 0 else f"【Thu {abs(s['demand'])} chiếc】"
                    label = f"Chặng {seq}"
                    if s['uid'] in visited_info:
                        visited_info[s['uid']]['label'] += f", {label}"
                    else:
                        visited_info[s['uid']] = {'label': label, 'task': task}
                    self.logger.info(f" {label}: {s['name']} -> {task}")
            self.map_manager.draw_route(path, color=color, name=f"Xe {v_id}", vehicle_id=v_id)

        # Redraw markers
        stations_to_display = []
        for s in self.stations:
            if s['status'] != "Safe":
                if s['uid'] in visited_info:
                    s['display_name'] = f"[{visited_info[s['uid']]['label']}]\n{s['name']}\n{visited_info[s['uid']]['task']}"
                else:
                    s['display_name'] = s['name']
                stations_to_display.append(s)
        
        # Add Depot
        depot = self.routing_stations[0]
        depot['display_name'] = "【XUẤT PHÁT】\nTrung tâm Điều phối"
        stations_to_display.append(depot)
        self.map_manager.update_markers(stations_to_display)

    def on_filter_change(self, event=None):
        val = self.filter_var.get()
        if val == LBL_ALL_VEHICLES:
            self._draw_all_routes()
        else:
            v_id = val.split(" ")[-1]
            self._draw_all_routes(filter_id=v_id)

    def on_clear(self):
        self.map_manager.clear_overlays()
        self.filter_combo['values'] = (LBL_ALL_VEHICLES)
        self.filter_combo.current(0)
        self.logger.info("Đã xóa dữ liệu trên bản đồ.")

    def auto_refresh(self):
        self.on_fetch()
        self.root.after(AUTO_REFRESH_INTERVAL, self.auto_refresh)
