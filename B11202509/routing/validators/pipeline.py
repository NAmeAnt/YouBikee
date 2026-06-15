from .capacity_validator import CapacityValidator
from .route_validator import RouteValidator
from .simulation_validator import SimulationValidator
from routing.core import ValidationResult


class RoutingValidationPipeline:
    """planner -> validator -> repair -> simulation gate.

    Repair is intentionally not implemented yet; invalid routes are blocked
    before reaching UI rendering.
    """

    def __init__(self, route_validator=None, capacity_validator=None, simulation_validator=None):
        self.route_validator = route_validator or RouteValidator()
        self.capacity_validator = capacity_validator or CapacityValidator()
        self.simulation_validator = simulation_validator or SimulationValidator()

    def validate(self, vehicle, tasks):
        result = ValidationResult()
        result.extend(self.route_validator.validate(vehicle, tasks))
        result.extend(self.capacity_validator.validate(vehicle, tasks))
        result.extend(self.simulation_validator.validate(vehicle, tasks))
        return result

