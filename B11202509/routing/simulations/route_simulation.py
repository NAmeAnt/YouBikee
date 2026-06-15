from routing.core import task_qty, task_station, task_type


def apply_station_task_effect(task, direction=1):
    """Apply or roll back a validated route task to station bike counts."""
    station = task_station(task)
    if station is None:
        return

    qty = task_qty(task)
    if qty <= 0:
        return

    op = task_type(task)
    current = int(getattr(station, "current_bikes", 0) or 0)
    capacity = int(getattr(station, "capacity", 0) or 0)

    if direction > 0:
        if op == "DROP_OFF":
            station.current_bikes = min(capacity, current + qty)
        elif op == "PICK_UP":
            station.current_bikes = max(0, current - qty)
    else:
        if op == "DROP_OFF":
            station.current_bikes = max(0, current - qty)
        elif op == "PICK_UP":
            station.current_bikes = min(capacity, current + qty)

    calculate_urgency = getattr(station, "calculate_urgency", None)
    if callable(calculate_urgency):
        calculate_urgency()

