# -*- coding: utf-8 -*-
"""cad_parser 单元测试。"""
import pytest
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "cad"


class TestCADParserDataModels:
    """测试数据模型。"""

    def test_layer_info_fields(self):
        from app.services.cad_parser import LayerInfo
        layer = LayerInfo("Wall", 1, (255, 0, 0), "Continuous", True, False,
                          False, 10, "line")
        assert layer.name == "Wall"
        assert layer.color_index == 1
        assert layer.color_rgb == (255, 0, 0)
        assert layer.entity_count == 10
        assert layer.geometry_type == "line"

    def test_entity_info_fields(self):
        from app.services.cad_parser import EntityInfo
        entity = EntityInfo("1A2B", "LINE", "Wall", 1,
                            (0.0, 0.0), (100.0, 0.0), 100.0)
        assert entity.handle == "1A2B"
        assert entity.entity_type == "LINE"
        assert entity.length == 100.0

    def test_cad_metadata_fields(self):
        from app.services.cad_parser import CADMetadata
        meta = CADMetadata("R2018", "Unitless", (0, 0), (100, 80), 5,
                           {"LINE": 4, "TEXT": 1}, 3, True, False, False, False)
        assert meta.version == "R2018"
        assert meta.total_entities == 5
        assert meta.has_text is True

    def test_aci_to_rgb(self):
        from app.services.cad_parser import aci_to_rgb
        assert aci_to_rgb(1) == (255, 0, 0)
        assert aci_to_rgb(7) == (255, 255, 255)
        assert aci_to_rgb(0) is None


class TestCADParserParse:
    """测试解析功能。"""

    def test_parse_simple_dxf(self):
        from app.services.cad_parser import CADParser
        result = CADParser().parse_file(str(FIXTURES / "simple.dxf"))
        assert result is not None
        assert result.metadata.total_entities > 0
        assert result.metadata.layer_count == 3

    def test_extract_layer_tree(self):
        from app.services.cad_parser import CADParser
        parser = CADParser()
        doc = parser._open_doc(str(FIXTURES / "simple.dxf"))
        layers = parser.extract_layer_tree(doc)
        names = {l.name for l in layers}
        assert "Wall" in names
        assert "Door" in names
        assert "Window" in names
        # Wall 层应有 4 条线 + 1 文本
        wall = [l for l in layers if l.name == "Wall"][0]
        assert wall.entity_count == 5
        assert wall.color_index == 1

    def test_extract_entities(self):
        from app.services.cad_parser import CADParser
        parser = CADParser()
        doc = parser._open_doc(str(FIXTURES / "simple.dxf"))
        page = parser.extract_entities(doc, offset=0, limit=100)
        assert page.total > 0
        assert len(page.entities) > 0

    def test_extract_entities_by_layer(self):
        from app.services.cad_parser import CADParser
        parser = CADParser()
        doc = parser._open_doc(str(FIXTURES / "simple.dxf"))
        page = parser.extract_entities(doc, layer_filter="Wall")
        for e in page.entities:
            assert e.layer == "Wall"

    def test_extract_text_content(self):
        from app.services.cad_parser import CADParser
        parser = CADParser()
        doc = parser._open_doc(str(FIXTURES / "simple.dxf"))
        texts = parser.extract_text_content(doc)
        assert len(texts) >= 1
        assert any("Room A" in t.text for t in texts)

    def test_extract_metadata(self):
        from app.services.cad_parser import CADParser
        parser = CADParser()
        doc = parser._open_doc(str(FIXTURES / "simple.dxf"))
        meta = parser.extract_metadata(doc)
        assert meta.version == "R2018"
        assert meta.has_text is True
        assert meta.has_dimensions is False
        assert meta.has_hatches is False

    def test_parse_nonexistent_file(self):
        from app.services.cad_parser import CADParser
        assert CADParser().parse_file("/nonexistent/file.dxf") is None

    def test_parse_complex_dxf(self):
        from app.services.cad_parser import CADParser
        result = CADParser().parse_file(str(FIXTURES / "complex.dxf"))
        assert result is not None
        assert result.metadata.total_entities > 50
        assert result.metadata.has_text is True
        assert result.metadata.layer_count == 5

    def test_extract_entities_pagination(self):
        from app.services.cad_parser import CADParser
        parser = CADParser()
        doc = parser._open_doc(str(FIXTURES / "complex.dxf"))
        page1 = parser.extract_entities(doc, offset=0, limit=5)
        page2 = parser.extract_entities(doc, offset=5, limit=5)
        assert page1.total == page2.total
        assert len(page1.entities) == 5
        assert page1.entities[0].handle != page2.entities[0].handle

    def test_extract_entities_type_filter(self):
        from app.services.cad_parser import CADParser
        parser = CADParser()
        doc = parser._open_doc(str(FIXTURES / "complex.dxf"))
        page = parser.extract_entities(doc, entity_type_filter="LINE")
        for e in page.entities:
            assert e.entity_type == "LINE"
        assert page.total >= 50  # 50 MEP lines + 1 Architecture line

    def test_extract_layer_tree_complex(self):
        from app.services.cad_parser import CADParser
        parser = CADParser()
        doc = parser._open_doc(str(FIXTURES / "complex.dxf"))
        layers = parser.extract_layer_tree(doc)
        assert len(layers) == 5
        mep = [l for l in layers if l.name == "MEP"][0]
        assert mep.entity_count == 50
        assert mep.geometry_type == "line"