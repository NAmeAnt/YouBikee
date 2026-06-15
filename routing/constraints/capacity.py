def clamp_load(load, capacity):
    return max(0, min(int(load), int(capacity)))

