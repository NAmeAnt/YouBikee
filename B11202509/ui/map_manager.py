import tkintermapview
from utils.constants import DEFAULT_LAT, DEFAULT_LON, DEFAULT_ZOOM

class MapManager:
    def __init__(self, parent_frame):
        self.map_widget = tkintermapview.TkinterMapView(parent_frame, corner_radius=0)
        self.map_widget.pack(fill="both", expand=True)
        self.map_widget.set_position(DEFAULT_LAT, DEFAULT_LON)
        self.map_widget.set_zoom(DEFAULT_ZOOM)
        
        self.markers = {} # UID -> marker_object
        self.routes = {}  # VehicleID -> list of route objects

    def clear_overlays(self):
        try:
            self.map_widget.delete_all_marker()
        except Exception:
            for marker in self.markers.values():
                try:
                    marker.delete()
                except Exception:
                    pass

        delete_all_path = getattr(self.map_widget, "delete_all_path", None)
        if callable(delete_all_path):
            try:
                delete_all_path()
            except Exception:
                for route_list in self.routes.values():
                    for route in route_list:
                        try:
                            route.delete()
                        except Exception:
                            pass
        else:
            for route_list in self.routes.values():
                for route in route_list:
                    try:
                        route.delete()
                    except Exception:
                        pass

        self.markers = {}
        self.routes = {}

    def update_markers(self, stations_to_display):
        """Optimized marker update: UID based."""
        new_uids = {s['uid'] for s in stations_to_display}
        
        # 1. Remove markers not in current list
        uids_to_remove = set(self.markers.keys()) - new_uids
        for uid in uids_to_remove:
            self.markers[uid].delete()
            del self.markers[uid]
            
        # 2. Add or Update
        for s in stations_to_display:
            uid = s['uid']
            # Drivers view: Sequence, Name, Task
            display_name = s.get('display_name', s['name'])
            text = f"{display_name}\nHiện tại: {s.get('available_bikes', 'N/A')}/{s.get('capacity', 'N/A')}"
            color = s['color']
            
            if uid in self.markers:
                self.markers[uid].delete()
            
            self.markers[uid] = self.map_widget.set_marker(
                s['lat'], s['lon'], 
                text=text, 
                marker_color_circle=color
            )

    def clear_markers(self):
        try:
            self.map_widget.delete_all_marker()
        except Exception:
            for marker in self.markers.values():
                try:
                    marker.delete()
                except Exception:
                    pass
        self.markers = {}

    def clear_routes(self, vehicle_id=None):
        if vehicle_id is not None:
            if str(vehicle_id) in self.routes:
                for route in self.routes[str(vehicle_id)]:
                    route.delete()
                del self.routes[str(vehicle_id)]
        else:
            delete_all_path = getattr(self.map_widget, "delete_all_path", None)
            if callable(delete_all_path):
                try:
                    delete_all_path()
                except Exception:
                    for v_id in list(self.routes.keys()):
                        for route in self.routes[v_id]:
                            try:
                                route.delete()
                            except Exception:
                                pass
            else:
                for v_id in list(self.routes.keys()):
                    for route in self.routes[v_id]:
                        try:
                            route.delete()
                        except Exception:
                            pass
            self.routes = {}

    def draw_route(self, path_coordinates, color="blue", name=None, vehicle_id=0):
        v_id_str = str(vehicle_id)
        if v_id_str not in self.routes:
            self.routes[v_id_str] = []
            
        route = self.map_widget.set_path(path_coordinates, color=color, name=name)
        self.routes[v_id_str].append(route)
        return route
