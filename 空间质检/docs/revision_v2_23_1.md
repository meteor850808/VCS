# 修订记录 v2.23.1 — 修复 PG 安装器参数引号丢失（deploy/）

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

> 附带说明：`--locale Chinese_China.936` 采用 Windows initdb 命名约定（`Language_Country.codepage`，
> 如官方文档示例 `German_Germany`、`Swedish_Sweden.1252`），非安装器 `--help` 所举例的
> “Long name / BCP47”形态；安装器实测越过参数解析且未因该值报错。若目标机在建集群阶段（50 之后）
> 出现 locale 相关报错，再评估改用长名 `Chinese (Simplified), China` 或省略 `--locale` 走 OS 默认。
