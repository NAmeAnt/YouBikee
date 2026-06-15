import math


PICKUP_TYPES = {"PICK_UP", "pickup", "回收"}
DROPOFF_TYPES = {"DROP_OFF", "dropoff", "投放"}


def vehicle_id(vehicle):
    return str(getattr(vehicle, "vehicle_id", "未知車輛"))


def vehicle_capacity(vehicle):
    return int(getattr(vehicle, "capacity", getattr(vehicle, "max_capacity", 0)) or 0)


def vehicle_initial_load(vehicle):
    if hasattr(vehicle, "initial_load_bikes"):
        return int(getattr(vehicle, "initial_load_bikes", 0) or 0)
    initial_load = getattr(vehicle, "initial_load", None)
    if callable(initial_load):
        return int(initial_load() or 0)
    return int(getattr(vehicle, "load_bikes", 0) or 0)


def station_name(station):
    if station is None:
        return "未知站點"
    return str(getattr(station, "name", getattr(station, "station_name", "未知站點")))


def station_key(station):
    if station is None:
        return None
    for attr in ("station_id", "StationUID", "uid", "id"):
        value = getattr(station, attr, None)
        if value:
            return str(value)
    name = station_name(station)
    lat = getattr(station, "lat", None)
    lng = getattr(station, "lng", None)
    return f"{name}:{lat}:{lng}"


def task_station(task):
    if isinstance(task, dict):
        return task.get("station_ref")
    if hasattr(task, "station"):
        return getattr(task, "station")
    if hasattr(task, "lat") and hasattr(task, "lng"):
        return task
    return None


def task_qty(task):
    if isinstance(task, dict):
        return max(0, int(task.get("qty", task.get("amount", 0)) or 0))
    qty = getattr(task, "qty", getattr(task, "amount", None))
    if qty is not None:
        return max(0, int(qty or 0))
    station = task_station(task)
    workload = getattr(station, "dispatch_workload", None)
    if callable(workload):
        return max(0, int(workload() or 0))
    return 0


def task_type(task):
    if isinstance(task, dict):
        raw_values = (
            task.get("type", ""),
            task.get("task_type", ""),
            task.get("action", ""),
        )
    else:
        raw_values = (
            getattr(task, "type", ""),
            getattr(task, "task_type", ""),
            getattr(task, "action", ""),
            getattr(task_station(task), "operation_state", ""),
        )

    for raw in raw_values:
        if raw in PICKUP_TYPES:
            return "PICK_UP"
        if raw in DROPOFF_TYPES:
            return "DROP_OFF"
    return ""


def has_coordinate(station):
    if station is None:
        return False
    lat = getattr(station, "lat", None)
    lng = getattr(station, "lng", None)
    return isinstance(lat, (int, float)) and isinstance(lng, (int, float))


def coordinate_is_valid(station):
    if not has_coordinate(station):
        return False
    lat = float(getattr(station, "lat"))
    lng = float(getattr(station, "lng"))
    return -90 <= lat <= 90 and -180 <= lng <= 180


def haversine_km(a, b):
    if not coordinate_is_valid(a) or not coordinate_is_valid(b):
        return float("inf")

    earth_radius = 6371.0
    lat1, lng1 = math.radians(float(a.lat)), math.radians(float(a.lng))
    lat2, lng2 = math.radians(float(b.lat)), math.radians(float(b.lng))
    dlat = lat2 - lat1
    dlng = lng2 - lng1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    return 2 * earth_radius * math.asin(math.sqrt(h))

