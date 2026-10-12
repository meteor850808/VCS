# 修订记录 v2.23.1 — 修复 PG 安装器参数（引号丢失 + locale/静默 UI）（deploy/）

> 前置版本：v2.23.0（Windows 离线一键部署子系统，见 `docs/revision_v2_23_0.md`）
> 变更性质：**缺陷修复**（hotfix）· **0 项数据库变更** · 唯一业务代码改动为 `app/main.py` version 字段
> 日期：2026-10-12

---

## §一 现象

目标机首次真跑 `deploy_offline.bat`（非 DryRun），在 **20_install_postgres** 阶段最早失败：

```
[09:55:31][INFO] [20_postgres] begin
[09:55:46][ERROR] [20_postgres] installer exit 1
[09:55:46][ERROR] <<< 20_install_postgres.ps1 FAILED (exit 1)
```

关键线索：**从 begin 到失败仅约 15 秒**。真实 PG 安装（解包 361MB + 建集群）需 1–3 分钟，
15 秒即退出说明安装器在**参数解析/早期阶段**就失败，而非安装中途失败。

（00_preflight 通过：管理员 / 64 位 / 41.5GB 空余 / manifest 127 文件 SHA-256 全通过。）

---

## §二 根因

`deploy/scripts/common.ps1::Invoke-SilentInstaller` 将参数数组**原样**交给
`Start-Process -ArgumentList`：

```powershell
Start-Process -FilePath $FilePath -ArgumentList $ArgumentList -NoNewWindow -Wait -PassThru
```

**`Start-Process -ArgumentList` 在接收数组时不会为元素加引号**。`20_install_postgres.ps1`
传入的 `--prefix 'C:\Program Files\PostgreSQL\15'` 含空格，于是子进程实际收到的是被拆开的两个 token：

```
--prefix C:\Program   Files\PostgreSQL\15   --datadir C:\Program   Files\PostgreSQL\15\data ...
```

安装器的参数解析器无法识别该命令行 → 早期报错退出码 1（约 15s）。

**实证**（本机复现，非侵入）：

```
$argsList = @('--prefix','C:\Program Files\PostgreSQL\15')
Start-Process -FilePath argdump.bat -ArgumentList $argsList ...
# 子进程实际收到的 token：
[--prefix]
[C:\Program]              <-- 被拆开
[Files\PostgreSQL\15]
```

**影响面**：仅 **20_install_postgres**（唯一传入含空格参数的阶段）。21/22/25 分别传
`/S`、`/quiet /norestart`、`/install /quiet /norestart`，不含空格，未受影响。

> 注：这与 TC（`f680ad8`）对 `deploy.ps1` 转调阶段脚本 `-File` 参数加引号是**同一类缺陷**；
> 当时修复了编排层，但 `Invoke-SilentInstaller` 这一层遗漏。

---

## §三 修复

新增纯函数 `Format-InstallerArg`（对含空白字符的元素加双引号），并在 `Invoke-SilentInstaller` 中应用：

```powershell
function Format-InstallerArg {
    param([string[]]$ArgumentList = @())
    @($ArgumentList | ForEach-Object { if ($_ -match '\s') { '"{0}"' -f $_ } else { $_ } })
}

function Invoke-SilentInstaller {
    ...
    $argv = Format-InstallerArg -ArgumentList $ArgumentList
    $p = Start-Process -FilePath $FilePath -ArgumentList $argv -NoNewWindow -Wait -PassThru
    return [int]$p.ExitCode
}
```

修复后子进程收到完整 token：`[C:\Program Files\PostgreSQL\15]`。

**为何放在 common.ps1**：一处修复覆盖所有静默安装阶段（现与将来），避免每个调用点各自加引号。

---

## §四 验证

1. **单元**：`Format-InstallerArg` 对含空格元素加引号、普通标志原样、空数组返回空。
2. **端到端（回归）**：临时 `.bat` 记录 argv，断言 `Invoke-SilentInstaller` 传入
   `--prefix 'C:\Program Files\PostgreSQL\15'` 时子进程看到的是**单个** token。
3. **真安装器早期路径**：以修复后的引号调用真实 `postgresql-15.15-2-windows-x64.exe`
   的 `--extract-only 1`（非侵入：不建服务/不建集群），安装器**越过参数解析**并开始解包
   （旧行为在 15s 内退出 1）。
4. **自测全绿**：`deploy/tests/run_tests.ps1` → **Passed: 23  Failed: 0**（原 17 + 新增 6）。

---

## §五 版本锚（→ v2.23.1）

| 文件 | 位置 | 值 |
|------|------|----|
| `app/main.py` | 第 67 行 | `version="2.23.1"` |
| `CONTEXT.md` | 第 4 行 | v2.23.1（第 5 行日期 2026-10-12） |
| `deploy_linux.sh` | 第 27 行 | v2.23.1 |
| `restart.bat` | 第 2/20 行 | v2.23.1 |
| `docs/revision_history.md` | 顶部 | 2026-10-12 / v2.23.1 + 新增 `## v2.23.1 批` |
| `BASELINE.md` | 顶部 + §15 | v2.23.1 |
| `deploy_windows.bat` | — | 无版本标题（薄封装，未改） |

---

## §六 目标机复验步骤

1. 将修复后的 `deploy/` 覆盖到目标机（或重新 `build_bundle.ps1` 后整包拷贝）。
2. **清理上次失败残留**（若 `C:\Program Files\PostgreSQL\15` 或服务 `postgresql-x64-15` 已残留则删除/卸载）。
4. 重新运行：`deploy_offline.bat`（或 `--from 20` 从 PG 阶段续跑）。
5. 预期：20 阶段安装器返回 0 或 3010，`postgresql-x64-15` 服务出现，随后 21/30/40/50/60/90/99 继续。

> 若仍失败：安装器自带日志在目标机 `%TEMP%`（`install-postgresql.log` 或 `bitrock_installer*.log`），
> 以其为准定位；此时才需进一步排查（如集群 initdb 阶段）。

> 附带说明（**已修正，见 §七**）：一旦确认安装器对 `--locale` 只接受长名或 BCP47，
> 原用的 `Chinese_China.936` 即为不被接受的格式，已改用 BCP47 `zh-CN`。

---

## §七 补充修复（同一 hotfix 内，目标机复测后追加）

首次修复（§二–§三）解决「含空格参数被拆 token」。目标机再复测时另有两位问题一并修复（本批为**最小修复**）：

### 7.1 `--unattendedmodeui` 未显式指定 → 默认 `minimal` 仍弹 UI

EDB 安装器 `--help` 显示 `--unattendedmodeui` 默认值为 **`minimal`**（允许 `none minimal minimalWithDialogs`）。
即「静默安装」仍会绘制最简 UI（进度条 + **安装结束后拉起 Stack Builder 的提示**）。在目标机受限会话下，
该提示会阻塞或让操作者误判为失败。**修复**：显式传 `--unattendedmodeui none`（完全无 UI）。

### 7.2 `--locale Chinese_China.936` 不被安装器参数解析器接受

安装器 `--help` 对 `--locale` 的定义为：**长名（`"English, United States"`）或 BCP47（`en-US`）**，默认 `DEFAULT`。
而 `Chinese_China.936` 是 `initdb` 风格字面量，**不在安装器认可格式内**，安装器在参数阶段即拒绝 →
早期退出码 1（≈15s，与 §一现象一致）。**修复**：改用文档认可的 BCP47 `zh-CN`。

### 7.3 安装后无结构性校验

原脚本仅判「服务是否存在」，失败信息笼统。**修复**：参数抽为可测纯函数 `Get-PostgresInstallerArg`，
安装后追加「服务存在 **且** `bin\psql.exe` 就位」双重校验；失败时在日志指明去 `%TEMP%` 查
`install-postgresql.log` / `bitrock_installer*.log`。

> 说明：本批为**最小修复**（只保证 PG 能真正装上）。**尚未**加入「探测已装 PG → 比版本 → 合格跳过 /
> 非 15 提示卸载」的复用逻辑（策略 A），留待后续批次。

### 7.3 验证

- `deploy/tests/run_tests.ps1` → **Passed: 30  Failed: 0**（23 + 新增 7：`Get-PostgresInstallerArg` 契约）。
- `common.ps1` / `20_install_postgres.ps1` / `run_tests.ps1`：**纯 ASCII、无 BOM、解析 0 错**。
