"""配置强类型与默认值校验（不加载模型）。"""

import re
from pathlib import Path

from app.config import Settings, settings


def test_defaults_align_with_env_example():
    # enable_llm_summary 默认应为 False，且与 .env.example 声明一致。
    # 直接读取代码声明的默认值，避免被本地 .env 的 ENABLE_LLM_SUMMARY 覆盖
    # （用户可能主动开启 LLM 纪要，本测试不应依赖运行环境）。
    assert Settings.model_fields["enable_llm_summary"].default is False

    # 同时校验 .env.example 声明的默认值也是 False
    example_path = Path(__file__).resolve().parent.parent / ".env.example"
    text = example_path.read_text(encoding="utf-8")
    m = re.search(r"^ENABLE_LLM_SUMMARY=(\S+)", text, re.MULTILINE)
    assert m is not None
    assert m.group(1).strip().lower() == "false"


def test_upload_and_store_dir_are_absolute():
    # upload_dir / store_dir 必须为项目根绝对路径，不受启动 cwd 影响
    assert settings.upload_dir.is_absolute()
    assert settings.store_dir.is_absolute()
    assert settings.upload_dir != settings.store_dir


def test_new_config_fields():
    assert settings.max_duration_sec == 7200
    assert settings.force_language == ""
    assert isinstance(settings.cors_origins, list)
    assert "*" not in settings.cors_origins


def test_cors_whitelist_default():
    # 默认白名单，不应是 "*"
    assert settings.cors_origins == [
        "http://localhost:8010",
        "http://127.0.0.1:8010",
    ]


def test_cors_origins_comma_parsing(monkeypatch):
    # CORS_ORIGINS 以逗号分隔解析为列表
    monkeypatch.setenv("CORS_ORIGINS", "http://a:9000,http://b:9001")
    s = Settings(_env_file=None)
    assert s.cors_origins == ["http://a:9000", "http://b:9001"]
