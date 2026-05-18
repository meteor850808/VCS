---
name: spatial-api-deployment
description: 空间矢量转换服务的 Docker 部署与运维操作流程
---

## 目标
在 Windows + Docker 环境中部署和运维空间矢量转换服务（FastAPI + PostGIS + Celery）。

## 步骤

### 1. 环境准备
```bash
# 确保 Docker Desktop 运行中
docker info

# 复制配置
cd 空间API服务
cp .env.example .env
```
编辑 `.env` 设置强密码。

### 2. 全栈启动
```bash
docker compose up -d
docker compose logs migrate   # 确认数据库初始化完成
```

### 3. 验证服务
```bash
# 健康检查
curl http://localhost:8000/health

# 获取初始 API Key（从 migrate 日志中提取）
docker compose logs migrate | findstr "API Key"
```

### 4. 创建 API Key
```bash
curl -X POST http://localhost:8000/api/v1/admin/apikeys \
  -H "X-Admin-Init-Key: <ADMIN_INIT_KEY>" \
  -H "Content-Type: application/json" \
  -d "{\"name\": \"production\", \"description\": \"生产环境\"}"
```

### 5. 测试转换任务
```bash
curl -X POST http://localhost:8000/api/v1/convert \
  -H "X-API-Key: <API_KEY>" \
  -F "file=@test.shp" \
  -F "output_format=GeoJSON"
```

### 6. 运维检查清单
- [ ] 容器健康：`docker compose ps`
- [ ] 资源用量：`docker stats --no-stream`
- [ ] 数据库备份：`docker compose exec postgres pg_dump -U vcs vcs > backup.sql`
- [ ] Redis 队列积压：`docker compose exec redis redis-cli LLEN celery`
- [ ] Worker 日志：`docker compose logs worker --tail 50`
