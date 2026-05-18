# 矢量转换服务中心（VCS）项目书

## 一、项目概述

### 1.1 项目名称
**矢量转换服务中心**（Vector Conversion Service，简称 VCS）

### 1.2 项目背景
在测绘地理信息行业，多源异构矢量数据的格式互转、坐标变换和质量检查是日常高频需求。现有解决方案存在以下痛点：
- 依赖桌面 GIS 软件（ArcGIS / QGIS），自动化程度低
- 批量处理能力弱，无法满足大规模生产岗位需求
- 数据质量依赖人工目视核验，效率低且易遗漏
- 缺乏统一的在线服务化平台，协作困难

### 1.3 建设目标
打造一套**在线化、自动化、可视化**的矢量数据治理服务平台，覆盖格式识别、批量转换、质量检查、实时监控的全流程闭环。

### 1.4 核心能力（4 大模块）

| 模块 | 能力描述 |
|------|----------|
| **全格式智能读取** | 自动识别 SHP / GeoJSON / KML / DWG / DXF / TIFF / GPKG 等主流测绘格式，精准解析空间参考（CRS）与底层属性 Schema |
| **跨格式自动化转换** | 多源数据向标准化格式批量转换，确保 YWBH（业务编号）、FEATURECODE（特征码）等关键语义属性无损流转 |
| **智能数据质量检查** | 全量自动化质检代替人工目视核验，自动识别属性缺失、空值率，生成 HTML/JSON 双格式质量报告 |
| **可视化操作界面** | 拖拽式文件上传、5 步流水线实时进度监控、质量报告在线查看，治理全流程可视化 |

---

## 二、技术架构

### 2.1 技术栈

| 层级 | 技术选型 | 说明 |
|------|----------|------|
| **Web 框架** | FastAPI (Python 3.11+) | 异步高性能 REST API，自动生成 OpenAPI 文档 |
| **异步任务** | Celery + Redis | 分布式任务队列，支持水平扩展 |
| **数据库** | PostgreSQL + PostGIS / SQLite | 生产环境 PG，本地开发 SQLite 零依赖 |
| **GIS 引擎** | GDAL/ogr2ogr + Fiona + Shapely + pyproj | 矢量格式转换、几何修复、坐标变换 |
| **编码检测** | chardet | 自动识别 GBK/GB2312/UTF-8 等中文编码 |
| **前端** | 原生 HTML5/CSS3/JavaScript | 零依赖 SPA，拖拽上传 + WebSocket 实时推送 |
| **部署** | Docker Compose | 一键启动全栈（API + Worker + Flower + PG + Redis） |

### 2.2 系统架构图

```
┌──────────────────────────────────────────────────────────────────┐
│                        Nginx / 反向代理                           │
├──────────────────────────────────────────────────────────────────┤
│                    FastAPI (REST + WebSocket)                      │
│  ┌──────────┬──────────┬──────────┬──────────┬──────────────┐   │
│  │ /convert │ /batch   │ /quality │ /detect  │ /ws/progress │   │
│  │ 单文件转换│ 批量转换  │ 质量检查  │ 格式预检  │ 实时进度推送  │   │
│  └──────────┴──────────┴──────────┴──────────┴──────────────┘   │
├──────────────────────────────────────────────────────────────────┤
│                    Redis (消息队列 + 进度 Pub/Sub)                 │
├──────────────────────────────────────────────────────────────────┤
│                    Celery Worker (可水平扩展)                      │
│  ┌─────────────────────────────────────────────────────────────┐ │
│  │  5 步转换流水线                                              │ │
│  │  格式检测 → CRS解析 → 属性处理 → 几何修复 → 脚本生成执行     │ │
│  │  每步发布进度: Redis Pub/Sub → WebSocket → 前端实时更新       │ │
│  └─────────────────────────────────────────────────────────────┘ │
├──────────────────────────────────────────────────────────────────┤
│              PostgreSQL + PostGIS (生产) / SQLite (开发)          │
├──────────────────────────────────────────────────────────────────┤
│                    Flower (Celery 监控 :5555)                     │
└──────────────────────────────────────────────────────────────────┘
```

### 2.3 项目目录结构

```
vcs_deploy/
├── app/
│   ├── main.py                          # FastAPI 入口 + /health
│   ├── config.py                        # 环境变量配置（16 项）
│   ├── core/
│   │   ├── security.py                  # API Key SHA-256 鉴权
│   │   └── deps.py                      # FastAPI 依赖注入
│   ├── db/
│   │   └── session.py                   # 异步 SQLAlchemy 引擎
│   ├── models/
│   │   ├── api_key.py                   # API Key ORM
│   │   ├── conversion_job.py            # 转换任务 ORM（30+ 字段，含状态机）
│   │   ├── batch_job.py                 # 批量任务 ORM
│   │   └── quality_report.py            # 质量报告 ORM
│   ├── schemas/
│   │   └── conversion.py                # Pydantic 模型（15 个 Schema）
│   ├── api/v1/
│   │   ├── router.py                    # 路由聚合（5 个子路由）
│   │   ├── convert.py                   # 单文件转换 + 格式预检
│   │   ├── batch.py                     # 批量上传转换
│   │   ├── quality.py                   # 质量检查 CRUD
│   │   ├── admin.py                     # API Key 管理
│   │   └── ws.py                        # WebSocket 实时进度
│   ├── services/                        # 6 个纯函数服务
│   │   ├── format_detection.py          # Magic Bytes + chardet 编码检测
│   │   ├── crs_transform.py             # pyproj 坐标解析 + 中文别名
│   │   ├── attribute_processing.py      # DBF/CSV/GeoJSON 属性解析
│   │   ├── geometry_repair.py           # shapely 几何修复（5 种策略）
│   │   ├── script_generation.py         # ogr2ogr/Fiona 脚本生成
│   │   ├── quality_checker.py           # 质量检查 + HTML 报告生成
│   │   └── progress_tracker.py          # Redis Pub/Sub 进度推送
│   ├── workers/
│   │   ├── celery_app.py                # Celery 实例配置
│   │   ├── tasks.py                     # 转换任务（5 步流水线）
│   │   └── batch_tasks.py               # 批量编排任务
│   └── frontend/
│       └── index.html                   # SPA 前端（42KB，零依赖）
├── alembic/versions/                    # 数据库迁移
├── scripts/
│   └── init_db.py                       # 初始化脚本
├── tests/
│   └── test_api.py                      # 集成测试
├── Dockerfile                           # 多阶段构建
├── docker-compose.yml                   # 全栈编排
└── requirements.txt                     # Python 依赖
```

---

## 三、功能模块详设

### 3.1 全格式智能读取

**实现文件**: `app/services/format_detection.py`

| 格式 | 检测方式 | 检测内容 |
|------|----------|----------|
| **SHP** | 二进制头 `0x0000270A` + 伴生 .dbf/.prj 解析 | 属性 Schema（.dbf 字段定义）、CRS（.prj WKT）、要素数量 |
| **GeoJSON** | 文本首字节 `{"type"` | 属性字段名/类型推断、CRS 成员、要素计数 |
| **KML/KMZ** | XML 声明 + `<kml` 命名空间 | ExtendedData Schema、Placemark 计数 |
| **DXF** | 文本头 `0\nSECTION` | HEADER 段 `$ACADVER` |
| **DWG** | 二进制 `AC10xx` 版本码 | DWG 版本号 |
| **TIFF/GeoTIFF** | 二进制 `II*\x00` 或 `MM\x00*` | GeoKeyDirectory CRS 标签 |
| **GPKG** | SQLite 文件头 | 图层列表 |

**编码检测**: 读取文件前 64KB，使用 `chardet` 自动识别 GBK/GB2312/UTF-8/Latin-1 等编码。

**置信度计算**:
- Magic Bytes + 扩展名一致 → 95%
- 仅 Magic Bytes → 90%
- 仅扩展名匹配 → 60%
- 无法识别 → 10%

**对应 API**: `POST /api/v1/detect`

### 3.2 跨格式自动化转换

**实现文件**: `app/workers/tasks.py`, `app/services/script_generation.py`

#### 5 步转换流水线

```
Step 1 ─── Step 2 ─── Step 3 ─── Step 4 ─── Step 5
格式识别     CRS解析    属性处理    几何修复    脚本生成&执行
  20%        40%        50%         60%         70% → 100%
  ↓          ↓          ↓           ↓           ↓
Magic       pyproj     YWBH/       shapely     ogr2ogr /
Bytes       EPSG       FEATURECODE buffer(0)   Fiona
```

#### 支持的格式互转矩阵

| 输入 → 输出 | GeoJSON | SHP | GPKG | KML | DXF |
|------------|---------|-----|------|-----|-----|
| SHP | ✓ | - | ✓ | ✓ | ✓ |
| GeoJSON | - | ✓ | ✓ | ✓ | ✓ |
| KML/KMZ | ✓ | ✓ | ✓ | - | ✓ |
| DXF | ✓ | ✓ | ✓ | ✓ | - |
| DWG | ✓ | ✓ | ✓ | ✓ | ✓ |
| GPKG | ✓ | ✓ | - | ✓ | ✓ |
| GML | ✓ | ✓ | ✓ | ✓ | ✓ |
| TIFF | 栅格→矢量 | - | - | - | - |

#### 关键字段保护机制
- `CRITICAL_FIELDS = ["YWBH", "FEATURECODE", "FEATURE_CODE"]`
- 即使用户未指定 `select_fields`，自动确保关键字段包含在输出中
- 质量检查阶段专项验证关键字段完整性

#### 单文件转换 API
```
POST /api/v1/convert
  -F "file=@buildings.shp"
  -F "dst_crs=EPSG:4490"
  -F "output_format=GeoJSON"
  -F "select_fields=NAME,CODE"
  → 202 { job_id, status: "pending" }
```

#### 批量转换 API
```
POST /api/v1/batch/convert
  -F "files=@a.shp" -F "files=@b.geojson" -F "files=@c.kml"
  -F "dst_crs=EPSG:4490"
  -F "output_format=GPKG"
  → 202 { batch_job_id, file_count: 3 }
```

### 3.3 智能数据质量检查

**实现文件**: `app/services/quality_checker.py`

#### 检查维度

| 维度 | 检测内容 | 严重级别 |
|------|----------|----------|
| **关键字段存在性** | YWBH/FEATURECODE 是否在数据中存在 | Critical |
| **关键字段完整性** | YWBH/FEATURECODE 空值率 | Critical |
| **通用空值率** | 所有字段的空值数量与比率 | Warning/Critical |
| **属性 Schema** | 字段名、类型、数量统计 | Info |

#### 评分算法
```
completeness_score = generic_score × 0.5 + critical_score × 0.5

generic_score  = 1.0 - avg(所有字段空值率)
critical_score = 1.0 - Σ(关键字段缺失扣分)
  - 字段不存在: -0.25
  - 字段存在但有空值: -0.25 × (空值数/总记录数)
```

#### 报告输出
- **HTML 报告**: 包含评分仪表盘、统计卡片、关键字段状态表、问题列表、空值统计表，风格为专业测绘工作台
- **JSON 报告**: 结构化数据，可对接第三方系统

#### API
```
POST /api/v1/quality/check        # 上传文件，立即获取报告
GET  /api/v1/quality              # 历史报告列表
GET  /api/v1/quality/{id}         # 报告详情
GET  /api/v1/quality/{id}/html    # HTML 报告页面
GET  /api/v1/quality/{id}/json    # JSON 报告下载
```

### 3.4 可视化操作界面

**实现文件**: `app/frontend/index.html`

#### 界面组成（单页应用，4 个视图）

| 视图 | 功能 |
|------|------|
| **上传转换** | 拖拽多文件上传区、目标 CRS/输出格式选择、文件列表预览、"开始批量转换"按钮、提交结果卡片 |
| **任务面板** | 4 张统计卡片（总数/运行中/成功/失败）、任务表格（文件名/格式/状态/进度条/时间）、点击行查看详情模态框 |
| **质量报告** | 上传区、报告列表（完整性评分色标：绿>85%/黄>60%/红<60%）、展开查看关键字段状态+问题表+空值统计、HTML/JSON 下载链接 |
| **实时进度** | WebSocket 连接到 `/ws/progress`，5 步流水线动画（脉冲蓝点=运行中/绿点=完成/灰点=等待中），每步显示名称和状态 |

#### 技术特点
- **零依赖**: 无 React/Vue/npm 构建，纯 HTML5 + CSS3 + ES6
- **暗色专业主题**: 深蓝灰底 + 电光蓝强调色 + 状态指示绿/黄/红
- **实时推送**: 原生 WebSocket，Celery Worker 每步通过 Redis Pub/Sub 推送进度
- **CSS Grid 响应式**: 自适应桌面/平板布局

---

## 四、API 接口汇总

### 4.1 完整端点列表（16 个）

| 方法 | 路径 | 鉴权 | 说明 |
|------|------|------|------|
| GET | `/health` | 无 | 服务健康检查（PG + Redis） |
| POST | `/api/v1/convert` | API Key | 上传文件提交单文件转换 |
| POST | `/api/v1/detect` | API Key | 格式预检（仅检测不转换） |
| GET | `/api/v1/jobs/{id}` | API Key | 查询任务详情 |
| GET | `/api/v1/jobs` | API Key | 分页查询任务列表 |
| DELETE | `/api/v1/jobs/{id}` | API Key | 取消/删除任务 |
| GET | `/api/v1/capabilities` | 无 | 查询支持格式与坐标系 |
| POST | `/api/v1/batch/convert` | API Key | 批量上传转换 |
| GET | `/api/v1/batch/{id}` | API Key | 批量任务详情 |
| GET | `/api/v1/batch` | API Key | 批量任务列表 |
| DELETE | `/api/v1/batch/{id}` | API Key | 取消批量任务 |
| GET | `/api/v1/batch/{id}/jobs` | API Key | 批量下子任务列表 |
| POST | `/api/v1/quality/check` | API Key | 质量检查 |
| GET | `/api/v1/quality` | API Key | 质量报告列表 |
| GET | `/api/v1/quality/{id}` | API Key | 报告详情 |
| GET | `/api/v1/quality/{id}/html` | API Key | HTML 报告 |
| GET | `/api/v1/quality/{id}/json` | API Key | JSON 报告 |
| WS | `/api/v1/ws/progress` | API Key | 实时进度推送 |
| POST | `/api/v1/admin/apikeys` | Admin Key | 创建 API Key |
| GET | `/api/v1/admin/apikeys` | Admin Key | 列出所有 API Key |
| DELETE | `/api/v1/admin/apikeys/{id}` | Admin Key | 撤销 API Key |

### 4.2 鉴权体系

| 鉴权方式 | 头部 | 用途 |
|----------|------|------|
| **X-API-Key** | `X-API-Key: vcs_xxx` | 业务 API 调用鉴权（SHA-256 哈希验证） |
| **X-Admin-Init-Key** | `X-Admin-Init-Key: xxx` | 管理员操作（创建/撤销 API Key） |

---

## 五、数据模型

### 5.1 数据库表

| 表名 | 字段数 | 说明 |
|------|--------|------|
| `api_keys` | 7 | API Key 管理（id, key_hash, name, description, is_active, created_at, last_used_at） |
| `conversion_jobs` | 30+ | 转换任务全生命周期（输入参数、检测结果、生成脚本、执行统计、状态日志、时间戳） |
| `batch_jobs` | 15 | 批量任务（名称、状态、成功/失败计数、输出格式） |
| `quality_reports` | 17 | 质量报告（完整性评分、空值统计、关键字段状态、问题列表、报告路径） |

### 5.2 转换任务状态机

```
PENDING ──→ RUNNING ──→ SUCCESS
  │            │
  └──→ CANCELLED        └──→ FAILED ──→ (retry ×2) ──→ FAILED
```

### 5.3 批量任务状态机

```
PENDING ──→ RUNNING ──→ SUCCESS (全部成功)
  │            │
  └──→ CANCELLED        ├──→ PARTIAL (部分成功)
                        └──→ FAILED (全部失败)
```

---

## 六、部署方案

### 6.1 Docker Compose 生产部署

```bash
cp .env.example .env
# 修改 POSTGRES_PASSWORD、SECRET_KEY、ADMIN_INIT_KEY
docker compose up -d
```

**服务编排**（6 个容器）:

| 服务 | 镜像 | 端口 | 副本 |
|------|------|------|------|
| postgres | postgis/postgis:15-3.4-alpine | 5432 | 1 |
| redis | redis:7-alpine | 6379 | 1 |
| migrate | 项目 Dockerfile base | - | 一次性 |
| api | 项目 Dockerfile api | 8000 | 1 |
| worker | 项目 Dockerfile worker | - | 2（可扩展） |
| flower | 项目 Dockerfile flower | 5555 | 1 |

### 6.2 本地开发部署

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python scripts/init_db.py
uvicorn app.main:app --reload --port 8000
```

**本地模式特点**:
- SQLite 替代 PostgreSQL，零外部依赖
- Redis 不可用时健康检查显示 `degraded`，API 核心功能不受影响
- 访问 `http://localhost:8000/app/` 使用可视化界面

### 6.3 环境变量配置

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `DATABASE_URL` | `sqlite+aiosqlite:///./vcs_local.db` | 异步数据库连接 |
| `DATABASE_URL_SYNC` | `sqlite:///./vcs_local.db` | 同步数据库连接 |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis 连接 |
| `MAX_UPLOAD_SIZE_MB` | 500 | 单文件最大上传限制 |
| `MAX_BATCH_SIZE` | 50 | 单批次最大文件数 |
| `SANDBOX_LIMIT` | 1000 | 沙箱执行行数限制 |
| `WS_HEARTBEAT_INTERVAL` | 30 | WebSocket 心跳间隔（秒） |

---

## 七、性能指标

| 指标 | 设计目标 | 实现方式 |
|------|----------|----------|
| **单文件转换延迟** | < 30s（100MB 文件） | GDAL C++ 底层引擎 |
| **批量并发数** | 50 文件/批次，Worker 可扩展到 N 副本 | Celery 分布式队列 |
| **文件大小上限** | 500MB/文件 | Starlette 流式上传 |
| **格式检测速度** | < 100ms | 仅读取头部 4KB |
| **质量检查速度** | < 5s（10 万要素） | 采样分析前 100 行 |
| **API 响应时间** | < 50ms（非转换接口） | FastAPI 异步架构 |

---

## 八、安全设计

| 层面 | 措施 |
|------|------|
| **传输鉴权** | X-API-Key SHA-256 哈希验证，X-Admin-Init-Key 管理员隔离 |
| **命令注入防护** | ogr2ogr 使用 `shlex.split` + 列表传参，禁用 `shell=True` |
| **文件上传安全** | 扩展名白名单、文件大小限制、独立上传目录隔离 |
| **CORS** | 生产环境 `allow_origins=[]`，关闭跨域 |
| **依赖安全** | Docker 构建后移除 gcc/g++ 编译工具链 |

---

## 九、扩展规划

| 阶段 | 内容 |
|------|------|
| **Phase 1**（已实现） | 格式检测、单文件转换、批量上传、质量检查、可视化界面、WebSocket 推送 |
| **Phase 2**（规划中） | TIFF/GeoTIFF 栅格支持、DWG 深度解析、自定义质量检查规则引擎 |
| **Phase 3**（规划中） | OGC WFS/WMS 服务接口、空间分析算子（缓冲区/叠加/裁剪）、第三方系统 Webhook 回调 |
| **Phase 4**（规划中） | Kubernetes Helm Chart、多租户隔离、用量计费、SLA 监控告警 |

---

*项目版本: 2.0.0 | 文档日期: 2026-05-09 | 技术框架: FastAPI + Celery + GDAL + PostgreSQL*
