from routing.core import (
    ValidationResult,
    station_name,
    task_qty,
    task_station,
    task_type,
    vehicle_capacity,
    vehicle_id,
    vehicle_initial_load,
)


class SimulationValidator:
    """Validate step-by-step load transitions generated for simulation."""

    def validate(self, vehicle, tasks):
        result = ValidationResult()
        capacity = vehicle_capacity(vehicle)
        load = vehicle_initial_load(vehicle)
        vid = vehicle_id(vehicle)

        for index, task in enumerate(tasks or []):
            qty = task_qty(task)
            op = task_type(task)
            station = task_station(task)
            name = station_name(station)

            if qty <= 0:
                result.error(
                    "SIM_QTY_INVALID",
                    "任務調度量必須大於 0",
                    vehicle_id=vid,
                    station_name=name,
                    step_index=index,
                )
                continue

            if op not in {"PICK_UP", "DROP_OFF"}:
                result.error(
                    "SIM_TASK_TYPE_INVALID",
                    "任務類型必須為回收或投放",
                    vehicle_id=vid,
                    station_name=name,
                    step_index=index,
                )
                continue

            recorded_before = task.get("load_before") if isinstance(task, dict) else None
            if recorded_before is not None and int(recorded_before) != load:
                result.error(
                    "SIM_LOAD_BEFORE_MISMATCH",
                    "任務 load_before 與模擬載重不一致",
                    vehicle_id=vid,
                    station_name=name,
                    step_index=index,
                    load=load,
                    capacity=capacity,
                )

            if op == "PICK_UP":
                next_load = load + qty
                self._validate_station_pickup(result, vehicle, station, qty, index)
            else:
                next_load = load - qty
                self._validate_station_dropoff(result, vehicle, station, qty, index)

            if next_load < 0 or next_load > capacity:
                result.error(
                    "SIM_LOAD_TRANSITION_INVALID",
                    "任務完成後載重超出合法範圍",
                    vehicle_id=vid,
                    station_name=name,
                    step_index=index,
                    load=next_load,
                    capacity=capacity,
                )

            recorded_after = task.get("load_after") if isinstance(task, dict) else None
            if recorded_after is not None and int(recorded_after) != next_load:
                result.error(
                    "SIM_LOAD_AFTER_MISMATCH",
                    "任務 load_after 與模擬載重不一致",
                    vehicle_id=vid,
                    station_name=name,
                    step_index=index,
                    load=next_load,
                    capacity=capacity,
                )

            load = next_load

        return result

    def _validate_station_pickup(self, result, vehicle, station, qty, index):
        if station is None:
            return
        current = int(getattr(station, "current_bikes", 0) or 0)
        if current - qty < 0:
            result.error(
                "SIM_STATION_PICKUP_INVALID",
                "回收量不可超過站點現有車輛",
                vehicle_id=vehicle_id(vehicle),
                station_name=station_name(station),
                step_index=index,
            )

    def _validate_station_dropoff(self, result, vehicle, station, qty, index):
        if station is None:
            return
        current = int(getattr(station, "current_bikes", 0) or 0)
        capacity = int(getattr(station, "capacity", 0) or 0)
        if capacity > 0 and current + qty > capacity:
            result.error(
                "SIM_STATION_DROPOFF_INVALID",
                "投放量不可超過站點剩餘空位",
                vehicle_id=vehicle_id(vehicle),
                station_name=station_name(station),
                step_index=index,
            )


def validate_simulation_steps(vehicle, tasks):
    return SimulationValidator().validate(vehicle, tasks)

