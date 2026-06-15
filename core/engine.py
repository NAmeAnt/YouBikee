import math
import os
import logging

os.environ.setdefault("OMP_NUM_THREADS", "1")

# Safe import for scikit-learn
try:
    from sklearn.cluster import KMeans
    HAS_SKLEARN = True
except ImportError:
    HAS_SKLEARN = False

# Safe import for ortools
try:
    from ortools.constraint_solver import routing_enums_pb2
    from ortools.constraint_solver import pywrapcp
    HAS_ORTOOLS = True
except (ImportError, AttributeError, OSError):
    HAS_ORTOOLS = False

from routing.validators import RoutingValidationPipeline


def safe_print(message):
    try:
        print(message)
    except UnicodeEncodeError:
        print(str(message).encode("ascii", errors="replace").decode("ascii"))


class DispatchEngine:
    def __init__(self, stations, vehicles):
        self.stations = stations
        self.vehicles = vehicles # List of Vehicle objects (active vehicles only)
        self.clusters = {} # cluster_id -> [stations]
        self.validation_pipeline = RoutingValidationPipeline()
        self.logger = logging.getLogger("UBikeSystem")

    def _log_solver_path(self, vehicle, solver_name, detail=""):
        suffix = f" ({detail})" if detail else ""
        message = f"[SOLVER] {vehicle.vehicle_id} solved by {solver_name}{suffix}"
        if self.logger:
            self.logger.info(message)
        else:
            safe_print(message)

    def _log_route_warning(self, vehicle, active_count):
        message = (
            f"[ROUTE WARNING] {vehicle.vehicle_id} cluster targets > 15, "
            f"route may be truncated ({active_count} targets)"
        )
        if self.logger:
            self.logger.warning(message)
        else:
            safe_print(message)

    def _calculate_haversine_distance(self, lat1, lng1, lat2, lng2):
        EARTH_RADIUS = 6371.0
        p_lat1, p_lng1 = math.radians(lat1), math.radians(lng1)
        p_lat2, p_lng2 = math.radians(lat2), math.radians(lng2)
        dlat = p_lat2 - p_lat1
        dlng = p_lng2 - p_lng1
        a = math.sin(dlat / 2)**2 + math.cos(p_lat1) * math.cos(p_lat2) * math.sin(dlng / 2)**2
        c = 2 * math.asin(math.sqrt(a))
        return int(c * EARTH_RADIUS * 1000)

    def _station_workload(self, station):
        workload_fn = getattr(station, "dispatch_workload", None)
        if callable(workload_fn):
            return max(0, workload_fn())

        state = getattr(station, "operation_state", "SAFE")
        if state == "DROP_OFF":
            return max(0, station.ideal_bikes - station.current_bikes)
        if state == "PICK_UP":
            return max(0, station.current_bikes - station.ideal_bikes)
        return 0

    def _station_signed_demand(self, station):
        workload = self._station_workload(station)
        state = getattr(station, "operation_state", "SAFE")
        if state == "PICK_UP":
            return workload
        if state == "DROP_OFF":
            return -workload
        return 0

    def _is_dispatch_target(self, station):
        return (
            getattr(station, "operation_state", "SAFE") in ["DROP_OFF", "PICK_UP"]
            and self._station_workload(station) > 0
            and getattr(station, "lat", None) is not None
            and getattr(station, "lng", None) is not None
        )

    def run_clustering(self):
        """
        [V10.1 Architecture]: Fault-Tolerant Dynamic Spatial Clustering
        """
        if not self.stations or not self.vehicles:
            return
            
        k_active = len(self.vehicles)
        active_stations = [s for s in self.stations if self._is_dispatch_target(s)]
        if not active_stations:
            self.clusters = {}
            for vehicle in self.vehicles:
                vehicle.route = []
                vehicle.total_distance_km = 0.0
            return self.clusters
            
        coords = [[s.lat, s.lng] for s in active_stations]
        k_active = min(k_active, len(coords))
        
        if k_active > 0:
            if HAS_SKLEARN:
                try:
                    kmeans = KMeans(n_clusters=k_active, random_state=42, n_init='auto')
                    cluster_labels = kmeans.fit_predict(coords).tolist()
                except Exception as e:
                    safe_print(f"⚠️ K-Means DLL or Execution Error: {e}, falling back to slicing.")
                    cluster_labels = self._fallback_clustering(active_stations, k_active)
            else:
                safe_print("⚠️ sklearn not found, using fallback clustering.")
                cluster_labels = self._fallback_clustering(active_stations, k_active)
            
            new_clusters = {i: [] for i in range(k_active)}
            for idx, s in enumerate(active_stations):
                cluster_id = cluster_labels[idx]
                new_clusters[cluster_id].append(s)
                s.cluster_id = f"CLUSTER_{cluster_id + 1}"
                
            self.clusters = new_clusters
        else:
            self.clusters = {}
            
        return self.clusters

    def _fallback_clustering(self, stations, k_active):
        """Pure-Python fallback for clustering if sklearn fails."""
        cluster_labels = []
        if k_active <= 0: return []
        avg = len(stations) / k_active
        for i in range(len(stations)):
            cluster_id = min(int(i / avg), k_active - 1)
            cluster_labels.append(cluster_id)
        return cluster_labels

    def _initial_load_for_route(self, vehicle, stations):
        calculate_initial_load = getattr(vehicle, "calculate_initial_load", None)
        if callable(calculate_initial_load):
            return calculate_initial_load(stations)
        total_dropoff = sum(
            self._station_workload(station)
            for station in stations
            if getattr(station, "operation_state", "") == "DROP_OFF"
        )
        return max(0, min(int(total_dropoff), int(getattr(vehicle, "max_capacity", 0) or 0)))

    def _capacity_feasible_greedy_route(self, vehicle, candidate_stations):
        unvisited = [station for station in (candidate_stations or []) if self._is_dispatch_target(station)]
        if not unvisited:
            return [], 0.0

        current_load = self._initial_load_for_route(vehicle, unvisited)
        capacity = int(getattr(vehicle, "max_capacity", 0) or 0)
        route = []
        current_station = None
        total_dist_meters = 0

        while unvisited:
            best_idx = None
            best_dist = float("inf")

            for idx, station in enumerate(unvisited):
                gap = self._station_workload(station)
                if getattr(station, "operation_state", "") == "DROP_OFF":
                    qty = min(current_load, gap)
                elif getattr(station, "operation_state", "") == "PICK_UP":
                    qty = min(capacity - current_load, gap)
                else:
                    qty = 0

                if qty <= 0:
                    continue

                if current_station is None:
                    distance = 0
                else:
                    distance = self._calculate_haversine_distance(
                        current_station.lat, current_station.lng,
                        station.lat, station.lng
                    )

                if distance < best_dist:
                    best_dist = distance
                    best_idx = idx

            if best_idx is None:
                break

            next_station = unvisited.pop(best_idx)
            gap = self._station_workload(next_station)
            if getattr(next_station, "operation_state", "") == "DROP_OFF":
                qty = min(current_load, gap)
                current_load -= qty
            else:
                qty = min(capacity - current_load, gap)
                current_load += qty

            current_load = max(0, min(current_load, capacity))
            if current_station is not None:
                total_dist_meters += best_dist
            current_station = next_station
            route.append(next_station)

        return route, round(total_dist_meters / 1000.0, 2)

    def validate_route(self, vehicle, tasks):
        result = self.validation_pipeline.validate(vehicle, tasks)
        for issue in result.issues:
            if issue.code == "CAPACITY VIOLATION":
                safe_print(
                    f"[CAPACITY VIOLATION] {issue.vehicle_id}, "
                    f"load={issue.load}, station={issue.station_name or '未知站點'}"
                )
            else:
                safe_print(issue.format())
        return result.ok

    def solve_routing(self):
        """
        [V10.1 Architecture]: Fault-Tolerant Routing
        Tries Google OR-Tools CVRP first, falls back to a Greedy Haversine if it fails.
        """
        if HAS_ORTOOLS:
            try:
                return self._solve_ortools_cvrp()
            except Exception as e:
                safe_print(f"⚠️ OR-Tools DLL or Execution Error: {e}, falling back to Greedy Haversine.")
                return self._solve_greedy_fallback("fallback due to exception")
        else:
            safe_print("OR-Tools 未安裝，使用簡化路線演算法。")
            return self._solve_greedy_fallback("missing package")

    def _solve_ortools_cvrp(self):
        routes_map = {}
        for idx, vehicle in enumerate(self.vehicles):
            cluster_stations = self.clusters.get(idx, [])
            active = [s for s in cluster_stations if self._is_dispatch_target(s)]
            
            # Require at least 2 points to route
            if not active or len(active) < 2:
                vehicle.route = active
                vehicle.total_distance_km = 0.0
                routes_map[vehicle.vehicle_id] = active
                self._log_solver_path(vehicle, "OR-Tools", f"trivial {len(active)} target")
                continue
                
            # Limit to 15 stations per vehicle for reasonable compute time
            if len(active) > 15:
                self._log_route_warning(vehicle, len(active))
            targets = active[:15] 

            distance_matrix = [[0] * len(targets) for _ in range(len(targets))]
            for i in range(len(targets)):
                for j in range(len(targets)):
                    if i != j:
                        distance_matrix[i][j] = self._calculate_haversine_distance(
                            targets[i].lat, targets[i].lng,
                            targets[j].lat, targets[j].lng
                        )

            demands = [self._station_signed_demand(st) for st in targets]

            manager = pywrapcp.RoutingIndexManager(len(distance_matrix), 1, [0], [0])
            routing = pywrapcp.RoutingModel(manager)

            def distance_callback(from_index, to_index):
                from_node = manager.IndexToNode(from_index)
                to_node = manager.IndexToNode(to_index)
                return distance_matrix[from_node][to_node]

            transit_callback_index = routing.RegisterTransitCallback(distance_callback)
            routing.SetArcCostEvaluatorOfAllVehicles(transit_callback_index)

            def demand_callback(from_index):
                from_node = manager.IndexToNode(from_index)
                return demands[from_node]

            demand_callback_index = routing.RegisterUnaryTransitCallback(demand_callback)
            routing.AddDimensionWithVehicleCapacity(
                demand_callback_index,
                0, 
                [vehicle.max_capacity], 
                False, 
                "Capacity"
            )
            capacity_dimension = routing.GetDimensionOrDie("Capacity")
            initial_load = self._initial_load_for_route(vehicle, targets)
            capacity_dimension.CumulVar(routing.Start(0)).SetRange(initial_load, initial_load)

            # Open VRP Setup
            routing.SetEndNodeEvaluatorOfVehicle(0, 0)

            search_parameters = pywrapcp.DefaultRoutingSearchParameters()
            search_parameters.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
            search_parameters.time_limit.seconds = 2 # Prevent blocking UI

            solution = routing.SolveWithParameters(search_parameters)

            if solution:
                ordered_route = []
                index = routing.Start(0)
                total_distance_meters = 0

                while not routing.IsEnd(index):
                    node_index = manager.IndexToNode(index)
                    ordered_route.append(targets[node_index])
                    previous_index = index
                    index = solution.Value(routing.NextVar(index))
                    if not routing.IsEnd(index):
                        total_distance_meters += routing.GetArcCostForVehicle(previous_index, index, 0)

                vehicle.route = ordered_route
                vehicle.total_distance_km = round(total_distance_meters / 1000.0, 2)
                routes_map[vehicle.vehicle_id] = ordered_route
                self._log_solver_path(vehicle, "OR-Tools")
            else:
                fallback_route, fallback_distance = self._capacity_feasible_greedy_route(vehicle, targets)
                vehicle.route = fallback_route
                vehicle.total_distance_km = fallback_distance
                routes_map[vehicle.vehicle_id] = fallback_route
                self._log_solver_path(vehicle, "Greedy fallback", "OR-Tools no solution")
            
        return routes_map

    def _solve_greedy_fallback(self, reason=""):
        """Pure-Python Greedy fallback with Capacity Guardrails."""
        routes_map = {}
        for idx, vehicle in enumerate(self.vehicles):
            cluster_stations = self.clusters.get(idx, [])
            active = [s for s in cluster_stations if self._is_dispatch_target(s)]
            
            if not active:
                vehicle.route = []
                vehicle.total_distance_km = 0.0
                routes_map[vehicle.vehicle_id] = []
                self._log_solver_path(vehicle, "Greedy fallback", reason or "empty cluster")
                continue
                
            route, total_distance_km = self._capacity_feasible_greedy_route(vehicle, active)
            vehicle.route = route
            vehicle.total_distance_km = total_distance_km
            routes_map[vehicle.vehicle_id] = route
            self._log_solver_path(vehicle, "Greedy fallback", reason)
            
        return routes_map
