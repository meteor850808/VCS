#!/usr/bin/env python3
"""ESRI File Geodatabase (.gdb) → Wavefront OBJ 转换器
支持 房屋白模 (PolygonZ / MultiPatch / MultiPolygon) 3D 建筑模型转换

用法:
  python gdb2obj.py <input.gdb> [output.obj]
  python gdb2obj.py <input.gdb.zip> [output.obj]  (自动解压)
"""
import sys, os, struct, zipfile, tempfile, shutil, traceback
from pathlib import Path

# ============================================================
# 尝试导入 fiona (GDAL 的 Python 绑定)
# ============================================================
try:
    import fiona
except ImportError:
    print("错误: 需要 fiona 库。请运行: pip install fiona")
    sys.exit(1)

# ============================================================
# 三角剖分工具
# ============================================================
def triangulate_polygon(pts):
    """简单耳剪法三角剖分平面多边形 (pts: 3D 点列表, 首尾不重复)"""
    n = len(pts)
    if n < 3:
        return []
    if n == 3:
        return [pts]
    if n == 4:
        # 四边形 → 2 个三角形 (尽可能生成面积更大的对角线)
        d1 = sq_dist(pts[0], pts[2])
        d2 = sq_dist(pts[1], pts[3])
        if d1 >= d2:
            return [[pts[0], pts[1], pts[2]], [pts[0], pts[2], pts[3]]]
        else:
            return [[pts[1], pts[2], pts[3]], [pts[1], pts[3], pts[0]]]

    # 耳剪法 (ear clipping)
    result = []
    indices = list(range(n))

    # 预计算所有点是顺时针还是逆时针
    def is_ear(i):
        """检查顶点 i 是否为耳 (不引起自交)"""
        prev = indices[(i - 1) % len(indices)]
        curr = indices[i]
        next = indices[(i + 1) % len(indices)]

        # 计算叉积判断朝向
        p0, p1, p2 = pts[prev], pts[curr], pts[next]
        # 投影到 2D (忽略最低变化坐标轴)
        cross = cross_2d(p0, p1, p2)
        if cross >= 0:  # 需要凸顶点
            return False
        # 检查其他顶点是否在三角形内部
        for j in indices:
            if j == prev or j == curr or j == next:
                continue
            if point_in_triangle(pts[j], p0, p1, p2):
                return False
        return True

    safety = 0
    while len(indices) > 3 and safety < 10000:
        safety += 1
        found = False
        for i in range(len(indices)):
            if is_ear(i):
                prev = indices[(i - 1) % len(indices)]
                curr = indices[i]
                next = indices[(i + 1) % len(indices)]
                result.append([pts[prev], pts[curr], pts[next]])
                indices.pop(i)
                found = True
                break
        if not found:
            # 退化情况: 用简单扇型法
            for j in range(1, len(indices) - 1):
                result.append([pts[indices[0]], pts[indices[j]], pts[indices[j + 1]]])
            break

    if len(indices) == 3:
        result.append([pts[indices[0]], pts[indices[1]], pts[indices[2]]])

    return result

def sq_dist(a, b):
    return (a[0]-b[0])**2 + (a[1]-b[1])**2 + (a[2]-b[2])**2

def cross_2d(p, a, b):
    """2D 叉积 (投影到 XY 平面)"""
    return (a[0] - p[0]) * (b[1] - p[1]) - (a[1] - p[1]) * (b[0] - p[0])

def point_in_triangle(pt, a, b, c):
    """点在三角形内检测 (2D 投影)"""
    def sign(p1, p2, p3):
        return (p1[0] - p3[0]) * (p2[1] - p3[1]) - (p2[0] - p3[0]) * (p1[1] - p3[1])
    d1 = sign(pt, a, b)
    d2 = sign(pt, b, c)
    d3 = sign(pt, c, a)
    has_neg = (d1 < 0) or (d2 < 0) or (d3 < 0)
    has_pos = (d1 > 0) or (d2 > 0) or (d3 > 0)
    return not (has_neg and has_pos)

def compute_normal(a, b, c):
    """计算三角面法线"""
    ux = b[0] - a[0]; uy = b[1] - a[1]; uz = b[2] - a[2]
    vx = c[0] - a[0]; vy = c[1] - a[1]; vz = c[2] - a[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    length = (nx*nx + ny*ny + nz*nz) ** 0.5
    if length > 0:
        nx /= length; ny /= length; nz /= length
    return (nx, ny, nz)

# ============================================================
# OBJ 生成
# ============================================================
def coords_to_obj(all_rings, layer_name="model"):
    """将坐标环列表转换为 OBJ 格式字符串"""
    vertices = []
    faces = []
    normals = []

    for ring_idx, ring in enumerate(all_rings):
        # 跳过退化的环 (< 3 个点)
        if len(ring) < 3:
            continue

        # 检查是否闭合 (首尾相同), 如果闭合则去掉尾点
        pts = list(ring)
        if len(pts) > 1 and pts[0] == pts[-1]:
            pts = pts[:-1]

        if len(pts) < 3:
            continue

        # 三角剖分
        tris = triangulate_polygon(pts)
        base_idx = len(vertices)

        for pt in pts:
            vertices.append((pt[0], pt[1], pt[2]))

        for tri in tris:
            if len(tri) != 3:
                continue
            # 找索引
            vi = []
            for p in tri:
                for j, v in enumerate(pts):
                    if (abs(v[0]-p[0]) < 0.0001 and
                        abs(v[1]-p[1]) < 0.0001 and
                        abs(v[2]-p[2]) < 0.0001):
                        vi.append(base_idx + j)
                        break
            if len(vi) == 3:
                n = compute_normal(vertices[vi[0]], vertices[vi[1]], vertices[vi[2]])
                normal_idx = len(normals) + 1
                normals.append(n)
                faces.append((vi[0] + 1, vi[1] + 1, vi[2] + 1, normal_idx))

    # 去重法线
    unique_normals = []
    nmap = {}
    for n in normals:
        key = f"{n[0]:.6f},{n[1]:.6f},{n[2]:.6f}"
        if key not in nmap:
            nmap[key] = len(unique_normals) + 1
            unique_normals.append(n)

    # 生成 OBJ
    lines = []
    lines.append(f"# GDB → OBJ Converter (fiona)")
    lines.append(f"# Layer: {layer_name}")
    lines.append(f"# Vertices: {len(vertices)}  Triangles: {len(faces)}")
    lines.append(f"")
    for v in vertices:
        lines.append(f"v {v[0]:.6f} {v[1]:.6f} {v[2]:.6f}")
    lines.append(f"")
    for n in unique_normals:
        lines.append(f"vn {n[0]:.6f} {n[1]:.6f} {n[2]:.6f}")
    lines.append(f"")
    for fv in faces:
        ni = nmap.get(f"{normals[fv[3]-1][0]:.6f},{normals[fv[3]-1][1]:.6f},{normals[fv[3]-1][2]:.6f}", fv[3])
        lines.append(f"f {fv[0]}//{ni} {fv[1]}//{ni} {fv[2]}//{ni}")

    return "\n".join(lines)

# ============================================================
# 主转换逻辑
# ============================================================
def convert_gdb(gdb_path, output_path=None):
    """转换 GDB → OBJ"""
    gdb_path = Path(gdb_path)
    temp_dir = None

    # 如果是 ZIP 文件, 自动解压
    if gdb_path.suffix.lower() == '.zip':
        print(f"解压 {gdb_path.name}...")
        temp_dir = tempfile.mkdtemp(prefix='gdb2obj_')
        with zipfile.ZipFile(gdb_path, 'r') as zf:
            zf.extractall(temp_dir)
        # 找到 .gdb 文件夹
        gdb_dir = None
        for f in os.listdir(temp_dir):
            if f.endswith('.gdb'):
                gdb_dir = os.path.join(temp_dir, f)
                break
        if not gdb_dir:
            print("错误: ZIP 中未找到 .gdb 文件夹")
            shutil.rmtree(temp_dir)
            return False
        gdb_path = Path(gdb_dir)
        print(f"解压至: {gdb_path}")

    if not gdb_path.exists():
        print(f"错误: 路径不存在: {gdb_path}")
        return False

    # 读取 GDB 中的所有图层
    try:
        layers = fiona.listlayers(str(gdb_path))
    except Exception as e:
        print(f"错误: 无法打开 GDB: {e}")
        return False

    if not layers:
        print("错误: GDB 中没有图层")
        return False

    print(f"发现图层: {layers}")

    all_rings = []
    total_features = 0

    for layer_name in layers:
        with fiona.open(str(gdb_path), layer=layer_name) as src:
            print(f"  图层 '{layer_name}': {len(src)} 个要素")
            for feat in src:
                total_features += 1
                g = feat.geometry
                if g is None or g.get('coordinates') is None:
                    continue
                coords = g['coordinates']

                # 处理不同类型的几何体
                if isinstance(coords, (list, tuple)):
                    _extract_rings(coords, all_rings)

    print(f"\n共读取 {total_features} 个要素, {len(all_rings)} 个环")

    # 生成 OBJ
    if len(all_rings) == 0:
        print("错误: 没有提取到几何数据")
        return False

    obj_content = coords_to_obj(all_rings, layers[0] if layers else "model")

    # 统计
    v_count = obj_content.count('\nv ')
    f_count = obj_content.count('\nf ')
    print(f"生成 OBJ: {v_count} 顶点, {f_count} 三角面")

    # 输出
    if output_path is None:
        base_name = gdb_path.stem.replace('.gdb', '') or 'output'
        output_path = Path(gdb_path.parent) / f"{base_name}.obj"

    with open(output_path, 'w', encoding='utf-8') as f:
        f.write(obj_content)

    print(f"已保存: {output_path}")

    # 清理临时目录
    if temp_dir:
        shutil.rmtree(temp_dir)
        print("临时文件已清理")

    return True

def _extract_rings(coords, all_rings):
    """递归从嵌套坐标中提取环"""
    if not coords:
        return

    # 检查是否是点坐标 (3 个数字)
    first = coords[0]
    if isinstance(first, (int, float)):
        # 单点, 跳过
        return

    # 检查是否是坐标三元组 [(x,y,z),...]
    if isinstance(first, (list, tuple)) and len(first) == 3 and isinstance(first[0], (int, float)):
        all_rings.append(coords)
        return

    # 嵌套层级: 递归
    for item in coords:
        _extract_rings(item, all_rings)

# ============================================================
# CLI 入口
# ============================================================
def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return

    input_path = sys.argv[1]
    output_path = sys.argv[2] if len(sys.argv) > 2 else None

    if not os.path.exists(input_path):
        print(f"错误: 文件不存在: {input_path}")
        return

    try:
        convert_gdb(input_path, output_path)
    except Exception as e:
        print(f"转换失败: {e}")
        traceback.print_exc()

if __name__ == '__main__':
    main()
