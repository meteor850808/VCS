# VCS 空间质检 — Windows 离线部署

> 本目录承载 VCS 的 **Windows 离线一键部署子系统**（v2.23.0）。面向实施人员，
> 下文按「构建 → 交付 → 安装 → 凭证 → 续跑/干跑 → 排障 → 重装」顺序说明。

---

## 本目录用途

```
deploy/
├── build_bundle.ps1      # 联网机执行：生成离线资源包（含 manifest 校验清单）
├── deploy_offline.bat    # 目标机执行：离线部署入口（UAC 自提升，支持 --from / --dry-run）
├── README.md             # 本文件
├── offline/              # 离线资源包（build_bundle.ps1 在联网机生成）
│   ├── manifest.json     # ← 离线资源校验清单（由 build_bundle.ps1 生成，交付的关键确认点）
│   ├── installers/       # 安装包：Python 3.13.3 / PostgreSQL 15.15 / PostGIS 3.6.1 /
│   │                     #            VC++2019 (MSVBCRT_AIO) / ACE2016 (AccessDatabaseEngine)
│   ├── redis/            # Redis win64 二进制（redis-server.exe + redis.conf）
│   ├── libredwg/         # LibreDWG win64 二进制（dwg2dxf.exe 等）
│   ├── wheels/           # Python 离线 wheel 包（cp313 win_amd64，--only-binary=:all:）
│   └── seed/             # 数据标准种子 JSON（一厅八室参照物）
├── scripts/              # 部署阶段脚本（00..99 十二阶段 + common.ps1 公共函数 + deploy.ps1 编排器）
├── tests/                # 部署脚本自测（run_tests.ps1，17 例）
└── logs/                 # 部署运行日志（deploy_YYYYMMDD_HHMMSS.log）
```

**离线资源 `offline/` 由 `build_bundle.ps1` 在联网机生成**：它从构建设定路径收集
Python/PostgreSQL/PostGIS/VC++/ACE 安装包、复制 `Redis8/` 与 `tools/libredwg/` 二进制、
`pip download` 全量 wheel（仅二进包）、收集种子 JSON，最后为 `offline/` 下**每个文件**
写 SHA-256 与体量到 `manifest.json`。目标机的 `00_preflight` 会逐文件校验哈希 ——
任一路径缺失或内容被篡改都会在第一步被拦截。

---

## 一、联网机构建（可选，已有 offline/ 可跳过）

在**能联网**的机器上，以管理员身份运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy\build_bundle.ps1
```

- 安装包路径可通过参数覆盖（`-PythonInstaller` / `-PgInstaller` / `-PostgisInstaller` /
  `-VcInstaller` / `-AceInstaller` / `-SeedDir`），默认路径见脚本头部。
- `-SkipWheels` 跳过 wheel 下载（已构建过或手工放置时）。
- ACE 安装包未提供时只告警，安装阶段会跳过 `22_install_ace`（非关键，见「排障」）。
- 成功时末尾打印 `manifest.json written: N files, X MB`。

---

## 二、交付

1. **整目录拷贝**：把整个 `空间质检\`（含 `.venv` 可选的**源码目录**）拷到目标机，
   保持目录结构不变。**不要只拷 `deploy/`** —— 部署脚本向上两级定位项目根
   （`scripts\common.ps1` 的 `Get-ProjectRoot`），`deploy/` 必须位于 `空间质检\deploy\`。
2. **确认 manifest 存在**：拷贝完成后核对
   `deploy\offline\manifest.json` 存在且非空。它既是资源清单，也是
   `00_preflight` 校验的目标 —— 缺失时安装会在第 0 阶段直接失败。
3. **体积提示**：`offline/` 含数百 MB 安装包与 wheel，整目录拷贝预计
   700MB~1GB，建议用 U 盘/内网共享，勿走低带宽通道。

---

## 三、目标机安装

> 前置：目标机为 64 位 Windows（Win10/Server 2019+），关闭再装 PG 无关干扰。

二选一：

- **右键** `deploy\deploy_offline.bat` → **以管理员身份运行**（最稳妥）；
- 或**直接双击** —— 脚本会检测权限，非管理员时自动经 UAC **自提升**
  （`Start-Process -Verb RunAs`）。

安装按 12 个阶段顺序执行（编号即顺序，先校验后安装，失败立即中断并落日志）：

| 阶段 | 内容 |
|------|------|
| `00_preflight` | 校验 `offline/manifest.json` 全量哈希 + 管理员权限 |
| `10_install_python` | 静默装 Python 3.13.3（已装则跳过） |
| `20_install_postgres` | 静默装 PostgreSQL 15.15 + 自动配服务 |
| `21_install_postgis` | 装 PostGIS 3.6.1（与 PG15 匹配的 bundle） |
| `22_install_ace` | 装 ACE2016（**非关键**，失败仅告警不中断） |
| `25_install_vcredist` | 装 VC++2019 运行库（**非关键**，同上） |
| `30_setup_redis` | 装 Redis 8.10.0 服务并开机自启 |
| `40_setup_venv` | 建 `.venv`，离线安装 wheel（不联网） |
| `50_init_database` | 建库/角色 + 启用 PostGIS + alembic 迁移到 head |
| `60_seed_and_key` | 写 `.env`（生成 `ADMIN_INIT_KEY`）+ 导入种子标准 |
| `90_start_services` | 启动 uvicorn(45679) + celery worker + flower(5555) |
| `99_verify` | 健康检查 + 打印凭证与入口地址 |

取期末端会打印汇总：`RESULT: SUCCESS`（绿）或 `RESULT: FAILED`（红，见日志）。

---

## 四、凭证（重要）

安装末尾（`60_seed_and_key` / `99_verify`）会打印两个密钥：

```
ADMIN_INIT_KEY : <随机 base64>
API_KEY        : <随机 base64>
```

- **`ADMIN_INIT_KEY`**：引导密钥，首次登录系统管理员使用。
- **`API_KEY`**：调用 API 的访问密钥（x-api-key）。
- 两份密钥同时保存在 **`deploy\.install_state.json`** —— 以后每次运行/续跑无需
  现场抄录，取这个文件即可。**请勿将本文件随系统一起对外分发。**

---

## 五、续跑 / 干跑

部署是**幂等**的：中断后可续跑，已完成的阶段会检测到并跳过。

```bat
deploy_offline.bat --from 40     rem 从 40 阶段（建 venv）续跑
deploy_offline.bat --from 50     rem 从 50 阶段（建库）续跑
deploy_offline.bat --dry-run     rem 干跑：只走校验不真装
deploy_offline.bat --dry-run --from 55
```

- `--from N`：跳过编号 `< N` 的阶段直接续跑（`--from 40` 常用于重装 venv）。
- `--dry-run`：各阶段只执行「检测/校验」分支，不做实际安装；用于安装前体检，
  或在目标机上验证资源包完整性。

---

## 六、排障

- **日志**：每次运行写 `deploy\logs\deploy_YYYYMMDD_HHMMSS.log`（每阶段一行，
  附时间戳与 INFO/OK/WARN/ERROR/SKIP 级别）。报错定位先看这里；干跑也照记。
- **PG 口令**：v2.23.0 交付路径锁定 PG 默认账号 `postgres`（安装/建库/迁移/`.env` 连接串
  全部一致）。`VCS_PG_SUPERPASSWORD` 环境变量**仅**作用于 `20_install_postgres` 与
  `50_init_database` 的 psql 安装/建库调用，**自定义口令会造成 50 阶段 alembic 迁移
  鉴权失败**（应用与 alembic 连接串仍为默认口令）——**本版不支持自定义口令**，请保持默认。
- **非关键阶段不阻塞**：ACE（`22`）与 VC++（`25`）失败只记 **WARN 并继续** ——
  它们影响的是 MDB 导出（ACE）与部分二进制依赖（VC++），不阻断 HTTP 主链路；
  需要时事后单独补装即可。
- **psql not found**：`50_init_database` 依赖 PG15 的 `psql`。若本机只有新版 PG
  （如 PG16）而无 PG15，该阶段会失败——这是**预期行径**，请确保目标机是
  `20/21` 阶段安装出的 PG15 环境。
- **端口占用**：默认 45679（API）、5555（Flower）、6379（Redis）。`30/90/99`
  阶段会检测占用。

---

## 七、重装 / 重置

| 目标 | 做法 |
|------|------|
| 重建 Python 环境 | 删 `.venv` → `deploy_offline.bat --from 40`（重建并装 wheel） |
| 重建数据库/种子 | 停服务 → 删空 PG 库 → `deploy_offline.bat --from 50`（建库+迁移+种子） |
| 彻底重装 | 卸载 PG15/Redis/PostGIS → 删 `.venv`、`data\`、`deploy\.install_state.json` → 从 `--from 10` 重跑 |
| 只重置凭证 | 删 `deploy\.install_state.json` 与 `.env` → `deploy_offline.bat --from 60`（重新生成并打印） |

> 卸载第三方组件请走「控制面板 → 程序」，不要手工删目录；PG 服务由 `20` 阶段
> 以 `postgresql-x64-15` 注册，卸载后如残留服务可用 `sc delete postgresql-x64-15` 清理。

---

## 附：版本矩阵

| 组件 | 版本 | 来源 |
|------|------|------|
| Python | 3.13.3 (win64) | `offline/installers/python-3.13.3-amd64.exe` |
| PostgreSQL | 15.15-2 (win64) | `offline/installers/postgresql-15.15-2-windows-x64.exe` |
| PostGIS | 3.6.1 (pg15 bundle) | `offline/installers/postgis-bundle-pg15x64-setup-3.6.1-1.exe` |
| Redis | 8.10.0 (win64) | `offline/redis/redis-server.exe` |
| LibreDWG | 0.14 (win64) | `offline/libredwg/dwg2dxf.exe` 等 |
| VC++ 运行库 | 2019 (MSVBCRT AIO) | `offline/installers/MSVBCRT_AIO_x64.exe` |
| ACE | 2016 (Access 2016 db engine) | `offline/installers/accessdatabaseengine_X64.exe` |

矩阵字段写入 `offline/manifest.json` 顶部（`python` / `postgres` / `postgis`）。
