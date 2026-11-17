"""六场景 N+1 基准测量脚本（独立运行，非 pytest）。

用法::

    python scripts/bench_n1.py \
        --features 1000 \
        --scenario all \
        --db-url postgresql+asyncpg://postgres:postgres@localhost:5432/vcs_bench

设计要点
--------
* 独立引擎：只用 ``--db-url`` 构造的 ``AsyncEngine`` 及其会话工厂进行读写，
  不引用项目全局会话工厂；目标库名被强制限定为 vcs_bench（见
  ``validate_target_db``），从入口处杜绝写入其它数据库。
* 建库 + 扩展沿用 ``scripts/create_test_db.py`` 的 admin-URL 派生思路：
  连到维护库 postgres 执行 CREATE DATABASE，再在目标库执行
  CREATE EXTENSION postgis。幂等，可重复执行。
* 场景：insert / export / page / quality / transform / repair，每个场景取
  3 次 ``time.perf_counter()`` 测量的中位数。export / page / quality / transform
  为只读路径（只 seed 一次）；insert / repair 为写入/写回路径（每轮重灌干净数据）。
  准备时间不计入测量。transform 命中 ``transform_db_features`` 只读批量热点。
* 结果写入 ``docs/benchmarks/YYYY-MM-DD-n1.json``，用于改造前后对比。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable

# 允许直接运行（python scripts/bench_n1.py），与 create_test_db.py 一致。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# ── 常量 ────────────────────────────────────────────────────────────────────

#: 基准专用数据库名。validate_target_db 强制 --db-url 指向它。
TARGET_DB_NAME = "vcs_bench"

#: 六个被测场景（``all`` 是 CLI 的聚合选项，不属于本集合）。
SCENARIOS = frozenset({"insert", "export", "page", "quality", "transform", "repair"})

#: 每场景的重复次数，取中位数。
RUNS = 3

FEATURE_CHOICES = (1000, 10000, 100000)


@dataclass
class BenchCtx:
    """场景间共享的上下文（种子 id、待写入要素、每次运行耗时）。"""

    features: int
    api_key_id: str
    stored_file_id: str
    filename: str
    tag: str
    features_data: list[dict] | None = None
    runs: dict[str, list[float]] = field(default_factory=dict)


# ── CLI ─────────────────────────────────────────────────────────────────────


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器。"""
    parser = argparse.ArgumentParser(description="N+1 改造基准测量（六场景）")
    parser.add_argument("--features", type=int, choices=FEATURE_CHOICES, default=1000,
                        help="每次测量的要素数量（默认 1000）")
    parser.add_argument("--scenario", default="all",
                        choices=("all",) + tuple(sorted(SCENARIOS)),
                        help="要测量的场景；all 表示全部六个（默认 all）")
    parser.add_argument("--db-url", required=True,
                        help=f"基准库 async 连接串（库名必须为 {TARGET_DB_NAME}）")
    return parser


def validate_target_db(db_url: str) -> str:
    """仅允许连接基准专用库；防止误把它指向其它库造成破坏。"""
    from sqlalchemy.engine import make_url

    name = make_url(db_url).database
    if name != TARGET_DB_NAME:
        raise ValueError(
            f"基准脚本仅允许连接 {TARGET_DB_NAME} 数据库，拒绝目标库: {name!r}"
        )
    return name


# ── 引擎 / 会话 / 库初始化 ──────────────────────────────────────────────────


def make_engine(db_url: str):
    """用传入的 ``--db-url`` 自建独立 AsyncEngine（不依赖项目全局配置）。"""
    return create_async_engine(db_url, echo=False, pool_pre_ping=True)


def make_session_factory(engine) -> async_sessionmaker[AsyncSession]:
    """由独立 engine 构造会话工厂。"""
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def ensure_database(db_url: str) -> None:
    """确保基准库存在且已启用 PostGIS（幂等）。

    从 ``--db-url`` 派生：维护库连接（postgres）用于 CREATE DATABASE，
    目标库连接用于 CREATE EXTENSION；全程只触及 ``--db-url`` 指定的库。
    """
    target = validate_target_db(db_url)
    from sqlalchemy.engine import make_url

    url = make_url(db_url)
    plain = url.set(drivername="postgresql").render_as_string(hide_password=False)
    admin_url = url.set(drivername="postgresql", database="postgres").render_as_string(
        hide_password=False
    )

    try:
        import asyncpg
    except ImportError as exc:  # pragma: no cover - 环境缺依赖才走
        raise RuntimeError("创建基准库需要 asyncpg 依赖") from exc

    admin = await asyncpg.connect(admin_url)
    try:
        exists = await admin.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1", target
        )
        if not exists:
            await admin.execute(f'CREATE DATABASE "{target}"')
            print(f"[bench] created database {target}")
        else:
            print(f"[bench] database {target} already exists")
    finally:
        await admin.close()

    target_conn = await asyncpg.connect(plain)
    try:
        await target_conn.execute("CREATE EXTENSION IF NOT EXISTS postgis")
        print("[bench] PostGIS extension ready")
    finally:
        await target_conn.close()


async def bootstrap(engine, n: int, *, tag: str = "bench") -> dict[str, str]:
    """在注入的 engine 上建全部表，并种一个 ApiKey + 一个 StoredFile。

    ``StoredFile.feature_count = n`` 用于满足质检的零要素守卫。
    只使用 ``engine`` 入参（经 ``make_session_factory``）写种子，便于离线注入测试。
    """
    from app import models  # noqa: F401  — 注册全部 ORM 模型到 Base.metadata
    from app.db.session import Base
    from app.models.api_key import ApiKey
    from app.models.stored_file import StoredFile

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = make_session_factory(engine)
    async with factory() as session:
        key = ApiKey(
            key_hash=f"bench-{tag}-{uuid.uuid4().hex}",
            name=f"bench-{tag}",
            is_active=True,
        )
        session.add(key)
        await session.flush()

        sf = StoredFile(
            id=str(uuid.uuid4()),
            api_key_id=key.id,
            original_name=f"bench_{n}.geojson",
            file_format="geojson",
            data_type="geometry",
            geometry_type="Point",
            layer_count=1,
            feature_count=n,
            point_count=n,
        )
        session.add(sf)
        await session.commit()

    return {"api_key_id": key.id, "stored_file_id": sf.id}


async def cleanup(engine, seed: dict[str, str]) -> None:
    """删除种子行及其全部分区（结束/异常时调用）。"""
    from sqlalchemy import delete

    from app.models.api_key import ApiKey
    from app.models.stored_file import StoredFile
    from app.services import feature_store

    factory = make_session_factory(engine)
    async with factory() as session:
        await session.rollback()
        await feature_store.drop_partition(session, seed["stored_file_id"])
        await session.execute(
            delete(StoredFile).where(StoredFile.id == seed["stored_file_id"])
        )
        await session.execute(
            delete(ApiKey).where(ApiKey.id == seed["api_key_id"])
        )
        await session.commit()


# ── 造数 / 复位 ─────────────────────────────────────────────────────────────


def gen_features(n: int, tag: str = "bench") -> list[dict]:
    """确定性点要素（仿 tests/e2e/preview_attr.py，无 faker）。"""
    return [
        {
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [116.0 + (i % 10) * 0.01, 39.0 + (i // 10) * 0.01],
            },
            "properties": {"seq_id": i, "name": f"bench-{tag}-{i}"},
        }
        for i in range(n)
    ]


async def _reset_features(session, stored_file_id: str) -> None:
    """清掉该文件的三张物理分区（连带其中要素），供写回场景重灌数据。"""
    from app.services import feature_store

    await session.rollback()
    await feature_store.drop_partition(session, stored_file_id)
    await session.commit()


async def _seed_features(session, ctx: BenchCtx) -> None:
    """准备一份干净的基准数据（准备时间不计入任何场景测量）。"""
    await _reset_features(session, ctx.stored_file_id)
    from app.services import feature_store

    await feature_store.write_features_batch(
        session, ctx.stored_file_id, ctx.api_key_id, ctx.filename,
        ctx.features_data or [], flush_every=1000, srid=4326,
    )
    await session.commit()


def _record(ctx: BenchCtx, scenario: str, runs: list[float]) -> float:
    """保存逐次耗时并返回中位数（秒）。"""
    ctx.runs[scenario] = [round(r, 6) for r in runs]
    return float(statistics.median(runs))


# ── 六个场景测量函数（均返回中位数秒数）────────────────────────────────────


async def bench_insert(session, n: int, ctx: BenchCtx) -> float:
    """insert：批量写入要素（write_features_batch 自身不 commit，计入总耗时）。"""
    from app.services import feature_store

    runs: list[float] = []
    for _ in range(RUNS):
        await _reset_features(session, ctx.stored_file_id)
        t0 = time.perf_counter()
        await feature_store.write_features_batch(
            session, ctx.stored_file_id, ctx.api_key_id, ctx.filename,
            ctx.features_data or [], flush_every=1000, srid=4326,
        )
        await session.commit()
        runs.append(time.perf_counter() - t0)
    return _record(ctx, "insert", runs)


async def bench_export(session, n: int, ctx: BenchCtx) -> float:
    """export：批量导出全量 GeoJSON（load_file_features_geojson）。"""
    from app.services import feature_store

    await _seed_features(session, ctx)
    runs: list[float] = []
    for _ in range(RUNS):
        t0 = time.perf_counter()
        await feature_store.load_file_features_geojson(session, ctx.stored_file_id)
        runs.append(time.perf_counter() - t0)
    return _record(ctx, "export", runs)


async def bench_page(session, n: int, ctx: BenchCtx) -> float:
    """page：分页预览查询（query_features_by_file，offset=0 limit=2000）。"""
    from app.services import feature_store

    await _seed_features(session, ctx)
    runs: list[float] = []
    for _ in range(RUNS):
        t0 = time.perf_counter()
        await feature_store.query_features_by_file(
            session, ctx.stored_file_id, ctx.api_key_id, 0, 2000
        )
        runs.append(time.perf_counter() - t0)
    return _record(ctx, "page", runs)


async def bench_quality(session, n: int, ctx: BenchCtx) -> float:
    """quality：标准为空 → topology-only（无标准时也能跑）。"""
    from app.services import quality_checker

    await _seed_features(session, ctx)
    runs: list[float] = []
    for _ in range(RUNS):
        t0 = time.perf_counter()
        await quality_checker.run_quality_check(
            session, None, ctx.stored_file_id, ctx.api_key_id,
            geometry_type="Point",
        )
        runs.append(time.perf_counter() - t0)
    return _record(ctx, "quality", runs)


async def bench_transform(session, n: int, ctx: BenchCtx) -> float:
    """transform：只读批量坐标变换（transform_db_features，SRID 4326 → 4490）。

    设计规格 line 88/93：本场景命中 Task 2 批量化的 ``transform_db_features``
    （返回副本、不写回）；原地写回的同类函数不单独设场景，
    以与 export / repair 分别覆盖三个不同的批量化热点。
    CRS 解析属于 setup，放在计时循环外；只读路径只 seed 一次。
    """
    from app.services import transform_engine

    # CRS 解析是每请求一次的 setup（设计约束：循环外各解析一次），不计入测量。
    src = await transform_engine.resolve_transform_crs(session, "EPSG:4326")
    dst = await transform_engine.resolve_transform_crs(session, "EPSG:4490")

    await _seed_features(session, ctx)

    runs: list[float] = []
    for _ in range(RUNS):
        t0 = time.perf_counter()
        await transform_engine.transform_db_features(
            session, ctx.stored_file_id, src, dst,
        )
        runs.append(time.perf_counter() - t0)
    return _record(ctx, "transform", runs)


async def bench_repair(session, n: int, ctx: BenchCtx) -> float:
    """repair：原地写回几何修复（每轮重灌干净数据）。"""
    from app.services import feature_store

    runs: list[float] = []
    for _ in range(RUNS):
        await _seed_features(session, ctx)
        t0 = time.perf_counter()
        await feature_store.repair_features_by_file(
            session, ctx.stored_file_id, ctx.api_key_id,
        )
        await session.commit()
        runs.append(time.perf_counter() - t0)
    return _record(ctx, "repair", runs)


BENCH_FNS: dict[str, Callable[..., Awaitable[float]]] = {
    "insert": bench_insert,
    "export": bench_export,
    "page": bench_page,
    "quality": bench_quality,
    "transform": bench_transform,
    "repair": bench_repair,
}


# ── 环境元数据 / 输出 ───────────────────────────────────────────────────────


def collect_env_metadata() -> dict:
    """采集 python / gdal / fiona / 驱动等版本；不可用的库记为 None。"""
    import platform
    import sys

    meta: dict = {
        "python": sys.version.split()[0],
        "os": platform.platform(),
    }
    try:
        import fiona

        meta["fiona"] = fiona.__version__
    except Exception:  # pragma: no cover - 可选依赖
        meta["fiona"] = None
    try:
        from osgeo import gdal

        meta["gdal"] = gdal.VersionInfo()
    except Exception:  # pragma: no cover - 本机未装 GDAL python 绑定
        meta["gdal"] = None
    try:
        import asyncpg

        meta["asyncpg"] = asyncpg.__version__
    except Exception:  # pragma: no cover
        meta["asyncpg"] = None
    return meta


def _output_path() -> Path:
    root = Path(__file__).resolve().parent.parent
    out_dir = root / "docs" / "benchmarks"
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir / f"{date.today().isoformat()}-n1.json"


def _write_results(payload: dict, scenario: str) -> Path:
    """写 JSON；单场景运行时合并进当天已有结果，避免覆盖其它场景。"""
    out = _output_path()
    if out.exists() and scenario != "all":
        try:
            previous = json.loads(out.read_text(encoding="utf-8"))
            merged = dict(previous.get("results") or {})
            merged.update(payload["results"])
            payload["results"] = merged
        except (ValueError, OSError):  # pragma: no cover - 旧文件损坏则覆写
            pass
    out.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return out


# ── 入口 ────────────────────────────────────────────────────────────────────


async def main(argv: list[str] | None = None) -> dict:
    """解析参数 → 建库/建表/种子 → 逐场景测量 → 写 JSON → 清理种子。"""
    from sqlalchemy import text

    args = build_parser().parse_args(argv)
    target = validate_target_db(args.db_url)
    tag = uuid.uuid4().hex[:6]

    print(f"[bench] target={target} features={args.features} scenario={args.scenario}")
    await ensure_database(args.db_url)

    engine = make_engine(args.db_url)
    factory = make_session_factory(engine)
    seed = await bootstrap(engine, args.features, tag=tag)

    scenarios = sorted(SCENARIOS) if args.scenario == "all" else [args.scenario]
    ctx = BenchCtx(
        features=args.features,
        api_key_id=seed["api_key_id"],
        stored_file_id=seed["stored_file_id"],
        filename=f"bench_{tag}.geojson",
        tag=tag,
    )

    results: dict[str, dict] = {}
    env: dict = {}
    try:
        async with factory() as session:
            env = collect_env_metadata()
            env["pg"] = (await session.execute(text("SELECT version()"))).scalar()
            for scenario in scenarios:
                if ctx.features_data is None:
                    ctx.features_data = gen_features(args.features, tag)
                median = await BENCH_FNS[scenario](session, args.features, ctx)
                results[scenario] = {
                    "features": args.features,
                    "median_seconds": round(median, 6),
                    "runs": ctx.runs.get(scenario, []),
                    # quality 场景未指定数据标准，走 topology-only 路径。
                    "no_standard": scenario == "quality",
                }
                print(
                    f"[bench] {scenario:9s} median={median:.4f}s "
                    f"({args.features} features, {RUNS} runs)"
                )
    finally:
        await cleanup(engine, seed)
        await engine.dispose()

    payload = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "date": date.today().isoformat(),
        "features": args.features,
        "runs_per_scenario": RUNS,
        "target_db": target,
        "scenarios": scenarios,
        "env": env,
        "results": results,
    }
    out = _write_results(payload, args.scenario)
    print(f"[bench] wrote {out}")
    return payload


if __name__ == "__main__":
    asyncio.run(main())
