# VCS 空间质检 — 项目压缩上下文

> **详细基准线**: 见 `BASELINE.md` — 完整的数据库表结构、API 端点、服务模块清单。  
> **版本**: v2.22.1  
> **最后更新**: 2026-09-28

### 🎯 核心定位
**矢量数据质检微服务** — 集格式转换、坐标系变换、质量检查、空间数据存储于一体。

### 🛠️ 技术栈
| 层级 | 技术 |
|------|------|
| 框架 | FastAPI + SQLAlchemy 2.0 async |
| 数据库 | PostgreSQL 15 / PostGIS 3.4 |
| 任务队列 | Celery 5 + Redis 7 |
| GIS | Fiona/Shapely/pyproj/geoalchemy2/ogr2ogr |
| 前端 | 单文件 HTML SPA (Vanilla JS + Leaflet) |

### 📁 目录结构
```
空间质检/
├── app/
│   ├── api/v1/          # 26个路由模块 (含 cad/ data_standard_v2/ 子目录, 147端点含1 WebSocket)
│   ├── services/        # 27个顶层服务模块 + quality/子包(5 files) = 32
│   ├── models/          # 28个ORM模型 (Base 子类)
│   ├── schemas/         # Pydantic 请求/响应模型
│   ├── core/            # 12个核心模块(2026-09-01 清理 services.py)
│   ├── frontend/        # SPA前端
│   └── workers/         # Celery任务
├── alembic/             # 数据库迁移
├── scripts/             # 初始化/迁移/修复工具脚本 (16 files: 13 py + ps1/bat 等)
├── tests/               # pytest 测试套件 (72 个 test_*.py, 1557 例)
└── docs/                # 设计文档（revision_history + archive/ 31 个归档文件）
```

### 🔑 核心功能模块
| 模块 | 说明 |
|------|------|
| **质检引擎** | 规则自动生成 + 五维评分(完整性/准确性/一致性/唯一性/拓扑) |
| **格式转换** | GDB/MDB/Shapefile/GeoJSON/KML/DXF → 多格式互转 |
| **空间存储** | 要素分表(point/line/polygon) + PostGIS GiST空间索引 |
| **API安全** | SHA-256哈希 + 分组权限隔离 + 密钥生命周期管理 |
| **数据标准 v2** | 层级图层树 + 表多分类 + 字典双维度(全局/标准) + 版本管理 |
| **源数据管理** | 旧版源表/字段/字典管理 (迁移中) |

### 🚀 快速启动
```bash
# 一键重启
restart.bat          # Windows
restart.sh           # Linux

# 手动启动
uvicorn app.main:app --host 127.0.0.1 --port 45679 --reload

# Docker
docker-compose up -d
```

### 📍 访问地址
- 前端: http://localhost:45679/app/
- API测试台: http://localhost:45679/app/test.html
- Swagger: http://localhost:45679/docs
- ReDoc: http://localhost:45679/redoc
- Flower: http://localhost:5555
- 健康检查: http://localhost:45679/health

### 📊 关键数字
- **114** REST API 端点 + 1 WebSocket
- **32** 数据库物理表
- **27** 服务模块
- **21** ORM 模型
- **14** 脚本文件
