# -*- coding: utf-8 -*-
"""cad_preview 单元测试。"""
import pytest
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "cad"


class TestCADPreview:
    """测试预览生成。"""

    def test_generate_svg(self):
        from app.services.cad_preview import CADPreviewGenerator
        svg = CADPreviewGenerator().generate_svg(str(FIXTURES / "simple.dxf"))
        assert svg is not None
        assert b"<svg" in svg

    def test_generate_png(self):
        from app.services.cad_preview import CADPreviewGenerator
        png = CADPreviewGenerator().generate_png(str(FIXTURES / "simple.dxf"))
        assert png is not None
        assert png[:4] == b"\x89PNG"

    def test_generate_thumbnail(self):
        from app.services.cad_preview import CADPreviewGenerator
        thumb = CADPreviewGenerator().generate_thumbnail(str(FIXTURES / "simple.dxf"))
        assert thumb is not None
        assert len(thumb) > 0

    def test_nonexistent_file_svg(self):
        from app.services.cad_preview import CADPreviewGenerator
        assert CADPreviewGenerator().generate_svg("/no/such/file.dxf") is None

    def test_nonexistent_file_png(self):
        from app.services.cad_preview import CADPreviewGenerator
        assert CADPreviewGenerator().generate_png("/no/such/file.dxf") is None

    def test_complex_svg(self):
        from app.services.cad_preview import CADPreviewGenerator
        svg = CADPreviewGenerator().generate_svg(str(FIXTURES / "complex.dxf"))
        assert svg is not None
        assert b"<svg" in svg

    def test_complex_png(self):
        from app.services.cad_preview import CADPreviewGenerator
        png = CADPreviewGenerator().generate_png(str(FIXTURES / "complex.dxf"))
        assert png is not None
        assert png[:4] == b"\x89PNG"