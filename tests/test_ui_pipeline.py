"""UI 流水线（spec → theme → gate）单元测试。

跑法：python3 -m pytest tests/test_ui_pipeline.py -q
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(SKILL, "scripts")
VENDOR = os.path.join(SKILL, "vendor")
for _p in (TOOLS, VENDOR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ui_gate  # noqa: E402
import ui_spec  # noqa: E402
import ui_theme_build  # noqa: E402


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _spec(tokens: dict | None = None, font: str | None = None) -> dict:
    data = {
        "schema_version": 1,
        "game_id": "test-game",
        "tokens": tokens or {
            "bg": "#10141A", "panel": "#1E2630", "text": "#EDEAE3",
            "accent": "#C8703C", "danger": "#D2554A", "ok": "#4E8C6A",
        },
        "text_sizes": {"title": 56, "body": 36, "caption": 28},
        "radius": 12,
        "spacing": 16,
        "components": [
            {"id": "panel.default", "kind": "panel"},
            {"id": "label.default", "kind": "label"},
            {"id": "label.title", "kind": "label", "font_size": 56},
            {"id": "button.primary", "kind": "button"},
            {"id": "button.secondary", "kind": "button"},
            {"id": "button.danger", "kind": "button"},
            {"id": "checkbox.default", "kind": "checkbox"},
            {"id": "line_edit.default", "kind": "line_edit"},
            {"id": "progress.default", "kind": "progress"},
            {"id": "separator.default", "kind": "separator"},
        ],
    }
    if font:
        data["font"] = font
    return data


class UiPipelineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="uikit-test-")

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    # ---- ui_spec ----

    def test_spec_builds_plan(self) -> None:
        _write(os.path.join(self.dir, "design", "ui-spec.json"),
               json.dumps(_spec(), ensure_ascii=False))
        rc = ui_spec.run(self.dir, check=False, init=False)
        self.assertEqual(rc, ui_spec.EXIT_PASS)
        with open(os.path.join(self.dir, "assets", "ui", "ui-plan.json"), encoding="utf-8") as fh:
            plan = json.load(fh)
        ids = [c["id"] for c in plan["components"]]
        self.assertEqual(len(ids), 10)
        by_id = {c["id"]: c for c in plan["components"]}
        primary = by_id["button.primary"]["styleboxes"]["normal"]["bg_color"].upper()
        secondary = by_id["button.secondary"]["styleboxes"]["normal"]["bg_color"].upper()
        danger = by_id["button.danger"]["styleboxes"]["normal"]["bg_color"].upper()
        self.assertEqual(primary, "#C8703C")
        self.assertEqual(secondary, "#1E2630")
        self.assertEqual(danger, "#D2554A")
        focus = by_id["button.primary"]["styleboxes"]["focus"]
        self.assertFalse(focus["draw_center"])
        self.assertEqual(focus["border_width"], 4)
        # 按钮字色自动选对比度高的一侧
        self.assertEqual(by_id["button.primary"]["colors"]["font"].upper(), "#10141A")
        self.assertTrue(plan["spec_hash"])

    def test_spec_contrast_hard_fail(self) -> None:
        tokens = {"bg": "#101010", "panel": "#101010", "text": "#111111",
                  "accent": "#C8703C", "danger": "#D2554A", "ok": "#4E8C6A"}
        _write(os.path.join(self.dir, "design", "ui-spec.json"),
               json.dumps(_spec(tokens=tokens), ensure_ascii=False))
        rc = ui_spec.run(self.dir, check=False, init=False)
        self.assertEqual(rc, ui_spec.EXIT_HARD)

    def test_spec_check_detects_stale(self) -> None:
        path = os.path.join(self.dir, "design", "ui-spec.json")
        _write(path, json.dumps(_spec(), ensure_ascii=False))
        self.assertEqual(ui_spec.run(self.dir, check=False, init=False), ui_spec.EXIT_PASS)
        _write(path, json.dumps(_spec(), ensure_ascii=False).replace('"spacing": 16', '"spacing": 20'))
        self.assertEqual(ui_spec.run(self.dir, check=True, init=False), ui_spec.EXIT_STALE)

    # ---- ui_theme_build ----

    def _make_plan_with_font(self, imported: bool = True) -> None:
        font = "res://assets/fonts/f.otf"
        _write(os.path.join(self.dir, "design", "ui-spec.json"),
               json.dumps(_spec(font=font), ensure_ascii=False))
        self.assertEqual(ui_spec.run(self.dir, check=False, init=False), ui_spec.EXIT_PASS)
        font_disk = os.path.join(self.dir, "assets", "fonts", "f.otf")
        os.makedirs(os.path.dirname(font_disk), exist_ok=True)
        with open(font_disk, "wb") as fh:
            fh.write(b"dummy")
        if imported:
            with open(font_disk + ".import", "w", encoding="utf-8") as fh:
                fh.write("[remap]\n")

    def test_theme_build_refuses_unimported_font(self) -> None:
        self._make_plan_with_font(imported=False)
        rc = ui_theme_build.run(self.dir, check=False, wire=False)
        self.assertEqual(rc, ui_theme_build.EXIT_INPUT)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "ui", "theme.tres")))

    def test_theme_build_deterministic(self) -> None:
        self._make_plan_with_font(imported=True)
        self.assertEqual(ui_theme_build.run(self.dir, check=False, wire=False),
                         ui_theme_build.EXIT_OK)
        theme_path = os.path.join(self.dir, "ui", "theme.tres")
        with open(theme_path, encoding="utf-8") as fh:
            first = fh.read()
        self.assertTrue(first.startswith("; AUTO-GENERATED"))
        self.assertIn('type="Theme"', first)
        self.assertIn("default_font = ExtResource", first)
        self.assertIn('id="sb_button_primary_normal"', first)
        self.assertIn("UiButtonSecondary/styles/normal", first)
        self.assertIn("UiLabelTitle/font_sizes/font_size = 56", first)
        self.assertIn("Button/styles/normal", first)
        os.unlink(theme_path)
        self.assertEqual(ui_theme_build.run(self.dir, check=False, wire=False),
                         ui_theme_build.EXIT_OK)
        with open(theme_path, encoding="utf-8") as fh:
            second = fh.read()
        self.assertEqual(first, second)
        manifest = json.load(open(os.path.join(self.dir, "ui", "theme.manifest.json"),
                                  encoding="utf-8"))
        self.assertEqual(manifest["theme_bytes"], len(first.encode("utf-8")))
        self.assertEqual(ui_theme_build.run(self.dir, check=True, wire=False),
                         ui_theme_build.EXIT_OK)

    def test_theme_build_check_detects_change(self) -> None:
        self._make_plan_with_font(imported=True)
        ui_theme_build.run(self.dir, check=False, wire=False)
        plan_path = os.path.join(self.dir, "assets", "ui", "ui-plan.json")
        with open(plan_path, encoding="utf-8") as fh:
            plan = json.load(fh)
        plan["components"][3]["styleboxes"]["normal"]["bg_color"] = "#FFFFFF"
        _write(plan_path, json.dumps(plan, ensure_ascii=False))
        self.assertEqual(ui_theme_build.run(self.dir, check=True, wire=False),
                         ui_theme_build.EXIT_STALE)
        ui_theme_build.run(self.dir, check=False, wire=False)
        self.assertEqual(ui_theme_build.run(self.dir, check=True, wire=False),
                         ui_theme_build.EXIT_OK)

    def test_theme_build_wire_project_idempotent(self) -> None:
        self._make_plan_with_font(imported=True)
        _write(os.path.join(self.dir, "project.godot"),
               '[application]\n\nconfig/name="t"\n')
        ui_theme_build.run(self.dir, check=False, wire=True)
        with open(os.path.join(self.dir, "project.godot"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn('[gui]\ntheme/custom="res://ui/theme.tres"', text)
        self.assertEqual(ui_theme_build.run(self.dir, check=False, wire=True),
                         ui_theme_build.EXIT_OK)
        with open(os.path.join(self.dir, "project.godot"), encoding="utf-8") as fh:
            again = fh.read()
        self.assertEqual(text, again)

    # ---- ui_gate ----

    def _png(self, name: str, size=(200, 80), fill=(200, 112, 60, 255),
             corner_clear: bool = True) -> str:
        try:
            from PIL import Image
        except ImportError:  # pragma: no cover
            self.skipTest("缺 Pillow")
        image = Image.new("RGBA", size, fill)
        if corner_clear:
            for x, y in ((0, 0), (size[0] - 1, 0), (0, size[1] - 1),
                         (size[0] - 1, size[1] - 1)):
                image.putpixel((x, y), (0, 0, 0, 0))
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        image.save(path)
        return path

    def test_gate_good_texture(self) -> None:
        path = self._png("good.png")
        tokens = _spec()["tokens"]
        rep = ui_gate.check_image(path, nine_slice={"left": 16, "top": 16, "right": 16,
                                                    "bottom": 16}, kind="button",
                                  radius=12, tokens=tokens)
        self.assertEqual(rep["problems"], [])
        self.assertEqual(rep["verdict"], "PASS")

    def test_gate_uniform_hard_fail(self) -> None:
        try:
            from PIL import Image
        except ImportError:  # pragma: no cover
            self.skipTest("缺 Pillow")
        path = os.path.join(self.dir, "empty.png")
        Image.new("RGBA", (128, 128), (0, 0, 0, 0)).save(path)
        rep = ui_gate.check_image(path)
        self.assertEqual(rep["verdict"], "HARD_FAIL")
        self.assertTrue(any("U3" in item for item in rep["problems"]))

    def test_gate_nine_slice_too_big(self) -> None:
        path = self._png("narrow.png", size=(80, 80))
        rep = ui_gate.check_image(path, nine_slice={"left": 40, "top": 10, "right": 10,
                                                    "bottom": 10}, kind="panel")
        self.assertTrue(any("U4" in item for item in rep["problems"]))

    def test_gate_missing_file(self) -> None:
        rep = ui_gate.check_image(os.path.join(self.dir, "nope.png"))
        self.assertEqual(rep["verdict"], "HARD_FAIL")

    # ---- ui_audit（无计划时必须 ENV_GAP，不跑 Godot） ----

    def test_audit_env_gap_without_plan(self) -> None:
        import ui_audit
        rep = ui_audit.run(self.dir)
        self.assertEqual(rep["verdict"], "ENV_GAP")


if __name__ == "__main__":
    unittest.main(verbosity=2)