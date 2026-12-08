# 坐标转换系统技术方案

| 项目 | 内容 |
|---|---|
| 文档类型 | 技术方案（设计说明） |
| 适用系统 | 空间质检平台（VCS） |
| 基线版本 | v2.13 统一变换引擎 / v2.10.5 自定义 SRID / v2.24.x 当前代码 |
| 文档状态 | 现行（基于已落地实现反向整理） |
| 依据源码 | `app/services/crs_transform.py`、`custom_crs.py`、`transform_engine.py`、`app/api/v1/spatial.py`、`app/workers/tasks.py`、`script_generation.py`、`topology_checker.py` |

---

## 1. 引言

### 1.1 背景

平台需要支持 SHP / GeoJSON / GPKG / KML / DXF / MDB / GDB 等多格式矢量数据的坐标转换与空间质检。实际数据普遍存在以下问题：

- 客户数据坐标系声明形态各异：EPSG 编码、中文别名、`.prj` WKT 全文、GeoJSON `crs` 成员、无声明；
- 存在大量**自定义工程坐标系**（如上海城市坐标系、上海地方坐标系），无 EPSG 编码，无法被标准库直接引用；
- 部分导出数据存在**假东/假北参数互换**等定义缺陷，直接变换会漂移到错误位置；
- 地理坐标系（度）与投影坐标系（米）混用，导致面积/长度量算结果错误或 PROJ 异常；
- 非 WGS84 的 GeoJSON 结果若不显式声明 CRS，会被下游 GIS 工具误判为 WGS84。

### 1.2 建设目标

| 编号 | 目标 | 可度量标准 |
|---|---|---|
| G1 | CRS 解析统一化 | 支持 EPSG / 数字 / 中文别名 / WKT / proj4 / URN / `Custom:code`，解析来源可追溯 |
| G2 | 自定义坐标系全链路可用 | 无 EPSG 编码的 CRS 注册为稳定 SRID，`ST_Transform` 与 pyproj 均可用 |
| G3 | 变换正确性 | 轴序不颠倒、Z 维不丢失、异常坐标不静默通过 |
| G4 | 数据无损 | 坐标转换以副本形式产出，原文件与要素表不改动 |
| G5 | 结果可解释 | 变换前后坐标域校验，失败/跳过/告警统计随结果返回 |
| G6 | 质检量算稳健 | 面积/长度/距离量算不因 CRS 缺失或跨带而整体失败 |

### 1.3 范围界定

**范围内**：文件级矢量转换任务、已入库要素的坐标转换、自定义 SRID 注册、CRS 目录、转换结果导出、质检量算的投影策略。

**范围外**：七参数/四参数等地方坐标系与 WGS84 之间的严密大地测量转换（本项目采用 PROJ 标准变换，不含区域格网改正）；高程基准转换（仅保留 Z 值，不做高程变换）；CAD 图纸的坐标标定。

### 1.4 术语表

| 术语 | 含义 |
|---|---|
| CRS | Coordinate Reference System，坐标参考系 |
| SRID | Spatial Reference System Identifier，空间参考系统标识 |
| WKT / proj4 | CRS 的两种文本表达格式 |
| `always_xy` | pyproj 参数，强制输入输出恒为 `(x, y)` 轴序 |
| 地理坐标系 | 单位为度（经纬度），如 EPSG:4326 / 4490 |
| 投影坐标系 | 单位为米，如 CGCS2000 高斯克吕格带 |
| 假东/假北 | `False_Easting` / `False_Northing`，投影原点平移量 |
| `detected_crs` | 文件检测出的原始 CRS 声明（溯源用） |

---

## 2. 现状分析与问题定义

### 2.1 历史问题（驱动本次方案的根本原因）

| 问题 | 现象 | 根因 |
|---|---|---|
| P1 自定义 CRS 被误标 | 上海地方坐标系（米值）被 `crs_to_srid()` 回退为 `SRID=4326` | 无法映射 EPSG 时静默回退 4326 |
| P2 质检批量 500 | `ST_Transform(geom, 4549)` 把米值当经纬度 → `Invalid coordinate (2049)` | P1 + 硬编码目标投影（跨带失真） |
| P3 变换落点错误 | 上海数据落到西太平洋 `(150.99E, 0.18N)` | 源文件假东/假北互换：`x_0=-3457147.81, y_0=0` |
| P4 带号 GK 误判 | Zone 41 的合法假东 `41500000` 被“纠正”为 `y_0=41500000` → `Point outside of projection domain (2050)` | 假东互换判据过宽 |
| P5 结果被误读 | EPSG:4490 的 GeoJSON 在 QGIS 显示为 WGS84 | RFC 7946 缺省 CRS 为 WGS84，结果缺少 `crs` 成员 |
| P6 点位颠倒 | 经纬度互换 | EPSG:4326/4490 默认轴序为 `(lat, lon)` |
| P7 量算整体失败 | 无 CRS 的 CAD 平面坐标被盲标 4326，单点选带产出 EPSG:32760，全量变换抛异常 | 缺少坐标域防线 |

### 2.2 设计约束

- 必须兼容 PROJ/GDAL 生态，不能引入自研投影数学库；
- 自定义 SRID 必须**跨进程、跨重启稳定**，不能用带随机盐的 Python `hash()`；
- 注册必须幂等，支持代码升级后对既有注册行自愈；
- 变换不能污染原始数据；
- 用户输入的 WKT / proj4 是不可信输入，需校验后再传给 fiona/PostGIS；
- 告警不得静默吞掉，但除“全部要素失败”外不阻断流程。

---

## 3. 总体方案

### 3.1 设计原则

1. **坐标系显式化**：读入后先断言 CRS 来源，未定义时才回退 4326，并标记 `source=fallback-*`。
2. **单一变换入口**：新增代码统一走 `transform_engine`，避免各服务重复实现产生行为漂移。
3. **定义权威化**：PostGIS `spatial_ref_sys` 是自定义 CRS 的唯一权威定义源；pyproj 从同一行取回纠正后的 `proj4text`，保证两条变换路径数学一致。
4. **可逆溯源**：`stored_files.detected_crs` 保留客户原始声明，注册的纠正定义与原始声明分离。
5. **校验前置 + 失败可见**：变换前后做坐标域/有限值校验，统计 `failed/skipped/warnings` 随结果返回。

### 3.2 分层架构

```mermaid
flowchart TB
    subgraph L1["接入层"]
        A1["Web UI / API<br/>app/api/v1/spatial.py, data.py, batch.py"]
        A2["Celery Worker<br/>app/workers/tasks.py"]
    end
    subgraph L2["解析层"]
        B1["crs_transform.resolve_crs<br/>别名 / EPSG / 数字 / WKT / pyproj"]
        B2["custom_crs.resolve_ingest_srid<br/>自定义 SRID 生成与注册"]
        B3["transform_engine.resolve_transform_crs<br/>统一 ResolvedCRS"]
    end
    subgraph L3["变换层"]
        C1["pyproj Transformer<br/>always_xy=True"]
        C2["GeoJSON 递归变换<br/>Z 维保留"]
        C3["坐标域 / 有限值校验"]
    end
    subgraph L4["存储层"]
        D1[("spatial_ref_sys<br/>自定义 CRS 定义")]
        D2[("stored_files<br/>detected_crs / srid / is_custom")]
        D3[("transform_results<br/>转换副本")]
        D4[("spatial_feature 三分区表")]
    end
    subgraph L5["消费层"]
        E1["预览 ST_Transform→4326"]
        E2["质检量算策略<br/>native / planar / utm"]
        E3["导出 SHP/GPKG/GeoJSON"]
    end
    A1 --> B3
    A2 --> B1 --> B2 --> D1
    B3 --> B2
    B3 --> C1 --> C2 --> C3
    C3 --> D3
    B2 --> D2
    D4 --> C1
    D3 --> E3
    D4 --> E1
    D4 --> E2
```

### 3.3 核心数据流

```mermaid
sequenceDiagram
    participant U as 用户/调用方
    participant API as spatial.py
    participant E as transform_engine
    participant C as custom_crs
    participant DB as PostgreSQL/PostGIS
    participant P as pyproj

    U->>API: POST /spatial/{id}/transform?target_crs=EPSG:4490
    API->>DB: 读取 StoredFile.detected_crs
    API->>E: resolve_transform_crs(src_str)
    E->>C: resolve_ingest_srid_async(src_str)
    C->>C: parse_crs_definition → EPSG 或 proj4/wkt
    alt 无 EPSG 且可解析
        C->>DB: 确定性 SRID + 幂等注册 spatial_ref_sys
    end
    C-->>E: SridResolution(srid, is_custom, source)
    E->>DB: 取纠正后 proj4text 作为 pyproj_crs
    API->>E: resolve_transform_crs(target_crs)
    E-->>API: src/dst ResolvedCRS
    API->>E: transform_db_features(db, file_id, src, dst)
    loop 三张分区表的每个要素
        E->>DB: ST_AsText(geometry)
        E->>P: Transformer.from_crs(src,dst,always_xy=True)
        P-->>E: 新坐标（保留 Z）
        E->>E: 域校验 / 有限值校验
    end
    E-->>API: features + TransformStats
    API->>API: 注入 GeoJSON crs 成员
    API->>DB: 写入 transform_results（副本）
    API-->>U: result_id + 统计 + 告警
```

### 3.4 技术选型与论证

| 决策点 | 备选方案 | 选择 | 理由 |
|---|---|---|---|
| 投影数学实现 | 自研七参数 / GDAL / pyproj | **pyproj（PROJ）** | 标准、维护成本低；GDAL 用于文件级脚本，pyproj 用于服务内几何变换，各展所长 |
| 自定义 CRS 表达 | 仅传 WKT / 仅分配序号 / 注册 SRID | **注册到 `spatial_ref_sys` + WKT 溯源** | 让 `ST_Transform` 可用；原始声明独立保存，纠正不丢溯源 |
| 自定义 SRID 分配 | 数据库自增序列 / Python `hash()` / SHA-256 确定性 | **SHA-256 确定性哈希 + 换盐** | 跨进程/跨重启稳定；无状态；碰撞可重试 |
| 变换执行位置 | 原地更新要素表 / 生成副本 | **副本（`transform_results`）** | 原始数据不可变，支持多次不同目标 CRS 转换与回溯 |
| 面积/长度量算 | geography 球面 / 硬编码 4549 / 自适应 | **自适应 native/planar/utm** | 球面面积可为负；硬编码跨带失真；自适应消除对异常数据的整体失败 |
| 地理 CRS 轴序 | 默认轴序 / `always_xy=True` | **`always_xy=True`** | 统一 `(x,y)`，避免 4326/4490 默认 `(lat,lon)` 颠倒 |
| 结果 CRS 声明 | 省略 / 写 EPSG URN / 按类型分流 | **按 SRID 分流 URN** | RFC 7946 缺省 WGS84；自定义 SRID 伪装 EPSG 会报“未知 CRS” |

---

## 4. 详细设计

### 4.1 CRS 解析层

`resolve_crs(crs_str) -> CRSInfo(epsg, wkt, proj4)` 的解析顺序：

1. 空串 / `None` → `epsg=4326`；
2. 中文 / 常用别名查表（`s.lower()` 匹配）；
3. `EPSG:xxxx` 前缀取整数；
4. 纯数字直接视为 EPSG 编码；
5. `pyproj.CRS.from_user_input()`：能映射 EPSG 则带 `proj4`，否则保存 `wkt + proj4`；
6. `GEOGCS` / `PROJCS` / `COMPD_CS` 开头但解析失败 → 保留原始 WKT；
7. 全部失败 → 回退 `epsg=4326`。

别名表（`CRS_ALIASES`）：

| 别名 | EPSG |
|---|---|
| `国家2000`、`cgcs2000`、`china2000`、`china 2000`、`大地2000`、`4490` | 4490 |
| `wgs84`、`wgs 84`、`4326` | 4326 |
| `北京54`、`beijing54` | 4214 |
| `西安80`、`xian80` | 4610 |
| `百度`、`web墨卡托`、`web mercator`、`3857` | 3857 |

前端 `app.js` 额外维护别名映射，把 `shanghaicity` / `上海城市坐标系` → `Custom:shanghaicity`，`shanghai_local` / `上海地方坐标系` → `Custom:shanghai_local`，与后端 `Custom:code` 语义一致。

### 4.2 自定义坐标系注册层（核心）

#### 4.2.1 常量参数

| 常量 | 值 | 说明 |
|---|---|---|
| `CUSTOM_SRID_BASE` | `910000` | 自定义 SRID 起始 |
| `CUSTOM_SRID_SPAN` | `89000` | 区间 `910000 ~ 998999`，避开 EPSG 官方段与 ESRI/IAU 保留段 |
| `AUTH_NAME` | `VCS-CUSTOM` | `spatial_ref_sys.auth_name`，区分自家注册与外部占用 |
| `DEFAULT_SRID` | `4326` | 唯一允许的回退值（空 CRS / 完全不可解析） |
| `_SUSPECT_FALSE_EASTING_M` | `999000.0` | 假东/假北互换判定的假东阈值（米） |
| `GEOGRAPHIC_DOMAIN` | `(-180.0, -90.0, 180.0, 90.0)` | 地理坐标系合法域 |

#### 4.2.2 确定性 SRID 生成算法

```
proj4_norm = " ".join(proj4.split())                    # 规范空白，作为缓存键与哈希输入
digest     = sha256(f"{salt}:{proj4_norm}").hexdigest()
srid       = 910000 + int(digest[:12], 16) % 89000
```

- 哈希输入必须是**源文件声明的原始 proj4**（未纠正），保证同一历史文件在任何代码版本下推导出同一 SRID；纠正只影响入库的 `proj4text`；
- `salt` 从 `0` 到 `9` 递增重试，应对哈希碰撞 / 外部 SRID 占用；
- 进程内缓存 `_resolution_cache`（键为规范化 CRS 文本），同一文本只解析+确认注册一次；
- 提供 `resolve_ingest_srid_sync`（脚本/线程）与 `resolve_ingest_srid_async`（FastAPI 请求路径）两个语义一致的入口。

#### 4.2.3 幂等注册与自愈

写入 `spatial_ref_sys(srid, auth_name, auth_srid, srtext, proj4text)`：

- `auth_name = 'VCS-CUSTOM'`、`auth_srid = srid`；
- `srtext = (纠正后 WKT 或 proj4)[:8000]`；
- `proj4text = 纠正后 proj4`；
- 已存在同 SRID 行：`auth_name` 一致且 `proj4text/srtext` 一致 → 直接复用；不一致 → **原地 UPDATE 自愈**（支持纠正逻辑升级）；`auth_name` 非 `VCS-CUSTOM` → 视为碰撞，换盐重试。

#### 4.2.4 假东/假北互换纠正

判据（保守）：

```
|x_0| > 999000 且 y_0 == 0 且 非带号制 GK 假东  →  判定互换
带号制 GK 例外：x_0 > 0 且 (x_0 - 500000) % 1000000 == 0（如 Zone41 的 41500000）
```

纠正动作：proj4 `+x_0=<原值>→+x_0=0`、`+y_0=0→+y_0=<原 x_0>`；WKT 中 `PARAMETER["False_Easting",…]→0`、`PARAMETER["False_Northing",…]→<原 x_0>`（兼容 WKT1/WKT2 大小写变体）。

必须同时纠正 `srtext` 的原因：PostGIS 3 + PROJ6 在 `srtext` 可解析时**优先使用 srtext**，`proj4text` 仅为回退。原始声明保存在 `stored_files.detected_crs`，纠正不影响溯源。告警明确“仅影响地理定位，不影响面积/长度量算”。

#### 4.2.5 坐标域校验

- `coord_domain_warning(is_geographic, extent)`：地理坐标系下坐标超出 `[-180,-90]~[180,90]` → 告警；投影坐标系出现小数值属可疑但合法，不反向告警；
- `get_srid_is_geographic()` 判定优先级：proj4 `+proj=longlat` → 地理；其他 `+proj=` → 投影；无 proj4 时按 WKT 关键字（`PROJCRS/PROJCS/PROJECTION` vs `GEODCRS/GEOGCS`）；均不匹配 → `None`（保守兜底）；
- `validate_loaded_extent()`：入库后对三张分区表取 `ST_Extent` 聚合校验，告警不阻断。

### 4.3 统一变换层

#### 4.3.1 `ResolvedCRS` 契约

| 字段 | 语义 |
|---|---|
| `srid` | 权威 SRID，用于落库/审计/`ST_Transform`；**不可直接作为 pyproj 的 EPSG 编码** |
| `pyproj_crs` | 传给 `pyproj.Transformer.from_crs` 的定义：标准 EPSG → `EPSG:xxx`；自定义 → 库内纠正后的 `proj4text` |
| `epsg` | 能映射 EPSG 时非空，自定义为 `None` |
| `is_custom` | 是否为注册的自定义 SRID |
| `source` | `epsg` / `alias` / `wkt-custom` / `fallback-empty` / `fallback-unparseable` |
| `display` | 可读标识，如 `EPSG:4490` / `Custom:shanghaicity` |

#### 4.3.2 变换算法

- 转换器：`pyproj.Transformer.from_crs(src.pyproj_crs, dst.pyproj_crs, always_xy=True)`；
- 递归变换 GeoJSON：`Point` / `MultiPoint` / `LineString` / `MultiLineString` / `Polygon` / `MultiPolygon` / `GeometryCollection`（先递归子几何）；
- Z 维：原 `coord[2:]` 原样追加，不做高程基准转换；
- 深拷贝后变换，不污染调用方对象；
- 校验链：源域检查（地理 CRS 坐标超 `±180/±90` 告警）→ 变换 → 有限值检查（`inf/NaN` 判失败）→ 目标域检查。

#### 4.3.3 内置自定义坐标系定义

| 参数 | `Custom:shanghaicity` | `Custom:shanghai_local` |
|---|---|---|
| 投影 | Transverse_Mercator | Transverse_Mercator |
| 椭球 | Krasovsky_1940（6378245, 298.3） | CGCS2000（6378137, 298.257222101） |
| 基准 | D_Beijing_1954 | China_2000 |
| 中央子午线 | 121.275° | 121.467° |
| False_Easting | 0 | 0 |
| False_Northing | -3457147.81 | -3457000 |
| Scale_Factor / Lat_Origin | 1 / 0 | 1 / 0 |
| 单位 | meter | meter |

> 两者基准不同，与 WGS84 互转存在基准差，闭环回归测试已记录容差。

### 4.4 服务接口设计

#### 4.4.1 坐标转换 API

`POST /spatial/{file_id}/transform`

| 参数 | 位置 | 默认 | 说明 |
|---|---|---|---|
| `file_id` | path | — | `StoredFile.id` |
| `target_crs` | query | `EPSG:4490` | 目标坐标系 |
| `source_crs` | query | `None` | 源 CRS；缺省读取 `detected_crs` |

源 CRS 优先级：`source_crs` > `detected_crs` > `EPSG:4326`。显式源 CRS 落入 `fallback-*` 时返回告警。

响应：`result_id / source_crs / target_crs / transformed / total / skipped / failed / warnings`。全部要素失败/跳过 → HTTP 400 并附告警与失败计数。

下载：`GET /spatial/transform-results/{result_id}/download?format=geojson|shp|gpkg`。SHP/GPKG 从 `spatial_ref_sys.srtext` 取目标 WKT（标准 EPSG 缺失时 pyproj 兜底）；GeoJSON 注入 `crs` 成员。

#### 4.4.2 CRS 目录 API

`GET /spatial/crs/catalog`：聚合内置自定义定义 + `spatial_ref_sys` 常用 SRID，按组返回。

| 分组 | SRID 范围 |
|---|---|
| 地理 | 4326, 4490 |
| CGCS2000 3° 带 | 4513~4526（zone 25~38） |
| CGCS2000 6° 带 | 4491~4501（zone 13~23） |
| Beijing1954 3° 带 | 2401~2421（zone 25~45） |
| Xian1980 3°/6° 带 | 2349~2361 / 2327~2337 |
| WGS84 UTM | 32643~32653 |
| 常用预设 | 4326, 4490, 4519（上海）, 4520（江浙）, 2406（上海）, 32651 |

#### 4.4.3 GeoJSON CRS 声明规则

| 目标 SRID | URN |
|---|---|
| 标准 EPSG（`< 910000`） | `urn:ogc:def:crs:EPSG::<srid>` |
| 自定义（`>= 910000`） | `urn:ogc:def:crs:VCS-CUSTOM::<srid>` |

写法：`{"type":"name","properties":{"name":"urn:..."}}`；自定义 SRID 绝不伪装成 EPSG 编码。

### 4.5 文件级转换任务设计

Celery 五阶段：`格式识别 → CRS 解析 → 属性处理 → 几何修复（GeoJSON）→ 脚本生成 + 沙箱预执行 + 完整执行`。

```python
src_crs_str = job.src_crs or fmt_result.crs_info or 'EPSG:4326'
dst_crs     = resolve_crs(job.dst_crs)
```

- 源 CRS 优先级：任务 `src_crs` > 格式检测 `detected_crs`（SHP `.prj` / GeoJSON `crs` / KML `WGS84 (KML default)`）> `EPSG:4326`；
- 目标 CRS：单文件 `/convert` 必填；批量表单默认 `EPSG:4490`。

ogr2ogr 脚本：

```
ogr2ogr -f "<格式>" "<输出>" "<输入>" \
  -s_srs "<源CRS>" -t_srs "<目标CRS>" \
  -nlt PROMOTE_TO_MULTI \
  [-oo ENCODING=<检测编码>] -lco ENCODING=UTF-8 \
  --config OGR2OGR_USE_GEOS_SRS_DETECTION YES \
  [-select <字段>] [-where <条件>] -overwrite
```

Fiona 脚本：`fiona.open(..., crs=DST_CRS)` + `transform_geom(SRC_CRS, DST_CRS, geom)`（仅在两者不同时）。脚本先经沙箱预执行，失败写入 `warnings`。

### 4.6 预览与质检量算设计

- 预览：`feature_store` 按每行要素自身 SRID 自适应 `ST_Transform(geometry, 4326)`，输出 Leaflet 可用的 WGS84 GeoJSON；
- 质检量算策略 `MetricStrategy`：

| mode | 条件 | 表达式 |
|---|---|---|
| `native` | 原生 SRID 为米制投影（`+units=m` 或 `+to_meter=1`） | `ST_Area(col)` 等，零变换 |
| `planar` | SRID=0/未注册、CAD 平面坐标、bbox 越界 | 原生平面量算，零变换 |
| `utm` | 真地理坐标系且 bbox 合法 | `ST_Area(ST_Transform(col, target_srid))` 等 |

动态 UTM 选带：`zone = min(60, max(1, int((lon+180)//6)+1))`，`epsg = (32600 if lat>=0 else 32700) + zone`；先用全量 bbox 做度域防线，越界则回落 `planar`。历史硬编码 `4549` 已退役。

---

## 5. 数据设计

| 表 / 字段 | 用途 |
|---|---|
| `spatial_ref_sys` | 标准 EPSG 由 PostGIS 预置；自定义 SRID 由本方案注册（`auth_name=VCS-CUSTOM`） |
| `stored_files.detected_crs` | 客户原始 CRS 声明，溯源用，不覆盖 |
| `stored_files.detected_crs_srid` / `crs_is_custom` | 入库解析后的权威 SRID 与自定义标记 |
| `spatial_feature` 三分区表 | point / line / polygon 要素，列 typmod 已移除 SRID 约束以容纳自定义 SRID |
| `transform_results` | 转换副本：`source_crs/source_srid/target_crs/target_srid/feature_count/output_data` |
| `conversion_job` / `batch_job` | 任务输入（`src_crs/dst_crs`）与进度；批量目标默认 4490 |

导出 WKT 解析优先级：`spatial_ref_sys.srtext(srid)` → `srid < 910000` 时 `pyproj.CRS.from_epsg().to_wkt()` → `detected_crs` 中经 `CRS.from_wkt` 校验合法的 `PROJCS` → `None`。

---

## 6. 异常、降级与告警策略

| 场景 | 策略 | 可观测性 |
|---|---|---|
| CRS 空 / 不可解析 | 回退 4326，`source=fallback-*` | 显式源 CRS 时返回告警；日志 warning |
| 自定义 SRID 哈希碰撞 | 换盐最多 10 次 | 日志 warning；耗尽抛 `RuntimeError` |
| 假东/假北互换 | 自动纠正 proj4 + WKT | 告警文案记录原值与纠正值 |
| 变换抛异常 | 该要素 `failed += 1`，返回 `None` | 计入 `stats.warnings` |
| 结果含 `inf/NaN` | 判定域不匹配，要素失败 | 告警提示核对源 CRS |
| 坐标域越界 | 记录告警，仍尝试变换 | `warnings` 随 API 响应返回 |
| 全部要素失败 | HTTP 400，不产出空数据集 | 响应附失败数与告警 |
| 质检量算无法投影 | 回落 `planar`，不阻断 | 日志 warning |
| 导出 WKT 非法 | 不传给 fiona | 日志 warning，CRS 置空 |

---

## 7. 安全设计

- **输入校验**：用户输入的 WKT / proj4 先经 pyproj 解析校验；非法 WKT 不传给 fiona（避免 500）；SRID 内联进 SQL 前经 `int()` 转换。
- **租户隔离**：API 通过 `api_key.scope_clause()` / `api_key.owns()` 限定文件与转换结果的访问范围。
- **脚本沙箱**：生成的 ogr2ogr / Fiona 脚本先沙箱预执行（`sandbox_limit`），再完整执行；WHERE 条件经 AST 预验证，不使用 `eval()`。
- **SQL 注入防护**：目录查询的 SRID 列表为硬编码常量；动态表名来自固定模型枚举，非用户输入。

---

## 8. 测试与验收

### 8.1 测试分层

| 层 | 覆盖内容 | 代表测试文件 |
|---|---|---|
| 单元 | `resolve_crs` 别名/数字/WKT/异常回退、`crs_to_srid`、`transform_coords` | `tests/test_crs_transform_p5o.py` |
| 单元 | 假东/假北判据、带号 GK 例外、SRID 解析与注册 | `tests/test_custom_crs_p6b.py` |
| 单元 | `ResolvedCRS` 解析、内置定义、Z 维保留、域校验 | `tests/test_transform_engine.py`、`test_transform_engine_p6c.py` |
| 集成 | API 转换、CRS 目录、结果下载、CRS URN 注入 | `tests/test_spatial_routes.py`、`test_transform_result_crs.py` |
| 集成 | 脚本生成参数、沙箱、Worker 编排 | `tests/test_script_generation.py`、`test_tasks_worker.py`、`test_convert_p7c.py` |
| E2E | 上传→转换→下载闭环 | `tests/e2e/dashboard_kanban.py` |

### 8.2 关键验收用例

1. `resolve_crs("国家2000") == EPSG:4490`；大小写不敏感；空串回退 4326。
2. 4326 → 3857 单点变换符合已知坐标值；异常 CRS 返回原坐标并记日志。
3. 上海城市系 WGS84 → 投影 → WGS84 闭环，误差在记录的基准差容差内；Z 维不丢失。
4. `x_0=-3457147.81, y_0=0` 被纠正；`x_0=41500000`（Zone41）不被纠正。
5. 自定义 SRID 两次解析结果一致（跨缓存/重启稳定）；重复注册幂等。
6. 非 WGS84 GeoJSON 结果含 `EPSG::<srid>` URN；自定义 SRID 含 `VCS-CUSTOM::<srid>` URN。
7. 全部要素失败时返回 400 且不产生空结果；部分失败时统计正确。
8. 无 CRS 的 CAD 平面坐标质检走 `planar`，不触发 `Invalid coordinate`。

### 8.3 验收标准

- G1~G6 全部达成；上述 8 项用例通过；
- 变更 CRS 相关代码时，上述测试必须随 PR 执行（现有 CI 已覆盖）。

---

## 9. 兼容性与演进

- **版本兼容**：保留 `crs_to_srid()` / `transform_coords()` 旧接口供历史脚本调用，但新代码禁用其静默回退路径；旧转换结果在下载时按 `target_srid` 补写 `crs` 成员并纠正无效 EPSG URN。
- **升级自愈**：纠正逻辑升级后，已有 `VCS-CUSTOM` 注册行在下次解析时原地更新，无需人工迁移。
- **回滚**：自定义 SRID 注册为增量写入，回滚代码不影响既有行；转换结果为副本，删除不影响源数据。
- **后续演进方向**：接入区域格网改正模型（提升地方基准转换精度）；CRS 目录按用户常用项做个性化排序；转换前提供坐标预览与落点校验的可视化确认。

---

## 10. 风险与缓解

| 风险 | 影响 | 缓解措施 |
|---|---|---|
| 自定义 SRID 哈希碰撞（极小概率） | 注册失败 | 10 次换盐重试；耗尽抛异常并告警 |
| 纠正判据误伤合法定义 | 落点错误 | 带号 GK 例外规则；告警保留原值便于人工复核 |
| 基准差导致闭环不闭合 | 用户误判精度 | 回归测试记录容差；文档中明确说明 |
| 超大要素集转换耗时长 | API 超时 | 副本写入 + 统计返回；必要时切换 Celery 异步执行 |
| 用户误选源 CRS | 结果错位 | 源域校验告警 + 失败统计 + 坐标预览 |
| 自定义 WKT 定义被后续 PROJ 版本解读差异 | 结果漂移 | 以 `spatial_ref_sys` 统一 pyproj 与 PostGIS 定义源 |

---

## 11. 参数速查（供实施/评审使用）

| 项 | 值 / 规则 |
|---|---|
| 默认目标 CRS | `EPSG:4490` |
| 默认源 CRS | `EPSG:4326`（标记 `fallback-*`） |
| 轴序 | `always_xy=True` |
| Z 维 | 保留 `coord[2:]` |
| 自定义 SRID | `910000 + int(sha256(f"{salt}:{norm_proj4}")[:12],16) % 89000`，`salt ∈ [0,9]` |
| 命名空间 | `VCS-CUSTOM` |
| 假东互换判据 | `|x_0| > 999000 且 y_0 == 0 且 非 n×1e6+500k` |
| 地理合法域 | `[-180,-90]~[180,90]` |
| 米制量算 | native / planar / utm（`32600|32700 + zone`） |
| GeoJSON URN | `urn:ogc:def:crs:EPSG::<srid>` / `urn:ogc:def:crs:VCS-CUSTOM::<srid>` |
| 内置上海 CM | 城市系 121.275°（北京54/Krasovsky）；地方系 121.467°（CGCS2000） |
| ogr2ogr 固定参数 | `-nlt PROMOTE_TO_MULTI`、`-lco ENCODING=UTF-8`、`--config OGR2OGR_USE_GEOS_SRS_DETECTION YES` |

---

## 12. 源码索引

| 主题 | 位置 |
|---|---|
| 别名表 / `resolve_crs` | `app/services/crs_transform.py:17-78` |
| 单点变换 | `app/services/crs_transform.py:105-118` |
| 自定义 SRID 常量与算法 | `app/services/custom_crs.py:32-67` |
| 假东/假北纠正 | `app/services/custom_crs.py:75-154, 239-253` |
| 注册 / 自愈 | `app/services/custom_crs.py:256-301, 333-371` |
| 坐标域校验 | `app/services/custom_crs.py:376-397, 450-492` |
| `ResolvedCRS` 与解析 | `app/services/transform_engine.py:42-155` |
| 内置自定义系 WKT | `app/services/transform_engine.py:158-200` |
| 变换与校验 | `app/services/transform_engine.py:288-418` |
| 转换 API / URN 注入 / CRS 目录 | `app/api/v1/spatial.py:33-151, 156-198, 201-302` |
| Celery CRS 解析 | `app/workers/tasks.py:87-110, 152-166` |
| 脚本参数 | `app/services/script_generation.py:35-81, 84-167` |
| 质检量算策略 | `app/services/topology_checker.py:118-304` |
