# LLM Wiki Schema — 知识库构建规范

本文档定义知识库的结构、约定和工作流程。LLM 在处理知识库操作时必须遵守此规范。

---

## 三层架构

```
knowledge-base/
├── SCHEMA.md          ← 本文件（规则层，LLM 和人类共同遵守）
├── README.md           ← 知识库概览
├── raw/                ← 原始资料层（不可变，仅追加）
│   ├── articles/       ── 文章/论文
│   ├── docs/           ── 技术文档
│   ├── notes/          ── 个人笔记/想法
│   └── clippings/      ── Web 剪藏
└── wiki/               ← 知识库层（LLM 生成和维护）
    ├── index.md        ── 目录索引（内容导向）
    ├── log.md          ── 操作日志（时间导向）
    └── topics/         ── 主题/概念页面
    └── projects/       ── 项目相关页面
    └── references/     ── 参考资料页面
```

## 核心原则

1. **raw/ 是不可变的** — LLM 只能读取 raw/，绝不修改。新资料你放入 raw/ 后，LLM 通过 Ingest 流程处理
2. **wiki/ 是 LLM 的领地** — LLM 负责创建、更新、重组 wiki/ 下的所有文件，人类只在审查时反馈修改意见
3. **知识编译一次，持续更新** — 不再每次查询都重新检索原始资料，而是维护已编译好的知识页面
4. **git 即版本历史** — 整个 knowledge-base/ 是 git 仓库，每次 Ingest/Lint 生成一个提交

---

## 三种核心操作

### 1. Ingest（摄入）— 处理新资料

当 raw/ 下新增资料时触发：

**步骤：**
1. LLM 读取 raw/ 中的新文件，与你讨论关键要点
2. 在 wiki/ 下创建/更新摘要页面
3. 更新 index.md（添加新页面的链接和描述）
4. 更新所有受影响的主题/概念页面（一份资料可能触及 10-15 个页面）
5. 在 log.md 追加摄入记录
6. 将已处理的原始资料标记为 `[ingested]`

**页面内容要求：**
- 每个页面必须包含 YAML frontmatter
- 每页不超过 500 行，超出则拆分
- 引用原始资料时必须标注来源路径（`see: raw/articles/xxx.md`）

### 2. Query（查询）— 向知识库提问

**步骤：**
1. LLM 先读 index.md 确定相关页面
2. 读取相关页面内容
3. 综合回答，标注引用来源
4. **好的回答应写回 wiki/** — 一次有深度的问答本身就是一篇新页面

### 3. Lint（检查）— 定期健康检查

LLM 定期扫描 wiki/，发现并报告：
- 页面间的矛盾（新旧资料冲突）
- 孤儿页面（没有入链）
- 重要概念提到了但没有独立页面
- 缺失的交叉引用
- 可通过 Web 搜索填补的数据空白
- 建议新的研究方向

---

## 文件规范

### wiki/index.md 格式

```markdown
# 知识库索引

## GIS / 3D
- [页面名](topics/xxx.md) — 一句话描述

## Python 开发
- ...

## 项目
- [项目A](projects/xxx.md) — 描述
```

### wiki/log.md 格式

```markdown
## [YYYY-MM-DD] ingest | 主题
- 来源: raw/articles/xxx.md
- 操作: 创建/更新了哪些页面
- 要点: 核心发现

## [YYYY-MM-DD] query | 问题简述
- 回答写入了: wiki/topics/yyy.md

## [YYYY-MM-DD] lint | 健康检查
- 发现: 矛盾/孤儿/缺口
- 建议: 后续行动
```

### 页面 Frontmatter 格式

```markdown
---
title: 页面标题
created: YYYY-MM-DD
updated: YYYY-MM-DD
sources: [raw/articles/xxx.md, raw/docs/yyy.md]
tags: [tag1, tag2]
---
```

---

## 上下文预算

- 每次 Ingest 处理一篇资料，不批量处理
- 大资料分块讨论，逐步构建页面
- Lint 每次覆盖 50-100 个页面，分多次完成
