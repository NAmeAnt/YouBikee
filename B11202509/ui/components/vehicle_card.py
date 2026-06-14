import math
import tkinter as tk
import customtkinter as ctk
from utils.station_display import station_display_name


class LogisticsVehicleCard(ctk.CTkFrame):
    """車輛 route task 總覽卡片。"""

    def __init__(self, master, vehicle, click_callback, switch_callback=None, is_selected=False, **kwargs):
        super().__init__(
            master,
            width=236,
            height=110,
            corner_radius=10,
            fg_color="#20252B" if is_selected else "#171A21",
            border_width=2 if is_selected else 1,
            border_color="#0D6EFD" if is_selected else "#2B3036",
            **kwargs
        )
        self.pack_propagate(False)
        self.vehicle = vehicle
        self.click_callback = click_callback
        self.switch_callback = switch_callback
        self.is_selected = is_selected

        load = self._current_load()
        load_ratio = load / vehicle.max_capacity if vehicle.max_capacity > 0 else 0
        self.load_ratio = load_ratio
        task_text = self._current_task_text()

        self.load_indicator = ctk.CTkFrame(
            self,
            width=40,
            fg_color="#0B1115",
            corner_radius=9,
            border_width=1,
            border_color="#2B3036"
        )
        self.load_indicator.pack(side="left", fill="y", padx=(6, 0), pady=6)
        self.load_indicator.pack_propagate(False)
        self.load_canvas = tk.Canvas(
            self.load_indicator,
            width=38,
            height=96,
            bd=0,
            highlightthickness=0,
            bg="#0B1115"
        )
        self.load_canvas.pack(fill="both", expand=True, padx=3, pady=3)
        self.load_canvas.bind("<Configure>", lambda event: self._draw_load_indicator())

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(side="left", fill="both", expand=True, padx=(8, 8), pady=5)

        top = ctk.CTkFrame(body, fg_color="transparent")
        top.pack(fill="x")
        self.vehicle_label = ctk.CTkLabel(
            top,
            text=f"🚚{self._vehicle_short_id()}",
            font=("Microsoft JhengHei", 14, "bold"),
            text_color="#F8F9FA"
        )
        self.vehicle_label.pack(side="left")
        self.task_label = ctk.CTkLabel(
            top,
            text=self._current_task_label(),
            width=58,
            height=22,
            corner_radius=11,
            fg_color=self._task_badge_bg(task_text),
            font=("Microsoft JhengHei", 12, "bold"),
            text_color=self._task_text_color(task_text)
        )
        self.task_label.pack(side="right")

        self.load_label = ctk.CTkLabel(
            body,
            text=f"{load}/{vehicle.max_capacity}",
            font=("Segoe UI", 12),
            text_color="#DDE2E6"
        )
        self.load_label.pack(anchor="w", pady=(2, 0))

        self.progress_label = ctk.CTkLabel(
            body,
            text=self._progress_text(),
            font=("Segoe UI", 11),
            text_color="#9AA4B2"
        )
        self.progress_label.pack(anchor="w", pady=(0, 0))

        self.next_station_label = ctk.CTkLabel(
            body,
            text=f"▶ {self._next_station_text()}",
            font=("Microsoft JhengHei", 11),
            text_color="#7CFFB2"
        )
        self.next_station_label.pack(anchor="w", pady=(0, 0))

        self.switcher = ctk.CTkFrame(body, fg_color="transparent")
        self.prev_lbl = ctk.CTkLabel(self.switcher, text="〈 上一輛車", font=("Microsoft JhengHei", 10), text_color="#ADB5BD")
        self.prev_lbl.pack(side="left")
        self.next_lbl = ctk.CTkLabel(self.switcher, text="下一輛車 〉", font=("Microsoft JhengHei", 10), text_color="#ADB5BD")
        self.next_lbl.pack(side="right")
        self.prev_lbl.bind("<Button-1>", lambda event: self._switch_vehicle(-1))
        self.next_lbl.bind("<Button-1>", lambda event: self._switch_vehicle(1))

        self._bind_card_click(self)
        self._bind_hover(self)
        self.after_idle(self._draw_load_indicator)

    def _vehicle_short_id(self):
        return str(self.vehicle.vehicle_id).replace("車_", "")

    def _route_index(self):
        # route_progress_index = 已完成的站點數量
        total = len(self._route_tasks())
        index = int(getattr(self.vehicle, "route_progress_index", 0) or 0)
        return max(0, min(index, total))

    def _route_tasks(self):
        tasks = getattr(self.vehicle, "route_tasks", None)
        if tasks is not None:
            return tasks
        return getattr(self.vehicle, "task_log", []) or []

    def _task_at(self, index):
        tasks = self._route_tasks()
        if 0 <= index < len(tasks):
            return tasks[index]
        return None

    def _task_station(self, task):
        return task.get("station_ref") if isinstance(task, dict) else None

    def _task_qty(self, task):
        if not isinstance(task, dict):
            return 0
        return max(0, int(task.get("qty", task.get("amount", 0)) or 0))

    def _current_load(self):
        index = self._route_index()
        current_load_at = getattr(self.vehicle, "current_load_at", None)
        if callable(current_load_at):
            return current_load_at(index)

        tasks = self._route_tasks()
        if not tasks:
            return getattr(self.vehicle, "load_bikes", 0)
        if index >= len(tasks):
            return tasks[-1].get("load_after", getattr(self.vehicle, "load_bikes", 0))
        return tasks[index].get("load_before", getattr(self.vehicle, "load_bikes", 0))

    def _current_task_text(self):
        tasks = self._route_tasks()
        if not tasks:
            return "已完成"
        if self._route_index() >= len(tasks):
            return "已完成"
        task = self._task_at(self._route_index())
        return task.get("action", "已完成") if task else "已完成"

    def _is_complete(self):
        tasks = self._route_tasks()
        return bool(tasks) and self._route_index() >= len(tasks)

    def _current_task_label(self):
        task_text = self._current_task_text()
        task = self._task_at(self._route_index())
        qty = self._task_qty(task)
        return f"{task_text} {qty}" if task_text != "已完成" and qty > 0 else task_text

    def _next_station_text(self):
        tasks = self._route_tasks()
        index = self._route_index()
        if index < len(tasks):
            return station_display_name(self._task_station(tasks[index]), max_chars=8)
        return "—"

    def _segment_distance_km(self, a, b):
        earth_radius = 6371.0
        lat1, lng1 = math.radians(a.lat), math.radians(a.lng)
        lat2, lng2 = math.radians(b.lat), math.radians(b.lng)
        dlat = lat2 - lat1
        dlng = lng2 - lng1
        h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
        return 2 * earth_radius * math.asin(math.sqrt(h))

    def _progress_text(self):
        tasks = self._route_tasks()
        total = len(tasks)
        if total == 0:
            return "0/0 • 0.0km"
        index = self._route_index()
        distance = 0.0
        if index + 1 < total:
            current_station = self._task_station(tasks[index])
            next_station = self._task_station(tasks[index + 1])
            if current_station and next_station:
                distance = self._segment_distance_km(current_station, next_station)
        return f"{index}/{total} • {distance:.1f}km"

    def _load_level_color(self, load_ratio):
        if load_ratio >= 0.75:
            return "#E74C3C"
        if load_ratio >= 0.35:
            return "#F1C40F"
        return "#20C997"

    def _load_fill_height(self, load_ratio):
        return max(0.08, min(1.0, float(load_ratio or 0)))

    def _draw_load_indicator(self):
        if not hasattr(self, "load_canvas"):
            return
        ratio = max(0.0, min(1.0, float(getattr(self, "load_ratio", 0) or 0)))
        width = max(32, self.load_canvas.winfo_width())
        height = max(88, self.load_canvas.winfo_height())
        fill_height = max(8, int(height * ratio))
        bar_width = max(16, int(width * 0.58))
        x0 = (width - bar_width) // 2
        x1 = x0 + bar_width
        y0 = height - fill_height

        self.load_canvas.delete("all")
        self.load_canvas.create_rectangle(
            x0,
            y0,
            x1,
            height,
            fill=self._load_level_color(ratio),
            outline=""
        )
        self.load_canvas.create_text(
            width // 2,
            height // 2,
            text=f"{int(round(ratio * 100))}%",
            fill="#F8F9FA",
            font=("Segoe UI", 10, "bold")
        )

    def _task_text_color(self, task_text):
        if task_text == "已完成":
            return "#7CFFB2"
        if task_text == "投放":
            return "#FF6B6B"
        if task_text == "回收":
            return "#FFD43B"
        return "#ADB5BD"

    def _task_badge_bg(self, task_text):
        if task_text == "已完成":
            return "#0F5132"
        return "transparent"

    def _switch_vehicle(self, direction):
        if self.switch_callback:
            self.switch_callback(self.vehicle.vehicle_id, direction)

    def refresh(self, vehicle=None):
        if vehicle is not None:
            self.vehicle = vehicle
        load = self._current_load()
        load_ratio = load / self.vehicle.max_capacity if self.vehicle.max_capacity > 0 else 0
        task_text = self._current_task_text()
        self.load_ratio = load_ratio
        self._draw_load_indicator()
        self.vehicle_label.configure(text=f"🚚{self._vehicle_short_id()}")
        self.task_label.configure(
            text=self._current_task_label(),
            text_color=self._task_text_color(task_text),
            fg_color=self._task_badge_bg(task_text)
        )
        self.load_label.configure(text=f"{load}/{self.vehicle.max_capacity}")
        self.progress_label.configure(text=self._progress_text())
        self.next_station_label.configure(text=f"▶ {self._next_station_text()}")
        self.set_selected(self.is_selected)

    def set_selected(self, selected):
        self.is_selected = selected
        self.configure(
            fg_color="#20252B" if selected else "#171A21",
            border_width=2 if selected else 1,
            border_color="#0D6EFD" if selected else "#2B3036"
        )
        if hasattr(self, "load_indicator"):
            self.load_indicator.configure(border_color="#4DABF7" if selected else "#2B3036")

    def _bind_card_click(self, widget):
        widget.bind("<Button-1>", lambda event: self.click_callback(self.vehicle.vehicle_id) if self.click_callback else None)
        for child in widget.winfo_children():
            if child in (self.prev_lbl, self.next_lbl):
                continue
            self._bind_card_click(child)

    def _bind_hover(self, widget):
        widget.bind("<Enter>", lambda event: self._show_switcher())
        widget.bind("<Leave>", lambda event: self._hide_switcher_delayed())
        for child in widget.winfo_children():
            self._bind_hover(child)

    def _show_switcher(self):
        if not self.switcher.winfo_ismapped():
            self.switcher.pack(fill="x", pady=(1, 0))
        self.configure(border_color="#0D6EFD")

    def _hide_switcher_delayed(self):
        self.after(120, self._hide_switcher_if_pointer_outside)

    def _hide_switcher_if_pointer_outside(self):
        pointer_x = self.winfo_pointerx()
        pointer_y = self.winfo_pointery()
        x0 = self.winfo_rootx()
        y0 = self.winfo_rooty()
        x1 = x0 + self.winfo_width()
        y1 = y0 + self.winfo_height()
        if x0 <= pointer_x <= x1 and y0 <= pointer_y <= y1:
            return
        self.switcher.pack_forget()
        self.set_selected(self.is_selected)
