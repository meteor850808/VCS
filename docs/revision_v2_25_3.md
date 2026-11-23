# v2.25.3 — 部署/运维修复（CI 仓库切换 + Flower 启动修复）

> 日期：2026-11-23
> 版本：v2.25.2 → v2.25.3
> 范围：CI 镜像发布仓库切换、Flower 容器启动修复。
> **无 API 契约变更、无表结构语义变更、无评分口径变更**（不碰评分口径 v3）。

本版为**部署/运维补丁版**，仅涉及镜像发布链路与容器启动编排，不改变任何业务语义。基线为 `release/main` @ `c935dd9`（v2.25.2 + CI 切换），修复提交 `8a73b29`。

## 1. CI 镜像发布仓库切换（commit `c935dd9`）

`.github/workflows/docker-publish.yml`：

- 镜像仓库由 Docker Hub 切换为 **ghcr.io**，认证改用 GitHub Actions 内置 `GITHUB_TOKEN` + `packages: write`，无需额外 Secret；namespace 自动取仓库 owner（`meteor850808`）。
- 保留双架构原生 runner 策略：`linux/amd64` → `ubuntu-latest`，`linux/arm64` → `ubuntu-24.04-arm`；每个「平台 × 镜像」单独 job 推 `<tag>-<arch>`，再由 `merge-manifest` 合并为 multi-arch manifest。
- tag 推导：`TAG="${GITHUB_REF_NAME#v}"`，即推 tag `v2.25.3` → 镜像 tag `2.25.3`。CI 仅在 `workflow_dispatch` 与 `push tags: ['v*']` 时触发，推分支不重建镜像。

实测 CI run 成功，`ghcr.io/meteor850808/vcs-{api,worker,beat,flower,nginx}:2.25.2` 五镜像齐全（本版以 2.25.3 重新发布）。

## 2. Flower 容器启动修复（commit `8a73b29`）

全栈冒烟测试暴露两处导致 Flower 反复重启的问题：

- **`docker-compose.release.yml`**：`flower` 用 `secrets:` 覆盖 `app-common` 时只声明了 `flower_basic_auth`，丢失 `admin_init_key` / `postgres_password`，导致 entrypoint 无法导出 `ADMIN_INIT_KEY`、`app.config` 强口令校验失败。已补齐两个 secret，并新增 `command` 覆盖以兼容已发布的 v2.25.2 镜像（其 Dockerfile 仍含非法参数）。
- **`Dockerfile`**：`--broker_api=redis://...` 被新版 Flower 拒绝（该参数原本只适用于 RabbitMQ 管理 API，仅接受 http/https）。Redis broker 由 `CELERY_BROKER_URL` 提供，无需该参数。已移除并加 `exec` 保证信号传递。

源 compose 实测：Flower 稳定 `Up`，无认证访问 `/` 返回 401、带认证返回 200。

## 3. 兼容性说明

- 已交付的 v2.25.2 离线包（`D:\vcs-offline`，含无 IP tag 镜像）通过 compose `command` 覆盖处理 Flower 启动问题，无需重导即可正常使用。
- 本版 tag `v2.25.3` 重新发布的是**源码级修复后**的镜像；旧 tag `v2.25.2` 保持不变，不覆盖。
- 无数据库迁移、无 API 契约变更、无评分口径变更。

## 4. 验收

- 版本一致性守卫 `tests/test_scoring_contract_v3.py::test_release_positions_are_consistent` 本地通过（六位点 + revision 文档同版本）。
- CI `docker-publish.yml` tag 触发成功，ghcr.io 五个镜像的 `2.25.3` multi-arch manifest 齐全。
