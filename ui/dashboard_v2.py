import customtkinter as ctk
import threading
import time
import csv
import os
import tkinter.ttk as ttk
import math
import concurrent.futures
from datetime import datetime
from dotenv import load_dotenv

from services.tdx_service import TDXService
from core.engine import DispatchEngine
from routing.simulations import apply_station_task_effect
from ui.map_component import TacticalMap
from ui.components.vehicle_card import LogisticsVehicleCard
from utils.logger import SystemLogger
from utils.metadata import TaiwanMetadata
from utils.station_display import station_display_name

load_dotenv()

APP_VERSION = "v10.15"
EMERGENCY_LOW_BIKES = 2
EMERGENCY_HIGH_RATIO = 0.9
MAP_FOCUS_ZOOM = 15
MIN_SMOOTH_PAN_ZOOM = 15
MAX_SMOOTH_PAN_ZOOM = 18
MAX_SMOOTH_PAN_DISTANCE_KM = 3.0
SMOOTH_PAN_STEPS = 10
SMOOTH_PAN_INTERVAL_MS = 20

ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")

def get_dispatch_workload(station):
    workload_fn = getattr(station, "dispatch_workload", None)
    if callable(workload_fn):
        return max(0, workload_fn())

    state = getattr(station, "operation_state", "SAFE")
    if state == "DROP_OFF":
        return max(0, getattr(station, "ideal_bikes", 0) - getattr(station, "current_bikes", 0))
    if state == "PICK_UP":
        return max(0, getattr(station, "current_bikes", 0) - getattr(station, "ideal_bikes", 0))
    return 0

class LogWindow(ctk.CTkToplevel):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.title("系統運行日誌 - 結構化檢視")
        self.geometry("800x500")
        
        style = ttk.Style()
        style.theme_use("default")
        style.configure("Treeview", background="#0d0d0d", foreground="#39FF14", fieldbackground="#0d0d0d", font=("Consolas", 10))
        style.map("Treeview", background=[('selected', '#1F51FF')])
        
        self.tree = ttk.Treeview(self, columns=("Time", "Type", "Message"), show="headings")
        self.tree.heading("Time", text="時間")
        self.tree.heading("Type", text="類型")
        self.tree.heading("Message", text="詳情")
        self.tree.column("Time", width=100, anchor="center")
        self.tree.column("Type", width=80, anchor="center")
        self.tree.column("Message", width=550, anchor="w")
        self.tree.pack(fill="both", expand=True, padx=10, pady=10)
        
        self.attributes("-topmost", True)
        self.focus_force()

    def log(self, msg, level="INFO"):
        ts = datetime.now().strftime("%H:%M:%S")
        self.tree.insert("", 0, values=(ts, level, msg))

class DispatchController:
    def __init__(self, tdx_service, logger):
        self.tdx_service = tdx_service
        self.logger = logger
        self.master_data_pool = []
        self.city_index = {} # 🎯 [V10.14]: O(1) City station lookup
        self.snapshot_time = "尚未同步"
        self.current_city = "Taipei"
        self.is_syncing = False
        self.is_solving = False
        self.solve_generation = 0 # 🎯 [V10.14]: Solve Race Condition Protection
        self.pending_solve_request = None
        self.vehicles = []

    def _parse_capacity_pattern(self, fleet_config):
        capacities = []
        for raw_value in str(fleet_config or "").split(","):
            value = raw_value.strip()
            if value.isdigit() and int(value) > 0:
                capacities.append(int(value))
        return capacities or [30]

    def _build_auto_fleet(self, total_demand, fleet_config):
        from core.models import Vehicle

        if total_demand <= 0:
            return [], 0

        capacity_pattern = self._parse_capacity_pattern(fleet_config)
        avg_capacity = sum(capacity_pattern) / len(capacity_pattern)
        active_count = max(1, math.ceil(total_demand / (avg_capacity * 1.5)))
        total_count = max(active_count, math.ceil(active_count * 1.2))
        vehicles = [
            Vehicle(f"車_{i+1}", capacity_pattern[i % len(capacity_pattern)])
            for i in range(total_count)
        ]
        return vehicles, active_count

    def _audit_station_uid(self, station):
        return getattr(station, "station_id", getattr(station, "StationUID", ""))

    def _audit_station_name(self, station):
        try:
            return station_display_name(station, max_chars=18)
        except Exception:
            return str(getattr(station, "name", self._audit_station_uid(station)))

    def _log_coverage_audit(self, dispatch_targets, total_demand, vehicles):
        allocated_by_station = {}
        total_allocated_qty = 0
        route_task_count = 0

        for vehicle in vehicles or []:
            tasks = getattr(vehicle, "route_tasks", None) or getattr(vehicle, "task_log", []) or []
            for task in tasks:
                if not isinstance(task, dict):
                    continue
                qty = max(0, int(task.get("qty", task.get("amount", 0)) or 0))
                if qty <= 0:
                    continue
                route_task_count += 1
                total_allocated_qty += qty
                station = task.get("station_ref")
                if station is None:
                    continue
                uid = self._audit_station_uid(station)
                allocated_by_station[uid] = allocated_by_station.get(uid, 0) + qty

        uncovered = [
            station for station in (dispatch_targets or [])
            if get_dispatch_workload(station) > 0
            and allocated_by_station.get(self._audit_station_uid(station), 0) <= 0
        ]
        coverage_pct = (total_allocated_qty / total_demand * 100.0) if total_demand > 0 else 100.0
        self.logger.info(
            "[COVERAGE AUDIT] "
            f"target_stations={len(dispatch_targets or [])}, "
            f"total_demand={total_demand}, "
            f"allocated_qty={total_allocated_qty}, "
            f"coverage={coverage_pct:.1f}%, "
            f"unallocated_stations={len(uncovered)}, "
            f"vehicle_route_tasks={route_task_count}"
        )
        if uncovered:
            preview = ", ".join(
                f"{self._audit_station_name(station)}({get_dispatch_workload(station)})"
                for station in uncovered[:25]
            )
            more = "" if len(uncovered) <= 25 else f", ... +{len(uncovered) - 25}"
            self.logger.warning(f"[COVERAGE AUDIT] unallocated_station_list={preview}{more}")

    def global_sync(self, status_callback, progress_callback, ui_sync_callback, main_thread_callback):
        if self.is_syncing: return
        self.is_syncing = True
        
        def run():
            try:
                main_thread_callback(0, lambda: status_callback("啟動全台並行數據同步...", "TASK"))
                cities = list(TaiwanMetadata.CITIES.keys())
                new_pool = []
                new_index = {}
                total = len(cities)
                
                with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
                    future_to_city = {
                        executor.submit(self.tdx_service.fetch_stations, cid): cid 
                        for cid in cities
                    }
                    completed = 0
                    for future in concurrent.futures.as_completed(future_to_city):
                        cid = future_to_city[future]
                        try:
                            city_data = future.result()
                            for s in city_data: s.city_tag = cid
                            new_pool.extend(city_data)
                            new_index[cid] = city_data # 🎯 Build index
                            main_thread_callback(0, lambda n=TaiwanMetadata.CITIES[cid].name_zh: status_callback(f"同步完成: {n}", "INFO"))
                        except Exception as e:
                            self.logger.error(f"❌ 城市同步失敗 {cid}: {e}")
                        completed += 1
                        main_thread_callback(0, lambda p=completed/total: progress_callback(p))
                
                self.master_data_pool = new_pool
                self.city_index = new_index
                self.snapshot_time = datetime.now().strftime("%H:%M:%S")
                self.is_syncing = False 
                main_thread_callback(0, ui_sync_callback)
            except Exception as e:
                self.logger.error(f"⚠️ 全域同步異常: {e}")
                self.is_syncing = False
                main_thread_callback(0, ui_sync_callback)
        
        threading.Thread(target=run, daemon=True).start()

    def solve_dispatch(self, filtered_stations, fleet_config, ui_sync_callback, main_thread_callback):
        if self.is_solving:
            self.pending_solve_request = (filtered_stations, fleet_config, ui_sync_callback, main_thread_callback)
            return

        # 🎯 [V10.14]: Increment solve generation
        self.solve_generation += 1
        current_solve_gen = self.solve_generation
        self.is_solving = True
        
        def run():
            try:
                dispatch_targets = [
                    s for s in filtered_stations
                    if get_dispatch_workload(s) > 0
                ]
                total_demand = sum(get_dispatch_workload(s) for s in dispatch_targets)
                new_vehicles, k_active = self._build_auto_fleet(total_demand, fleet_config)
                
                if k_active > 0:
                    active_vehicles = new_vehicles[:k_active]
                    engine = DispatchEngine(dispatch_targets, active_vehicles)
                    engine.run_clustering()
                    engine.solve_routing()
                    for v in active_vehicles:
                        v.calculate_actual_exchanges()
                        if not engine.validate_route(v, getattr(v, "route_tasks", getattr(v, "task_log", []))):
                            self.logger.error(f"路線驗證失敗，已排除: {v.vehicle_id}")
                            reset_route = getattr(v, "_set_standby", None)
                            if callable(reset_route):
                                reset_route()
                
                for v in new_vehicles[k_active:]:
                    v.calculate_actual_exchanges()

                self._log_coverage_audit(dispatch_targets, total_demand, new_vehicles)
                
                self.vehicles = new_vehicles
                pending_request = self.pending_solve_request
                self.pending_solve_request = None
                self.is_solving = False
                # 🎯 Check generation before UI callback
                main_thread_callback(0, lambda: ui_sync_callback(filtered_stations, new_vehicles, current_solve_gen))
                if pending_request:
                    main_thread_callback(0, lambda req=pending_request: self.solve_dispatch(*req))
            except Exception as e:
                self.logger.error(f"Solve Error: {e}")
                
                fallback_fleet = []
                from core.models import Vehicle
                caps = self._parse_capacity_pattern(fleet_config)
                for i, cap in enumerate(caps or [30]):
                    v = Vehicle(f"車_{i+1}", cap)
                    v.task_log = [{"station": "⚠️ 系統降級", "action": "任務完成", "amount": 0}]
                    v.next_task = v.task_log[0]
                    fallback_fleet.append(v)
                
                self.vehicles = fallback_fleet
                pending_request = self.pending_solve_request
                self.pending_solve_request = None
                self.is_solving = False
                main_thread_callback(0, lambda: ui_sync_callback(filtered_stations, fallback_fleet, current_solve_gen))
                if pending_request:
                    main_thread_callback(0, lambda req=pending_request: self.solve_dispatch(*req))
        threading.Thread(target=run, daemon=True).start()


class DashboardV2(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(f"YouBike 補車路線任務模擬 {APP_VERSION}")
        self.geometry("1550x980")
        
        self.logger = SystemLogger.get_logger()
        self.tdx_service = TDXService(os.getenv("TDX_CLIENT_ID"), os.getenv("TDX_CLIENT_SECRET"))
        self.controller = DispatchController(self.tdx_service, self.logger)
        
        self.current_filtered_stations = []
        self.log_window = None
        self.selected_vehicle_id = None
        self.render_generation = 0 
        self.current_display_stations = []
        self.current_routes_map = {}
        self.current_rendered_vehicles = []
        self.vehicle_card_widgets = {}
        self.vehicle_card_filter = "有任務"
        self.vehicle_card_filter_buttons = {}
        self.assigned_task_qty_by_station = {}
        self.assigned_task_by_station = {}
        self.audit_row_station_refs = {}
        self._force_station_marker_replace = False
        self._last_station_label_state = None
        self.vehicle_detail_panel = None
        self.vehicle_detail_empty_frame = None
        self.vehicle_detail_empty_label = None
        self.vehicle_detail_empty_hint_label = None
        self.vehicle_detail_content_frame = None
        self.vehicle_detail_info_frame = None
        self.vehicle_detail_vehicle_id = None
        self.vehicle_detail_labels = {}
        self.vehicle_detail_status_badge = None
        self.vehicle_detail_action_frame = None
        self.vehicle_detail_prev_btn = None
        self.vehicle_detail_next_btn = None
        self.audit_mode = "站點監控"
        self.audit_mode_buttons = {}
        self.left_panel_active_tab = "操作說明"
        self.left_panel_tab_buttons = {}
        self.left_panel_tab_frames = {}
        self.fleet_strip_frame = None
        self.fleet_filter_buttons = {}
        self.summary_labels = {}
        self.sync_status_label = None
        self.layer_menu_button = None
        self.layer_popover = None
        self.settings_popover = None
        self.fleet_entry = ctk.StringVar(value="30")
        self.smooth_pan_var = ctk.BooleanVar(value=False)
        self.smooth_pan_checkbox = None
        self.map_pan_job = None
        self.vehicle_section_count_label = None
        self.dispatch_needed_label = None
        self.vehicle_capacity_entry = None
        self.task_workspace_count_label = None
        self.workbench_frame = None
        self.task_workbench_panel = None
        self.unified_task_panel = None
        self.layer_filter_vars = {
            "投放": ctk.BooleanVar(value=True),
            "回收": ctk.BooleanVar(value=True),
            "平衡": ctk.BooleanVar(value=False),
            "維護": ctk.BooleanVar(value=False),
            "模擬車": ctk.BooleanVar(value=True),
            "路線": ctk.BooleanVar(value=True),
        }
        self.layer_filter_checkboxes = {}
        self.gap_filter_var = ctk.StringVar(value="全部")
        self.current_area_stations = []
        self.dispatch_station_ids_set = set()
        self.display_station_ids_set = set()
        
        self._setup_ui()
        # [V10.11]: Mouse binding removed to prevent race conditions.
        
        # Initial Dropdown Sync
        self._on_city_changed("Taipei | 臺北市")
        self.after(1000, self._on_sync_clicked)

    def _setup_ui(self):
        self.grid_rowconfigure(0, weight=0)
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, minsize=350, weight=0)
        self.grid_columnconfigure(1, weight=1)

        self._build_toolbar()
        self._build_left_panel()
        self._build_right_panes()

    def _build_toolbar(self):
        self.toolbar = ctk.CTkFrame(self, height=78, corner_radius=0, fg_color="#0F1115")
        self.toolbar.grid(row=0, column=0, columnspan=2, sticky="new")
        self.toolbar.grid_propagate(False)
        self.toolbar.grid_columnconfigure(0, weight=1)
        self.toolbar.grid_columnconfigure(1, minsize=280, weight=0)
        self.toolbar.grid_columnconfigure(2, minsize=118, weight=0)
        self.toolbar.grid_rowconfigure(0, weight=1)

        filter_section = ctk.CTkFrame(self.toolbar, fg_color="#171A21", corner_radius=10, border_width=1, border_color="#2B3036")
        filter_section.grid(row=0, column=0, sticky="ew", padx=(12, 8), pady=12)
        filter_section.grid_columnconfigure(12, weight=1)
        ctk.CTkLabel(filter_section, text="篩選區", font=("Microsoft JhengHei", 12, "bold"), text_color="#0DCAF0").grid(row=0, column=0, padx=(12, 8), pady=10)
        ctk.CTkLabel(filter_section, text="城市", font=("Microsoft JhengHei", 11), text_color="#ADB5BD").grid(row=0, column=1, padx=(0, 5), pady=10)

        city_list = TaiwanMetadata.get_city_display_list()
        self.city_menu = ctk.CTkOptionMenu(filter_section, width=132, height=30, values=city_list, command=self._on_city_changed)
        self.city_menu.grid(row=0, column=2, sticky="w", padx=(0, 10), pady=10)

        ctk.CTkLabel(filter_section, text="行政區", font=("Microsoft JhengHei", 11), text_color="#ADB5BD").grid(row=0, column=3, padx=(0, 5), pady=10)

        self.district_menu = ctk.CTkOptionMenu(filter_section, width=150, height=30, values=[], command=self._on_district_changed)
        self.district_menu.grid(row=0, column=4, sticky="w", padx=(0, 10), pady=10)

        ctk.CTkLabel(
            filter_section,
            text="顯示門檻",
            font=("Microsoft JhengHei", 11),
            text_color="#ADB5BD"
        ).grid(row=0, column=5, padx=(0, 5), pady=10)
        self.gap_filter_menu = ctk.CTkOptionMenu(
            filter_section,
            width=108,
            height=30,
            values=["全部", "缺口≥5", "缺口≥10", "僅嚴重站"],
            variable=self.gap_filter_var,
            font=("Microsoft JhengHei", 12, "bold"),
            command=lambda _choice: self._on_render_filter_changed()
        )
        self.gap_filter_menu.grid(row=0, column=6, sticky="w", padx=(0, 8), pady=10)
        self.layer_menu_button = ctk.CTkButton(
            filter_section,
            text="圖層 4 ▾",
            width=86,
            height=30,
            font=("Microsoft JhengHei", 12, "bold"),
            fg_color="#27313D",
            hover_color="#34404D",
            command=self._open_layer_filter_menu
        )
        self.layer_menu_button.grid(row=0, column=7, sticky="w", padx=(0, 8), pady=10)
        self.sync_cam_btn = ctk.CTkButton(
            filter_section,
            text="定位",
            width=58,
            height=30,
            font=("Microsoft JhengHei", 12, "bold"),
            fg_color="#6200EE",
            command=self.execute_sync_matrix
        )
        self.sync_cam_btn.grid(row=0, column=8, sticky="w", padx=(0, 12), pady=10)

        data_section = ctk.CTkFrame(self.toolbar, fg_color="#171A21", corner_radius=10, border_width=1, border_color="#2B3036")
        data_section.grid(row=0, column=1, sticky="ew", padx=(0, 8), pady=12)
        data_section.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(data_section, text="資料區", font=("Microsoft JhengHei", 12, "bold"), text_color="#0DCAF0").grid(row=0, column=0, padx=(12, 8), pady=10)
        self.sync_status_label = ctk.CTkLabel(
            data_section,
            text="● 尚未同步",
            font=("Microsoft JhengHei", 12, "bold"),
            text_color="#FFD43B"
        )
        self.sync_status_label.grid(row=0, column=1, sticky="w", padx=(0, 10), pady=10)
        self.sync_btn = ctk.CTkButton(
            data_section,
            text="同步",
            width=62,
            height=30,
            font=("Microsoft JhengHei", 12, "bold"),
            fg_color="#1F51FF",
            command=self._on_sync_clicked
        )
        self.sync_btn.grid(row=0, column=2, padx=(0, 12), pady=10)

        tools_section = ctk.CTkFrame(self.toolbar, fg_color="#171A21", corner_radius=10, border_width=1, border_color="#2B3036")
        tools_section.grid(row=0, column=2, sticky="e", padx=(0, 12), pady=12)
        ctk.CTkLabel(tools_section, text="工具區", font=("Microsoft JhengHei", 12, "bold"), text_color="#0DCAF0").pack(side="left", padx=(12, 8), pady=10)
        self.settings_btn = ctk.CTkButton(
            tools_section,
            text="⚙ 設定",
            width=78,
            height=30,
            font=("Microsoft JhengHei", 12, "bold"),
            fg_color="#27313D",
            hover_color="#34404D",
            command=self._open_settings_menu
        )
        self.settings_btn.pack(side="left", padx=(0, 12), pady=10)

    def _build_left_panel(self):
        self.left_panel = ctk.CTkFrame(self, corner_radius=0, fg_color="#0F1115")
        self.left_panel.grid(row=1, column=0, sticky="nsew", padx=(5, 3), pady=5)
        self.left_panel.grid_columnconfigure(0, weight=1)
        self.left_panel.grid_rowconfigure(1, weight=1)

        tab_frame = ctk.CTkFrame(
            self.left_panel,
            fg_color="#171A21",
            corner_radius=10,
            border_width=1,
            border_color="#2B3036"
        )
        tab_frame.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 8))
        for column_index in range(3):
            tab_frame.grid_columnconfigure(column_index, weight=1)

        self.left_panel_tab_buttons = {}
        for column_index, tab_name in enumerate(("操作說明", "車輛詳情", "圖例說明")):
            button = ctk.CTkButton(
                tab_frame,
                text=tab_name,
                height=30,
                corner_radius=8,
                font=("Microsoft JhengHei", 12, "bold"),
                command=lambda selected_tab=tab_name: self._set_left_panel_tab(selected_tab)
            )
            button.grid(row=0, column=column_index, sticky="ew", padx=(4 if column_index else 6, 4), pady=5)
            self.left_panel_tab_buttons[tab_name] = button

        self.left_panel_content = ctk.CTkFrame(
            self.left_panel,
            fg_color="#171A21",
            corner_radius=8,
            border_width=1,
            border_color="#2B3036"
        )
        self.left_panel_content.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        self.left_panel_content.grid_columnconfigure(0, weight=1)
        self.left_panel_content.grid_rowconfigure(0, weight=1)

        self.left_panel_tab_frames = {}
        for tab_name in ("操作說明", "車輛詳情", "圖例說明"):
            frame_class = ctk.CTkFrame if tab_name == "車輛詳情" else ctk.CTkScrollableFrame
            frame = frame_class(self.left_panel_content, fg_color="transparent")
            frame.grid_columnconfigure(0, weight=1)
            frame.grid_rowconfigure(0, weight=1)
            self.left_panel_tab_frames[tab_name] = frame

        self._build_operation_help_tab(self.left_panel_tab_frames["操作說明"])
        self._build_left_vehicle_detail_tab(self.left_panel_tab_frames["車輛詳情"])
        self._build_map_legend_tab(self.left_panel_tab_frames["圖例說明"])
        self._set_left_panel_tab("操作說明")

    def _left_section_title(self, master, row, text, color="#0DCAF0"):
        ctk.CTkLabel(
            master,
            text=text,
            font=("Microsoft JhengHei", 14, "bold"),
            text_color=color
        ).grid(row=row, column=0, sticky="w", padx=12, pady=(12 if row == 0 else 16, 6))

    def _left_text(self, master, row, text, color="#DDE2E6", font_size=11, pady=(0, 6)):
        ctk.CTkLabel(
            master,
            text=text,
            anchor="w",
            justify="left",
            wraplength=292,
            font=("Microsoft JhengHei", font_size),
            text_color=color
        ).grid(row=row, column=0, sticky="ew", padx=12, pady=pady)

    def _build_operation_help_tab(self, master):
        self._left_section_title(master, 0, "專案定位")
        self._left_text(
            master,
            1,
            "僅呈現已載入站點資料與路線任務模擬，不顯示未取得的車輛即時狀態。",
            font_size=12,
            pady=(0, 12)
        )
        self._left_section_title(master, 2, "操作提示", color="#ADB5BD")
        tips = (
            "點擊車輛卡片載入路線",
            "點擊地圖站點查看詳情",
            "使用上一站 / 下一站模擬任務進度",
            "在任務工作區切換站點監控與車輛任務",
            "使用篩選區切換城市、行政區與顯示門檻",
        )
        for offset, text in enumerate(tips, start=3):
            self._left_text(master, offset, f"• {text}", pady=(0, 7))

    def _build_left_vehicle_detail_tab(self, master):
        master.grid_columnconfigure(0, weight=1)
        master.grid_rowconfigure(0, weight=1)
        self.vehicle_detail_panel = ctk.CTkFrame(
            master,
            fg_color="transparent",
            corner_radius=0
        )
        self.vehicle_detail_panel.grid(row=0, column=0, sticky="nsew")
        self._build_vehicle_detail_panel()

    def _build_map_legend_tab(self, master):
        self._left_section_title(master, 0, "顏色說明")
        legend_rows = (
            ("●", "#E84545", "投放 / 缺車"),
            ("●", "#F0B429", "回收 / 過剩"),
            ("●", "#9AA5B1", "平衡 / 背景站點"),
            ("●", "#6B7280", "維護 / 不可用站點"),
            ("━", "#00D9FF", "粗青色路線：目前選取車輛路線"),
            ("━", "#58616D", "灰色路線：非當前主路線"),
        )
        for row_index, (symbol, color, text) in enumerate(legend_rows, start=1):
            row = ctk.CTkFrame(master, fg_color="transparent")
            row.grid(row=row_index, column=0, sticky="ew", padx=12, pady=(0, 7))
            row.grid_columnconfigure(1, weight=1)
            ctk.CTkLabel(
                row,
                text=symbol,
                width=22,
                font=("Microsoft JhengHei", 16, "bold"),
                text_color=color
            ).grid(row=0, column=0, sticky="w")
            ctk.CTkLabel(
                row,
                text=text,
                anchor="w",
                font=("Microsoft JhengHei", 11),
                text_color="#DDE2E6"
            ).grid(row=0, column=1, sticky="ew")

        start_row = len(legend_rows) + 1
        self._left_section_title(master, start_row, "地圖符號說明", color="#ADB5BD")
        symbol_rows = (
            "① ② ③ ... = 路線順序",
            "🚚 閃爍標記 = 目前所在站",
            "↗ → ↘ = 路線方向",
            "▶ = 下一站",
        )
        for offset, text in enumerate(symbol_rows, start=start_row + 1):
            self._left_text(master, offset, f"• {text}", pady=(0, 7))

    def _set_left_panel_tab(self, tab_name):
        if tab_name not in self.left_panel_tab_frames:
            return
        self.left_panel_active_tab = tab_name
        for name, frame in self.left_panel_tab_frames.items():
            if name == tab_name:
                frame.grid(row=0, column=0, sticky="nsew")
            else:
                frame.grid_forget()
        for name, button in self.left_panel_tab_buttons.items():
            active = name == tab_name
            button.configure(
                fg_color="#0DCAF0" if active else "transparent",
                hover_color="#0AA2C0" if active else "#212631",
                text_color="#F8F9FA" if active else "#ADB5BD"
            )
        if tab_name == "車輛詳情":
            vehicle = self._find_vehicle(self.selected_vehicle_id)
            if vehicle and self._vehicle_route_tasks(vehicle):
                self._update_vehicle_detail_panel(vehicle)
            else:
                self._show_vehicle_detail_empty()

    def _layer_filter_items(self):
        return [
            ("投放", "🔴 缺車/投放"),
            ("回收", "🟡 過剩/回收"),
            ("平衡", "⚪ 平衡"),
            ("維護", "⚪ 維護"),
            ("模擬車", "🚚 模擬車"),
            ("路線", "路線"),
        ]

    def _position_popover(self, popover, anchor_widget):
        popover.update_idletasks()
        x = anchor_widget.winfo_rootx()
        y = anchor_widget.winfo_rooty() + anchor_widget.winfo_height() + 6
        popover.geometry(f"+{x}+{y}")

    def _update_layer_button_text(self):
        if not self.layer_menu_button:
            return
        active_count = sum(1 for var in self.layer_filter_vars.values() if var.get())
        self.layer_menu_button.configure(text=f"圖層 {active_count} ▾")

    def _open_layer_filter_menu(self):
        if self.layer_popover and self.layer_popover.winfo_exists() and self.layer_popover.winfo_viewable():
            self.layer_popover.withdraw()
            return

        if not self.layer_popover or not self.layer_popover.winfo_exists():
            self.layer_popover = ctk.CTkToplevel(self)
            self.layer_popover.title("圖層篩選")
            self.layer_popover.geometry("230x245")
            self.layer_popover.attributes("-topmost", True)
            self.layer_popover.protocol("WM_DELETE_WINDOW", self.layer_popover.withdraw)

            body = ctk.CTkFrame(self.layer_popover, fg_color="#171A21", corner_radius=8, border_width=1, border_color="#2B3036")
            body.pack(fill="both", expand=True, padx=10, pady=10)
            body.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                body,
                text="圖層篩選",
                font=("Microsoft JhengHei", 13, "bold"),
                text_color="#0DCAF0"
            ).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 6))
            self.layer_filter_checkboxes = {}
            for row_index, (key, label) in enumerate(self._layer_filter_items(), start=1):
                checkbox = ctk.CTkCheckBox(
                    body,
                    text=label,
                    variable=self.layer_filter_vars[key],
                    command=self._on_render_filter_changed,
                    font=("Microsoft JhengHei", 12),
                    checkbox_width=16,
                    checkbox_height=16,
                    text_color="#E0E0E0"
                )
                checkbox.grid(row=row_index, column=0, sticky="w", padx=12, pady=(0, 7))
                self.layer_filter_checkboxes[key] = checkbox

        self._refresh_layer_counts()
        self.layer_popover.deiconify()
        self.layer_popover.lift()
        self._position_popover(self.layer_popover, self.layer_menu_button)

    def _open_settings_menu(self):
        if self.settings_popover and self.settings_popover.winfo_exists() and self.settings_popover.winfo_viewable():
            self.settings_popover.withdraw()
            return

        if not self.settings_popover or not self.settings_popover.winfo_exists():
            self.settings_popover = ctk.CTkToplevel(self)
            self.settings_popover.title("設定")
            self.settings_popover.geometry("230x310")
            self.settings_popover.attributes("-topmost", True)
            self.settings_popover.protocol("WM_DELETE_WINDOW", self.settings_popover.withdraw)

            body = ctk.CTkFrame(self.settings_popover, fg_color="#171A21", corner_radius=8, border_width=1, border_color="#2B3036")
            body.pack(fill="both", expand=True, padx=10, pady=10)
            body.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                body,
                text="工具區",
                font=("Microsoft JhengHei", 13, "bold"),
                text_color="#0DCAF0"
            ).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 8))

            ctk.CTkButton(
                body,
                text="分析中心",
                height=30,
                font=("Microsoft JhengHei", 12, "bold"),
                fg_color="#0B7285",
                hover_color="#0C8599",
                command=lambda: (self.settings_popover.withdraw(), self._open_dispatch_analysis_center())
            ).grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 8))
            ctk.CTkButton(
                body,
                text="日誌",
                height=30,
                font=("Microsoft JhengHei", 12, "bold"),
                fg_color="#495057",
                hover_color="#5C6670",
                command=lambda: (self.settings_popover.withdraw(), self._toggle_logs())
            ).grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 8))

            self.smooth_pan_checkbox = ctk.CTkCheckBox(
                body,
                text="移動動畫：關",
                variable=self.smooth_pan_var,
                command=self._on_smooth_pan_toggled,
                font=("Microsoft JhengHei", 12),
                checkbox_width=16,
                checkbox_height=16,
                text_color="#DDE2E6"
            )
            self.smooth_pan_checkbox.grid(row=3, column=0, sticky="w", padx=12, pady=(0, 10))
            self._update_smooth_pan_label()

            for row_index, label in enumerate(("主題：即將推出", "圖標 / 標記樣式：即將推出", "其他工具：即將推出"), start=4):
                ctk.CTkButton(
                    body,
                    text=label,
                    height=30,
                    font=("Microsoft JhengHei", 12),
                    fg_color="#212631",
                    text_color="#6C757D",
                    state="disabled"
                ).grid(row=row_index, column=0, sticky="ew", padx=12, pady=(0, 8 if row_index < 6 else 12))

        self.settings_popover.deiconify()
        self.settings_popover.lift()
        self._position_popover(self.settings_popover, self.settings_btn)

    def _update_smooth_pan_label(self):
        if self.smooth_pan_checkbox:
            state_text = "開" if self.smooth_pan_var.get() else "關"
            self.smooth_pan_checkbox.configure(text=f"移動動畫：{state_text}")

    def _on_smooth_pan_toggled(self):
        self._update_smooth_pan_label()
        if not self.smooth_pan_var.get():
            self._cancel_smooth_pan()

    def _set_sync_progress(self, progress):
        pct = max(0, min(100, int(round(float(progress or 0) * 100))))
        if self.sync_status_label:
            self.sync_status_label.configure(text=f"● 同步中 {pct}%", text_color="#FFD43B")

    def _set_sync_result(self, ok):
        if not self.sync_status_label:
            return
        if ok:
            self.sync_status_label.configure(text=f"● 已同步 {self.controller.snapshot_time}", text_color="#20C997")
            return
        failed_at = datetime.now().strftime("%H:%M:%S")
        self.sync_status_label.configure(text=f"● 同步失敗 {failed_at}", text_color="#E74C3C")

    def _build_unified_task_panel(self):
        self.unified_task_panel.grid_columnconfigure(0, weight=1)
        self.unified_task_panel.grid_rowconfigure(1, weight=1)

        task_header = ctk.CTkFrame(self.unified_task_panel, fg_color="transparent")
        task_header.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 6))
        task_header.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            task_header,
            text="任務工作區",
            font=("Microsoft JhengHei", 14, "bold"),
            text_color="#FFD700"
        ).grid(row=0, column=0, sticky="w")
        self.task_workspace_count_label = ctk.CTkLabel(
            task_header,
            text="站點任務：0　嚴重站：0",
            font=("Microsoft JhengHei", 12, "bold"),
            text_color="#ADB5BD"
        )
        self.task_workspace_count_label.grid(row=0, column=1, sticky="w", padx=(12, 8))

        mode_frame = ctk.CTkFrame(
            task_header,
            fg_color="#0F1115",
            corner_radius=10,
            border_width=1,
            border_color="#2B3036"
        )
        mode_frame.grid(row=0, column=2, sticky="e")
        self.audit_mode_buttons = {}
        for mode in ("站點監控", "車輛任務"):
            button = ctk.CTkButton(
                mode_frame,
                text=mode,
                width=90,
                height=30,
                corner_radius=8,
                font=("Microsoft JhengHei", 12, "bold"),
                command=lambda selected_mode=mode: self._set_audit_mode(selected_mode)
            )
            button.pack(side="left", padx=2, pady=2)
            self.audit_mode_buttons[mode] = button

        style = ttk.Style()
        style.theme_use("default")
        style.configure(
            "Dispatch.Treeview",
            background="#0F1115",
            foreground="#E9ECEF",
            fieldbackground="#0F1115",
            rowheight=31,
            font=("Microsoft JhengHei", 10)
        )
        style.configure(
            "Dispatch.Treeview.Heading",
            background="#27313D",
            foreground="#F8F9FA",
            font=("Microsoft JhengHei", 11, "bold"),
            padding=(8, 5)
        )
        style.map("Dispatch.Treeview", background=[("selected", "#1F51FF")])

        table_frame = ctk.CTkFrame(self.unified_task_panel, fg_color="transparent")
        table_frame.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        table_frame.grid_columnconfigure(0, weight=1)
        table_frame.grid_rowconfigure(0, weight=1)

        self.audit_tree = ttk.Treeview(
            table_frame,
            columns=("Name", "Cap", "Status", "Demand"),
            show="headings",
            height=6,
            style="Dispatch.Treeview"
        )
        self.audit_tree.heading("Name", text="站點名稱")
        self.audit_tree.heading("Cap", text="車輛")
        self.audit_tree.heading("Status", text="任務")
        self.audit_tree.heading("Demand", text="調度量")

        self.audit_tree.column("Name", width=220, minwidth=150, anchor="w", stretch=True)
        self.audit_tree.column("Cap", width=92, minwidth=70, anchor="center", stretch=False)
        self.audit_tree.column("Status", width=105, minwidth=90, anchor="center", stretch=False)
        self.audit_tree.column("Demand", width=86, minwidth=70, anchor="center", stretch=False)
        self.audit_tree.tag_configure("dropoff", foreground="#FF6B6B", background="#1A1114")
        self.audit_tree.tag_configure("pickup", foreground="#FFD43B", background="#1A1810")
        self.audit_tree.tag_configure("safe", foreground="#8FD6C8", background="#10151C")
        self.audit_tree.tag_configure("offline", foreground="#6C757D", background="#111111")
        self.audit_tree.tag_configure("empty", foreground="#ADB5BD", background="#0F1115")
        self.audit_tree.tag_configure("processed", foreground="#20C997", background="#0F1A16")
        self.audit_tree.tag_configure("current", foreground="#0DCAF0", background="#071A20")
        self.audit_tree.tag_configure("pending", foreground="#ADB5BD", background="#0F1115")
        audit_scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.audit_tree.yview)
        self.audit_tree.configure(yscrollcommand=audit_scrollbar.set)
        self.audit_tree.grid(row=0, column=0, sticky="nsew")
        self.audit_tree.bind("<Double-1>", self._on_task_row_double_click)
        audit_scrollbar.grid(row=0, column=1, sticky="ns", padx=(6, 0))

        self._update_audit_mode_buttons()

    def _build_right_panes(self):
        self.right_container = ctk.CTkFrame(self, fg_color="transparent")
        self.right_container.grid(row=1, column=1, sticky="nsew", padx=5, pady=5)
        self.right_container.grid_rowconfigure(0, weight=1)
        self.right_container.grid_rowconfigure(1, weight=0, minsize=360)
        self.right_container.grid_columnconfigure(0, weight=1)
        self.zone_b = TacticalMap(self.right_container)
        self.zone_b.grid(row=0, column=0, sticky="nsew", pady=(0, 5))
        self._sync_render_filters_to_map()
        self.bottom_dispatch_frame = ctk.CTkFrame(self.right_container, height=360, fg_color="#0F1115", corner_radius=8)
        self.bottom_dispatch_frame.grid(row=1, column=0, sticky="ew")
        self.bottom_dispatch_frame.grid_propagate(False)
        self.bottom_dispatch_frame.grid_rowconfigure(0, weight=0, minsize=140)
        self.bottom_dispatch_frame.grid_rowconfigure(1, weight=1)
        self.bottom_dispatch_frame.grid_columnconfigure(0, weight=1)

        self.fleet_strip_frame = ctk.CTkFrame(self.bottom_dispatch_frame, fg_color="#111116", corner_radius=8)
        self.fleet_strip_frame.grid(row=0, column=0, sticky="nsew", padx=0, pady=(0, 8))
        self.fleet_strip_frame.grid_columnconfigure(0, weight=1)
        self.fleet_strip_frame.grid_rowconfigure(1, weight=1)

        fleet_filter_bar = ctk.CTkFrame(self.fleet_strip_frame, fg_color="transparent")
        fleet_filter_bar.grid(row=0, column=0, sticky="ew", padx=10, pady=(5, 0))
        fleet_filter_bar.grid_columnconfigure(0, weight=1)
        self.vehicle_section_count_label = ctk.CTkLabel(
            fleet_filter_bar,
            text="模擬車：0",
            font=("Microsoft JhengHei", 12, "bold"),
            text_color="#ADB5BD"
        )
        self.vehicle_section_count_label.grid(row=0, column=0, sticky="w")

        capacity_frame = ctk.CTkFrame(fleet_filter_bar, fg_color="transparent")
        capacity_frame.grid(row=0, column=1, sticky="e", padx=(8, 8))
        ctk.CTkLabel(
            capacity_frame,
            text="容量",
            font=("Microsoft JhengHei", 11),
            text_color="#ADB5BD"
        ).pack(side="left", padx=(0, 5))
        self.vehicle_capacity_entry = ctk.CTkEntry(
            capacity_frame,
            height=24,
            width=58,
            justify="center",
            textvariable=self.fleet_entry
        )
        self.vehicle_capacity_entry.pack(side="left", padx=(0, 8))
        self.vehicle_capacity_entry.bind("<Return>", lambda event: self._apply_filters())
        self.vehicle_capacity_entry.bind("<FocusOut>", lambda event: self._apply_filters())
        self.dispatch_needed_label = ctk.CTkLabel(
            capacity_frame,
            text="需派：--",
            font=("Microsoft JhengHei", 11, "bold"),
            text_color="#20C997"
        )
        self.dispatch_needed_label.pack(side="left")

        filter_segment = ctk.CTkFrame(fleet_filter_bar, fg_color="#0F1115", corner_radius=8)
        filter_segment.grid(row=0, column=2, sticky="e")
        self.vehicle_card_filter_buttons = {}
        for mode in ("全部", "有任務", "已完成"):
            button = ctk.CTkButton(
                filter_segment,
                text=mode,
                width=78,
                height=24,
                font=("Microsoft JhengHei", 11, "bold"),
                command=lambda selected_mode=mode: self._set_vehicle_card_filter(selected_mode)
            )
            button.pack(side="left", padx=2, pady=2)
            self.vehicle_card_filter_buttons[mode] = button
        self._update_vehicle_card_filter_buttons()

        self.fleet_scroll = ctk.CTkScrollableFrame(
            self.fleet_strip_frame,
            orientation="horizontal",
            height=112,
            fg_color="#111116"
        )
        self.fleet_scroll.grid(row=1, column=0, sticky="nsew", padx=0, pady=(0, 2))

        self.workbench_frame = ctk.CTkFrame(self.bottom_dispatch_frame, fg_color="transparent")
        self.workbench_frame.grid(row=1, column=0, sticky="nsew")
        self.workbench_frame.grid_columnconfigure(0, weight=1)
        self.workbench_frame.grid_rowconfigure(0, weight=1)

        self.task_workbench_panel = ctk.CTkFrame(
            self.workbench_frame,
            fg_color="#171A21",
            corner_radius=8,
            border_width=1,
            border_color="#2B3036"
        )
        self.task_workbench_panel.grid(row=0, column=0, sticky="nsew")
        self.unified_task_panel = self.task_workbench_panel
        self._build_unified_task_panel()

    def execute_sync_matrix(self):
        try:
            self._log_feed("🔍 偵測地圖中心區域...", "TASK")
            curr_lat, curr_lng = self.zone_b.map_widget.get_position()
            curr_zoom = self.zone_b.map_widget.zoom 
            
            closest_city_id = None
            min_city_dist = float("inf")
            for city_id, info in TaiwanMetadata.CITIES.items():
                dist = math.sqrt((curr_lat - info.coords[0])**2 + (curr_lng - info.coords[1])**2)
                if dist < min_city_dist:
                    min_city_dist = dist
                    closest_city_id = city_id
            
            if not closest_city_id: return
            city_display = f"{closest_city_id} | {TaiwanMetadata.CITIES[closest_city_id].name_zh}"
            if self.city_menu.get() != city_display:
                self.city_menu.set(city_display)
                self.controller.current_city = closest_city_id
                self._update_district_menu(closest_city_id)
            if curr_zoom > 13:
                closest_dist = TaiwanMetadata.ALL_DISTRICTS_LABEL
                min_d_dist = float("inf")
                districts_dict = self._district_camera_candidates(closest_city_id)
                if districts_dict:
                    for d_name, d_coords in districts_dict.items():
                        if d_name == TaiwanMetadata.ALL_DISTRICTS_LABEL:
                            continue
                        dist = math.sqrt((curr_lat - d_coords[0])**2 + (curr_lng - d_coords[1])**2)
                        if dist < min_d_dist:
                            min_d_dist = dist
                            closest_dist = d_name
                if self.district_menu.get() != closest_dist:
                    self.district_menu.set(closest_dist)
                    self._log_feed(f"地圖同步: 偵測到 {closest_dist}", "INFO")
            else:
                self.district_menu.set(TaiwanMetadata.ALL_DISTRICTS_LABEL)
                self._log_feed(f"地圖同步: 偵測到 {TaiwanMetadata.CITIES[closest_city_id].name_zh}", "INFO")
            self._apply_filters()
        except Exception as e:
            self._log_feed(f"同步矩陣出錯: {e}", "WARN")

    def _on_city_changed(self, selected_city_display):
        city_id = selected_city_display.split(" | ")[0]
        self.controller.current_city = city_id
        new_districts = TaiwanMetadata.get_districts(city_id)
        self.district_menu.configure(values=new_districts)
        self.district_menu.set(TaiwanMetadata.ALL_DISTRICTS_LABEL)
        if city_id in TaiwanMetadata.CITIES:
            city_info = TaiwanMetadata.CITIES[city_id]
            self.zone_b.map_widget.set_position(*city_info.coords)
            self.zone_b.map_widget.set_zoom(city_info.default_zoom)
        self._log_feed(f"切換觀察城市: {TaiwanMetadata.CITIES[city_id].name_zh}", "INFO")
        self._apply_filters()

    def _on_district_changed(self, selected_district):
        current_city = self.controller.current_city
        city_coords_map = TaiwanMetadata.DISTRICT_COORDS.get(current_city, {})
        if selected_district in city_coords_map:
            lat, lon = city_coords_map[selected_district]
            self.zone_b.map_widget.set_position(lat, lon)
            if selected_district == TaiwanMetadata.ALL_DISTRICTS_LABEL:
                self.zone_b.map_widget.set_zoom(TaiwanMetadata.CITIES[current_city].default_zoom)
            else: self.zone_b.map_widget.set_zoom(15)
        elif selected_district != TaiwanMetadata.ALL_DISTRICTS_LABEL:
            centroid = self._station_centroid(self._stations_for_district(current_city, selected_district))
            if centroid:
                self.zone_b.map_widget.set_position(*centroid)
                self.zone_b.map_widget.set_zoom(15)
            self._log_feed(f"切換地圖分區: {selected_district}", "INFO")
        self._apply_filters()

    def _district_search_terms(self, district_name):
        local_dist_map = {
            "Da'an": "大安", "Xinyi": "信義", "Zhongzheng": "中正", "Zhongshan": "中山",
            "Wanhua": "萬華", "Datong": "大同", "Songshan": "松山", "Neihu": "內湖",
            "Nangang": "南港", "Shilin": "士林", "Beitou (Guandu)": "北投", "Wenshan": "文山",
            "East District": "東", "North District": "北", "Xiangshan": "香山",
            "Zhubei City": "竹北", "Zhudong": "竹東", "Hukou": "湖口", "Xinpu": "新埔"
        }
        target_zh = local_dist_map.get(district_name, district_name)
        # 🎯 [V10.15.1]: Aggressive suffix stripping to match raw API 'sarea'
        for suffix in ("區", "市", "鎮", "鄉", "District", "City"):
            target_zh = target_zh.replace(suffix, "")
        return target_zh.strip(), district_name.lower()

    def _station_matches_district(self, station, district_name):
        target_zh, target_en = self._district_search_terms(district_name)
        station_name = str(getattr(station, 'name', ''))
        station_district = str(getattr(station, 'district', '')).lower()
        return (
            target_zh in station_name or
            target_en in station_name.lower() or
            target_zh in station_district or
            target_en in station_district
        )

    def _stations_for_district(self, city_id, district_name):
        stations = self.controller.city_index.get(city_id, [])
        if district_name == TaiwanMetadata.ALL_DISTRICTS_LABEL:
            return stations
        return [s for s in stations if self._station_matches_district(s, district_name)]

    def _station_centroid(self, stations):
        valid = [s for s in stations if getattr(s, 'lat', None) is not None and getattr(s, 'lng', None) is not None]
        if not valid:
            return None
        return (
            sum(s.lat for s in valid) / len(valid),
            sum(s.lng for s in valid) / len(valid)
        )

    def _district_camera_candidates(self, city_id):
        display_districts = TaiwanMetadata.get_districts(city_id)
        display_set = set(display_districts)
        candidates = {}

        for d_name, d_coords in TaiwanMetadata.DISTRICT_COORDS.get(city_id, {}).items():
            if d_name != TaiwanMetadata.ALL_DISTRICTS_LABEL and d_name in display_set:
                candidates[d_name] = d_coords

        for district in display_districts:
            if district == TaiwanMetadata.ALL_DISTRICTS_LABEL or district in candidates:
                continue
            centroid = self._station_centroid(self._stations_for_district(city_id, district))
            if centroid:
                candidates[district] = centroid

        return candidates

    def _station_dispatch_workload(self, station):
        return get_dispatch_workload(station)

    def _is_emergency_station(self, station):
        if getattr(station, "service_status", 1) != 1:
            return False
        capacity = max(1, int(getattr(station, "capacity", 0) or 0))
        current = max(0, int(getattr(station, "current_bikes", 0) or 0))
        if self._station_dispatch_workload(station) <= 0:
            return False
        return current <= EMERGENCY_LOW_BIKES or (current / capacity) >= EMERGENCY_HIGH_RATIO

    def _should_show_station_labels(self):
        return False

    def _station_dispatch_label(self, station, workload):
        current = int(getattr(station, "current_bikes", 0) or 0)
        capacity = int(getattr(station, "capacity", 0) or 0)
        if getattr(station, "operation_state", "SAFE") == "DROP_OFF":
            target = min(capacity, current + workload)
            return f"投放 {workload}（{current}→{target}）"
        target = max(0, current - workload)
        return f"回收 {workload}（{current}→{target}）"

    def _route_order_label(self, order_index):
        circled = ["①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩"]
        if 1 <= order_index <= len(circled):
            return circled[order_index - 1]
        return str(order_index)

    def _sync_render_filters_to_map(self):
        if not hasattr(self, "zone_b"):
            return

        gap_choice = self.gap_filter_var.get()
        min_gap = 0
        severe_only = False
        if gap_choice == "缺口≥5":
            min_gap = 5
        elif gap_choice == "缺口≥10":
            min_gap = 10
        elif gap_choice == "僅嚴重站":
            severe_only = True

        self.zone_b.set_filters({
            key: var.get() for key, var in self.layer_filter_vars.items()
        } | {
            "min_gap": min_gap,
            "severe_only": severe_only,
        })

    def _visible_stations_for_render(self, stations):
        self._sync_render_filters_to_map()
        return self.zone_b.filter_stations(
            stations,
            workload_fn=self._station_dispatch_workload,
            emergency_fn=self._is_emergency_station
        )

    def _refresh_layer_counts(self):
        if not hasattr(self, "zone_b"):
            return
        self._sync_render_filters_to_map()
        counts = self.zone_b.count_station_categories(
            self.current_area_stations,
            workload_fn=self._station_dispatch_workload,
            emergency_fn=self._is_emergency_station
        )
        task_vehicle_count = len([v for v in self.current_rendered_vehicles if getattr(v, "route", [])])
        route_count = len(self.current_routes_map)
        labels = {
            "投放": f"🔴 缺車/投放 ({counts['投放']})",
            "回收": f"🟡 過剩/回收 ({counts['回收']})",
            "平衡": f"⚪ 平衡 ({counts['平衡']})",
            "維護": f"⚪ 維護 ({counts['維護']})",
            "模擬車": f"🚚 模擬車 ({task_vehicle_count})",
            "路線": f"路線 ({route_count})",
        }
        self._update_layer_button_text()
        for key, text in labels.items():
            checkbox = self.layer_filter_checkboxes.get(key)
            if checkbox and checkbox.winfo_exists():
                checkbox.configure(text=text)

    def _on_render_filter_changed(self):
        self._update_layer_button_text()
        self._refresh_render_layers()

    def _display_stations_for_map(self, stations):
        return self._visible_stations_for_render(stations)

    def _clear_map_layers_for_pending_render(self):
        if not hasattr(self, "zone_b"):
            return
        self.render_generation += 1
        self.remaining_stations_to_render = []
        self.zone_b.clear_overlays(clear_routes=True)

    def _apply_filters(self, *args):
        # 🎯 [V10.14]: Use O(1) City Index Lookup
        city_id = self.controller.current_city
        filtered = self.controller.city_index.get(city_id, [])
        
        dist_filter = self.district_menu.get()
        
        # 2. Robust Multi-Field District Filter
        if dist_filter != TaiwanMetadata.ALL_DISTRICTS_LABEL:
            filtered = [s for s in filtered if self._station_matches_district(s, dist_filter)]
            
        self.current_area_stations = filtered
        self.current_filtered_stations = filtered
        self._clear_map_layers_for_pending_render()
        self._recalculate_routing()

    def _on_sync_clicked(self):
        self.sync_btn.configure(state="disabled")
        self._set_sync_progress(0)
        self._clear_map_layers_for_pending_render()
        self.controller.global_sync(self._log_feed, self._set_sync_progress, self._render_full_sync, self.after)

    def _render_full_sync(self):
        self.sync_btn.configure(state="normal")
        self._set_sync_result(self.controller.snapshot_time != "尚未同步")
        self._apply_filters()

    def _recalculate_routing(self):
        # 🎯 [V10.14]: The controller now returns current_solve_gen in the callback
        self.controller.solve_dispatch(self.current_filtered_stations, self.fleet_entry.get(), self._render_dispatch_result, self.after)

    def _task_vehicles_for_render(self):
        return [v for v in self.current_rendered_vehicles if getattr(v, "route", [])]

    def _clear_audit_table(self):
        self.audit_row_station_refs.clear()
        for item in self.audit_tree.get_children():
            self.audit_tree.delete(item)

    def _update_audit_mode_buttons(self):
        for mode, button in self.audit_mode_buttons.items():
            active = mode == self.audit_mode
            button.configure(
                fg_color="#0DCAF0" if active else "transparent",
                hover_color="#0AA2C0" if active else "#212631",
                text_color="#F8F9FA" if active else "#ADB5BD"
            )
        if hasattr(self, "audit_tree"):
            self.audit_tree.heading("Status", text="任務")
        self._update_task_workspace_header()

    def _set_audit_mode(self, mode, refresh=True):
        if mode not in ("站點監控", "車輛任務"):
            return
        self.audit_mode = mode
        self._update_audit_mode_buttons()
        if not refresh or not hasattr(self, "audit_tree"):
            return

        if mode == "車輛任務":
            vehicle = self._find_vehicle(self.selected_vehicle_id)
            self._clear_audit_table()
            if vehicle and self._vehicle_route_tasks(vehicle):
                self._focus_vehicle_map(vehicle)
                self._update_vehicle_detail_panel(vehicle)
            else:
                self.audit_tree.insert("", "end", values=("請先選擇車輛", "-", "• 無", "-"), tags=("empty",))
            return

        self._restore_full_map_view()

    def _station_uid(self, station):
        if hasattr(self, "zone_b"):
            return self.zone_b.station_uid(station)
        return getattr(station, "station_id", getattr(station, "StationUID", ""))

    def _vehicle_route_tasks(self, vehicle):
        tasks = getattr(vehicle, "route_tasks", None)
        if tasks is not None:
            return tasks
        return getattr(vehicle, "task_log", []) or []

    def _task_station(self, task):
        station = task.get("station_ref") if isinstance(task, dict) else None
        return station

    def _task_qty(self, task):
        if not isinstance(task, dict):
            return 0
        return max(0, int(task.get("qty", task.get("amount", 0)) or 0))

    def _task_action(self, task):
        if not isinstance(task, dict):
            return "已完成"
        return task.get("action") or ("回收" if task.get("type") == "PICK_UP" else "投放" if task.get("type") == "DROP_OFF" else "已完成")

    def _task_status_text(self, task):
        action = self._task_action(task)
        qty = self._task_qty(task)
        return f"{action} {qty}" if qty > 0 and action != "已完成" else action

    def _task_marker_category(self, task):
        action = self._task_action(task)
        task_type = task.get("type") if isinstance(task, dict) else None
        if action == "投放" or task_type == "DROP_OFF":
            return "投放"
        if action == "回收" or task_type == "PICK_UP":
            return "回收"
        return None

    def _station_assigned_qty(self, station):
        return self.assigned_task_qty_by_station.get(self._station_uid(station), 0)

    def _station_display_qty(self, station, route_task=None):
        task_qty = self._task_qty(route_task) if route_task else self._station_assigned_qty(station)
        workload = self._station_dispatch_workload(station)
        return task_qty if task_qty > 0 else workload

    def _station_monitor_sort_key(self, station):
        return self._station_display_qty(station)

    def _rebuild_assigned_task_index(self, vehicles):
        self.assigned_task_qty_by_station = {}
        self.assigned_task_by_station = {}
        for vehicle in vehicles or []:
            for task in self._vehicle_route_tasks(vehicle):
                station = self._task_station(task)
                if station is None:
                    continue
                uid = self._station_uid(station)
                qty = self._task_qty(task)
                self.assigned_task_qty_by_station[uid] = self.assigned_task_qty_by_station.get(uid, 0) + qty
                self.assigned_task_by_station.setdefault(uid, task)

    def _render_vehicle_task_table(self, vehicle):
        tasks = self._vehicle_route_tasks(vehicle)
        progress_index = self._vehicle_route_index(vehicle)
        if not tasks:
            self.audit_tree.insert("", "end", values=("目前無路線任務", vehicle.vehicle_id, "• 無", "-"), tags=("empty",))
            return

        for task_index, task in enumerate(tasks):
            station = self._task_station(task)
            if station is None:
                continue
            if self._task_action(task) in ("投放", "回收") and self._task_qty(task) <= 0:
                continue

            if task_index < progress_index:
                status_text = "✓ 已處理"
                row_tag = "processed"
            elif task_index == progress_index:
                status_text = "● 任務中"
                row_tag = "current"
            else:
                status_text = "○ 待處理"
                row_tag = "pending"

            task_text = self._task_status_text(task)
            values = (
                station_display_name(station, max_chars=12),
                vehicle.vehicle_id,
                status_text,
                task_text,
            )
            item_id = self.audit_tree.insert("", "end", values=values, tags=(row_tag,))
            self.audit_row_station_refs[item_id] = station

    def _vehicle_card_counts(self, vehicles=None):
        vehicle_list = list(vehicles if vehicles is not None else (self.current_rendered_vehicles or []))
        completed = sum(1 for vehicle in vehicle_list if self._vehicle_route_complete(vehicle))
        active = sum(
            1 for vehicle in vehicle_list
            if self._vehicle_route_tasks(vehicle) and not self._vehicle_route_complete(vehicle)
        )
        return {
            "全部": len(vehicle_list),
            "有任務": active,
            "已完成": completed,
        }

    def _update_vehicle_section_header(self, vehicles=None):
        counts = self._vehicle_card_counts(vehicles)
        if self.vehicle_section_count_label:
            self.vehicle_section_count_label.configure(text=f"模擬車：{counts['全部']}")
        if self.dispatch_needed_label:
            self.dispatch_needed_label.configure(text=f"需派：{counts['有任務']} 輛")
        self._update_vehicle_card_filter_buttons(counts)

    def _update_vehicle_card_filter_buttons(self, counts=None):
        counts = counts or self._vehicle_card_counts()
        for mode, button in self.vehicle_card_filter_buttons.items():
            active = mode == self.vehicle_card_filter
            button.configure(
                text=f"{mode}({counts.get(mode, 0)})",
                fg_color="#0D6EFD" if active else "#212631",
                hover_color="#0B5ED7" if active else "#2B3036",
                text_color="#F8F9FA" if active else "#ADB5BD"
            )

    def _set_vehicle_card_filter(self, mode):
        if mode not in ("全部", "有任務", "已完成"):
            return
        self.vehicle_card_filter = mode
        self._update_vehicle_card_filter_buttons()
        self._render_vehicle_cards(self.current_rendered_vehicles or [])

    def _vehicle_route_complete(self, vehicle):
        tasks = self._vehicle_route_tasks(vehicle)
        return bool(tasks) and self._vehicle_route_index(vehicle) >= len(tasks)

    def _vehicle_matches_card_filter(self, vehicle):
        tasks = self._vehicle_route_tasks(vehicle)
        if self.vehicle_card_filter == "全部":
            return True
        if self.vehicle_card_filter == "已完成":
            return self._vehicle_route_complete(vehicle)
        return bool(tasks) and not self._vehicle_route_complete(vehicle)

    def _filtered_vehicle_cards(self, vehicles):
        return [vehicle for vehicle in (vehicles or []) if self._vehicle_matches_card_filter(vehicle)]

    def _render_vehicle_cards(self, vehicles):
        for child in self.fleet_scroll.winfo_children():
            child.destroy()

        self.vehicle_card_widgets = {}
        self._update_vehicle_section_header(vehicles)
        if not self.zone_b.should_render_vehicles():
            ctk.CTkLabel(
                self.fleet_scroll,
                text="模擬車圖層已隱藏",
                font=("Microsoft JhengHei", 12, "bold"),
                text_color="#ADB5BD"
            ).pack(anchor="w", padx=18, pady=12)
            self.selected_vehicle_id = None
            self._show_vehicle_detail_empty()
            return

        visible_vehicles = self._filtered_vehicle_cards(vehicles)
        if visible_vehicles:
            ctk.CTkFrame(self.fleet_scroll, width=12, fg_color="transparent").pack(side="left", fill="y")
            for vehicle in visible_vehicles:
                card = LogisticsVehicleCard(
                    self.fleet_scroll,
                    vehicle,
                    self._on_vehicle_card_clicked,
                    self._on_vehicle_switch_clicked,
                    is_selected=(vehicle.vehicle_id == self.selected_vehicle_id)
                )
                self.vehicle_card_widgets[vehicle.vehicle_id] = card
                card.pack(side="left", padx=8, pady=3)
            ctk.CTkFrame(self.fleet_scroll, width=12, fg_color="transparent").pack(side="left", fill="y")
        else:
            ctk.CTkLabel(
                self.fleet_scroll,
                text="目前沒有路線任務",
                font=("Microsoft JhengHei", 12, "bold"),
                text_color="#ADB5BD"
            ).pack(anchor="w", padx=18, pady=12)
            if not self.selected_vehicle_id:
                self._show_vehicle_detail_empty()

        self.update_idletasks()
        try:
            self.fleet_scroll._canvas.configure(scrollregion=self.fleet_scroll._canvas.bbox("all"))
        except Exception:
            pass

    def _refresh_system_summary(self, station_count, task_vehicle_count, severe_count):
        if not self.summary_labels:
            return
        completed_tasks = sum(self._vehicle_route_index(vehicle) for vehicle in self._task_vehicles_for_render())
        values = {
            "站點": station_count,
            "模擬車": task_vehicle_count,
            "嚴重站": severe_count,
            "已完成任務": completed_tasks,
        }
        for key, value in values.items():
            label = self.summary_labels.get(key)
            if label:
                label.configure(text=str(value))

    def _refresh_system_summary_from_current(self):
        visible_stations = self.current_display_stations or []
        task_vehicles = self._task_vehicles_for_render()
        severe_count = len([station for station in visible_stations if self._is_emergency_station(station)])
        self._refresh_system_summary(len(visible_stations), len(task_vehicles), severe_count)

    def _update_task_workspace_header(self):
        if not self.task_workspace_count_label:
            return

        if self.audit_mode == "車輛任務":
            vehicle = self._find_vehicle(self.selected_vehicle_id)
            tasks = self._vehicle_route_tasks(vehicle) if vehicle else []
            if not vehicle or not tasks:
                self.task_workspace_count_label.configure(text="請先選擇車輛", text_color="#ADB5BD")
                return
            total = len(tasks)
            processed = self._vehicle_route_index(vehicle)
            pending = max(0, total - processed)
            self.task_workspace_count_label.configure(
                text=f"{vehicle.vehicle_id}：{total}站　已處理：{processed}　待處理：{pending}",
                text_color="#DDE2E6"
            )
            return

        visible_stations = self.current_display_stations or []
        severe_count = len([station for station in visible_stations if self._is_emergency_station(station)])
        self.task_workspace_count_label.configure(
            text=f"站點任務：{len(visible_stations)}　嚴重站：{severe_count}",
            text_color="#DDE2E6"
        )

    def _refresh_render_layers(self, full_redraw=False):
        if not hasattr(self, "zone_b"):
            return

        self._sync_render_filters_to_map()
        self.render_generation += 1
        current_gen = self.render_generation

        task_vehicles = self._task_vehicles_for_render()
        visible_stations = self._visible_stations_for_render(self.current_area_stations)
        visible_routes = self.current_routes_map if self.zone_b.should_render_routes() else {}
        self.current_display_stations = visible_stations
        label_state = self._should_show_station_labels()
        self._force_station_marker_replace = (
            self._last_station_label_state is not None
            and self._last_station_label_state != label_state
        )
        self._last_station_label_state = label_state

        if full_redraw:
            self.zone_b.clear_overlays(clear_routes=True)
        else:
            self.zone_b.delete_station_markers_not_in(visible_stations)
        if full_redraw or visible_routes != getattr(self.zone_b, "routes_data", {}):
            self.zone_b.update_map(visible_stations, visible_routes)
        self._clear_audit_table()
        self._refresh_layer_counts()

        total_st = len(visible_stations)
        critical_st = len([station for station in visible_stations if self._is_emergency_station(station)])
        self._refresh_system_summary(total_st, len(task_vehicles), critical_st)
        self._update_task_workspace_header()

        self._render_vehicle_cards(self.current_rendered_vehicles or [])
        selected_vehicle = next((v for v in task_vehicles if v.vehicle_id == self.selected_vehicle_id), None)

        if not self.current_area_stations:
            self.audit_tree.insert("", "end", values=("無 YouBike 基礎設施", "-", "◌ 無", "-"), tags=("empty",))
            self.selected_vehicle_id = None
            self._show_vehicle_detail_empty()
            return

        if not visible_stations and not (selected_vehicle and self.audit_mode == "車輛任務"):
            self.audit_tree.insert("", "end", values=("目前篩選無站點", "-", "• 無", "-"), tags=("empty",))
            if self.selected_vehicle_id and not self.zone_b.should_render_vehicles():
                self.selected_vehicle_id = None
                self._show_vehicle_detail_empty()
            return

        if selected_vehicle and self.zone_b.should_render_vehicles() and self.audit_mode == "車輛任務":
            self._focus_vehicle_map(selected_vehicle, current_gen)
            self._update_vehicle_detail_panel(selected_vehicle)
        elif self.audit_mode == "車輛任務":
            self.audit_tree.insert("", "end", values=("請先選擇車輛", "-", "• 無", "-"), tags=("empty",))
            if self.selected_vehicle_id and not self.zone_b.should_render_vehicles():
                self.selected_vehicle_id = None
                self._show_vehicle_detail_empty()
        else:
            if selected_vehicle and self.zone_b.should_render_vehicles():
                self._update_vehicle_detail_panel(selected_vehicle)
            elif self.selected_vehicle_id:
                self.selected_vehicle_id = None
                self._show_vehicle_detail_empty()
            self.remaining_stations_to_render = sorted(
                visible_stations,
                key=self._station_monitor_sort_key,
                reverse=True
            )
            self._stream_render_marker_chunks(current_gen)

    def _render_dispatch_result(self, stations, vehicles, solve_gen):
        try:
            # 🎯 [V10.14]: Protection against stale solver results
            if solve_gen != self.controller.solve_generation:
                return

            task_vehicles = [vehicle for vehicle in vehicles if getattr(vehicle, "route", [])]
            self.current_area_stations = list(stations or [])
            self.current_filtered_stations = self.current_area_stations
            self.current_routes_map = {vehicle.vehicle_id: vehicle.route for vehicle in task_vehicles}
            self.current_rendered_vehicles = vehicles
            self._rebuild_assigned_task_index(task_vehicles)
            self.dispatch_station_ids_set = {
                getattr(station, 'station_id', '')
                for station in self.current_area_stations
                if self._station_dispatch_workload(station) > 0
            }
            self._refresh_render_layers(full_redraw=True)
        except Exception as e:
            self._log_feed(f"Render Error: {e}", "WARN")

    def _add_station_marker_for_state(self, station, include_audit=True, route_order=None, selected_route=False, route_task=None):
        try:
            u_score = getattr(station, 'urgency_score', 0)
            current_bikes = getattr(station, 'current_bikes', 0)
            capacity = getattr(station, 'capacity', 30)
            workload = self._station_dispatch_workload(station)
            display_qty = self._station_display_qty(station, route_task)
            show_label = bool(selected_route)
            display_name = station_display_name(station, max_chars=6)
            task_category = self._task_marker_category(route_task) if route_task else None
            if task_category:
                marker_style = {
                    "category": task_category,
                    "marker_color_circle": self.zone_b.CATEGORY_COLORS.get(task_category, "#9AA5B1"),
                    "marker_color_outside": self.zone_b.CATEGORY_OUTLINE_COLORS.get(task_category, "#111111"),
                }
            else:
                marker_style = self.zone_b.station_style(station, workload_fn=self._station_dispatch_workload)
            category = marker_style["category"]
            if category in ("投放", "回收") and display_qty <= 0:
                category = "平衡"
                marker_style = {
                    **marker_style,
                    "category": "平衡",
                    "marker_color_circle": "#9AA5B1",
                    "marker_color_outside": "#111111",
                }
            replace_marker = (
                getattr(self, "_force_station_marker_replace", False)
                or selected_route
                or route_order is not None
            )
            marker_outline = "#00FFFF" if selected_route else marker_style["marker_color_outside"]

            if category == "維護":
                marker_text = f"{display_name} 維護中" if show_label else ""
                self.zone_b.add_station_marker(
                    station, text=marker_text,
                    replace=replace_marker,
                    marker_color_circle=marker_style["marker_color_circle"],
                    marker_color_outside=marker_outline,
                    text_color="#95A5A6"
                )
                values = (station_display_name(station, max_chars=12), "-", "◌ 維護", "-")
                row_tag = "offline"
            elif category == "平衡":
                marker_text = f"{self._route_order_label(route_order)} {display_name}" if selected_route and route_order is not None else ""
                self.zone_b.add_station_marker(
                    station, text=marker_text,
                    replace=replace_marker,
                    marker_color_circle=marker_style["marker_color_circle"],
                    marker_color_outside=marker_outline,
                    text_color="#0B1115" if marker_text else "#FFFFFF"
                )
                values = (
                    station_display_name(station, max_chars=12),
                    f"{current_bikes:>2}/{capacity:<2}",
                    "• 平衡",
                    "-" if display_qty <= 0 else f"{display_qty}"
                )
                row_tag = "safe"
            else:
                task_name = category
                label_text = self._station_dispatch_label(station, display_qty)
                if route_order is not None:
                    order_label = self._route_order_label(route_order)
                    marker_text = f"{order_label} {display_name} {task_name}{display_qty}" if selected_route else order_label
                else:
                    marker_text = f"{display_name} {label_text}" if show_label else ""
                self.zone_b.add_station_marker(
                    station, text=marker_text,
                    replace=replace_marker,
                    marker_color_circle=marker_style["marker_color_circle"],
                    marker_color_outside=marker_outline,
                    text_color="#0B1115" if marker_text else "#FFFFFF"
                )
                if category == "投放":
                    status_str = "● 投放"
                    row_tag = "dropoff"
                else:
                    status_str = "○ 回收"
                    row_tag = "pickup"
                values = (station_display_name(station, max_chars=12), f"{current_bikes:>2}/{capacity:<2}", status_str, f"{display_qty}")

            if include_audit:
                item_id = self.audit_tree.insert("", "end", values=values, tags=(row_tag,))
                self.audit_row_station_refs[item_id] = station
        except Exception:
            pass

    def _focus_vehicle_map(self, vehicle, gen_id=None):
        if gen_id is None:
            self.render_generation += 1
            gen_id = self.render_generation
        if gen_id != self.render_generation:
            return

        self.remaining_stations_to_render = []
        self.zone_b.clear_overlays(clear_routes=False)
        if self.zone_b.should_render_routes():
            self.zone_b.routes_data = self.current_routes_map
            self.zone_b.highlight_route(vehicle.vehicle_id)

        if self.audit_mode == "車輛任務":
            self._clear_audit_table()
            self._render_vehicle_task_table(vehicle)
            self._update_task_workspace_header()

        for order_index, task in enumerate(self._vehicle_route_tasks(vehicle), start=1):
            station = self._task_station(task)
            if station is None:
                continue
            self._add_station_marker_for_state(
                station,
                include_audit=False,
                route_order=order_index,
                selected_route=True,
                route_task=task
            )
        self._update_current_station_indicator(vehicle)

    def _restore_full_map_view(self):
        self.render_generation += 1
        current_gen = self.render_generation
        self.remaining_stations_to_render = sorted(
            self.current_display_stations,
            key=self._station_monitor_sort_key,
            reverse=True
        )
        self.zone_b.clear_overlays(clear_routes=False)
        visible_routes = self.current_routes_map if self.zone_b.should_render_routes() else {}
        self.zone_b.update_map(self.current_display_stations, visible_routes)

        self._clear_audit_table()

        self._stream_render_marker_chunks(current_gen)

    def _stream_render_marker_chunks(self, gen_id):
        if gen_id != self.render_generation: return
        if not hasattr(self, 'remaining_stations_to_render') or not self.remaining_stations_to_render:
            self._log_feed("✅ 地圖圖層同步完成！", "INFO")
            return
        
        # 🎯 [V10.15]: High-speed chunking
        current_chunk = []
        for _ in range(min(50, len(self.remaining_stations_to_render))):
            current_chunk.append(self.remaining_stations_to_render.pop(0))
            
        for s in current_chunk:
            self._add_station_marker_for_state(s)
                
        self.after(5, lambda: self._stream_render_marker_chunks(gen_id))

    def _find_vehicle(self, vehicle_id):
        return next((v for v in (self.controller.vehicles or []) if v.vehicle_id == vehicle_id), None)

    def _route_task_vehicles(self):
        return [v for v in (self.controller.vehicles or []) if self._vehicle_route_tasks(v)]

    def _vehicle_route_index(self, vehicle):
        # route_progress_index = 已完成的站點數量
        total = len(self._vehicle_route_tasks(vehicle))
        index = int(getattr(vehicle, "route_progress_index", 0) or 0)
        return max(0, min(index, total))

    def _vehicle_task_at(self, vehicle, index):
        tasks = self._vehicle_route_tasks(vehicle)
        if 0 <= index < len(tasks):
            return tasks[index]
        return None

    def _vehicle_current_load(self, vehicle):
        index = self._vehicle_route_index(vehicle)
        current_load_at = getattr(vehicle, "current_load_at", None)
        if callable(current_load_at):
            return current_load_at(index)

        tasks = self._vehicle_route_tasks(vehicle)
        if not tasks:
            return getattr(vehicle, "load_bikes", 0)
        if index >= len(tasks):
            return tasks[-1].get("load_after", getattr(vehicle, "load_bikes", 0))
        return tasks[index].get("load_before", getattr(vehicle, "load_bikes", 0))

    def _vehicle_initial_load(self, vehicle):
        initial_load = getattr(vehicle, "initial_load", None)
        if callable(initial_load):
            return initial_load()
        return max(0, min(
            int(getattr(vehicle, "initial_load_bikes", 0) or 0),
            int(getattr(vehicle, "max_capacity", 0) or 0)
        ))

    def _segment_distance_km(self, current_station, next_station):
        earth_radius = 6371.0
        lat1, lng1 = math.radians(current_station.lat), math.radians(current_station.lng)
        lat2, lng2 = math.radians(next_station.lat), math.radians(next_station.lng)
        dlat = lat2 - lat1
        dlng = lng2 - lng1
        h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
        return 2 * earth_radius * math.asin(math.sqrt(h))

    def _distance_between_points_km(self, lat1, lng1, lat2, lng2):
        earth_radius = 6371.0
        lat1, lng1 = math.radians(lat1), math.radians(lng1)
        lat2, lng2 = math.radians(lat2), math.radians(lng2)
        dlat = lat2 - lat1
        dlng = lng2 - lng1
        h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
        return 2 * earth_radius * math.asin(math.sqrt(h))

    def _cancel_smooth_pan(self):
        if self.map_pan_job:
            try:
                self.after_cancel(self.map_pan_job)
            except Exception:
                pass
            self.map_pan_job = None

    def _map_full_refresh_running(self):
        return bool(getattr(self, "remaining_stations_to_render", []) or [])

    def _get_current_map_zoom(self):
        get_zoom = getattr(self.zone_b.map_widget, "get_zoom", None)
        try:
            if callable(get_zoom):
                zoom = get_zoom()
            else:
                zoom = getattr(self.zone_b.map_widget, "zoom", None)
            return int(zoom) if zoom is not None else None
        except Exception:
            return None

    def _get_effective_focus_zoom(self):
        current_zoom = self._get_current_map_zoom()
        return current_zoom if current_zoom is not None else MAP_FOCUS_ZOOM

    def _table_focus_smooth_allowed(self, station, focus_zoom):
        if not self.smooth_pan_var.get():
            return False
        if station is None or self._map_full_refresh_running():
            return False
        current_zoom = self._get_current_map_zoom()
        if current_zoom is None:
            return False
        if current_zoom < MIN_SMOOTH_PAN_ZOOM or current_zoom > MAX_SMOOTH_PAN_ZOOM:
            return False
        if focus_zoom < MIN_SMOOTH_PAN_ZOOM or focus_zoom > MAX_SMOOTH_PAN_ZOOM:
            return False

        try:
            center_lat, center_lng = self.zone_b.map_widget.get_position()
            center_distance = self._distance_between_points_km(
                center_lat,
                center_lng,
                station.lat,
                station.lng
            )
        except Exception:
            return False
        return center_distance <= MAX_SMOOTH_PAN_DISTANCE_KM

    def _focus_station_from_table(self, station):
        if station is None or not hasattr(self, "zone_b"):
            return
        current_zoom = self._get_current_map_zoom()
        focus_zoom = current_zoom if current_zoom is not None else MAP_FOCUS_ZOOM

        if self._table_focus_smooth_allowed(station, focus_zoom):
            self._smooth_pan_to_station(station)
            return

        self._cancel_smooth_pan()
        self.zone_b.map_widget.set_position(station.lat, station.lng)
        if current_zoom is None:
            self.zone_b.map_widget.set_zoom(focus_zoom)

    def _on_task_row_double_click(self, event):
        if not hasattr(self, "audit_tree"):
            return
        item_id = self.audit_tree.identify_row(event.y)
        if not item_id:
            selection = self.audit_tree.selection()
            item_id = selection[0] if selection else ""
        station = self.audit_row_station_refs.get(item_id)
        if station is None:
            return
        self._focus_station_from_table(station)

    def _smooth_pan_allowed(self, vehicle, previous_station, target_station, focus_zoom):
        if not self.smooth_pan_var.get():
            return False
        if not vehicle or vehicle.vehicle_id != self.selected_vehicle_id:
            return False
        if previous_station is None or target_station is None:
            return False
        route = getattr(vehicle, "route", []) or []
        if previous_station not in route or target_station not in route:
            return False
        current_zoom = int(getattr(self.zone_b.map_widget, "zoom", 0) or 0)
        if current_zoom < MIN_SMOOTH_PAN_ZOOM or current_zoom > MAX_SMOOTH_PAN_ZOOM:
            return False
        if focus_zoom < MIN_SMOOTH_PAN_ZOOM or focus_zoom > MAX_SMOOTH_PAN_ZOOM:
            return False
        if self._map_full_refresh_running():
            return False

        try:
            route_distance = self._segment_distance_km(previous_station, target_station)
            center_lat, center_lng = self.zone_b.map_widget.get_position()
            center_distance = self._distance_between_points_km(
                center_lat,
                center_lng,
                target_station.lat,
                target_station.lng
            )
        except Exception:
            return False
        return route_distance <= MAX_SMOOTH_PAN_DISTANCE_KM and center_distance <= MAX_SMOOTH_PAN_DISTANCE_KM

    def _direct_map_jump(self, station, focus_zoom=MAP_FOCUS_ZOOM, preserve_zoom=False):
        self._cancel_smooth_pan()
        self.zone_b.map_widget.set_position(station.lat, station.lng)
        if not preserve_zoom:
            self.zone_b.map_widget.set_zoom(focus_zoom)
            return
        if self._get_current_map_zoom() is None and focus_zoom is not None:
            self.zone_b.map_widget.set_zoom(focus_zoom)

    def _smooth_pan_to_station(self, station):
        self._cancel_smooth_pan()
        start_lat, start_lng = self.zone_b.map_widget.get_position()
        target_lat, target_lng = station.lat, station.lng
        step_index = 0

        def step():
            nonlocal step_index
            step_index += 1
            t = step_index / SMOOTH_PAN_STEPS
            lat = start_lat + (target_lat - start_lat) * t
            lng = start_lng + (target_lng - start_lng) * t
            self.zone_b.map_widget.set_position(lat, lng)
            if step_index < SMOOTH_PAN_STEPS:
                self.map_pan_job = self.after(SMOOTH_PAN_INTERVAL_MS, step)
            else:
                self.map_pan_job = None

        step()

    def _fly_to_vehicle_station(self, vehicle, smooth=False, previous_station=None, preserve_zoom=False):
        route = getattr(vehicle, "route", []) or []
        if not route:
            return
        index = self._vehicle_route_index(vehicle)
        station = route[-1] if index >= len(route) else route[index]
        focus_zoom = self._get_effective_focus_zoom() if preserve_zoom else MAP_FOCUS_ZOOM
        if smooth and self._smooth_pan_allowed(vehicle, previous_station, station, focus_zoom):
            self._smooth_pan_to_station(station)
            return
        self._direct_map_jump(station, focus_zoom, preserve_zoom=preserve_zoom)

    def _current_station_for_vehicle(self, vehicle):
        route = getattr(vehicle, "route", []) or []
        if not route:
            return None
        index = self._vehicle_route_index(vehicle)
        return route[-1] if index >= len(route) else route[index]

    def _update_current_station_indicator(self, vehicle):
        if not hasattr(self, "zone_b"):
            return
        self.zone_b.set_current_station_marker(self._current_station_for_vehicle(vehicle))

    def _refresh_selected_vehicle_task_table(self, vehicle):
        if self.audit_mode != "車輛任務":
            return
        self._clear_audit_table()
        self._render_vehicle_task_table(vehicle)
        self._update_task_workspace_header()

    def _partial_vehicle_progress_update(self, vehicle, fly_to_station=True, smooth_pan=False, previous_station=None):
        self._update_vehicle_detail_panel(vehicle)
        self._refresh_selected_vehicle_task_table(vehicle)
        self._update_vehicle_section_header(self.current_rendered_vehicles or [])
        self._update_current_station_indicator(vehicle)
        if fly_to_station:
            self._fly_to_vehicle_station(
                vehicle,
                smooth=smooth_pan,
                previous_station=previous_station,
                preserve_zoom=smooth_pan
            )

    def _set_vehicle_progress(self, vehicle, index):
        total = len(self._vehicle_route_tasks(vehicle))
        vehicle.route_progress_index = max(0, min(index, total))
        vehicle.completed_stops = min(vehicle.route_progress_index, total)
        vehicle.load_bikes = self._vehicle_current_load(vehicle)
        current_task = self._vehicle_task_at(vehicle, vehicle.route_progress_index)
        vehicle.next_task = current_task

    def _build_vehicle_detail_panel(self):
        for child in self.vehicle_detail_panel.winfo_children():
            child.destroy()

        self.vehicle_detail_panel.grid_columnconfigure(0, weight=1)
        self.vehicle_detail_panel.grid_rowconfigure(0, weight=1)
        self.vehicle_detail_panel.grid_rowconfigure(1, weight=0)

        self.vehicle_detail_empty_frame = ctk.CTkFrame(self.vehicle_detail_panel, fg_color="transparent")
        self.vehicle_detail_empty_frame.grid(row=0, column=0, sticky="nsew", padx=14, pady=10)
        self.vehicle_detail_empty_frame.grid_columnconfigure(0, weight=1)
        self.vehicle_detail_empty_frame.grid_rowconfigure(0, weight=1)
        empty_content = ctk.CTkFrame(self.vehicle_detail_empty_frame, fg_color="transparent")
        empty_content.grid(row=0, column=0)
        ctk.CTkLabel(
            empty_content,
            text="🚚",
            font=("Microsoft JhengHei", 24, "bold"),
            text_color="#0DCAF0"
        ).pack(anchor="center", pady=(0, 6))
        self.vehicle_detail_empty_label = ctk.CTkLabel(
            empty_content,
            text="請選擇車輛查看詳情",
            font=("Microsoft JhengHei", 14, "bold"),
            text_color="#ADB5BD"
        )
        self.vehicle_detail_empty_label.pack(anchor="center", pady=(0, 4))
        self.vehicle_detail_empty_hint_label = ctk.CTkLabel(
            empty_content,
            text="點擊上方車輛卡片或地圖路線",
            font=("Microsoft JhengHei", 11),
            text_color="#6C757D"
        )
        self.vehicle_detail_empty_hint_label.pack(anchor="center")

        self.vehicle_detail_content_frame = ctk.CTkFrame(self.vehicle_detail_panel, fg_color="transparent")
        self.vehicle_detail_content_frame.grid_columnconfigure(0, weight=1)
        self.vehicle_detail_content_frame.grid_rowconfigure(1, weight=1)

        detail_header = ctk.CTkFrame(self.vehicle_detail_content_frame, fg_color="transparent")
        detail_header.grid(row=0, column=0, sticky="ew", padx=14, pady=(8, 3))
        detail_header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            detail_header,
            text="車輛詳情",
            font=("Microsoft JhengHei", 15, "bold"),
            text_color="#0D6EFD"
        ).grid(row=0, column=0, sticky="w")
        self.vehicle_detail_status_badge = ctk.CTkLabel(
            detail_header,
            text="已完成",
            width=58,
            height=22,
            corner_radius=11,
            fg_color="#0F5132",
            font=("Microsoft JhengHei", 11, "bold"),
            text_color="#7CFFB2"
        )

        body = ctk.CTkScrollableFrame(
            self.vehicle_detail_content_frame,
            fg_color="transparent"
        )
        body.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 4))
        body.grid_columnconfigure(0, weight=1)
        self.vehicle_detail_info_frame = body

        fields = [
            ("vehicle_no", "車號"),
            ("task", "目前任務"),
            ("initial_load", "初始載重"),
            ("load", "目前載重"),
            ("capacity_limit", "容量上限"),
            ("progress", "路線進度"),
            ("current_station", "目前站點"),
            ("next_station", "下一站點"),
            ("distance", "剩餘距離"),
            ("route_plan", "路線規劃"),
        ]

        self.vehicle_detail_labels = {}
        for row_index, (key, title) in enumerate(fields):
            row = ctk.CTkFrame(body, fg_color="transparent")
            row.grid(row=row_index, column=0, sticky="ew", padx=4, pady=0)
            row.grid_columnconfigure(1, weight=1)
            ctk.CTkLabel(
                row,
                text=f"{title}：",
                width=78,
                anchor="w",
                font=("Microsoft JhengHei", 10),
                text_color="#ADB5BD"
            ).grid(row=0, column=0, sticky="w")
            value = ctk.CTkLabel(
                row,
                text="—",
                anchor="w",
                justify="left",
                wraplength=260,
                font=("Microsoft JhengHei", 10, "bold"),
                text_color="#F8F9FA"
            )
            value.grid(row=0, column=1, sticky="ew")
            self.vehicle_detail_labels[key] = value

        self.vehicle_detail_action_frame = ctk.CTkFrame(self.vehicle_detail_panel, fg_color="transparent")
        self.vehicle_detail_action_frame.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 10))
        self.vehicle_detail_action_frame.grid_columnconfigure(0, weight=1)
        self.vehicle_detail_action_frame.grid_columnconfigure(1, weight=1)
        self.vehicle_detail_prev_btn = ctk.CTkButton(
            self.vehicle_detail_action_frame,
            text="上一站",
            height=30,
            fg_color="#495057",
            hover_color="#5C6670",
            text_color="#F8F9FA",
            state="disabled"
        )
        self.vehicle_detail_prev_btn.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.vehicle_detail_next_btn = ctk.CTkButton(
            self.vehicle_detail_action_frame,
            text="下一站",
            height=30,
            fg_color="#0D6EFD",
            hover_color="#0B5ED7",
            text_color="#F8F9FA",
            state="disabled"
        )
        self.vehicle_detail_next_btn.grid(row=0, column=1, sticky="ew", padx=(8, 0))

    def _show_vehicle_detail_empty(self):
        self.vehicle_detail_vehicle_id = None
        if self.vehicle_detail_content_frame:
            self.vehicle_detail_content_frame.grid_forget()
        if self.vehicle_detail_status_badge:
            self.vehicle_detail_status_badge.grid_forget()
        if self.vehicle_detail_empty_frame and not self.vehicle_detail_empty_frame.winfo_ismapped():
            self.vehicle_detail_empty_frame.grid(row=0, column=0, sticky="nsew", padx=14, pady=10)
        if self.vehicle_detail_prev_btn:
            self.vehicle_detail_prev_btn.configure(state="disabled", command=None)
        if self.vehicle_detail_next_btn:
            self.vehicle_detail_next_btn.configure(state="disabled", command=None)

    def _update_vehicle_detail_panel(self, vehicle):
        if not vehicle or not getattr(vehicle, "route", None):
            self._show_vehicle_detail_empty()
            return

        if self.vehicle_detail_empty_frame:
            self.vehicle_detail_empty_frame.grid_forget()
        if self.vehicle_detail_content_frame and not self.vehicle_detail_content_frame.winfo_ismapped():
            self.vehicle_detail_content_frame.grid(row=0, column=0, sticky="nsew")

        self.vehicle_detail_vehicle_id = vehicle.vehicle_id
        tasks = self._vehicle_route_tasks(vehicle)
        route = [self._task_station(task) for task in tasks if self._task_station(task) is not None]
        index = self._vehicle_route_index(vehicle)
        total = len(tasks)
        task = self._vehicle_task_at(vehicle, index)
        is_complete = index >= total
        if self.vehicle_detail_status_badge:
            if is_complete:
                self.vehicle_detail_status_badge.grid(row=0, column=1, sticky="e")
            else:
                self.vehicle_detail_status_badge.grid_forget()
        current_station = route[-1] if is_complete and route else self._task_station(task) if task else None
        next_task = self._vehicle_task_at(vehicle, index + 1)
        next_station = self._task_station(next_task)
        display_progress = index
        distance = self._segment_distance_km(current_station, next_station) if current_station and next_station else 0.0
        initial_load = self._vehicle_initial_load(vehicle)
        load = self._vehicle_current_load(vehicle)
        route_nodes = [
            f"{station_display_name(self._task_station(route_task), max_chars=6)}({self._task_status_text(route_task)})"
            for route_task in tasks[:6]
        ]
        route_plan = " → ".join(route_nodes) if route_nodes else "—"
        if len(route) > 6:
            route_plan += " → …"

        values = {
            "vehicle_no": vehicle.vehicle_id,
            "task": "已完成" if is_complete else self._task_status_text(task),
            "initial_load": f"{initial_load}/{vehicle.max_capacity}",
            "load": f"{load}/{vehicle.max_capacity}",
            "capacity_limit": f"{vehicle.max_capacity} 輛",
            "progress": f"{display_progress}/{total}",
            "current_station": station_display_name(current_station) if current_station else "—",
            "next_station": station_display_name(next_station) if next_station else "—",
            "distance": f"{distance:.1f} km" if next_station else "0.0 km",
            "route_plan": route_plan,
        }
        for key, value in values.items():
            self.vehicle_detail_labels[key].configure(text=value)

        prev_state = "normal" if index > 0 else "disabled"
        next_state = "normal" if index < total else "disabled"
        self.vehicle_detail_prev_btn.configure(
            state=prev_state,
            fg_color="#495057",
            hover_color="#5C6670",
            command=lambda v=vehicle: self._go_previous_station(v)
        )
        self.vehicle_detail_next_btn.configure(
            state=next_state,
            fg_color="#0D6EFD",
            hover_color="#0B5ED7",
            command=lambda v=vehicle: self._go_next_station(v)
        )

        self._refresh_vehicle_card(vehicle)

    def _refresh_vehicle_card(self, vehicle):
        card = self.vehicle_card_widgets.get(vehicle.vehicle_id)
        if card and card.winfo_exists():
            card.refresh(vehicle)
            card.set_selected(vehicle.vehicle_id == self.selected_vehicle_id)

    def _refresh_vehicle_card_selection(self):
        for vehicle_id, card in self.vehicle_card_widgets.items():
            if card and card.winfo_exists():
                card.set_selected(vehicle_id == self.selected_vehicle_id)

    def _close_vehicle_detail(self):
        self.selected_vehicle_id = None
        self._set_audit_mode("站點監控", refresh=False)
        self._show_vehicle_detail_empty()
        self._refresh_vehicle_card_selection()
        self._restore_full_map_view()

    def _apply_task_station_effect(self, task, direction):
        apply_station_task_effect(task, direction=direction)

    def _go_previous_station(self, vehicle):
        current_index = self._vehicle_route_index(vehicle)
        if current_index <= 0:
            return
        self._apply_task_station_effect(self._vehicle_task_at(vehicle, current_index - 1), direction=-1)
        self._set_vehicle_progress(vehicle, current_index - 1)
        self._partial_vehicle_progress_update(vehicle, fly_to_station=False)

    def _go_next_station(self, vehicle):
        current_index = self._vehicle_route_index(vehicle)
        if current_index >= len(self._vehicle_route_tasks(vehicle)):
            return
        self._apply_task_station_effect(self._vehicle_task_at(vehicle, current_index), direction=1)
        self._set_vehicle_progress(vehicle, current_index + 1)
        self._partial_vehicle_progress_update(vehicle, fly_to_station=False)

    def _reset_vehicle_simulation(self, vehicle):
        for task_index in range(self._vehicle_route_index(vehicle) - 1, -1, -1):
            self._apply_task_station_effect(self._vehicle_task_at(vehicle, task_index), direction=-1)
        self._set_vehicle_progress(vehicle, 0)
        self._partial_vehicle_progress_update(vehicle)

    def _on_vehicle_switch_clicked(self, vehicle_id, direction):
        vehicles = self._route_task_vehicles()
        if not vehicles:
            return
        current_index = next((idx for idx, v in enumerate(vehicles) if v.vehicle_id == vehicle_id), 0)
        target = vehicles[(current_index + direction) % len(vehicles)]
        self._show_vehicle_detail(target)

    def _show_vehicle_detail(self, vehicle):
        if not vehicle or not getattr(vehicle, "route", None):
            self.selected_vehicle_id = None
            self._set_audit_mode("站點監控", refresh=False)
            self._restore_full_map_view()
            self._show_vehicle_detail_empty()
            self._refresh_vehicle_card_selection()
            return

        self.selected_vehicle_id = vehicle.vehicle_id
        self._set_audit_mode("車輛任務", refresh=False)
        self._focus_vehicle_map(vehicle)
        self._fly_to_vehicle_station(vehicle)
        self._update_vehicle_detail_panel(vehicle)
        self._refresh_vehicle_card_selection()

    def _on_vehicle_card_clicked(self, vehicle_id):
        vehicle = self._find_vehicle(vehicle_id)
        if not vehicle:
            return
        self._show_vehicle_detail(vehicle)

    def _analysis_row(self, master, label, value, row_index):
        row = ctk.CTkFrame(master, fg_color="transparent")
        row.grid(row=row_index, column=0, sticky="ew", padx=18, pady=4)
        row.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            row,
            text=label,
            width=130,
            anchor="w",
            font=("Microsoft JhengHei", 12),
            text_color="#ADB5BD"
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            row,
            text=str(value),
            anchor="e",
            font=("Microsoft JhengHei", 13, "bold"),
            text_color="#F8F9FA"
        ).grid(row=0, column=1, sticky="e")

    def _open_dispatch_analysis_center(self):
        panel = ctk.CTkToplevel(self)
        panel.title("調度分析中心")
        panel.geometry("430x420")
        panel.attributes("-topmost", True)

        ctk.CTkLabel(
            panel,
            text="調度分析中心",
            font=("Microsoft JhengHei", 18, "bold"),
            text_color="#0DCAF0"
        ).pack(anchor="w", padx=18, pady=(18, 2))
        ctk.CTkLabel(
            panel,
            text="以下統計僅使用已載入站點資料與路線任務模擬結果。",
            font=("Microsoft JhengHei", 11),
            text_color="#ADB5BD"
        ).pack(anchor="w", padx=18, pady=(0, 12))

        body = ctk.CTkFrame(panel, fg_color="#171A21", corner_radius=8, border_width=1, border_color="#2B3036")
        body.pack(fill="both", expand=True, padx=18, pady=(0, 14))
        body.grid_columnconfigure(0, weight=1)

        self._sync_render_filters_to_map()
        loaded_stations = self.current_area_stations or []
        visible_stations = self.current_display_stations or []
        counts = self.zone_b.count_station_categories(
            loaded_stations,
            workload_fn=self._station_dispatch_workload,
            emergency_fn=self._is_emergency_station
        )
        task_vehicles = self._task_vehicles_for_render()
        total_assigned_qty = sum(
            self._task_qty(task)
            for vehicle in task_vehicles
            for task in self._vehicle_route_tasks(vehicle)
        )
        visible_station_ids = {self._station_uid(station) for station in visible_stations}
        visible_assigned_qty = sum(
            qty for station_id, qty in self.assigned_task_qty_by_station.items()
            if station_id in visible_station_ids
        )
        severe_count = len([station for station in loaded_stations if self._is_emergency_station(station)])
        route_stop_count = sum(len(self._vehicle_route_tasks(vehicle)) for vehicle in task_vehicles)
        route_distance = sum(float(getattr(vehicle, "total_distance_km", 0.0) or 0.0) for vehicle in task_vehicles)

        rows = [
            ("已載入站點", len(loaded_stations)),
            ("目前顯示站點", len(visible_stations)),
            ("缺車 / 投放", counts["投放"]),
            ("過剩 / 回收", counts["回收"]),
            ("平衡", counts["平衡"]),
            ("維護", counts["維護"]),
            ("嚴重站", severe_count),
            ("總調度量", total_assigned_qty),
            ("目前顯示調度量", visible_assigned_qty),
            ("模擬車數", len(task_vehicles)),
            ("路線停靠點", route_stop_count),
            ("模擬路線距離", f"{route_distance:.1f} km"),
        ]
        for row_index, (label, value) in enumerate(rows):
            self._analysis_row(body, label, value, row_index)

        ctk.CTkButton(
            panel,
            text="關閉",
            width=90,
            height=30,
            fg_color="#495057",
            hover_color="#5C6670",
            command=panel.destroy
        ).pack(anchor="e", padx=18, pady=(0, 16))

    def _update_district_menu(self, city_id):
        menu_values = TaiwanMetadata.get_districts(city_id)
        self.district_menu.configure(values=menu_values); self.district_menu.set(menu_values[0])

    def _toggle_logs(self):
        if not self.log_window or not self.log_window.winfo_exists(): self.log_window = LogWindow(self)
        self.log_window.deiconify(); self.log_window.lift(); self.log_window.focus()

    def _log_feed(self, msg, level="INFO"):
        if self.log_window and self.log_window.winfo_exists(): self.log_window.log(msg, level)
        self.logger.info(f"[{level}] {msg}")

if __name__ == "__main__":
    app = DashboardV2()
    app.mainloop()
