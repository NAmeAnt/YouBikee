import customtkinter as ctk
import math
import queue
import requests
import threading
import tkintermapview
from utils.logger import SystemLogger
from utils.station_display import station_display_name

class TacticalMap(ctk.CTkFrame):
    CATEGORY_COLORS = {
        "投放": "#E84545",
        "回收": "#F0B429",
        "平衡": "#9AA5B1",
        "維護": "#6B7280",
    }
    CATEGORY_OUTLINE_COLORS = {
        "投放": "#111111",
        "回收": "#111111",
        "平衡": "#1A252F",
        "維護": "#2C3E50",
    }

    def __init__(self, master, **kwargs):
        super().__init__(master, **kwargs)
        self.logger = SystemLogger.get_logger()
        
        # Tile Server config: Google Maps Traditional Chinese
        self.map_widget = tkintermapview.TkinterMapView(self, corner_radius=10)
        self.map_widget.pack(fill="both", expand=True, padx=5, pady=5)
        self.map_widget.set_tile_server("https://mt0.google.com/vt/lyrs=m&hl=zh-TW&x={x}&y={y}&z={z}&s=Ga", max_zoom=22)
        
        self.markers = {} # UID -> marker object
        self.polylines = {} # vehicle_id -> polyline object
        self.route_direction_markers = []
        self.current_station_marker = None
        self.current_station_marker_station = None
        self.current_station_marker_label = "🚚"
        self.current_station_marker_pulse = False
        self.current_station_blink_job = None
        self.routes_data = {} # vehicle_id -> [Station objects]
        self.filters = {
            "投放": True,
            "回收": True,
            "平衡": False,
            "維護": False,
            "模擬車": True,
            "路線": True,
            "min_gap": 0,
            "severe_only": False,
        }
        self.route_generation = 0
        self.active_route_keys = {}
        self.active_route_styles = {}
        self.road_route_cache = {}
        self.pending_road_routes = set()
        self.road_route_results = queue.Queue()
        self.after(100, self._drain_road_route_results)

    def _delete_station_markers(self):
        for marker in list(self.markers.values()):
            try:
                marker.delete()
            except Exception:
                pass
        self.markers.clear()

    def _delete_route_direction_markers(self):
        for marker in list(self.route_direction_markers):
            try:
                marker.delete()
            except Exception:
                pass
        self.route_direction_markers = []

    def clear_current_station_marker(self):
        if self.current_station_blink_job:
            try:
                self.after_cancel(self.current_station_blink_job)
            except Exception:
                pass
            self.current_station_blink_job = None
        if self.current_station_marker:
            try:
                self.current_station_marker.delete()
            except Exception:
                pass
            self.current_station_marker = None
        self.current_station_marker_station = None

    def _draw_current_station_overlay(self):
        station = self.current_station_marker_station
        if station is None:
            return None

        if self.current_station_marker:
            try:
                self.current_station_marker.delete()
            except Exception:
                pass
            self.current_station_marker = None

        pulse_on = bool(self.current_station_marker_pulse)
        self.current_station_marker = self.map_widget.set_marker(
            station.lat,
            station.lng,
            text=self.current_station_marker_label,
            marker_color_circle="#111116",
            marker_color_outside="#F8F9FA" if pulse_on else "#6C757D",
            text_color="#F8F9FA" if pulse_on else "#ADB5BD"
        )
        return self.current_station_marker

    def _pulse_current_station_marker(self):
        if self.current_station_marker_station is None:
            self.current_station_blink_job = None
            return

        self.current_station_marker_pulse = not self.current_station_marker_pulse
        self._draw_current_station_overlay()
        try:
            if self.winfo_exists():
                self.current_station_blink_job = self.after(520, self._pulse_current_station_marker)
        except Exception:
            self.current_station_blink_job = None

    def _delete_all_paths(self):
        delete_all_path = getattr(self.map_widget, "delete_all_path", None)
        if callable(delete_all_path):
            try:
                delete_all_path()
                return
            except Exception:
                pass

        for path in list(self.polylines.values()):
            try:
                path.delete()
            except Exception:
                pass

    def clear_overlays(self, clear_routes=False):
        self.route_generation += 1
        self._delete_station_markers()
        self.clear_current_station_marker()
        if clear_routes:
            self._delete_all_paths()
            self._delete_route_direction_markers()
            self.polylines.clear()
            self.active_route_keys = {}
            self.active_route_styles = {}
        if clear_routes:
            self.routes_data = {}

    def clear_markers(self):
        """
        [V10.15]: Safely clears all station markers and resets the registry.
        Reduces memory leak risk by ensuring Tkinter elements are destroyed.
        """
        self._delete_station_markers()

    def station_uid(self, station):
        return getattr(
            station,
            'station_id',
            getattr(station, 'StationUID', f"{getattr(station, 'lat', '')}{getattr(station, 'lng', '')}")
        )

    def has_station_marker(self, station):
        return self.station_uid(station) in self.markers

    def delete_station_markers_not_in(self, stations):
        visible_uids = {self.station_uid(station) for station in (stations or [])}
        for uid, marker in list(self.markers.items()):
            if uid in visible_uids:
                continue
            try:
                marker.delete()
            except Exception:
                pass
            self.markers.pop(uid, None)

    def set_filters(self, filters):
        self.filters.update(filters or {})

    def station_category(self, station, workload_fn=None):
        if getattr(station, "service_status", 1) != 1 or getattr(station, "operation_state", "SAFE") == "OFFLINE":
            return "維護"

        workload = self.station_workload(station, workload_fn)
        op_state = getattr(station, "operation_state", "SAFE")
        if op_state == "DROP_OFF" and workload > 0:
            return "投放"
        if op_state == "PICK_UP" and workload > 0:
            return "回收"
        return "平衡"

    def station_style(self, station, workload_fn=None):
        category = self.station_category(station, workload_fn)
        return {
            "category": category,
            "marker_color_circle": self.CATEGORY_COLORS.get(category, "#9AA5B1"),
            "marker_color_outside": self.CATEGORY_OUTLINE_COLORS.get(category, "#111111"),
        }

    def station_workload(self, station, workload_fn=None):
        if callable(workload_fn):
            return max(0, int(workload_fn(station) or 0))

        workload_method = getattr(station, "dispatch_workload", None)
        if callable(workload_method):
            return max(0, int(workload_method() or 0))

        ideal = int(getattr(station, "ideal_bikes", 0) or 0)
        current = int(getattr(station, "current_bikes", 0) or 0)
        return abs(ideal - current)

    def station_matches_filters(self, station, workload_fn=None, emergency_fn=None):
        category = self.station_category(station, workload_fn)
        if not self.filters.get(category, False):
            return False

        workload = self.station_workload(station, workload_fn)
        min_gap = int(self.filters.get("min_gap", 0) or 0)
        if min_gap > 0 and workload < min_gap:
            return False

        if self.filters.get("severe_only", False):
            if callable(emergency_fn):
                return bool(emergency_fn(station))
            return False

        return True

    def filter_stations(self, stations, workload_fn=None, emergency_fn=None):
        return [
            station for station in (stations or [])
            if self.station_matches_filters(station, workload_fn, emergency_fn)
        ]

    def count_station_categories(self, stations, workload_fn=None, emergency_fn=None):
        counts = {"投放": 0, "回收": 0, "平衡": 0, "維護": 0}
        for station in (stations or []):
            counts[self.station_category(station, workload_fn)] += 1
        return counts

    def should_render_routes(self):
        return bool(self.filters.get("路線", True))

    def should_render_vehicles(self):
        return bool(self.filters.get("模擬車", True))

    def set_current_station_marker(self, station, label="🚚"):
        self.clear_current_station_marker()
        if station is None:
            return None

        self.current_station_marker_station = station
        self.current_station_marker_label = label
        self.current_station_marker_pulse = True
        self._draw_current_station_overlay()
        self.current_station_blink_job = self.after(520, self._pulse_current_station_marker)
        return self.current_station_marker

    def add_station_marker(self, station, replace=False, **style):
        """
        [V10.15]: Factory method for station markers.
        Binds click command to detailed intelligence popup.
        """
        uid = self.station_uid(station)
        
        # Prevent duplicate markers for the same station UID
        if uid in self.markers:
            if not replace:
                return self.markers[uid]
            try: self.markers[uid].delete()
            except Exception: pass
            
        marker = self.map_widget.set_marker(
            station.lat, 
            station.lng, 
            command=lambda m, s=station: self._on_marker_click(s),
            **style
        )
        self.markers[uid] = marker
        return marker

    def update_map(self, stations, routes=None):
        """
        Route layer renderer. Markers are streamed externally for UI performance.
        """
        self.routes_data = routes if routes else {}
        self._draw_routes()

    def _station_route_key(self, path_stations):
        parts = []
        for station in path_stations:
            station_id = getattr(station, "station_id", "")
            lat = round(float(getattr(station, "lat", 0.0)), 6)
            lng = round(float(getattr(station, "lng", 0.0)), 6)
            parts.append(f"{station_id}:{lat},{lng}")
        return "|".join(parts)

    def _station_coords(self, path_stations):
        coords = []
        previous = None
        for station in path_stations:
            coord = (float(station.lat), float(station.lng))
            if coord != previous:
                coords.append(coord)
                previous = coord
        return coords

    def _draw_polyline(self, vehicle_id, coords, color, width):
        old_path = self.polylines.get(vehicle_id)
        if old_path:
            try: old_path.delete()
            except: pass
        self.polylines[vehicle_id] = self.map_widget.set_path(coords, color=color, width=width)

    def _bearing_arrow(self, start, end):
        lat1, lng1 = start
        lat2, lng2 = end
        avg_lat = (lat1 + lat2) / 2
        dy = lat2 - lat1
        dx = (lng2 - lng1) * max(0.2, abs(math.cos(math.radians(avg_lat))))
        angle = (math.degrees(math.atan2(dx, dy)) + 360) % 360
        if angle < 22.5 or angle >= 337.5:
            return "↑"
        if angle < 67.5:
            return "↗"
        if angle < 112.5:
            return "→"
        if angle < 157.5:
            return "↘"
        if angle < 202.5:
            return "↓"
        if angle < 247.5:
            return "↙"
        if angle < 292.5:
            return "←"
        return "↖"

    def _draw_direction_markers(self, coords, color, selected=False):
        if len(coords) < 2:
            return

        marker_count = 3 if selected else 1
        step = max(1, len(coords) // (marker_count + 1))
        drawn = 0
        for idx in range(step, len(coords), step):
            if drawn >= marker_count:
                break
            start = coords[max(0, idx - 1)]
            end = coords[idx]
            lat = (start[0] + end[0]) / 2
            lng = (start[1] + end[1]) / 2
            arrow = self._bearing_arrow(start, end)
            marker = self.map_widget.set_marker(
                lat,
                lng,
                text=arrow,
                marker_color_circle=color,
                marker_color_outside="#0B1115",
                text_color=color
            )
            self.route_direction_markers.append(marker)
            drawn += 1

    def _road_route_url(self, coords):
        coord_text = ";".join(f"{lng:.6f},{lat:.6f}" for lat, lng in coords)
        return (
            f"https://router.project-osrm.org/route/v1/driving/{coord_text}"
            "?overview=full&geometries=geojson&steps=false"
        )

    def _fetch_road_route(self, coords):
        if len(coords) < 2:
            return None

        response = requests.get(self._road_route_url(coords), timeout=4)
        response.raise_for_status()
        payload = response.json()
        routes = payload.get("routes") or []
        if not routes:
            return None

        geometry = routes[0].get("geometry", {})
        coordinates = geometry.get("coordinates") or []
        road_coords = [(lat, lng) for lng, lat in coordinates]
        return road_coords if len(road_coords) >= 2 else None

    def _drain_road_route_results(self):
        try:
            while True:
                vehicle_id, route_key, road_coords = self.road_route_results.get_nowait()
                self.pending_road_routes.discard(route_key)
                self.road_route_cache[route_key] = road_coords

                if route_key != getattr(self, "active_route_keys", {}).get(vehicle_id) or not road_coords:
                    continue

                color, width = getattr(self, "active_route_styles", {}).get(vehicle_id, ("#00FFFF", 3))
                self._draw_polyline(vehicle_id, road_coords, color, width)
        except queue.Empty:
            pass

        try:
            if self.winfo_exists():
                self.after(100, self._drain_road_route_results)
        except Exception:
            pass

    def _load_road_route_async(self, vehicle_id, route_key, coords):
        if route_key in self.pending_road_routes:
            return

        self.pending_road_routes.add(route_key)

        def run():
            road_coords = None
            try:
                road_coords = self._fetch_road_route(coords)
            except Exception as e:
                self.logger.info(f"[WARN] Road route fallback for {vehicle_id}: {e}")

            self.road_route_results.put((vehicle_id, route_key, road_coords))

        threading.Thread(target=run, daemon=True).start()

    def _draw_routes(self, highlighted_vid=None, only_vehicle_id=None):
        """
        Surgical Redraw Strategy: Deletes old lines and renders new ones to avoid CanvasPath bugs.
        """
        self.route_generation += 1
        self.active_route_keys = {}
        self.active_route_styles = {}

        self._delete_all_paths()
        self.polylines = {}
        for marker in self.route_direction_markers:
            try: marker.delete()
            except: pass
        self.route_direction_markers = []
        
        if not self.routes_data: return
        
        # Dispatch Color Palette
        standard_colors = ["#FF3131", "#F1C40F", "#1F51FF", "#BC13FE"]
        
        for idx, (v_id, path_stations) in enumerate(self.routes_data.items()):
            if only_vehicle_id is not None and v_id != only_vehicle_id:
                continue
            if not path_stations or len(path_stations) < 2: continue
            
            coords = self._station_coords(path_stations)
            if len(coords) < 2:
                continue
            
            if highlighted_vid is not None:
                color = "#00D9FF" if v_id == highlighted_vid else "#58616D"
                width = 6 if v_id == highlighted_vid else 2
            else:
                color = standard_colors[idx % len(standard_colors)]
                width = 3

            route_key = self._station_route_key(path_stations)
            self.active_route_keys[v_id] = route_key
            self.active_route_styles[v_id] = (color, width)
            cached_road_coords = self.road_route_cache.get(route_key)
            draw_coords = cached_road_coords or coords

            self._draw_polyline(v_id, draw_coords, color, width)
            self._draw_direction_markers(draw_coords, color, selected=(v_id == highlighted_vid))
            if route_key not in self.road_route_cache:
                self._load_road_route_async(v_id, route_key, coords)

    def highlight_route(self, vehicle_id):
        self._draw_routes(highlighted_vid=vehicle_id)

    def focus_route(self, vehicle_id):
        self._draw_routes(only_vehicle_id=vehicle_id)

    def _on_marker_click(self, station):
        """
        [V10.15]: Enterprise Station Intelligence Popup.
        Provides full transparency into station telemetry.
        """
        display_name = station_display_name(station)
        popup = ctk.CTkToplevel(self)
        popup.title(f"情報分析: {display_name}")
        popup.geometry("380x480")
        popup.attributes("-topmost", True)
        
        ctk.CTkLabel(popup, text=f"📍 {display_name}", font=("Microsoft JhengHei", 18, "bold"), text_color="#39FF14").pack(pady=15)
        
        if getattr(station, 'operation_state', 'SAFE') == "OFFLINE":
            ctk.CTkLabel(popup, text="🚫 該站點目前暫停服務", font=("Microsoft JhengHei", 13), text_color="#E74C3C").pack(pady=(0, 10))
        
        # Telemetry Matrix
        current = station.current_bikes
        capacity = station.capacity
        urgency = round(station.urgency_score, 1)
        category = self.station_category(station)
        state_label = {
            "投放": "缺車 / 投放",
            "回收": "過剩 / 回收",
            "平衡": "平衡",
            "維護": "暫停服務",
        }.get(category, category)
        
        data = [
            ("即時存量", f"{current} 輛"),
            ("剩餘空位", f"{capacity - current} 位"),
            ("總站容量", f"{capacity} 樁"),
            ("站點狀態", state_label),
            ("缺口分數", f"{urgency}")
        ]
        
        for l, v in data:
            row = ctk.CTkFrame(popup, fg_color="transparent")
            row.pack(fill="x", padx=40, pady=4)
            ctk.CTkLabel(row, text=l, font=("Microsoft JhengHei", 12)).pack(side="left")
            ctk.CTkLabel(row, text=v, font=("Consolas", 13, "bold"), text_color="#ADB5BD" if "輛" in v else "#FFD700").pack(side="right")
            
        ctk.CTkFrame(popup, height=2, fg_color="#343A40").pack(fill="x", padx=40, pady=15)
        ctk.CTkButton(popup, text="確認並關閉", command=popup.destroy, width=120, fg_color="gray30").pack(pady=10)
