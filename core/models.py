import math


class Station:
    def __init__(self, station_id, name, lat, lng, capacity, current_bikes, service_status=1, district=""):
        self.station_id = station_id
        self.name = name
        self.lat = lat
        self.lng = lng
        self.capacity = capacity
        self.current_bikes = current_bikes
        self.service_status = service_status
        self.district = district

        self.ideal_bikes = math.floor(capacity / 2)
        self.urgency_score = 0.0
        self.cluster_id = None
        self.operation_state = "SAFE"  # DROP_OFF, PICK_UP, SAFE, OFFLINE

    def calculate_urgency(self, traffic_factor=1.0):
        """
        Blueprint: U = |I_ideal - I_current| * alpha_traffic.
        Offline stations are excluded from dispatch.
        """
        if self.service_status != 1:
            self.urgency_score = 0.0
            self.operation_state = "OFFLINE"
            return 0.0

        imbalance = abs(self.ideal_bikes - self.current_bikes)
        self.urgency_score = imbalance * traffic_factor

        ratio = self.current_bikes / self.capacity if self.capacity > 0 else 0.5
        if ratio < 0.2:
            self.operation_state = "DROP_OFF"
        elif ratio > 0.8:
            self.operation_state = "PICK_UP"
        else:
            self.operation_state = "SAFE"

        return self.urgency_score

    def dispatch_workload(self):
        """Actionable bike movement count used by dispatch and routing."""
        if self.operation_state == "DROP_OFF":
            return max(0, self.ideal_bikes - self.current_bikes)
        if self.operation_state == "PICK_UP":
            return max(0, self.current_bikes - self.ideal_bikes)
        return 0


class Vehicle:
    def __init__(self, vehicle_id, max_capacity):
        self.vehicle_id = vehicle_id
        self.max_capacity = max_capacity
        self.status = "STANDBY"  # ACTIVE, STANDBY, RETURNING

        self.initial_load_bikes = 0
        self.load_bikes = 0
        self.peak_load = 0

        self.route = []
        self.route_tasks = []
        self.total_distance_km = 0.0
        self.total_stops = 0
        self.completed_stops = 0
        self.route_progress_index = 0
        self.next_task = None
        self.task_log = []

    def _clamp_load(self, load):
        return max(0, min(int(load), self.max_capacity))

    @property
    def capacity(self):
        return self.max_capacity

    @property
    def current_load(self):
        return self.current_load_at()

    def calculate_initial_load(self, route=None):
        route = self.route if route is None else route
        total_dropoff = 0
        for station in route or []:
            if getattr(station, "operation_state", "") != "DROP_OFF":
                continue
            total_dropoff += max(
                0,
                int(getattr(station, "ideal_bikes", 0) or 0)
                - int(getattr(station, "current_bikes", 0) or 0)
            )
        return self._clamp_load(total_dropoff)

    def initial_load(self):
        return self._clamp_load(self.initial_load_bikes)

    def current_load_at(self, route_progress_index=None):
        """route_progress_index is the number of completed route tasks."""
        index = self.route_progress_index if route_progress_index is None else route_progress_index
        tasks = self.route_tasks or self.task_log
        index = max(0, min(int(index or 0), len(tasks)))
        load = self.initial_load()

        for task in tasks[:index]:
            amount = int(task.get("qty", task.get("amount", 0)) or 0)
            task_type = task.get("task_type", "")
            operation_type = task.get("type", "")
            action = task.get("action", "")
            if task_type == "pickup" or operation_type == "PICK_UP" or action == "回收":
                load += amount
            elif task_type == "dropoff" or operation_type == "DROP_OFF" or action == "投放":
                load -= amount
            load = self._clamp_load(load)

        return self._clamp_load(load)

    def _route_distance_km(self, route):
        if len(route) < 2:
            return 0.0

        total_meters = 0.0
        earth_radius = 6371.0
        for a, b in zip(route, route[1:]):
            lat1, lng1 = math.radians(a.lat), math.radians(a.lng)
            lat2, lng2 = math.radians(b.lat), math.radians(b.lng)
            dlat = lat2 - lat1
            dlng = lng2 - lng1
            h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
            total_meters += 2 * earth_radius * math.asin(math.sqrt(h)) * 1000
        return round(total_meters / 1000.0, 2)

    def _set_standby(self):
        self.status = "STANDBY"
        self.initial_load_bikes = 0
        self.load_bikes = 0
        self.peak_load = 0
        self.total_stops = 0
        self.completed_stops = 0
        self.route_progress_index = 0
        self.next_task = None
        self.task_log = []
        self.route_tasks = []
        self.route = []
        self.total_distance_km = 0.0

    def _station_gap(self, station):
        if station.operation_state == "DROP_OFF":
            return max(0, station.ideal_bikes - station.current_bikes)
        if station.operation_state == "PICK_UP":
            return max(0, station.current_bikes - station.ideal_bikes)
        return 0

    def _build_route_task(self, station, operation_type, qty, station_gap, load_before, load_after):
        action = "投放" if operation_type == "DROP_OFF" else "回收"
        task_type = "dropoff" if operation_type == "DROP_OFF" else "pickup"
        return {
            "station": station.name,
            "station_ref": station,
            "type": operation_type,
            "action": action,
            "task_type": task_type,
            "qty": int(qty),
            "amount": int(qty),
            "station_gap": int(station_gap),
            "load_before": int(load_before),
            "load_after": int(load_after),
        }

    def calculate_actual_exchanges(self):
        """
        Materialize solver station order into actionable route tasks.
        Stops that would move 0 bikes are dropped before validation/rendering.
        """
        if not self.route:
            self._set_standby()
            return 0

        self.status = "ACTIVE"
        self.initial_load_bikes = self.calculate_initial_load(self.route)
        current_load = self.initial_load()
        self.task_log = []
        self.route_tasks = []
        route_tasks = []
        peak_load = current_load

        for station in list(self.route):
            if station.operation_state == "DROP_OFF":
                gap = self._station_gap(station)
                qty = min(current_load, gap)
                if qty <= 0:
                    continue

                load_before = current_load
                current_load = self._clamp_load(current_load - qty)
                route_tasks.append(self._build_route_task(
                    station, "DROP_OFF", qty, gap, load_before, current_load
                ))

            elif station.operation_state == "PICK_UP":
                gap = self._station_gap(station)
                empty_space = self.max_capacity - current_load
                qty = min(empty_space, gap)
                if qty <= 0:
                    continue

                load_before = current_load
                current_load = self._clamp_load(current_load + qty)
                peak_load = max(peak_load, current_load)
                route_tasks.append(self._build_route_task(
                    station, "PICK_UP", qty, gap, load_before, current_load
                ))

        if not route_tasks:
            self._set_standby()
            return 0

        self.route_tasks = route_tasks
        self.task_log = route_tasks
        self.route = [task["station_ref"] for task in route_tasks]
        self.load_bikes = self.current_load_at(0)
        self.peak_load = peak_load
        self.total_distance_km = self._route_distance_km(self.route)
        self.total_stops = len(self.route)
        self.completed_stops = 0
        self.route_progress_index = 0
        self.next_task = self.task_log[0]

        return self.peak_load
