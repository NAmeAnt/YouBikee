from ortools.constraint_solver import routing_enums_pb2
from ortools.constraint_solver import pywrapcp

class VRPSolver:
    def __init__(self, stations, vehicle_capacities, depot_index=0, initial_loads=None):
        self.stations = stations
        self.vehicle_capacities = vehicle_capacities
        self.depot_index = depot_index
        self.distance_matrix = None
        self.demands = [s['demand'] for s in stations]
        self.initial_loads = initial_loads or self._default_initial_loads()

    def _default_initial_loads(self):
        total_dropoff = sum(abs(demand) for demand in self.demands if demand < 0)
        return [
            max(0, min(int(capacity), int(total_dropoff)))
            for capacity in self.vehicle_capacities
        ]

    def solve(self, distance_matrix):
        self.distance_matrix = distance_matrix
        
        # Create the routing index manager.
        manager = pywrapcp.RoutingIndexManager(
            len(self.distance_matrix),
            len(self.vehicle_capacities),
            self.depot_index
        )

        # Create Routing Model.
        routing = pywrapcp.RoutingModel(manager)

        # Create and register a transit callback.
        def distance_callback(from_index, to_index):
            """Returns the distance between the two nodes."""
            from_node = manager.IndexToNode(from_index)
            to_node = manager.IndexToNode(to_index)
            return self.distance_matrix[from_node][to_node]

        transit_callback_index = routing.RegisterTransitCallback(distance_callback)

        # Define cost of each arc.
        routing.SetArcCostEvaluatorOfAllVehicles(transit_callback_index)

        # Add Capacity constraint.
        def demand_callback(from_index):
            """Returns the demand of the node."""
            from_node = manager.IndexToNode(from_index)
            # Signed demand: pickup is positive, dropoff is negative.
            return self.demands[from_node]

        demand_callback_index = routing.RegisterUnaryTransitCallback(demand_callback)
        
        routing.AddDimensionWithVehicleCapacity(
            demand_callback_index,
            0,  # no artificial slack; load must stay within capacity
            self.vehicle_capacities,  # vehicle maximum capacities
            False,  # start cumul is fixed explicitly below
            'Capacity'
        )
        
        capacity_dimension = routing.GetDimensionOrDie('Capacity')
        for i in range(len(self.vehicle_capacities)):
            index = routing.Start(i)
            initial_load = max(0, min(int(self.initial_loads[i]), int(self.vehicle_capacities[i])))
            capacity_dimension.CumulVar(index).SetRange(initial_load, initial_load)

        # Setting first solution heuristic.
        search_parameters = pywrapcp.DefaultRoutingSearchParameters()
        search_parameters.first_solution_strategy = (
            routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
        )
        search_parameters.local_search_metaheuristic = (
            routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
        )
        search_parameters.time_limit.seconds = 5

        # Solve the problem.
        solution = routing.SolveWithParameters(search_parameters)

        if solution:
            return self._extract_routes(manager, routing, solution)
        else:
            return None

    def _extract_routes(self, manager, routing, solution):
        routes = []
        for vehicle_id in range(len(self.vehicle_capacities)):
            index = routing.Start(vehicle_id)
            route = []
            while not routing.IsEnd(index):
                node_index = manager.IndexToNode(index)
                route.append(node_index)
                index = solution.Value(routing.NextVar(index))
            node_index = manager.IndexToNode(index)
            route.append(node_index)
            if len(route) > 2: # Only keep non-empty routes
                routes.append({
                    "vehicle": vehicle_id,
                    "nodes": route,
                    "capacity": self.vehicle_capacities[vehicle_id],
                    "initial_load": self.initial_loads[vehicle_id]
                })
        return routes
