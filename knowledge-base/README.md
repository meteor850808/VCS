# LLM Wiki — 个人知识库

基于 [Andrej Karpathy 的 LLM Wiki 理念](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) 构建的知识管理系统。

## 架构

```
raw/          ← 原始资料（不可变，你放入）
wiki/         ← 结构化知识（LLM 维护）
SCHEMA.md     ← 规则文件（定义流程和规范）
```

## 使用方式

### 摄入新资料
1. 将文件放入 `raw/` 对应子目录
2. 要求 LLM 执行 Ingest 流程

### 查询知识
直接提问，LLM 会自动搜索 wiki/ 综合回答

### 健康检查
要求 LLM 执行 Lint 扫描

## 初始状态

- `raw/` — 空，待补充原始资料
- `wiki/` — 仅 index.md + log.md 骨架
- 已定义完整 SCHEMA.md

Sources:
- [Karpathy's LLM Wiki Gist](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)
- [Karpathy LLM Wiki 详解 - Toolin AI](https://toolin.ai/blog/karpathy-llm-wiki-tutorial)
