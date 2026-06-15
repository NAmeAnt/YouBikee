# YouBike Routing Optimization System (MVP)

University-level operations optimization project for Taiwan YouBike redistribution.

## Features
- **Real-time Data:** Fetches live station status via TDX API.
- **Demand Analysis:** Classifies stations as Hungry, Overflow, or Safe.
- **Route Optimization:** Uses Google OR-Tools to solve Capacitated Vehicle Routing Problem (CVRP).
- **Interactive Map:** Visualizes stations and optimized truck routes.
- **Modular Design:** Clean separation of data, routing, and UI logic.

## Project Structure
- `/data`: API fetching and preprocessing.
- `/routing`: Haversine distance and VRP solver.
- `/ui`: Tkinter dashboard and map management.
- `/utils`: Constants and logging.

## Installation
```bash
pip install tkintermapview ortools requests
```

## Usage
Run the main application:
```bash
python main.py
```

## Engineering Notes
- **Distance Metric:** Haversine distance is used for the MVP. It does not account for road geometry or traffic.
- **Demand Logic:** 
  - `demand > 0`: Station lacks bikes (Deliver)
  - `demand < 0`: Station overflow (Pickup)
- **Station Classification:**
  - Overflow (> 80% bikes): Purple
  - Hungry (< 20% bikes): Red
  - Safe (40% - 60% bikes): Gray (Excluded from optimization)

## Current Project Status
- **MVP baseline:** The current codebase already includes a working Tkinter dashboard in `ui/dashboard.py`, live TDX fetching in `data/fetch_tdx.py`, and VRP routing in `routing/vrp_solver.py`.
- **Advanced prototype:** The project also contains a more ambitious version in `ui/dashboard_v2.py` with clustering, tactical UI, and multi-city dispatch logic.
- **Architecture direction:** The next step is to strengthen the data infrastructure and implementation strategy so the system moves from a demo prototype to a real deployable dispatch platform.

## MVP Limitations / 展示說明

本專案為 YouBike 補車路線規劃與任務模擬 MVP。
目前車輛數量由總調度需求量估算，並非成本最佳化結果。
路線距離主要使用 Haversine / station-to-station distance，尚未納入真實道路、交通壅塞、depot、司機成本、班次時間與 time window。
後續可擴充為 user-controlled fleet size、coverage validator、depot/shift/cost model、road distance matrix 與 full CVRP/PDVRP。

## PHẦN 4: HẠ TẦNG DỮ LIỆU VÀ QUẢN TRỊ ĐỘI XE (DATA INFRASTRUCTURE)

Để vận hành được một đội xe biến thiên và theo dõi hiệu suất thời gian thực, hệ thống không chỉ dựa vào bộ nhớ tạm mà xây dựng trên một cấu trúc CSDL quan hệ chuẩn hóa (Normalized Relational Model).

### 4.1. Sơ đồ thực thể và Mối quan hệ (ERD)
Hệ thống quản lý năng lực vận tải thông qua 5 bảng cốt lõi:
- **Vehicle_Types:** Định nghĩa "trần năng lực" cho từng loại phương tiện.
- **Vehicles:** Quản lý định danh vật lý, biển số và trạng thái hoạt động (`ACTIVE`, `MAINTENANCE`).
- **Shifts:** Định nghĩa khung giờ làm việc để lọc đội xe khả dụng.
- **Vehicle_Assignments:** Bảng phân công động, ràng buộc một xe vào một `Cluster_ID` và một `Shift_ID` cụ thể.
- **Load_Logs:** Nhật ký tải trọng real-time. Ghi lại số lượng xe tốt / xe hỏng sau mỗi điểm dừng để tính $\Delta U$ và `Empty-Mileage Ratio`.

### 4.2. Cơ chế đồng bộ hóa dữ liệu (Synchronization Pipeline)
Để giải quyết xung đột giữa dữ liệu API và thao tác con người, hệ thống vận hành theo luồng:
`TDX API` → `ETL Processor (Flattening)` → `Background Store (Redis/Cache)` → `Locking Mechanism` → `Frontend UI`.
- **Background Store:** Lưu trữ dữ liệu tạm để Admin truy vấn tức thời mà không gọi API liên tục.
- **Locking Mechanism:** Đảm bảo thao tác kéo-thả xe được khóa tạm thời khi dữ liệu mới từ API đang được xếp hàng.

## PHẦN 5: CHIẾN LƯỢC TRIỂN KHAI KỸ THUẬT (IMPLEMENTATION STRATEGY)

Hệ thống được hiện thực hóa thông qua kiến trúc phân lớp để đảm bảo khả năng mở rộng.

### 5.1. Lớp Mô hình hóa Dữ liệu (Data Modeling Layer)
Sử dụng **SQLAlchemy ORM (Python)** để ánh xạ CSDL thành các đối tượng lập trình. Điều này giúp hệ thống dễ chuyển từ SQLite sang PostgreSQL mà không cần viết lại toàn bộ mã nguồn.

### 5.2. Lớp Logic Điều phối (Dispatch Logic Layer)
- **DPDVRP Engine:** Triển khai thuật toán tìm đường ngắn nhất kết hợp ràng buộc tải trọng.
- **Cluster-based Routing:** Chia nhỏ bài toán thành các cụm độc lập để giảm độ phức tạp tính toán từ $O(n!)$ xuống mức có thể xử lý real-time.

### 5.3. Lớp Giao diện Người dùng (Presentation Layer)
- **Frontend:** Sử dụng framework hiện đại (React/Vue) kết hợp với Mapbox/Google Maps API.
- **State Management:** Sử dụng Redux hoặc Vuex để quản lý trạng thái đội xe và hover cards trên toàn màn hình.

## 🏁 TỔNG KẾT GIÁ TRỊ CỐT LÕI CỦA HỆ THỐNG (VALUE PROPOSITION)

| Tiêu chí | Mô hình Cũ (Greedy) | Hệ thống UBike Smart Dispatch | Giá trị mang lại |
| --- | --- | --- | --- |
| **Chiến lược** | Tối ưu cục bộ (Local) | Tối ưu toàn cục (Global) | Tránh tê liệt mạng lưới. |
| **Vận hành** | Thụ động (Reactive) | Chủ động (Predictive) | Giảm thời gian trạm cạn xe. |
| **Tải trọng** | Giả định cố định | Kiểm soát vật lý (Guardrails) | Loại bỏ lệnh điều phối phi lý. |
| **Giao diện** | Hiển thị thô (Raw) | Quản trị trực quan (SaaS) | Tăng tốc độ ra quyết định. |
| **Đánh giá** | Cảm tính / Quan sát | Dựa trên dữ liệu ($\Delta U$) | Minh bạch hóa hiệu suất. |

### 💡 Gợi ý cuối
Khi trình bày dự án, hãy nhấn mạnh vào **PHẦN 5**. Việc nêu rõ dùng SQLAlchemy ORM, DPDVRP và State Management sẽ chứng minh rằng đây không chỉ là ý tưởng, mà là một kế hoạch lập trình cụ thể để biến giải pháp thành sản phẩm thực tế.
