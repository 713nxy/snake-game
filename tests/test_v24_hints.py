"""阶段 2 收尾：危险预警与开局引导（纯渲染层）的行为测试。

设计约束：本轮新增内容不得触碰规则层，因此测试同时验证「视觉确实生效」
与「开关不影响规则输出」两侧，避免把提示做成隐性规则变更。

运行：python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from collections import deque
from pathlib import Path

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pygame  # noqa: E402

pygame.init()

import snake as S  # noqa: E402


def pixel(surface, x: int, y: int):
    return tuple(surface.get_at((x, y))[:3])


class RenderHarness(unittest.TestCase):
    """构造无头 Renderer 与可控局面的公共脚手架。"""

    def build(self, *, show_hints: bool = True, key_scheme: int = 0,
              mode: S.GameMode = S.GameMode.CLASSIC):
        cfg = S.Config()
        cfg.cell_size = cfg.cell_size_for_resolution
        cfg.control_mode = "player"
        cfg.show_hints = show_hints
        cfg.key_scheme = key_scheme
        cfg.skin = "neon"
        screen = pygame.display.set_mode(cfg.screen_size)
        renderer = S.Renderer(cfg, screen)
        game = S.SnakeGame(cfg, seed=1)
        game.start(mode, seed=1)
        game.begin()
        game.state = S.GameState.PLAYING
        return cfg, screen, renderer, game

    def obstacle_ahead(self, cfg, game, head=(10, 8)):
        """把蛇摆成向右、前方一格有障碍的可控局面。"""
        hx, hy = head
        game.snake.body = deque([(hx, hy), (hx - 1, hy), (hx - 2, hy)])
        game.snake._occupied = set(game.snake.body)
        game.snake.direction = S.Direction.RIGHT
        game.obstacles = {(hx + 1, hy)}
        return game


class HintSettingTests(unittest.TestCase):
    """提示开关必须能从设置界面写入并作用于 Config。"""

    def test_config_defaults_to_hints_on(self):
        self.assertTrue(S.Config().show_hints)

    def test_settings_defaults_contain_show_hints(self):
        with tempfile.TemporaryDirectory() as d:
            store = S.SettingsStore(S.JsonStore(Path(d) / "s.json"))
            self.assertIn("show_hints", S.SettingsStore.DEFAULTS)
            self.assertTrue(store.data["show_hints"])

    def test_apply_to_propagates_show_hints(self):
        with tempfile.TemporaryDirectory() as d:
            store = S.SettingsStore(S.JsonStore(Path(d) / "s.json"))
            cfg = S.Config()
            store.data["show_hints"] = False
            store.apply_to(cfg)
            self.assertFalse(cfg.show_hints)
            store.data["show_hints"] = True
            store.apply_to(cfg)
            self.assertTrue(cfg.show_hints)

    def test_bool_setting_mapping_uses_hints_action(self):
        self.assertEqual(S._BOOL_SETTINGS.get("hints"), "show_hints")

    def test_apply_setting_toggles_hints(self):
        with tempfile.TemporaryDirectory() as d:
            store = S.SettingsStore(S.JsonStore(Path(d) / "s.json"))
            self.assertTrue(S._apply_setting("hints", 0, store))
            self.assertFalse(store.data["show_hints"])
            self.assertTrue(S._apply_setting("hints", 0, store))
            self.assertTrue(store.data["show_hints"])

    def test_legacy_settings_file_gets_default(self):
        """旧配置文件没有 show_hints 字段时应补默认值，不能 KeyError。"""
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "s.json"
            path.write_text(json.dumps({"key_scheme": 2}), encoding="utf-8")
            store = S.SettingsStore(S.JsonStore(path))
            self.assertTrue(store.data["show_hints"])
            cfg = S.Config()
            store.apply_to(cfg)
            self.assertTrue(cfg.show_hints)
            self.assertEqual(cfg.key_scheme, 2)

    def test_settings_page_exposes_hints_row(self):
        cfg = S.Config()
        cfg.cell_size = cfg.cell_size_for_resolution
        screen = pygame.display.set_mode(cfg.screen_size)
        ui = S.UI(cfg, screen, S.Renderer(cfg, screen))
        with tempfile.TemporaryDirectory() as d:
            store = S.SettingsStore(S.JsonStore(Path(d) / "s.json"))
            ui.settings_page = 2  # 画面
            ui.draw_settings(store)
            actions = {button.action for button in ui.buttons}
            self.assertIn("hints", actions, "画面页应有「提示与预警」可调整行")


class ThreatWarningTests(RenderHarness):
    """前方致命格与收缩预告必须真的画出来，且只在开关开启时画。"""

    def test_threat_cell_finds_nearest_fatal_cell(self):
        cfg, _, renderer, game = self.build(mode=S.GameMode.CHALLENGE)
        self.obstacle_ahead(cfg, game)
        self.assertEqual(renderer._threat_cell(game), ((11, 8), 1))

    def test_threat_cell_returns_none_on_clear_path(self):
        cfg, _, renderer, game = self.build()
        game.snake.body = deque([(4, 8), (3, 8), (2, 8)])
        game.snake._occupied = set(game.snake.body)
        game.snake.direction = S.Direction.RIGHT
        game.obstacles = set()
        found = renderer._threat_cell(game)
        self.assertTrue(found is None or found[1] > 2)

    def test_threat_probe_is_read_only(self):
        cfg, _, renderer, game = self.build(mode=S.GameMode.CHALLENGE)
        self.obstacle_ahead(cfg, game)
        before = (list(game.snake.body), set(game.obstacles), game.score,
                  game.step_count, game.danger_margin,
                  None if game.food is None else game.food.cell, game.state)
        renderer._threat_cell(game)
        after = (list(game.snake.body), set(game.obstacles), game.score,
                 game.step_count, game.danger_margin,
                 None if game.food is None else game.food.cell, game.state)
        self.assertEqual(before, after, "预警探测不得改动规则层状态")

    def test_threat_overlay_changes_pixels(self):
        cfg, _, renderer, game = self.build(mode=S.GameMode.CHALLENGE)
        self.obstacle_ahead(cfg, game)
        ox, oy = cfg.board_origin
        size = cfg.cell_size
        px, py = ox + 11 * size + size // 2, oy + 8 * size + size // 2
        renderer.draw_game(game)
        shown = pixel(renderer._real_screen, px, py)
        cfg.show_hints = False
        renderer.draw_game(game)
        hidden = pixel(renderer._real_screen, px, py)
        self.assertNotEqual(shown, hidden, "开启预警时致命格应有可见警示")

    def test_out_of_bounds_warning_renders(self):
        """越界方向没有可贴格，走边缘警示条分支，需保证不抛异常。"""
        cfg, _, renderer, game = self.build()
        game.snake.body = deque([(cfg.grid_width - 2, 8),
                                 (cfg.grid_width - 3, 8),
                                 (cfg.grid_width - 4, 8)])
        game.snake._occupied = set(game.snake.body)
        game.snake.direction = S.Direction.RIGHT
        renderer.draw_game(game)
        self.assertIs(game.state, S.GameState.PLAYING)

    def test_shrink_warning_marks_next_ring(self):
        cfg, _, renderer, game = self.build(mode=S.GameMode.SURVIVAL)
        game.danger_margin = 2
        game.food_eaten = 3  # survival_shrink_every=4 → 即将收缩
        ox, oy = cfg.board_origin
        size = cfg.cell_size
        x, y = ox + 3 * size, oy + 3 * size
        renderer.draw_game(game)
        shown = pixel(renderer._real_screen, x + 2, y)
        cfg.show_hints = False
        renderer.draw_game(game)
        hidden = pixel(renderer._real_screen, x + 2, y)
        self.assertNotEqual(shown, hidden, "下一圈收缩边界应有金色虚线预告")

    def test_shrink_warning_inactive_in_classic(self):
        cfg, _, renderer, game = self.build(mode=S.GameMode.CLASSIC)
        game.danger_margin = 2
        game.food_eaten = 3
        renderer.draw_game(game)  # 经典模式不应进入收缩分支
        self.assertEqual(game.danger_margin, 2)

    def test_pulse_is_constant_when_reduce_motion(self):
        cfg, _, renderer, _ = self.build()
        cfg.reduce_motion = True
        renderer._phase = 12.3
        self.assertEqual(renderer._pulse_level(), 1.0)


class TutorialTests(RenderHarness):
    """开局引导按方案/模式给文案，且会自动消失。"""

    def test_key_and_mode_hints_cover_all_options(self):
        self.assertEqual(set(S.KEY_HINTS), {0, 1, 2})
        self.assertEqual(set(S.MODE_HINTS), set(S.GameMode))
        self.assertEqual(S.KEY_HINTS[2], "IJKL 转向")
        self.assertIn("收缩", S.MODE_HINTS[S.GameMode.SURVIVAL])

    def test_tutorial_text_is_cached_per_scheme_and_mode(self):
        _, _, renderer, _ = self.build()
        first = renderer._tutorial_text(2, S.GameMode.SURVIVAL)
        self.assertIs(first, renderer._tutorial_text(2, S.GameMode.SURVIVAL))
        self.assertIsNot(first, renderer._tutorial_text(0, S.GameMode.SURVIVAL))
        self.assertGreater(first.get_width(), 0)

    def test_tutorial_panel_changes_pixels(self):
        cfg, _, renderer, game = self.build(key_scheme=2)
        panel = renderer._tutorial_panel
        bx, by = cfg.board_origin
        bw, bh = cfg.board_size
        x = bx + (bw - panel.get_width()) // 2
        y = by + bh - panel.get_height() - 10
        renderer.draw_game(game)
        shown = pixel(renderer._real_screen, x + 4, y + 15)
        cfg.show_hints = False
        renderer.draw_game(game)
        hidden = pixel(renderer._real_screen, x + 4, y + 15)
        self.assertNotEqual(shown, hidden, "开局引导条应在棋盘底部可见")

    def test_tutorial_hidden_outside_player_mode(self):
        cfg, _, renderer, game = self.build()
        cfg.control_mode = "demo"
        panel = renderer._tutorial_panel
        bx, by = cfg.board_origin
        bw, bh = cfg.board_size
        x = bx + (bw - panel.get_width()) // 2
        y = by + bh - panel.get_height() - 10
        renderer.draw_game(game)
        demo = pixel(renderer._real_screen, x + 4, y + 15)
        cfg.show_hints = False
        renderer.draw_game(game)
        hidden = pixel(renderer._real_screen, x + 4, y + 15)
        self.assertEqual(demo, hidden, "AI 演示模式不应显示玩家引导")

    def test_tutorial_hidden_after_score_or_long_game(self):
        cfg, _, renderer, game = self.build()
        panel = renderer._tutorial_panel
        bx, by = cfg.board_origin
        bw, bh = cfg.board_size
        x = bx + (bw - panel.get_width()) // 2
        y = by + bh - panel.get_height() - 10
        game.score = 10
        renderer.draw_game(game)
        after_score = pixel(renderer._real_screen, x + 4, y + 15)
        game.score = 0
        game.step_count = renderer.TUTORIAL_STEPS + 1
        renderer.draw_game(game)
        after_steps = pixel(renderer._real_screen, x + 4, y + 15)
        cfg.show_hints = False
        renderer.draw_game(game)
        hidden = pixel(renderer._real_screen, x + 4, y + 15)
        self.assertEqual(after_score, hidden)
        self.assertEqual(after_steps, hidden)

    def test_footer_hint_follows_key_scheme(self):
        """底栏提示不能在选择 IJKL 后仍写「方向键 / WASD」。"""
        _, _, renderer, _ = self.build(key_scheme=0)
        self.assertNotEqual(renderer._text["hints"][0],
                            renderer._text["hints"][2])
        self.assertLess(renderer._text["hints"][2].get_width(),
                        renderer._text["hints"][0].get_width())

    def test_all_resolutions_render_tutorial_without_error(self):
        for index in range(len(S.RESOLUTIONS)):
            with self.subTest(resolution=index):
                cfg = S.Config()
                cfg.resolution_index = index
                cfg.cell_size = cfg.cell_size_for_resolution
                cfg.control_mode = "player"
                cfg.key_scheme = index % 3
                screen = pygame.display.set_mode(cfg.screen_size)
                renderer = S.Renderer(cfg, screen)
                game = S.SnakeGame(cfg, seed=3)
                game.start(S.GameMode.CLASSIC, seed=3)
                game.begin()
                game.state = S.GameState.PLAYING
                renderer.draw_game(game)
                # 引导条不得溢出棋盘
                self.assertGreaterEqual(renderer._tutorial_panel.get_width(), 120)
                self.assertLess(renderer._tutorial_panel.get_width(),
                                cfg.board_size[0])


class RenderIsolationTests(unittest.TestCase):
    """本轮是纯渲染改动：规则版本与对局结果不得因开关而变化。"""

    def test_rule_version_unchanged(self):
        self.assertEqual(S.RULE_VERSION, "2.4")

    def test_hints_do_not_change_game_outcome(self):
        def run(show_hints: bool):
            cfg = S.Config()
            cfg.show_hints = show_hints
            game = S.SnakeGame(cfg, seed=11)
            game.start(S.GameMode.CLASSIC, seed=11)
            game.begin()
            ai = S.AiController(cfg)
            for _ in range(180):
                if game.is_over():
                    break
                direction = ai.decide(game)
                if direction:
                    game.queue_turn(direction)
                game.step()
            return (game.score, game.step_count, game.state, list(game.snake.body),
                    game.combo, game.max_combo, round(game.move_fps, 2),
                    None if game.food is None else game.food.cell)

        self.assertEqual(run(True), run(False),
                         "提示开关只影响画面，不得改变任何规则输出")

    def test_draw_game_never_mutates_rules(self):
        cfg = S.Config()
        cfg.show_hints = True
        screen = pygame.display.set_mode(cfg.screen_size)
        renderer = S.Renderer(cfg, screen)
        game = S.SnakeGame(cfg, seed=4)
        game.start(S.GameMode.SURVIVAL, seed=4)
        game.begin()
        game.state = S.GameState.PLAYING
        game.danger_margin = 1
        before = (game.score, game.step_count, game.danger_margin, game.state,
                  list(game.snake.body))
        for _ in range(3):
            renderer.draw_game(game)
        after = (game.score, game.step_count, game.danger_margin, game.state,
                 list(game.snake.body))
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
