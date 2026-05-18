# AI 项目工作区 — 项目层宪章

本文件是**项目层覆盖**。底层框架规则（工程纪律/Python规范/Git规范）定义在 `~/.claude/rules/`，全局 Agent 和 Skill 定义在 `~/.claude/agents/` 和 `~/.claude/skills/`。

---

## 工作区结构

```
AI项目/
├── gdb2obj-tool-v2/         ← GDB → OBJ 3D 建筑白模转换工具
│   ├── gdb2obj.py           ── Python CLI（fiona/GDAL，耳剪法三角剖分）
│   ├── gdb2obj.html         ── Web 前端（拖拽上传，浏览器端转换）
│   └── convert.bat          ── Windows 快速启动
├── 空间API服务/              ← 矢量转换服务中心（VCS）
│   ├── app/                 ── FastAPI + SQLAlchemy + Celery
│   │   ├── main.py          ── 入口（生命周期/CORS/路由）
│   │   ├── api/v1/          ── 8 个路由模块（33+ REST 端点 + WebSocket）
│   │   ├── services/        ── 12 个子服务（质检/拓扑/转换/修复/标准）
│   │   ├── models/          ── 9 个 ORM 模型（含 PostGIS Geometry）
│   │   ├── workers/         ── Celery 任务定义
│   │   └── frontend/        ── SPA（6 页）+ API 测试台
│   ├── docker-compose.yml   ── PG / Redis / API / Worker / Flower
│   ├── scripts/             ── 初始化/迁移/修复脚本
│   └── tests/               ── pytest 测试套件
├── 流程图/                  ← 数据调整流程 DrawIO 分析
└── 外环运河*.mdb            ← 测试数据（ESRI Personal GDB）
```

## 项目专用规范

### Python
- 三方库版本锁在 `requirements.txt`

### 前端 (gdb2obj.html)
- 不依赖 CDN 外部资源，全部内联
- 深色主题优先（GIS 行业惯例）

### 不被纳入版本控制的文件
- `.env`、`.mdb`、`__pycache__`、`.pyc`

## 记忆系统

`~/.claude/projects/C--Users-Administrator-Desktop-AI--/memory/MEMORY.md`
