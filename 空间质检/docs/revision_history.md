# VCS 空间质检 — 版本修订记录汇总

> **维护规则**: 每次发版追加新版本段落，不修改旧段落。  
> **最后更新**: 2026-08-27  
> **当前版本**: v2.12.0

---

## v2.12.0 — MDB (ESRI Personal Geodatabase) 支持 (2026-08-27)

**类型**: 新功能

### 变更内容

1. **MDB 格式识别**: `format_detection.py` 新增 MDB 识别，通过 Magic Bytes (`Standard Jet DB`) + 扩展名 (`.mdb`) 检测，分类为空间格式（`data_type='spatial'`）
2. **MDB 处理器**: 新建 `mdb_processor.py`，使用 pyodbc + MS Access Driver (ODBC) 读取 `.mdb` 文件中的空间表
   - 支持 WKB 和 WKT 两种几何存储格式
   - 自动检测几何类型（Point/LineString/Polygon）
   - `extract_mdb_features()` — 提取 MDB 中所有空间表的 GeoJSON features
   - `extract_mdb_to_stored_files()` — 将 MDB 表转换为 StoredFile 对象并写入数据库
3. **上传端点集成**: `data.py` upload 端点在检测到 MDB 格式时调用 `mdb_processor` 提取并入库
4. **测试覆盖**: 11 项单元测试 + 集成测试框架

### 新增文件
- `app/services/mdb_processor.py` — MDB 处理器
- `tests/test_mdb_processor.py` — MDB 处理器单元测试 (11 tests)
- `tests/test_format_detection_mdb.py` — MDB 格式检测测试
- `tests/test_upload_mdb.py` — MDB 上传端点测试
- `tests/integration/test_mdb_integration.py` — MDB 集成测试框架

### 版本追踪更新
- `BASELINE.md` — v2.12.0
- `CONTEXT.md` — v2.12.0
- `deploy_linux.sh` — v2.12.0
- `deploy_windows.bat` — v2.12.0
- `restart.bat` — v2.12.0
- `app/main.py` — version="2.12.0"

---

## v2.11.0 — 坐标转换结果管理 + Bug 修复 (2026-08-26)

**类型**: 功能重构 + Bug 修复

### 变更内容

1. **坐标转换安全重构**: 转换端点不再原地修改要素，改为生成 GeoJSON 副本存入新表 `transform_results`，支持查询、下载、删除
2. **Bug 修复 — MissingGreenlet**: `topology_checker.py` 中 `db.rollback()` 导致 ORM 对象过期，quality.py/data.py 3 个端点提前缓存 `api_key_id`
3. **Bug 修复 — 格式转换静默挂起**: 添加 Celery worker 同步回退机制，`restart.bat` 新增 Step 7 启动 Celery worker
4. **CRS 目录加载修复**: 前端 CRS 下拉改用 `_t()` 直接 fetch 绕过 `ah()` 认证检查（CRS 目录为公开端点）

### 新增数据库表
- `transform_results` — 坐标转换结果存储（`alembic/versions/0011_transform_results.py`）

### 新增 API 端点 (3)
- `GET /api/v1/spatial/transform-results` — 转换结果列表
- `GET /api/v1/spatial/transform-results/{result_id}/download` — 下载 GeoJSON
- `DELETE /api/v1/spatial/transform-results/{result_id}` — 删除结果

### 受影响文件
- `app/api/v1/spatial.py` — 重写 transform 端点 + 新增 3 个端点
- `app/api/v1/quality.py` — 修复 MissingGreenlet（2 处）
- `app/api/v1/data.py` — 修复 MissingGreenlet（1 处）
- `app/api/v1/batch.py` — 添加 Redis 不可用同步回退
- `app/models/transform_result.py` — 新增 ORM 模型
- `app/schemas/transform_result.py` — 新增 Pydantic schema
- `app/models/__init__.py` — 注册新模型
- `alembic/versions/0011_transform_results.py` — 新增迁移
- `app/frontend/index.html` — 前端转换结果表格 + 下载/删除
- `restart.bat` — 新增 Step 7 Celery worker + v2.11.0 标题

---

## v2.10.6 — 坐标转换功能修复与增强 (2026-08-25)

**类型**: Bug 修复 + 功能增强

### 问题现象
- 坐标转换页面下拉列表为空，无法选择任何已上传的文件
- 首页最近文件列表、数据预览页文件下拉同样为空

### 根因
- `/api/v1/data` 返回 `PaginatedFiles` 对象 `{items: [...], total: N, ...}`
- `loadTxFiles` / `loadPvFiles` / `loadRecent` 直接对该对象调用 `.filter()` / `.map()`
- 对象无这些方法，异常被 `try/catch` 静默吞掉，导致列表始终为空
- 数据管理页 `loadFiles` 已正确处理：`const raw=resp.items||resp`

### 修复内容

**前端 (index.html)**
1. `loadTxFiles`：修正响应解析 `(resp?.items||resp||[])`，page_size 提升至 200，下拉选项显示 CRS 标签
2. `loadPvFiles`：同样的响应格式修复
3. `loadRecent`：同样的响应格式修复
4. 坐标转换页选择文件时自动填充源 CRS（从 `detected_crs` 读取）
5. 预览区新增 CRS 信息显示（源 CRS + 坐标值）
6. 转换完成后自动刷新文件列表并重新选中当前文件

**后端 (spatial.py / feature_store.py)**
1. `transform_features_by_file`：移除内部 `commit()`（由调用方统一管理事务），移除 `api_key_id` 过滤（文件级权限已在 API 端校验）
2. `repair_features_by_file`：同样的事务管理和过滤修复
3. 坐标转换端点：转换后同步更新 `detected_crs_srid` / `crs_is_custom`，重跑图层统计聚合

---

## v2.10.5 — 自定义坐标系 SRID 注册 + 米制量算策略重构 (2026-08-24)

**类型**: Bug 修复（质检 500 根治） + 架构增强

### 问题现象
- FW.gdb.zip 上海地方坐标系文件（纯面要素）执行质检时，
  面裂隙/极大面/极小面（T09/T03/T04）必然失败，
  PostGIS 抛 `transform: Invalid coordinate (2049)`；
  其余依赖米制变换的规则（T05/T06/T07/T08）在同类型数据下同样受威胁。

### 根因链（两层缺陷叠加）
1. **入库误标 SRID**：自定义投影坐标系 `PROJCS["shanghaicity"...]`（无 EPSG 编码）
   被 `crs_transform.crs_to_srid()` 回退标记为 4326，投影米值被当作经纬度存储；
2. **量算硬编码目标投影**：v2.10.4 将量算统一 `ST_Transform(geom, 4549)`，
   对误标数据必然触发 PROJ 坐标域异常。
3. **附带发现**：源文件 WKT 存在假东/假北互换导出缺陷
   （False_Easting=-3457147.81 / False_Northing=0，实测数据按 x_0=0/y_0=-3457147.81 才落回上海），
   仅影响预览落点不影响量算，注册时自动检测并纠正。

### 方案A 实施（全部落地）
- **A1 新增 `app/services/custom_crs.py`**：
  - 无 EPSG 编码但 pyproj 可解析的 CRS → 确定性分配自定义 SRID `910000~998999`
    （SHA-256 哈希跨进程稳定，冲突换盐重试），幂等注册到 `spatial_ref_sys`
    （auth_name=`VCS-CUSTOM`）；
  - 假东/假北互换检测纠正：判据 `|x_0| > 999km 且 y_0 = 0`（合法 TM/GK 假东 ≤835km）；
    因 PostGIS+PROJ6 **优先读 srtext**，WKT 与 proj4 双修正；已注册旧行自愈更新；
    源文件原始声明完整保留于 `stored_files.detected_crs` 不影响溯源；
  - 坐标域防线：`validate_loaded_extent()` 地理坐标系下坐标超 ±180/±90 告警。
- **A2 迁移 `0009_stored_file_crs_srid.py`**：`stored_files` 增加
  `detected_crs_srid Integer NULL` / `crs_is_custom Boolean DEFAULT false`。
- **A3 入库全路径接线 `app/api/v1/data.py`**：上传/合并/重索引等 8 处调用点
  统一走 `_ingest_srid()` 解析并落元数据；异步加载器完成后执行坐标域校验，
  告警写入处理统计 `crs_warning`；GDB 分组先在主会话解析 SRID 再派发线程子任务（规避竞态）。
- **A4 存量修复工具 `scripts/repair_feature_srid.py`**：对比源文件声明 CRS 与要素实际 SRID，
  重标误标数据 + 补全元数据 + 注册自定义坐标系；默认 dry-run，`--apply` 执行，`--file-id` 过滤。
- **A5 米制量算策略重构 `app/services/topology_checker.py`**：
  硬编码 4549 替换为 `MetricStrategy` 运行期自适应 ——
  - 数据原生 SRID 为米制投影 → **native** 原生量算（零变换）；
  - 地理坐标系 → 按数据质心动选 UTM 带 EPSG:326xx(北)/327xx(南) — **utm**
    （选带查询用 `ST_PointOnSurface` 取样点；不可用 ST_Extent——其 box2d 丢失 SRID 致 transform 0 报错）；
  - 无法判定 → 兜底 4549 — **legacy**；
  - T03/T04/T06/T07/T08/T09 全部经策略生成表达式/SQL 片段；
  - T05 微短线顺带修复单位错配（原地理坐标下用"度数长度"对比米制阈值）。

### 验证结论（实测）
- 问题文件 `FW.gdb.zip/FW_CILP`(103 面) 重标 4326→918073 后：11 条规则 0 异常，
  原 500 的 T03/T04/T09 均 PASS；量算 SQL 为原生 `ST_Area(geometry)`（native 模式）；
- 4490 地理坐标测试数据自动选带 UTM 51N(EPSG:32651)，11 规则 0 异常（utm 模式）；
- 自定义 SRID 918073 变换落点由 (150.99E, 0.18N) 纠正为 (121.39E, 31.44N) 上海 ✓；
- 两个同源文件解析到同一确定性 SRID 918073（哈希复用验证 ✓）；修复脚本幂等（复跑全 ok）。

### 影响面
`custom_crs.py`(新增)、`topology_checker.py`、`api/v1/data.py`、`models/stored_file.py`、
`alembic/versions/0009_stored_file_crs_srid.py`(新增)、`scripts/repair_feature_srid.py`(新增)。
升级后需对存量数据执行一次 `python scripts/repair_feature_srid.py --apply`。

### 附：DWG 图形文件识别修复
- **现象**: 上传 `.dwg` 文件后列表分类显示"unknown/未知"，未被识别为图形文件；
- **根因**: 魔数检测正常（`AC10xx` → format_name='DWG', confidence 0.95），
  但 `format_detection.GEOMETRY_FORMATS` 分类集合遗漏 `"DWG"`，
  `detect_data_type('DWG')` 落入 unknown 分支（对照 DXF 在集合内 → geometry）；
- **限制说明**: GDAL/Fiona 无 DWG 驱动（DXF/DGN 有），DWG 仅能"识别归类"，
  要素解析需先经 ODA File Converter 转 DXF，当前栈不做解析；
- **修复**: `GEOMETRY_FORMATS` 加入 `"DWG"`；`data.py` 空间展开跳过黑名单补 `.dwg`
  （避免上传时必然失败的 Fiona 解析尝试与告警噪音）；
- **验证**: 17 种格式分类回归全对（仅 DWG 由 unknown→geometry，其余不变）、
  `_detect_and_populate` 上传路径 E2E 断言 data_type='geometry'、
  `tests/test_format_normalization.py` 8/8 通过。

### 附 2：DGN 图形文件全支持（识别 + 要素解析）
- **现象**: 与 DWG 同类缺陷——`.dgn` 分类落 unknown；且压缩包展开门控
  `VECTOR_EXTENSIONS` 不含 `.dgn`，即使识别了也不会提取要素；
- **能力实证**: GDAL 内置 DGN 驱动（V7）实测可完整读写——构造真实 DGN 样本，
  经 `detect_format` → `extract_features_from_file` 全链路提取出 Polygon 要素 ✓；
- **限制说明**: V8 格式需 ODA 驱动（本环境缺失），此类文件解析失败时按既有
  防线优雅降级（Fiona 异常捕获 → 空要素统计，不中断上传）；
- **修复**: `GEOMETRY_FORMATS` 加入 `"DGN"`；`VECTOR_EXTENSIONS` 加入 `'.dgn'`
  （压缩包子文件空间展开放行）；`spatial_loader._guess_format` 已有 `.dgn→DGN` 映射无需改动；
- **验证**: 分类矩阵 17/17、矢量门控 `.dgn=True/.dwg=False`、上传路径双格式
  E2E 断言、真实 DGN 样本要素提取 2/2、单测 8/8 通过。

### 附 3：未知格式兜底路由修复（CC.dwg UnicodeDecodeError）
- **现象**: 上传 `CC.dwg` 报 `'utf-8' codec can't decode byte 0xc0 in position 13`
  （同类：再个高线范围.dwg position 40），前端以 ⚠ 警告呈现；
- **根因**: `spatial_loader._guess_format()` 对未知扩展名兜底返回 `'GeoJSON'`
  （`.get(ext, 'GeoJSON')`）→ 二进制 DWG 被送入 `_extract_from_geojson()`
  做严格 UTF-8 `json.load` 必然崩溃；且 `_extract_from_geojson` 是唯一无
  try/except 防护的提取器，异常穿透到上传响应成为逐文件警告；
- **修复（双层）**:
  1. `_guess_format` 兜底 `'GeoJSON'` → `None`——未知扩展名走 Fiona 驱动嗅探
     （异常安全），消除整类"任意二进制当 GeoJSON 解析"缺陷；
  2. `_extract_from_geojson` 补 try/except 优雅降级为空列表（损坏/非 UTF-8
     的 .json 同样不再中断上传）；
- **验证**: CC.dwg 字节复现原错误→修复后优雅降级 0 要素；损坏 GBK .json 降级 ✓；
  合法 GeoJSON 提取回归 ✓；DXF fiona 通道回归 ✓；分类矩阵与单测 8/8 ✓；
- **部署注意**: uvicorn 无 `--reload`，代码修复后必须重启服务才生效
  （本次事故中服务自前一日运行未重启，旧代码持续触发已修复路径）。

### 附 4：DWG 要素解析全支持（LibreDWG 集成）
- **背景**: 上述修复后 DWG 可正确归类为图形文件，但 GDAL 无 DWG 驱动，
  `feature_count=0` 无法识别要素记录——用户上传实测后反馈此缺口；
- **方案**: 集成 GNU LibreDWG v0.14（win64 二进制，GPL 开源）至
  `tools/libredwg/`（dwg2dxf.exe + libredwg-0/libiconv-2/libpcre2 运行时 DLL），
  DWG→DXF 转换后复用既有 Fiona DXF 解析链路；
- **实现**:
  - 新增 `app/services/dwg_converter.py`：子进程调用 dwg2dxf（120s 超时、
    独立临时目录、非致命告警降级 debug 日志、产物用后即清）；
  - `spatial_loader`：`_guess_format` 增加 `.dwg→DWG` 路由 +
    `_extract_from_dwg()` 分支（转换失败返回空列表，不中断上传）；
  - `data.py`：`.dwg` 加入 `VECTOR_EXTENSIONS`（ZIP 子文件展开生效）、
    移出空间展开跳过名单；
- **实测**: 用户真实 CC.dwg (20KB) → DXF(100KB) → **33 个要素**
  （23 LineString + 10 MultiLineString）全链路通过；
- **回归**: 分类矩阵 17/17、上传路径模拟、GeoJSON/损坏 JSON/DXF 通道全过；
  tests 套件中 test_api 的 4 failed/5 errors 为既有 httpx 异步夹具环境问题
  （Event loop is closed，与本次改动无关）；
- **部署注意**: 服务已重启加载；存量 DWG 记录（优化#5 不留存原始字节）
  无法 reindex，需删除后重新上传。

### 附 5：DWG 闭合多段线面语义还原
- **现象**: CC.dwg 解析出的 33 个要素全部为 LineString/MultiLineString，
  用户反馈"应识别为面"；
- **根因**: DXF 中 44 条 LWPOLYLINE 全部带闭合标志（flag&1=44/44），但
  GDAL DXF 驱动默认输出线要素；`CLOSED_LINE_AS_POLYGON=YES` 打开选项在
  本环境 GDAL 版本无效（实测结果不变）；
- **修复**: `spatial_loader._cad_lines_to_polygons()`——闭合环（≥4 点且首尾
  重合容差 1e-6）提升为 Polygon：单环→Polygon、多环→MultiPolygon、
  混合 MultiLineString→拆分为面+线两要素、面积≈0 退化环与无效几何
  （make_valid 失败）保留原线形态；挂接 `_extract_from_dwg` 输出；
- **实测**: CC.dwg 33/33 全部转为 Polygon×23 + MultiPolygon×10，
  坐标域合理（CAD 本地坐标系）；
- **边界说明**: 仅作用于 DWG 转换路径；DXF 直传保持原行为（一致性改造列入
  多类型归类改进计划备选项）。

### 附 6：图层 × 几何类型二维归类 + 质检图层圈定（2026-08-25）
- **背景**: ①列表/详情仅按文件级单一 geometry_type 展示，DXF/DWG/GDB 等混合
  类型文件的线面并存被掩盖（且 fiona 对 CAD 的 layer_name 恒为 'entities'，
  真实图层藏在要素属性里）；②拓扑检查全量扫文件，无法只检指定图层。
- **数据库**（迁移 `0010_layer_stats_and_qc_scope.py`）:
  - 新表 `stored_file_layers`：文件-图层聚合行
    （layer_name/geometry_type/point_count/line_count/polygon_count/feature_count，
    UNIQUE(stored_file_id, layer_name)，api_key_id 可空兼容回填）；
  - `stored_files` 冗余三维计数列 point_count/line_count/polygon_count（列表页零 JOIN）；
  - `quality_reports.checked_layers` JSONB——报告记录本次质检圈定的图层（NULL=全部）。
- **后端**:
  - `feature_store.aggregate_layer_stats()`：三分区表 GROUP BY 实时聚合 →
    DELETE+INSERT 幂等落 stored_file_layers + update() 刷新文件级计数；
    上传（单文件/压缩包逐子文件）/合并两分支/reindex 四路径挂接，
    全部包 `begin_nested()` SAVEPOINT——聚合失败只回滚保存点不拖垮主事务；
  - `spatial_loader._promote_cad_layers()`：CAD 要素 `props['Layer']` 提升为
    feature.layer_name；**顺带修复 DXF 直传缺面还原缺陷**（此前只有 DWG→DXF
    链路挂 `_cad_lines_to_polygons`，直传 DXF 的闭合多段线不转面）；
  - `topology_checker.run_topology_checks(layer_names=...)`：全部 14 个查询点
    贯通圈定（9 处 ORM 附加 where + 5 处原生 SQL `_sql_clause` + ANY(:layers)），
    圈定语义 = 所有规则仅在所选图层要素集内计算（含 T6-T9 跨要素空间关系）；
  - QC 端点新增 Form 参数 `layers`（JSON 数组）：未知图层名 400 并列出可用图层，
    报告落 checked_layers；六个响应构造点（CheckResponse/Brief/Detail×4）补齐字段。
- **API 变更**: `/data/{id}/structure` 重写为真实图层清单（含每层 P/L/G 计数，
  按 feature_count 降序；历史数据无聚合行时回退旧伪单层结构保持兼容）；
  `/data` 列表 geometry_type 筛选改计数驱动（mixed 文件可被命中）；
  `/data/stats` 新增 feature_totals{point,line,polygon,total}。
- **前端**（index.html）: 列表徽章组合化（●点/─线/◆面彩色计数 chip + N图层角标）；
  统计卡改用 feature_totals；详情抽屉加要素构成堆叠条 + 图层清单表；
  抽屉质检页加「检查范围」图层多选 + 按圈定范围质检按钮，报告显示「已检图层」标签；
  修复遗留空指针 loadDInfoTypes（dinfo-type-cnt/dinfo-total 元素不存在时崩溃）。
- **工具**: `scripts/backfill_layer_stats.py` 存量数据幂等回填（--dry-run/--file-id）。
- **验证**: 单层 DWG E2E 12 项 / 双图层 DXF E2E 9 项全过（含未知图层 400、
  checked_layers 落库、删除清理）；Playwright 浏览器端到端（图层表渲染、构成条、
  范围面板、范围质检→报告「已检图层」标签）零 JS 错误；pytest 8/8；
  回归 7/7。已知边界：测试用坐标 (200,200) 以默认 SRID 4326 入库属非法经度，
  T5 变换报 Invalid coordinate 属预期防线（真实数据不受影响）。

### 附 7：无 CRS 的 CAD 平面坐标质检崩溃修复——planar 量算模式（2026-08-25）
- **现象**: 用户上传 `LANDSURVEY_PLANNING_RANGE_Ex.DWG`（用地红线图，7 面，
  CAD 本地平面坐标 X∈[27040,27753] / Y∈[-1940,-1374]）执行质检，
  T03 极大面/T04 极小面/T06 面重叠报 "transform: Invalid coordinate (2049)"，
  T09 面裂隙 SQL 异常跳过，目标投影竟为 EPSG:32760（UTM 60S 南非海域）。
- **根因**（v2.10.5 主修复的盲区——该修复解决"有 CRS 但误标"，本例是"根本没有 CRS"）：
  1) 无 CRS 检出 → 要素入库盲标默认 SRID=4326（米值被当经纬度语义存储）；
  2) `_resolve_metric_strategy` 判定 4326 为地理坐标系 → 动态 UTM 选带；
  3) 选带用单要素质心取样：X=27385 直接当经度 → zone clamp 到 60，
     Y=-1644<0 → 南区 → EPSG:32760；
  4) T03/T04/T06/T09 对全量要素 ST_Transform(geom, 32760) → 经度 27040
     远超 PROJ 有效域 → Invalid coordinate。
- **修复**（`topology_checker.py` 单文件）：
  - MetricStrategy 新增 **planar 模式**（零变换直接量算，单位=数据原生平面单位，
    CAD 图纸即米）；原 legacy(4549) 兜底路径全部退役改 planar——对 SRID=0/
    未注册数据 ST_Transform 本就必然抛异常，planar 是唯一安全选择；
  - `_utm_strategy_for_data` 加**全量 bbox 度域防线**：ST_Extent + ST_SetSRID
    补回丢失 SRID 后变换到 4326，任一角点 |lon|>180 或 |lat|>90 → 判定平面
    坐标走 planar 并告警；同时把"单点取样"升级为"全量 bbox"（覆盖部分要素
    越界场景）；选带基准从质心改为 bbox 中心；
  - 附6 会话中曾误判同类现象（合成 DXF (200,200)）为"测试数据问题"，实为
    同一根因的真实暴露，本附一并根治。
- **实测**: 用户文件 618e35e1 复跑 14 条规则零异常（T03/T04/T06/T09 全转绿，
  score_topology 0→0.929；唯一 fail 为 T11 不规则面 ×1 —— 真实几何质量发现，
  与修复前一致）；CC.dwg（X∈[-8533],Y∈[6908] 平面坐标）同样正确判 planar；
  合成经纬度数据 (116E/39.9N) 仍正确选带 UTM 50N(EPSG:32650) 不误伤；
  pytest 8/8、回归 6/6 全过。

---

## v2.10.4 — 量算平面化 + 规则异常隔离【补录】 

**类型**: Bug 修复（2026-08-24 补录；原发日期未记录，内容据 BASELINE 5.2 摘要）

- **米制量算平面化**: `ST_Transform(geom,4326)::geography` 改为平面投影
  `ST_Transform(geom,4549)`（CGCS2000/3度GK），规避 geography 球面面积
  `area < 0.0` InternalServerError 并级联拖垮整次质检 → 500；
- **规则隔离**: T03/T04/T06/T07/T08/T09 增加 try/except + db.rollback，
  单规则异常不再中断整次检查；
- **MissingGreenlet 修复**: `quality.py`/`data.py` 在 session 过期前缓存
  `file_name`，消除报告构建期同步懒加载 → 500。

---

## v2.10.3 — 米制阈值体系建立【补录】

**类型**: 功能修正（2026-08-24 补录；原发日期未记录，内容据 BASELINE 5.2 摘要）

- 面积/距离/长度返回真实米制单位；前端 km² 输入 ×1e6 转 m²；
- 默认阈值修正 max_area=1e10 m² / min_area=0.01 m²。

---

## v2.10.2 — 连接池优化 + 子任务并发控制 (2026-08-21)

**类型**: 性能优化 + 稳定性修复

- **连接池调优**: 异步引擎 `pool_size=5` / `max_overflow=15`（总上限 20），同步引擎自动 `min(3)` / `min(5)`（总上限 8），新增 `pool_timeout=30`
- **子任务并发控制**: 新增 `asyncio.Semaphore(5)` 限制 asyncio.gather 并发子任务数量，防止连接池被单次上传撑满
- **根因**: `asyncio.gather` 并发启动 N 个子任务（_load_extracted_features / _load_shp_group_features / _load_all_features_to_spatial），每个创建独立 session，N>20 时连接池耗尽
- **影响**: `app/config.py`、`app/db/session.py`、`app/api/v1/data.py`（3 个 async 子任务添加 semaphore）
- **验证**: GeoJSON 上传 → feature_count=1，point_features 分区 1 条；OBJ zip 上传 → 子记录 + 3D 要素写入正常

---

## v2.10.1 — 质检检查器修复 + 规则生成器 v2 适配 (2026-08-19)

**类型**: Bug 修复 + 功能增强

- **拓扑检查器**: 移除全部 13 处 `api_key_id` 过滤条件（要素表 api_key_id 为 NULL 导致恒 0 结果）
- **属性检查器**: `load_features_by_file()` 移除 api_key_id 过滤
- **规则生成器 v2 适配**: 重写使用 v2 `StandardField` 模型，新增字典关联 `VALUE_IN_SET` 规则 + 主键 `UNIQUE` 规则
- **标准质检概览**: 新增 `GET /data-standards-v2/{id}/qc-summary` 端点
- **影响**: `topology_checker.py`、`attribute_checker.py`、`rule_generator.py`、`quality_rules.py`、`data_standard_v2.py`

---

## v2.10 — 空间分表 LIST 分区化 + 流式全量落库 (2026-08-08)

**类型**: 架构重构 + 性能优化

- **三张分表转分区**: point/line/polygon_features → `PARTITION BY LIST (stored_file_id)`，每源一物理分区
- **PK 改复合**: `(stored_file_id, id)`；`stored_file_id` NOT NULL
- **properties JSON→JSONB**（GIN 索引要求）
- **Geometry 统一 `'GEOMETRY'`**（分区父/子 typmod 须一致）
- **流式全量**: `read_layer_features` 生成器化 + `write_features_batch_sync`（SyncSessionLocal + flush_every=1000）+ `_load_gdb_layer_async` → `to_thread(_sync_load_gdb_layer)`
- **移除 `max_features_per_upload`** 与全部 truncated 逻辑
- **删除端点**: `_delete_file_recursive`（递归删子记录 + 分区 DETACH+DROP 秒删）
- **asyncpg DDL 兼容**: `_ensure_partition` 的 `FOR VALUES IN` 改内联（防御转义）
- **影响**: `spatial_feature.py`、`stored_file.py`、`config.py`、`session.py`、`feature_store.py`、`gdb_processor.py`、`data.py`

---

## v2.9.1 — scope_clause 全链路健康检查 (2026-08-17)

**类型**: Bug 修复

- **Bug**: `scope_clause()` 超级管理员返回 Python `True`，`source_data.py` 使用 `|` 运算符组合 → `TypeError`
- **修复**: `scope_clause()` 改为返回 `sqlalchemy.true()`（`ClauseElement`），支持所有 SQLAlchemy 表达式运算符
- **影响**: `app/core/auth_context.py`（1 行修改 + 1 行 import）
- **验证**: 全组件 14 个端点 HTTP 200 回归通过

---

## v2.9 — 数据字典展示拆分 (2026-08-12)

**类型**: 功能拆分

- **全局/标准双维度**: 数据字典面板拆分为「🌐 全局字典」与「📋 标准字典」两个独立 tab
- **后端**: 标准端点强制 `scope='standard'`；新增 `POST /dictionaries` 全局创建端点；全局列表只返回 `scope='global' AND standard_id IS NULL`
- **前端**: tab 切换 + 按维度加载 + 创建分流 + 删除联动
- **数据清洗**: 清理 2 条隐身脏字典 + 32 个测试标准
- **验证**: 8 项集成测试 + Playwright 浏览器级验证通过

---

## v2.8 S1 — PostGIS 入库稳定性 (2026-08-04)

**类型**: 稳定性修复

- **make_valid 兜底**: `geojson_to_wkt` 解析成功但无效几何 → `shapely.validation.make_valid()` 修复
- **状态化报告**: `GeometryStatus` enum（OK / CORRECTED / FAILED / EMPTY）+ `validation_status` / `validation_message`
- **子任务独立 AsyncSession**: `asyncio.gather` 并发时每个子任务创建独立 session，不再共享
- **单文件隔离事务**: 每个子文件独立 `async with AsyncSessionLocal()`
- **同步全量落库**: `_sync_load_gdb_layer` 使用 `SyncSessionLocal` + `flush_every=1000`（异步 `await to_thread`）
- **移除 `max_features_per_upload`**: 旧截断逻辑全删，真实图层不再截断
- **GDB schema 丢失修复**: Fiona GDB driver 对含 `_` 前缀图层无 schema → 手动 `detect_union_schema`
- **WKT 吞异常修复**: 解析失败不再静默返回 EMPTY

---

## v2.7 — ERROR.txt 批量修复 (2026-08-04)

**类型**: Bug 修复 + 功能完善

**8 模块 30+ 项修复**:
- **管理 API**: Key 启用/重新生成端点
- **前端通用**: `esc()` 单引号转义、fetch 30s 超时、adminKey 持久化、拖拽拦截、压缩包过滤
- **字典 CRUD**: 增删改、层组父级下拉、showGroupModal 竞态
- **质检空要素**: 前置 400 + Phase 0.5 守卫 + score 0 分修正
- **数据标准 v2**: 字典 409/scope 400、Excel v2 优先解析
- **健康检查**: PG/Redis ping 2s 超时
- **WebSocket**: Redis 不可用时连接存活检测
- **下载**: RFC 5987 文件名编码
- **restart.bat**: Start-Process 隐藏窗口 + 自动关窗 + curl 超时

---

## v2.6 — 质检页重构 (2026-07-31)

**类型**: 前端重构 + 后端适配

- **紧凑布局**: 单页工作台（文件栏 + 标准栏 + 可折叠检查配置 + 报告表）
- **检查项横向排列**: 胶囊形式 flex-wrap，13 拓扑 + 9 属性
- **字号体系**: 表格 12px / 按钮 11px / 全选 10px
- **无标准纯拓扑检查**: `standard_id` 为空时仅执行拓扑
- **超级管理员可见性**: `is_super_admin` 标记 + scope/owns 放行
- **验证**: Playwright + Chrome 20 项全通过

---

## v2.5 — 分组权限 + 超级管理员 (2026-07-29)

**类型**: 权限体系升级

- **KeyGroup 分组**: API Key 归入分组，同组 Key 共享数据访问
- **AuthContext**: `accessible_key_ids` / `scope_clause()` / `owns()` 三级权限模型
- **超级管理员**: `ADMIN_INIT_KEY` 可查所有数据
- **API Key 硬删除**: 永久移除废弃 Key
- **查询模式迁移**: 68 处 `api_key.id` → `scope_clause()` / `owns()`（9 个路由文件）
- **验证**: 分组数据共享、超级管理员可见性、硬删除 E2E 全通过

---

## v2.4 — 上传模块重建 + 数据类型细分 (2026-07-22)

**类型**: 核心模块重建

- **标准分类入库**: 上传时关联已有/新建标准
- **自动建标准表**: 根据 field_schema 自动创建层组→表→字段层级
- **格式检测重写**: BOM 修复、几何类型检测、FormatResult 新增 geometry_type/data_type
- **大文件切片上传**: upload_id + chunk_index + total_chunks
- **数据类型细分**: geometry/table/archive/unknown + Point/LineString/Polygon/3d/table
- **前端上传配置**: 三互斥 Radio（不关联/关联已有/新增标准）

---

## v2.3 — 质检模块重建 (2026-07-21)

**类型**: 核心模块重建

- **标准驱动质检**: 读取 v2.2 标准定义驱动检查
- **属性检查 9 项**: A1-A9（图层/类型/结构/必填/值域/唯一/空值/小数位/长度）
- **拓扑检查 13 项**: T01-T13（混合 PostGIS SQL + shapely）
- **五维评分**: completeness 25% / accuracy 25% / consistency 20% / uniqueness 15% / topology 15%
- **可配置容差**: 8 项拓扑容差参数

---

## v2.2 — 数据标准功能 (2026-07-15)

**类型**: 功能升级 + 数据库扩展

- **合并双轨模型**: DataStandard + SourceTable → 统一层级体系
- **嵌套层组**: 最多 5 层树形结构
- **共享字典**: standard / global 两种作用域
- **多格式导入**: JSON / Excel / CSV
- **版本管理**: 发布版本快照 + 版本对比
- **45 个新 API 端点**: 标准 CRUD / 层组 / 数据表 / 字段 / 字典 / 版本 / 导入

---

## v2.1 — 数据库架构升级 (2026-07-15)

**类型**: 数据库架构重构

- **单基线迁移链**: 消除双基线问题
- **外键约束**: 全表添加 FK 确保数据完整性
- **BYTEA 大文件存储**: `max_single_file_size_mb=100` + 分片策略
- **空间约束**: `ST_IsValid(geometry)` CHECK
- **审计字段**: 所有表添加 `updated_at`

---

## 历史迭代稿（已删除，仅保留最终版）

以下 HTML 原型已删除（7 个中间迭代稿，共 ~2,900 行），仅保留 `qc_redesign_v5.html`（v2.6 实现依据）：

- ~~`qc_page_mockup.html`~~ / ~~`qc_page_mockup_batch.html`~~ / ~~`qc_page_mockup_v2.html`~~ — v2.5 早期布局稿
- ~~`qc_redesign_preview.html`~~ / ~~`qc_redesign_v2.html`~~ / ~~`qc_redesign_v3.html`~~ / ~~`qc_redesign_v4.html`~~ — 中间迭代稿

---

*详细变更记录见各版本 `archive/revision_vX_Y.md` 原文。*
