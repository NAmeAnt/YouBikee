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


class CapacityValidator:
    """Validate cumulative vehicle load for route tasks."""

    def validate(self, vehicle, tasks):
        result = ValidationResult()
        capacity = vehicle_capacity(vehicle)
        load = vehicle_initial_load(vehicle)
        vid = vehicle_id(vehicle)

        if capacity <= 0:
            result.error(
                "CAPACITY_INVALID",
                "車輛容量必須大於 0",
                vehicle_id=vid,
                load=load,
                capacity=capacity,
            )
            return result

        if load < 0 or load > capacity:
            result.error(
                "CAPACITY VIOLATION",
                "初始載重超出車輛容量",
                vehicle_id=vid,
                load=load,
                capacity=capacity,
            )

        for index, task in enumerate(tasks or []):
            qty = task_qty(task)
            op = task_type(task)
            station = task_station(task)
            if op == "PICK_UP":
                load += qty
            elif op == "DROP_OFF":
                load -= qty
            else:
                continue

            if load < 0 or load > capacity:
                result.error(
                    "CAPACITY VIOLATION",
                    "路線累積載重超出容量限制",
                    vehicle_id=vid,
                    station_name=station_name(station),
                    step_index=index,
                    load=load,
                    capacity=capacity,
                )

        return result


def validate_capacity(vehicle, tasks):
    return CapacityValidator().validate(vehicle, tasks)

