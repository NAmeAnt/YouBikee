from utils.constants import COLOR_OVERFLOW, COLOR_HUNGRY, COLOR_SAFE, COLOR_UNKNOWN

def calculate_demand(station):
    """
    Demand logic:
    demand > 0 = lacks bikes (deliver)
    demand < 0 = overflow (pickup)
    """
    capacity = station['capacity']
    available = station['available_bikes']
    
    if capacity == 0:
        return 0, COLOR_UNKNOWN, "Safe"

    ratio = available / capacity
    
    # Classification
    if ratio > 0.8:
        # Overflow: want to remove bikes. target 50%
        demand = int(capacity * 0.5 - available) # e.g., 25 - 28 = -3
        return demand, COLOR_OVERFLOW, "Overflow"
    elif ratio < 0.2:
        # Hungry: want to add bikes. target 50%
        demand = int(capacity * 0.5 - available) # e.g., 25 - 3 = 22
        return demand, COLOR_HUNGRY, "Hungry"
    elif 0.4 <= ratio <= 0.6:
        return 0, COLOR_SAFE, "Safe"
    else:
        return 0, COLOR_SAFE, "Normal"

def preprocess_stations(raw_data):
    processed = []
    for s in raw_data:
        demand, color, status = calculate_demand(s)
        s['demand'] = demand
        s['color'] = color
        s['status'] = status
        processed.append(s)
    return processed

def filter_optimization_stations(processed_data):
    # Exclude Safe/Normal stations from routing to reduce complexity
    return [s for s in processed_data if s['demand'] != 0]
