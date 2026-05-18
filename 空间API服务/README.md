# 矢量转换服务 (Vector Conversion Service) — 部署指南

## 快速启动（Docker Compose 一键部署）

```bash
# 1. 复制并编辑环境变量
cp .env.example .env
# 修改 POSTGRES_PASSWORD、SECRET_KEY、ADMIN_INIT_KEY

# 2. 一键启动全栈
docker compose up -d

# 3. 查看初始化日志（获取初始 API Key）
docker compose logs migrate

# 4. 验证服务
curl http://localhost:8000/health
```

## 服务端口

| 服务       | 端口   | 说明                        |
|------------|--------|-----------------------------|
| FastAPI    | 8000   | REST API + Swagger Docs     |
| Flower     | 5555   | Celery 任务监控 UI          |
| PostgreSQL | 5432   | 数据库（内网，不对外暴露）  |
| Redis      | 6379   | 消息队列（内网）            |

## API 使用示例

### 创建 API Key（需要 X-Admin-Init-Key）
```bash
curl -X POST http://localhost:8000/api/v1/admin/apikeys \
  -H "X-Admin-Init-Key: your_admin_init_key" \
  -H "Content-Type: application/json" \
  -d '{"name": "my_app", "description": "生产环境调用"}'
```

### 提交矢量转换任务
```bash
curl -X POST http://localhost:8000/api/v1/convert \
  -H "X-API-Key: vcs_your_api_key" \
  -F "file=@/path/to/buildings.shp" \
  -F "dst_crs=EPSG:4490" \
  -F "output_format=GeoJSON" \
  -F "select_fields=NAME,CODE" \
  -F "repair_strategy=auto_fix"
```

### 查询任务状态
```bash
curl http://localhost:8000/api/v1/jobs/{job_id} \
  -H "X-API-Key: vcs_your_api_key"
```

### 查询支持格式
```bash
curl http://localhost:8000/api/v1/capabilities \
  -H "X-API-Key: vcs_your_api_key"
```

## 数据库迁移（生产环境）

```bash
# 应用迁移
docker compose exec api alembic upgrade head

# 生成新迁移（修改模型后）
docker compose exec api alembic revision --autogenerate -m "add new field"
```

## 本地开发

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 启动 PG + Redis（仅基础设施）
docker compose up postgres redis -d

cp .env.example .env
# 将 POSTGRES_HOST 改为 localhost

# 初始化数据库
python scripts/init_db.py

# 启动 API
uvicorn app.main:app --reload --port 8000

# 启动 Worker（另一个终端）
celery -A app.workers.celery_app.celery_app worker --loglevel=info

# 运行测试
pip install pytest pytest-asyncio httpx aiosqlite
pytest tests/ -v
```

## 项目结构

```
vcs_deploy/
├── app/
│   ├── main.py                  FastAPI 入口 + /health
│   ├── config.py                环境变量配置
│   ├── core/
│   │   ├── security.py          API Key SHA-256 鉴权
│   │   └── deps.py              FastAPI 依赖注入
│   ├── db/session.py            异步 SQLAlchemy + get_db
│   ├── models/
│   │   ├── api_key.py           API Key ORM
│   │   └── conversion_job.py    转换任务 ORM（含状态机）
│   ├── schemas/conversion.py    Pydantic 请求/响应模型
│   ├── api/v1/
│   │   ├── convert.py           POST /convert, GET /jobs
│   │   └── admin.py             API Key 管理
│   ├── services/                5 个子服务（纯函数，无 I/O 耦合）
│   │   ├── format_detection.py  Magic Bytes + 扩展名识别
│   │   ├── crs_transform.py     pyproj + 中文别名解析
│   │   ├── attribute_processing.py  DBF/CSV/Excel 字段过滤
│   │   ├── geometry_repair.py   shapely/GEOS 修复
│   │   └── script_generation.py ogr2ogr / Fiona 脚本生成
│   └── workers/
│       ├── celery_app.py        Celery 实例配置
│       └── tasks.py             run_conversion 任务（5步流水线）
├── alembic/                     数据库迁移
├── scripts/init_db.py           初始化 + 首个 API Key
├── tests/                       pytest 测试套件
├── Dockerfile                   多阶段构建（api/worker/flower）
├── docker-compose.yml           全栈编排
└── .env.example                 环境变量模板
```
