# VCS 矢量转换服务中心 — Linux 生产环境部署文档

## 一、环境要求

### 1.1 操作系统
| 系统 | 版本 | 架构 |
|------|------|------|
| CentOS 7/8 | 7.9+ / 8.4+ | x86_64 |
| Rocky Linux | 8.x / 9.x | x86_64 |
| Ubuntu Server | 20.04 / 22.04 / 24.04 LTS | x86_64 |
| Debian | 11 / 12 | x86_64 |
| openEuler | 22.03+ | x86_64 / aarch64 |

### 1.2 硬件建议

| 场景 | CPU | 内存 | 磁盘 | 说明 |
|------|-----|------|------|------|
| 最小测试 | 2 核 | 4 GB | 20 GB | 单 worker、小文件 |
| 标准生产 | 4 核 | 8 GB | 100 GB SSD | 2 worker、500MB 文件 |
| 高性能 | 8 核+ | 16 GB+ | 500 GB SSD | 4 worker、大文件批量 |

### 1.3 端口规划

| 端口 | 服务 | 方向 | 说明 |
|------|------|------|------|
| 8000 | FastAPI | 入站 | REST API + WebSocket |
| 5432 | PostgreSQL | 本地 | 数据库（不对外开放） |
| 6379 | Redis | 本地 | 消息队列（不对外开放） |
| 5555 | Flower | 入站（可选） | Celery 监控面板 |
| 80/443 | Nginx | 入站 | 反向代理（生产推荐） |

---

## 二、方式一：Docker Compose 一键部署（推荐）

### 2.1 安装 Docker

```bash
# Ubuntu / Debian
sudo apt update
sudo apt install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
sudo systemctl enable docker --now
```

```bash
# CentOS / Rocky Linux
sudo dnf config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo
sudo dnf install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
sudo systemctl enable docker --now
```

### 2.2 验证安装

```bash
docker --version          # >= 24.0
docker compose version    # >= 2.20
```

### 2.3 部署步骤

```bash
# 1. 上传项目到服务器
scp -r /path/to/vcs_deploy user@server:/opt/
cd /opt/vcs_deploy

# 2. 配置环境变量
cp .env.example .env
```

编辑 `.env`，**务必修改以下 3 项**：

```ini
POSTGRES_PASSWORD=<生成强随机密码，至少16位>
SECRET_KEY=<生成强随机密码，至少32位>
ADMIN_INIT_KEY=<生成强随机密码，至少32位>
```

生成随机密码：
```bash
# 生成 32 位随机字符串
openssl rand -hex 16
# 或
cat /dev/urandom | tr -dc 'A-Za-z0-9' | head -c 32 && echo
```

**完整 .env 参考**：

```ini
# ── 数据库 ──────────────────────────
POSTGRES_DB=vcs_db
POSTGRES_USER=vcs_user
POSTGRES_PASSWORD=a3f7b2c9e1d4f6a8b0c2d5e7f9a1b3c5

DATABASE_URL=postgresql+asyncpg://vcs_user:a3f7b2c9e1d4f6a8b0c2d5e7f9a1b3c5@postgres:5432/vcs_db
DATABASE_URL_SYNC=postgresql://vcs_user:a3f7b2c9e1d4f6a8b0c2d5e7f9a1b3c5@postgres:5432/vcs_db

# ── Redis / Celery ──────────────────
REDIS_URL=redis://redis:6379/0
CELERY_BROKER_URL=redis://redis:6379/0
CELERY_RESULT_BACKEND=redis://redis:6379/1

# ── 安全 ────────────────────────────
SECRET_KEY=d4e6f8a0b2c4d6e8f0a2b4c6d8e0f2a4
ADMIN_INIT_KEY=b1c3d5e7f9a1b3c5d7e9f1a3b5c7d9e1

# ── 应用 ────────────────────────────
DEBUG=false
LOG_LEVEL=INFO
MAX_UPLOAD_SIZE_MB=500
UPLOAD_DIR=/data/uploads
OUTPUT_DIR=/data/outputs
SANDBOX_LIMIT=1000
MAX_BATCH_SIZE=50
QUALITY_REPORT_DIR=/data/quality_reports
FRONTEND_DIR=app/frontend
```

```bash
# 3. 启动全栈服务
docker compose up -d

# 4. 查看启动日志
docker compose logs -f

# 5. 查看初始 API Key（仅显示一次！）
docker compose logs migrate | grep "X-API-Key"

# 6. 验证服务
curl http://localhost:8000/health
```

### 2.4 服务管理命令

```bash
# 查看所有服务状态
docker compose ps

# 查看各服务日志
docker compose logs api      # API 服务
docker compose logs worker   # Celery Worker
docker compose logs postgres # 数据库
docker compose logs redis    # 缓存

# 重启单个服务
docker compose restart api
docker compose restart worker

# 扩展 Worker 数量（高性能场景）
docker compose up -d --scale worker=4

# 停止所有服务
docker compose down

# 停止服务并清除数据卷（危险！）
docker compose down -v
```

### 2.5 Docker Compose 文件一键备份与迁移

```bash
# 备份
docker compose down
tar -czf vcs_backup_$(date +%Y%m%d).tar.gz \
  /opt/vcs_deploy/app \
  /opt/vcs_deploy/docker-compose.yml \
  /opt/vcs_deploy/Dockerfile \
  /opt/vcs_deploy/.env \
  /opt/vcs_deploy/alembic \
  /opt/vcs_deploy/scripts \
  /opt/vcs_deploy/requirements.txt
docker compose up -d

# 同时备份数据库
docker compose exec postgres pg_dump -U vcs_user vcs_db > vcs_db_backup_$(date +%Y%m%d).sql
```

---

## 三、方式二：手动部署（不使用 Docker）

### 3.1 安装系统依赖

```bash
# Ubuntu / Debian
sudo apt update
sudo apt install -y \
    python3.11 python3.11-venv python3.11-dev \
    gdal-bin libgdal-dev libgeos-dev libproj-dev \
    postgresql-15 postgresql-15-postgis-3 \
    redis-server \
    gcc g++ make \
    libpq-dev \
    curl nginx

# CentOS / Rocky Linux
sudo dnf install -y epel-release
sudo dnf config-manager --enable crb  # Rocky 9
sudo dnf install -y \
    python3.11 python3.11-devel \
    gdal gdal-devel geos-devel proj-devel \
    postgresql15-server postgresql15-devel postgis33_15 \
    redis \
    gcc gcc-c++ make \
    libpq-devel \
    curl nginx
```

### 3.2 编译安装 GDAL Python 绑定（重要）

```bash
# 检测系统 GDAL 版本
gdal-config --version
# 输出示例: 3.6.2

# 安装匹配版本的 Python 绑定
export CPLUS_INCLUDE_PATH=/usr/include/gdal
export C_INCLUDE_PATH=/usr/include/gdal
pip install gdal==$(gdal-config --version)
```

### 3.3 配置 PostgreSQL

```bash
# 初始化数据库（CentOS/Rocky 需要）
# sudo postgresql-setup --initdb

# 启动并设为开机自启
sudo systemctl enable postgresql --now
sudo systemctl status postgresql
```

```bash
# 创建数据库用户和数据库
sudo -u postgres psql <<EOF
CREATE USER vcs_user WITH PASSWORD 'your_strong_password';
CREATE DATABASE vcs_db OWNER vcs_user;
GRANT ALL PRIVILEGES ON DATABASE vcs_db TO vcs_user;

\c vcs_db

-- 安装 PostGIS 扩展（可选，空间查询增强）
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS postgis_topology;

-- 授予 schema 权限
GRANT ALL ON SCHEMA public TO vcs_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO vcs_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO vcs_user;
EOF
```

```bash
# 验证连接
PGPASSWORD=your_strong_password psql -h 127.0.0.1 -U vcs_user -d vcs_db -c "SELECT 1"
```

### 3.4 配置 Redis

```bash
# 启动并设为开机自启
sudo systemctl enable redis-server --now

# 设置密码（推荐生产环境）
sudo sed -i 's/^# requirepass .*/requirepass your_redis_password/' /etc/redis/redis.conf
sudo systemctl restart redis-server

# 验证
redis-cli ping
# 如果设置了密码: redis-cli -a your_redis_password ping
```

### 3.5 配置 Python 虚拟环境

```bash
# 创建应用目录
sudo mkdir -p /opt/vcs_deploy /data/uploads /data/outputs /data/quality_reports
sudo chown -R $USER:$USER /opt/vcs_deploy /data/uploads /data/outputs /data/quality_reports

# 复制项目文件
cd /opt/vcs_deploy

# 创建虚拟环境
python3.11 -m venv .venv
source .venv/bin/activate

# 升级 pip 并安装依赖
pip install --upgrade pip
pip install -r requirements.txt
pip install gdal==$(gdal-config --version)   # GDAL 匹配系统版本
```

### 3.6 配置环境变量

```bash
# 复制模板
cp .env.example .env

# 编辑 .env（非 Docker 部署注意改为 localhost）
vi .env
```

**手动部署 .env 关键差异**：

```ini
# ⚠ 非 Docker 部署：主机名用 127.0.0.1，不是服务名
DATABASE_URL=postgresql+asyncpg://vcs_user:your_pg_password@127.0.0.1:5432/vcs_db
DATABASE_URL_SYNC=postgresql://vcs_user:your_pg_password@127.0.0.1:5432/vcs_db

REDIS_URL=redis://127.0.0.1:6379/0
CELERY_BROKER_URL=redis://127.0.0.1:6379/0
CELERY_RESULT_BACKEND=redis://127.0.0.1:6379/1

# 如果 Redis 设置了密码:
# REDIS_URL=redis://:your_redis_password@127.0.0.1:6379/0
```

### 3.7 初始化数据库

```bash
source .venv/bin/activate
cd /opt/vcs_deploy

# 运行数据库迁移
alembic upgrade head

# 初始化 API Key
python scripts/init_db.py
```

输出类似：
```
▶ 正在创建数据库表...
  ✓ 数据库表已就绪

============================================================
✅ 初始化完成！请保存以下信息（仅显示一次）：

   X-API-Key: vcs_d4e6f8a0b2c4d6e8f0a2b4c6d8e0f2a4

============================================================
```

**请妥善保存此 API Key！**

### 3.8 配置 Systemd 服务（生产托管）

#### 3.8.1 API 服务

```bash
sudo tee /etc/systemd/system/vcs-api.service <<'EOF'
[Unit]
Description=VCS FastAPI Service
After=network.target postgresql.service redis-server.service
Wants=postgresql.service redis-server.service

[Service]
Type=simple
User=vcs
Group=vcs
WorkingDirectory=/opt/vcs_deploy
Environment="PYTHONIOENCODING=utf-8"
EnvironmentFile=/opt/vcs_deploy/.env
ExecStart=/opt/vcs_deploy/.venv/bin/uvicorn app.main:app \
    --host 0.0.0.0 \
    --port 8000 \
    --workers 4 \
    --proxy-headers \
    --log-level info
Restart=always
RestartSec=5
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
EOF
```

#### 3.8.2 Celery Worker 服务

```bash
sudo tee /etc/systemd/system/vcs-worker.service <<'EOF'
[Unit]
Description=VCS Celery Worker
After=network.target redis-server.service
Wants=redis-server.service

[Service]
Type=simple
User=vcs
Group=vcs
WorkingDirectory=/opt/vcs_deploy
Environment="PYTHONIOENCODING=utf-8"
EnvironmentFile=/opt/vcs_deploy/.env
ExecStart=/opt/vcs_deploy/.venv/bin/celery -A app.workers.celery_app.celery_app worker \
    --loglevel=info \
    --concurrency=4 \
    -Q vector_conversion
Restart=always
RestartSec=5
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
EOF
```

#### 3.8.3 Flower 监控服务（可选）

```bash
sudo tee /etc/systemd/system/vcs-flower.service <<'EOF'
[Unit]
Description=VCS Flower Monitor
After=network.target redis-server.service
Wants=redis-server.service

[Service]
Type=simple
User=vcs
Group=vcs
WorkingDirectory=/opt/vcs_deploy
Environment="PYTHONIOENCODING=utf-8"
EnvironmentFile=/opt/vcs_deploy/.env
ExecStart=/opt/vcs_deploy/.venv/bin/celery -A app.workers.celery_app.celery_app flower \
    --port=5555 \
    --url_prefix=flower
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
```

#### 3.8.4 创建运行用户并启动

```bash
# 创建专用用户
sudo useradd -r -s /sbin/nologin vcs
sudo chown -R vcs:vcs /opt/vcs_deploy /data/uploads /data/outputs /data/quality_reports

# 启用服务
sudo systemctl daemon-reload
sudo systemctl enable vcs-api vcs-worker --now

# 查看状态
sudo systemctl status vcs-api
sudo systemctl status vcs-worker

# 启用 Flower（可选）
sudo systemctl enable vcs-flower --now
```

---

## 四、Nginx 反向代理配置（生产必备）

### 4.1 配置文件

```bash
sudo tee /etc/nginx/conf.d/vcs.conf <<'EOF'
upstream vcs_api {
    server 127.0.0.1:8000;
    keepalive 32;
}

upstream vcs_flower {
    server 127.0.0.1:5555;
}

# HTTP → HTTPS 重定向
server {
    listen 80;
    server_name vcs.your-domain.com;
    return 301 https://$host$request_uri;
}

# HTTPS 主配置
server {
    listen 443 ssl http2;
    server_name vcs.your-domain.com;

    # SSL 证书（提前申请好）
    ssl_certificate     /etc/nginx/ssl/vcs.crt;
    ssl_certificate_key /etc/nginx/ssl/vcs.key;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ciphers HIGH:!aNULL:!MD5;

    # 日志
    access_log /var/log/nginx/vcs_access.log;
    error_log  /var/log/nginx/vcs_error.log;

    # 上传大小限制
    client_max_body_size 500m;
    proxy_read_timeout 3600s;
    proxy_send_timeout 3600s;

    # API
    location / {
        proxy_pass http://vcs_api;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    # WebSocket（实时进度推送）
    location /api/v1/ws/ {
        proxy_pass http://vcs_api;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_read_timeout 86400s;
    }

    # Flower 监控面板
    location /flower/ {
        proxy_pass http://vcs_flower;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }
}
EOF

# 测试并重载
sudo nginx -t
sudo systemctl reload nginx
```

### 4.2 申请 SSL 证书（Let's Encrypt）

```bash
# 安装 certbot
sudo apt install -y certbot python3-certbot-nginx   # Ubuntu/Debian
# sudo dnf install -y certbot python3-certbot-nginx  # CentOS/Rocky

# 自动申请并配置
sudo certbot --nginx -d vcs.your-domain.com

# 设置自动续期
sudo systemctl enable certbot.timer
sudo certbot renew --dry-run
```

---

## 五、防火墙配置

```bash
# firewalld（CentOS/Rocky）
sudo firewall-cmd --permanent --add-service=http
sudo firewall-cmd --permanent --add-service=https
sudo firewall-cmd --reload

# ufw（Ubuntu/Debian）
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw enable

# iptables（通用）
sudo iptables -A INPUT -p tcp --dport 80 -j ACCEPT
sudo iptables -A INPUT -p tcp --dport 443 -j ACCEPT
sudo iptables-save > /etc/iptables/rules.v4
```

**注意**：不要开放 5432（PostgreSQL）和 6379（Redis）到外网。

---

## 六、验证部署

### 6.1 基础功能验证

```bash
# 设置 API Key 变量（替换为 init_db.py 输出的实际值）
API_KEY="vcs_your_actual_api_key_here"

# 1. 健康检查
curl https://vcs.your-domain.com/health
# 期望: {"status":"ok","postgres":"ok","redis":"ok"}

# 2. 查询支持格式
curl -H "X-API-Key: $API_KEY" https://vcs.your-domain.com/api/v1/capabilities

# 3. 创建测试 GeoJSON
cat > /tmp/test.geojson <<'GEOJSON'
{
  "type": "FeatureCollection",
  "features": [
    {
      "type": "Feature",
      "geometry": {"type": "Point", "coordinates": [116.4074, 39.9042]},
      "properties": {"YWBH": "BJ-001", "FEATURECODE": "CAPITAL", "NAME": "北京"}
    },
    {
      "type": "Feature",
      "geometry": {"type": "Point", "coordinates": [121.4737, 31.2304]},
      "properties": {"YWBH": "SH-002", "FEATURECODE": "MEGA", "NAME": ""}
    }
  ]
}
GEOJSON

# 4. 格式预检
curl -X POST https://vcs.your-domain.com/api/v1/detect \
  -H "X-API-Key: $API_KEY" \
  -F "file=@/tmp/test.geojson"

# 5. 提交转换任务
curl -X POST https://vcs.your-domain.com/api/v1/convert \
  -H "X-API-Key: $API_KEY" \
  -F "file=@/tmp/test.geojson" \
  -F "dst_crs=EPSG:4490" \
  -F "output_format=GeoJSON"

# 6. 查询任务进度（替换为返回的 job_id）
curl -H "X-API-Key: $API_KEY" https://vcs.your-domain.com/api/v1/jobs/{job_id}

# 7. 质量检查
curl -X POST https://vcs.your-domain.com/api/v1/quality/check \
  -H "X-API-Key: $API_KEY" \
  -F "file=@/tmp/test.geojson"

# 8. 界面访问
curl -I https://vcs.your-domain.com/app/
```

### 6.2 性能压测

```bash
# 安装 Apache Bench
sudo apt install -y apache2-utils

# 并发压力测试
ab -n 1000 -c 10 -H "X-API-Key: $API_KEY" \
  https://vcs.your-domain.com/api/v1/capabilities

# 文件上传压测
for i in $(seq 1 10); do
  curl -X POST https://vcs.your-domain.com/api/v1/convert \
    -H "X-API-Key: $API_KEY" \
    -F "file=@/tmp/test.geojson" \
    -F "dst_crs=EPSG:4490" &
done
wait
```

---

## 七、日志与监控

### 7.1 日志位置

| 组件 | 路径 | 说明 |
|------|------|------|
| API 服务 | `journalctl -u vcs-api -f` | systemd 日志 |
| Celery Worker | `journalctl -u vcs-worker -f` | systemd 日志 |
| Nginx 访问 | `/var/log/nginx/vcs_access.log` | HTTP 请求记录 |
| Nginx 错误 | `/var/log/nginx/vcs_error.log` | HTTP 错误记录 |
| PostgreSQL | `/var/log/postgresql/` | 数据库日志 |
| Redis | `redis-cli INFO` | 运行状态统计 |

### 7.2 查看日志命令

```bash
# 实时查看 API 日志
sudo journalctl -u vcs-api -f --since "10 min ago"

# 查看 Worker 日志
sudo journalctl -u vcs-worker -f

# 查看最近 100 条错误
sudo journalctl -u vcs-api -p err -n 100

# Nginx 访问统计
tail -f /var/log/nginx/vcs_access.log
awk '{print $9}' /var/log/nginx/vcs_access.log | sort | uniq -c | sort -rn  # HTTP 状态码统计

# API 调用量 TOP 10 IP
awk '{print $1}' /var/log/nginx/vcs_access.log | sort | uniq -c | sort -rn | head -10
```

### 7.3 数据库维护

```bash
# 连接数据库
sudo -u postgres psql -d vcs_db

# 查看表大小
SELECT
    tablename,
    pg_size_pretty(pg_total_relation_size(tablename)) AS size,
    n_live_tup AS rows
FROM pg_stat_user_tables
ORDER BY pg_total_relation_size(tablename) DESC;

# 查看活跃连接
SELECT pid, usename, application_name, state, query
FROM pg_stat_activity
WHERE datname = 'vcs_db';

# 清理旧任务记录（保留最近 90 天）
DELETE FROM conversion_jobs WHERE created_at < NOW() - INTERVAL '90 days';
DELETE FROM batch_jobs WHERE created_at < NOW() - INTERVAL '90 days';
DELETE FROM quality_reports WHERE created_at < NOW() - INTERVAL '90 days';

# 清理后执行 VACUUM 回收空间
VACUUM ANALYZE conversion_jobs;
VACUUM ANALYZE batch_jobs;
VACUUM ANALYZE quality_reports;
```

### 7.4 定时清理脚本

```bash
sudo tee /opt/vcs_deploy/scripts/cleanup.sh <<'EOF'
#!/bin/bash
# 定期清理过期数据，建议添加到 crontab：0 3 * * 0 /opt/vcs_deploy/scripts/cleanup.sh

RETENTION_DAYS=90
PSQL="PGPASSWORD=your_pg_password psql -h 127.0.0.1 -U vcs_user -d vcs_db"

$PSQL -c "DELETE FROM conversion_jobs WHERE created_at < NOW() - INTERVAL '$RETENTION_DAYS days';"
$PSQL -c "DELETE FROM batch_jobs WHERE created_at < NOW() - INTERVAL '$RETENTION_DAYS days';"
$PSQL -c "DELETE FROM quality_reports WHERE created_at < NOW() - INTERVAL '$RETENTION_DAYS days';"
$PSQL -c "VACUUM ANALYZE conversion_jobs; VACUUM ANALYZE batch_jobs; VACUUM ANALYZE quality_reports;"

# 清理过期上传/输出文件
find /data/uploads -type d -mtime +$RETENTION_DAYS -exec rm -rf {} \; 2>/dev/null
find /data/outputs -type d -mtime +$RETENTION_DAYS -exec rm -rf {} \; 2>/dev/null

echo "$(date): Cleanup completed"
EOF

sudo chmod +x /opt/vcs_deploy/scripts/cleanup.sh

# 添加到 crontab（每周日凌晨 3 点执行）
(crontab -l 2>/dev/null; echo "0 3 * * 0 /opt/vcs_deploy/scripts/cleanup.sh >> /var/log/vcs_cleanup.log 2>&1") | crontab -
```

---

## 八、故障排查

### 8.1 常见问题

| 问题 | 原因 | 解决方案 |
|------|------|----------|
| 健康检查 PG 报错 | PostgreSQL 未启动或密码错误 | `sudo systemctl restart postgresql`，检查 `.env` 中密码 |
| 健康检查 Redis 报错 | Redis 未启动或密码错误 | `sudo systemctl restart redis-server`，检查 `REDIS_URL` |
| 转换任务一直 PENDING | Celery Worker 未启动 | `sudo systemctl restart vcs-worker` |
| 上传大文件 413 错误 | Nginx/API 文件大小限制 | 检查 `client_max_body_size` 和 `MAX_UPLOAD_SIZE_MB` |
| ogr2ogr 命令找不到 | GDAL 未安装 | `sudo apt install gdal-bin` / `sudo dnf install gdal` |
| asyncpg 模块找不到 | 缺少 PostgreSQL 开发库 | `sudo apt install libpq-dev` + `pip install asyncpg` |
| 磁盘空间不足 | 上传/输出文件堆积 | 执行清理脚本，增加磁盘 |

### 8.2 应急命令

```bash
# 快速重启全栈
sudo systemctl restart vcs-api vcs-worker redis-server postgresql

# Docker 方式快速重启
docker compose restart

# 检查端口占用
sudo ss -tlnp | grep -E '8000|5432|6379'

# 检查进程
ps aux | grep -E 'uvicorn|celery|postgres|redis'

# 查看系统资源
free -h      # 内存
df -h        # 磁盘
top -bn1 | head -5  # CPU
```

---

## 九、安全加固清单

| 序号 | 检查项 | 操作 |
|------|--------|------|
| 1 | 修改默认密码 | 修改 `.env` 中 `POSTGRES_PASSWORD`、`SECRET_KEY`、`ADMIN_INIT_KEY` |
| 2 | PostgreSQL 不对外 | `postgresql.conf` 中 `listen_addresses = 'localhost'` |
| 3 | Redis 设置密码 | `redis.conf` 中 `requirepass <password>` |
| 4 | 防火墙限制端口 | 仅开放 80/443，禁止 5432/6379 对外 |
| 5 | SSL 证书 | 配置 HTTPS，所有 API 调用走加密通道 |
| 6 | Nginx 安全头 | 添加 `X-Content-Type-Options`, `X-Frame-Options` 等 |
| 7 | 日志脱敏 | 确保 API Key 不出现在日志中 |
| 8 | 定期更新 | `apt update && apt upgrade` 或 `dnf update` |
| 9 | 备份策略 | 数据库每日备份 + 应用文件每周备份 |
| 10 | 最小权限 | 使用专用 `vcs` 用户运行，不要用 root |

---

## 十、附录

### A. 一键部署脚本

```bash
#!/bin/bash
# VCS 一键部署脚本（Ubuntu 22.04）
# 用法: sudo bash install_vcs.sh

set -e

echo "=== VCS 一键部署开始 ==="

# 系统依赖
apt update
apt install -y python3.11 python3.11-venv python3.11-dev \
  gdal-bin libgdal-dev libgeos-dev libproj-dev \
  postgresql-15 redis-server gcc make libpq-dev curl nginx

# PostgreSQL 配置
systemctl enable postgresql redis-server nginx --now
sudo -u postgres psql -c "CREATE USER vcs_user WITH PASSWORD '$(openssl rand -hex 16)';"
sudo -u postgres psql -c "CREATE DATABASE vcs_db OWNER vcs_user;"

# 应用部署
mkdir -p /opt/vcs_deploy /data/uploads /data/outputs /data/quality_reports
cp -r . /opt/vcs_deploy/
cd /opt/vcs_deploy
python3.11 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
pip install gdal==$(gdal-config --version) asyncpg

# 初始化
alembic upgrade head
python scripts/init_db.py

# Systemd 注册
cp scripts/vcs-*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable vcs-api vcs-worker --now

echo "=== 部署完成 ==="
echo "请从上方输出中复制 X-API-Key"
```

### B. 联系信息

| 项目 | 路径 |
|------|------|
| 项目书 | `/opt/vcs_deploy/VCS_项目书.md` |
| Swagger 文档 | `https://vcs.your-domain.com/docs` |
| ReDoc 文档 | `https://vcs.your-domain.com/redoc` |
| 前端界面 | `https://vcs.your-domain.com/app/` |
| Flower 监控 | `https://vcs.your-domain.com/flower/` |

---

*文档版本: 2.0.0 | 适用系统: Ubuntu 20.04+ / Rocky Linux 8+ / Debian 11+*
