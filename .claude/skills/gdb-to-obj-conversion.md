---
name: gdb-to-obj-conversion
description: ESRI GDB → OBJ 3D 建筑白模转换完整工作流
---

## 目标
将 ESRI File/Personal Geodatabase (.gdb/.mdb) 中的建筑物数据转换为 Wavefront OBJ 3D 模型。

## 步骤

### 1. 环境检测
```bash
python -c "import fiona; print(fiona.__version__)"
python -c "import numpy; print(numpy.__version__)"
```
缺少依赖则安装：
```bash
pip install fiona numpy shapely
```

### 2. 数据探查
- 识别 GDB 类型（FileGDB vs PersonalGDB）
- 列出所有图层：`fiona.listlayers(path)`
- 检查目标图层 Schema（几何类型、属性字段）
- 确认坐标参考系

### 3. 几何解析
- 支持 PolygonZ → 提取外环 + 内环（孔洞）
- MultiPolygon → 拆分为独立多边形
- 跳过非面几何（Point, LineString 等）

### 4. 三角剖分
- 耳剪法（Ear Clipping）处理凸/凹多边形
- 四边形对角线优化（四顶点面拆两个三角形）
- 退化情况回退到扇形法（Fan）

### 5. OBJ 输出
- 顶点格式: `v x y z`
- 法线: `vn nx ny nz`
- 面: `f v1//vn1 v2//vn2 v3//vn3`
- 按 BuildingID 分组为对象（`o Building_123`）

### 6. 验证
- OBJ 可被 Blender/MeshLab 打开
- 面数为偶数（所有三角形）
- 法线方向一致向外

## 输出文件
- `output.obj` — 模型文件
- `output.log` — 转换日志（建筑物数量、顶点数、面数统计）
