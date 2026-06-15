YOUBIKE_PREFIXES = ("YouBike2.0_", "YouBike1.0_", "YouBike_")


def clean_station_display_name(station_name):
    text = str(station_name or "").strip()
    for prefix in YOUBIKE_PREFIXES:
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
            break

    if len(text) > 1 and text.endswith("站"):
        text = text[:-1].strip()

    return text or str(station_name or "").strip()


def truncate_display_name(name, max_chars=None):
    text = str(name or "").strip()
    if max_chars is None or max_chars <= 0 or len(text) <= max_chars:
        return text
    if max_chars <= 1:
        return text[:max_chars]
    return f"{text[:max_chars - 1]}…"


def station_display_name(station, max_chars=None):
    if station is None:
        return "—"

    display_name = getattr(station, "display_name", None)
    if not display_name:
        display_name = clean_station_display_name(getattr(station, "name", station))
        try:
            setattr(station, "display_name", display_name)
        except Exception:
            pass

    return truncate_display_name(display_name, max_chars)
