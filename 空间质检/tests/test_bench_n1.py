"""bench_n1.py 基准脚本的轻量自检（不建库、不跑 10 万要素）。

覆盖：CLI 解析、六个场景注册、bootstrap 依赖注入隔离（engine 来自 --db-url，
不引用 settings.database_url / AsyncSessionLocal）。所有检查均为离线，测试本身
不依赖 PostgreSQL 是否可用。
"""

import importlib.util
import inspect
import sys
from pathlib import Path

import pytest

_BENCH_PATH = Path(__file__).resolve().parents[1] / "scripts" / "bench_n1.py"


def _load_bench():
    """按文件路径加载 scripts/bench_n1.py（scripts 非 Python 包）。"""
    spec = importlib.util.spec_from_file_location("bench_n1", str(_BENCH_PATH))
    if spec is None or spec.loader is None:  # pragma: no cover - 防御
        raise ImportError(f"无法加载 {_BENCH_PATH}")
    module = importlib.util.module_from_spec(spec)
    # dataclass + postponed annotations 需要从 sys.modules 反查本模块。
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(spec.name, None)
        raise
    return module


# 模块缺失时此处即抛错 → 测试收集失败（RED），符合 TDD 第一步预期。
bench_n1 = _load_bench()


# ── CLI 解析 ───────────────────────────────────────────────────────────────


def test_build_parser_parses_full_cli():
    url = "postgresql+asyncpg://u:p@localhost:5432/vcs_bench"
    args = bench_n1.build_parser().parse_args(
        ["--features", "10000", "--scenario", "export", "--db-url", url]
    )
    assert args.features == 10000
    assert args.scenario == "export"
    assert args.db_url == url


def test_build_parser_feature_choices_and_defaults():
    parser = bench_n1.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["--db-url", "postgresql+asyncpg://u:p@localhost/vcs_bench",
                           "--features", "12345"])
    args = parser.parse_args(["--db-url", "postgresql+asyncpg://u:p@localhost/vcs_bench"])
    assert args.features == 1000
    assert args.scenario == "all"


# ── 场景注册 ───────────────────────────────────────────────────────────────


def test_scenarios_contains_exactly_six_names():
    assert set(bench_n1.SCENARIOS) == {
        "insert", "export", "page", "quality", "transform", "repair",
    }
    assert len(bench_n1.SCENARIOS) == 6


# ── 隔离：engine 源自 --db-url，且仅允许 vcs_bench ───────────────────────────


def test_make_engine_is_built_from_db_url():
    import asyncio

    url = "postgresql+asyncpg://u:p@localhost:6543/vcs_bench"
    engine = bench_n1.make_engine(url)
    try:
        assert engine.url.database == "vcs_bench"
        assert engine.url.host == "localhost"
        assert engine.url.port == 6543
    finally:
        asyncio.run(engine.dispose())


def test_target_db_guard_rejects_non_bench_names():
    base = "postgresql+asyncpg://u:p@localhost:5432/{}"
    assert bench_n1.validate_target_db(base.format("vcs_bench")) == "vcs_bench"
    for forbidden in ("vcs_db", "vcs_test", "postgres"):
        with pytest.raises(ValueError):
            bench_n1.validate_target_db(base.format(forbidden))


def test_bench_module_source_has_no_legacy_session_usage():
    src = Path(bench_n1.__file__).read_text(encoding="utf-8")
    assert "AsyncSessionLocal" not in src
    assert "settings.database_url" not in src
    assert "vcs_db" not in src
    assert "vcs_test" not in src
    assert "create_async_engine" in src


def test_main_wires_db_url_into_engine_and_bootstrap():
    src = inspect.getsource(bench_n1.main)
    assert "make_engine" in src
    assert "db_url" in src
    assert "bootstrap" in src


# ── bootstrap 的依赖注入（用假 engine / 假 session，零 DB 连接）─────────────


class _FakeConn:
    def __init__(self):
        self.run_sync_calls = []

    async def run_sync(self, fn):
        # 不真正调用 create_all（需要真实 sync Connection），仅记录调用。
        self.run_sync_calls.append(fn)
        return None


class _FakeBegin:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *exc):
        return False


class _FakeEngine:
    def __init__(self):
        self.conn = _FakeConn()
        self.begin_calls = 0

    def begin(self):
        self.begin_calls += 1
        return _FakeBegin(self.conn)


class _FakeSession:
    def __init__(self):
        self.added = []

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):  # pragma: no cover - 测试桩
        return None

    async def commit(self):  # pragma: no cover - 测试桩
        return None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeFactory:
    def __init__(self, session):
        self.session = session
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.session


@pytest.mark.asyncio
async def test_bootstrap_uses_injected_engine(monkeypatch):
    """bootstrap 只经入参 engine 建表、经注入的 session factory 写种子。"""
    engine = _FakeEngine()
    session = _FakeSession()
    factory = _FakeFactory(session)
    monkeypatch.setattr(bench_n1, "make_session_factory", lambda _e: factory)

    seed = await bench_n1.bootstrap(engine, 5, tag="unit")

    assert engine.begin_calls == 1
    assert len(engine.conn.run_sync_calls) == 1  # Base.metadata.create_all
    assert factory.calls == 1
    assert len(session.added) == 2  # ApiKey + StoredFile
    sf = next(obj for obj in session.added if hasattr(obj, "feature_count"))
    assert sf.feature_count == 5
    assert seed["stored_file_id"] == sf.id
    assert seed["api_key_id"] == sf.api_key_id


# ── transform 场景必须命中只读批量热点 transform_db_features（spec G1 / line 88）──


@pytest.mark.asyncio
async def test_bench_transform_uses_readonly_transform_db_features(monkeypatch):
    """transform 只调用 transform_db_features；CRS 解析一次、seed 一次、无写回 commit。"""
    from app.services import transform_engine

    calls = {"resolve": [], "transform": [], "seed": []}
    src_obj, dst_obj = object(), object()

    async def fake_resolve(db, crs_str):
        calls["resolve"].append(crs_str)
        return src_obj if crs_str == "EPSG:4326" else dst_obj

    async def fake_transform(db, file_id, src, dst, include_table_name=False):
        calls["transform"].append((file_id, src, dst, include_table_name))
        return [], None  # (features, stats) — 场景不消费返回值

    async def fake_seed(session, ctx):
        calls["seed"].append(ctx.stored_file_id)

    monkeypatch.setattr(transform_engine, "resolve_transform_crs", fake_resolve)
    monkeypatch.setattr(transform_engine, "transform_db_features", fake_transform)
    monkeypatch.setattr(bench_n1, "_seed_features", fake_seed)

    class _NoWriteSession:
        def __init__(self):
            self.commits = 0

        async def commit(self):
            self.commits += 1

    session = _NoWriteSession()
    ctx = bench_n1.BenchCtx(
        features=5, api_key_id="k", stored_file_id="f-1",
        filename="bench.geojson", tag="t",
    )

    median = await bench_n1.bench_transform(session, 5, ctx)

    assert isinstance(median, float)
    assert calls["resolve"] == ["EPSG:4326", "EPSG:4490"]  # 循环外各解析一次
    assert calls["seed"] == ["f-1"]  # 只读路径只 seed 一次
    assert len(calls["transform"]) == bench_n1.RUNS
    assert all(
        file_id == "f-1" and src is src_obj and dst is dst_obj and include is False
        for file_id, src, dst, include in calls["transform"]
    )
    assert session.commits == 0  # 只读，不写回
    assert len(ctx.runs["transform"]) == bench_n1.RUNS

    source = inspect.getsource(bench_n1.bench_transform)
    assert "transform_db_features" in source
    assert "transform_features_by_file" not in source
