import math

from routing.constraints import DEFAULT_MAX_LEG_KM
from routing.core import (
    ValidationResult,
    haversine_km,
    station_key,
    station_name,
    task_station,
    vehicle_id,
)
from routing.core.task_utils import coordinate_is_valid


class RouteValidator:
    """Validate route-level structure before it is rendered by the UI."""

    def __init__(self, max_leg_km=DEFAULT_MAX_LEG_KM):
        self.max_leg_km = float(max_leg_km)

    def validate(self, vehicle, tasks):
        result = ValidationResult()
        vid = vehicle_id(vehicle)
        task_list = list(tasks or [])

        if not task_list:
            result.error("ROUTE_EMPTY", "路線不可為空", vehicle_id=vid)
            return result

        seen = set()
        stations = []
        for index, task in enumerate(task_list):
            station = task_station(task)
            name = station_name(station)
            key = station_key(station)

            if station is None:
                result.error(
                    "ROUTE_STATION_MISSING",
                    "路線任務缺少站點資料",
                    vehicle_id=vid,
                    step_index=index,
                )
                continue

            if not coordinate_is_valid(station):
                result.error(
                    "ROUTE_COORDINATE_INVALID",
                    "站點座標不合法",
                    vehicle_id=vid,
                    station_name=name,
                    step_index=index,
                )

            if key in seen:
                result.error(
                    "ROUTE_DUPLICATE_STATION",
                    "同一路線不可重複停靠同一站點",
                    vehicle_id=vid,
                    station_name=name,
                    step_index=index,
                )
            seen.add(key)
            stations.append(station)

        for index, (current_station, next_station) in enumerate(zip(stations, stations[1:]), start=1):
            distance_km = haversine_km(current_station, next_station)
            if not math.isfinite(distance_km) or distance_km < 0:
                result.error(
                    "ROUTE_DISTANCE_INVALID",
                    "站點間距離不可計算",
                    vehicle_id=vid,
                    station_name=station_name(next_station),
                    step_index=index,
                )
            elif distance_km > self.max_leg_km:
                result.error(
                    "ROUTE_DISTANCE_UNREASONABLE",
                    f"站點間距離超過 {self.max_leg_km:.0f} km",
                    vehicle_id=vid,
                    station_name=station_name(next_station),
                    step_index=index,
                )

        total_distance = float(getattr(vehicle, "total_distance_km", 0.0) or 0.0)
        if total_distance < 0:
            result.error(
                "ROUTE_TOTAL_DISTANCE_INVALID",
                "路線總距離不可為負數",
                vehicle_id=vid,
            )

        return result


def validate_route_structure(vehicle, tasks):
    return RouteValidator().validate(vehicle, tasks)

