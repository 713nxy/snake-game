"""阶段 1 工程加固回归测试（无头，仅标准库 + pygame）。

覆盖上一轮视觉/体验改造引入的隐性契约：
键位方案三档语义、暂停恢复 READY 缓冲、状态流转、HUD 相对布局、
渲染层极端场景冒烟、录像规则版本盖章。

运行：python -m unittest discover -s tests -v
"""

from __future__ import annotations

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


class KeyBindingTests(unittest.TestCase):
    """键位方案必须真的切换按键集合，不能让方向键在所有方案里残留。"""

    ARROWS = (pygame.K_UP, pygame.K_DOWN, pygame.K_LEFT, pygame.K_RIGHT)
    WASD = (pygame.K_w, pygame.K_s, pygame.K_a, pygame.K_d)
    IJKL = (pygame.K_i, pygame.K_k, pygame.K_j, pygame.K_l)

    def test_scheme0_exposes_arrows_and_wasd(self):
        b = S.build_key_bindings(0)
        for key in self.ARROWS + self.WASD:
            self.assertIn(key, b, f"方案 0 应包含按键 {key}")
        self.assertNotIn(self.IJKL[0], b, "方案 0 不应混入 IJKL")

    def test_scheme1_is_wasd_only(self):
        b = S.build_key_bindings(1)
        self.assertEqual(set(b), set(self.WASD))
        for key in self.ARROWS:
            self.assertNotIn(key, b, "方案 1 不应残留方向键")

    def test_scheme2_is_ijkl_only(self):
        b = S.build_key_bindings(2)
        self.assertEqual(set(b), set(self.IJKL))
        for key in self.ARROWS + self.WASD:
            self.assertNotIn(key, b, "方案 2 不应残留方向键或 WASD")

    def test_every_scheme_covers_all_directions(self):
        for scheme in (0, 1, 2, 99):
            with self.subTest(scheme=scheme):
                values = set(S.build_key_bindings(scheme).values())
                self.assertEqual(values, set(S.Direction),
                                 "任何方案都应能转向上/下/左/右四个方向")

    def test_bindings_do_not_mutate_shared_state(self):
        """连续取两档不应互相污染（返回独立字典）。"""
        first = S.build_key_bindings(0)
        first[pygame.K_w] = S.Direction.DOWN
        self.assertEqual(S.build_key_bindings(0)[pygame.K_w], S.Direction.UP)
        self.assertNotIn(pygame.K_w, S.build_key_bindings(2))


class StateFlowTests(unittest.TestCase):
    """暂停恢复必须经 READY 缓冲；状态转换只在合法前置状态下生效。"""

    def make(self):
        cfg = S.Config()
        game = S.SnakeGame(cfg, seed=1)
        game.start(S.GameMode.CLASSIC, seed=1)
        return game, cfg

    def test_resume_enters_ready_with_short_buffer(self):
        game, cfg = self.make()
        game.begin()
        self.assertIs(game.state, S.GameState.PLAYING)
        game.pause()
        game.resume()
        self.assertIs(game.state, S.GameState.READY,
                      "恢复后应先回到 READY，而不是直接 PLAYING")
        self.assertGreater(game.ready_remaining, 0.0)
        self.assertLessEqual(game.ready_remaining, 1.2)
        self.assertLessEqual(game.ready_remaining, cfg.ready_seconds)
        result = game.step()
        self.assertFalse(result.ate_food, "READY 期间不应推进逻辑步")

    def test_resume_is_noop_outside_paused(self):
        game, _ = self.make()
        game.resume()
        self.assertIs(game.state, S.GameState.READY, "非 PAUSED 时 resume 应为空操作")
        game.begin()
        game.resume()
        self.assertIs(game.state, S.GameState.PLAYING)

    def test_begin_only_from_ready(self):
        game, _ = self.make()
        game.begin()
        game.begin()
        self.assertIs(game.state, S.GameState.PLAYING)
        game.to_menu()
        game.begin()
        self.assertIs(game.state, S.GameState.MENU, "MENU 不应被 begin 拉进 PLAYING")

    def test_restart_keeps_mode_and_difficulty(self):
        game, _ = self.make()
        game.start(S.GameMode.TIME_ATTACK, 2, seed=9)
        game.begin()
        game.restart()
        self.assertIs(game.mode, S.GameMode.TIME_ATTACK)
        self.assertEqual(game.difficulty, 2)
        self.assertIs(game.state, S.GameState.READY)
        self.assertEqual(game.score, 0)

    def test_step_is_noop_outside_playing(self):
        game, _ = self.make()
        for state in (S.GameState.READY, S.GameState.MENU):
            game.state = state
            result = game.step()
            self.assertIs(result.state, state)
            self.assertEqual(game.step_count, 0, f"{state.name} 不应推进步数")


class HudLayoutTests(unittest.TestCase):
    """顶栏按屏宽比例分区：紧凑分辨率下速度条末端仍在窗口内。"""

    def build(self, cell_size):
        cfg = S.Config()
        cfg.resolution_index = {20: 0, 24: 1, 30: 2}[cell_size]
        cfg.cell_size = cell_size
        screen = pygame.display.set_mode(cfg.screen_size)
        return cfg, screen, S.Renderer(cfg, screen)

    def hud_geometry(self, cfg):
        """复现 Renderer._draw_hud 的分区公式，作为布局契约。"""
        width, pad = cfg.screen_width, cfg.padding
        brand_w = 152
        divider = pad + brand_w
        usable = max(240, width - pad * 2 - brand_w)
        x = divider + 16
        x_best = x + int(usable * 0.22)
        x_speed = x_best + int(usable * 0.20)
        return x, x_best, x_speed, x_speed + cfg.speed_segments * 13

    def test_partitions_are_monotonic_and_within_screen(self):
        for size in (20, 24, 30):
            with self.subTest(cell_size=size):
                cfg, _, _ = self.build(size)
                x, x_best, x_speed, speed_end = self.hud_geometry(cfg)
                self.assertLess(cfg.padding, x)
                self.assertLess(x, x_best)
                self.assertLess(x_best, x_speed)
                self.assertLess(speed_end, cfg.screen_width - cfg.padding,
                                "速度条不得超出顶栏右侧安全区")

    def test_hud_renders_with_timer_and_effects(self):
        """限时倒计时 + 状态效果同时出现时，顶栏不应抛异常或留空。"""
        for size in (20, 24, 30):
            with self.subTest(cell_size=size):
                cfg, screen, renderer = self.build(size)
                game = S.SnakeGame(cfg, seed=4)
                game.start(S.GameMode.TIME_ATTACK, seed=4)
                game.begin()
                game.effects.activate(S.PowerUpKind.SLOW)
                game.effects.activate(S.PowerUpKind.SHIELD)
                screen.fill((0, 0, 0))
                # 与「绘制前」逐点比较：只要求右侧确实产生了像素变化，
                # 不假定具体颜色或字形位置（Linux 无中文字体时字形会不同）。
                before = screen.copy()
                renderer._draw_hud(game)
                hits = 0
                for px in range(cfg.screen_width // 2,
                                cfg.screen_width - cfg.padding, 3):
                    for py in range(4, cfg.hud_height - 4, 3):
                        if screen.get_at((px, py))[:3] != before.get_at((px, py))[:3]:
                            hits += 1
                self.assertGreater(hits, 0, f"{size}px 顶栏右侧未绘制任何内容")


class RenderSmokeTests(unittest.TestCase):
    """上一轮重写了蛇身/食物/道具绘制，需在极端状态下冒烟。"""

    def test_draw_game_with_full_board_objects(self):
        cfg = S.Config()
        screen = pygame.display.set_mode(cfg.screen_size)
        renderer = S.Renderer(cfg, screen)
        game = S.SnakeGame(cfg, seed=8)
        game.start(S.GameMode.SURVIVAL, seed=8)
        game.begin()
        game.snake.body = deque([(10, 10), (9, 10), (8, 10), (8, 11), (8, 12)])
        game.snake._occupied = set(game.snake.body)
        game.food = S.Food((11, 10), S.FoodKind.GOLDEN, 30)
        game.powerup = S.PowerUp((12, 10), S.PowerUpKind.SPEED, 5.0)
        game.obstacles = {(6, 6), (7, 6)}
        renderer.draw_game(game)
        self.assertIs(game.state, S.GameState.PLAYING, "渲染不应改变规则层状态")

    def test_all_ui_states_render_without_error(self):
        cfg = S.Config()
        screen = pygame.display.set_mode(cfg.screen_size)
        renderer = S.Renderer(cfg, screen)
        ui = S.UI(cfg, screen, renderer)
        game = S.SnakeGame(cfg, seed=2)
        game.high_score = 0
        with tempfile.TemporaryDirectory() as d:
            store = S.SqliteStore(Path(d) / "smoke.db")
            try:
                lb = S.Leaderboard(store)
                rs = S.ReplayStore(store)
                settings = S.SettingsStore(S.JsonStore(Path(d) / "s.json"))
                ui.draw_menu()
                ui.draw_settings(settings)
                ui.draw_game_over(game, lb, False)
                game.pause()
                ui.draw_pause(game)
                ui.draw_replays(rs)
                self.assertTrue(ui.buttons, "各界面应至少产生可点击按钮")
            finally:
                store.close()


class ReplayVersionStampTests(unittest.TestCase):
    """录像必须盖上当前规则版本，否则回放校验会误判。"""

    def test_recorder_stamps_current_rule_version(self):
        cfg = S.Config()
        game = S.SnakeGame(cfg, seed=1)
        game.start(S.GameMode.CLASSIC, seed=1)
        rec = S.ReplayRecorder()
        rec.start(game, 1, cfg, "TEST", "player")
        entry = rec.finish(game)
        self.assertEqual(entry.rule_version, S.RULE_VERSION)
        self.assertFalse(entry.truncated)


if __name__ == "__main__":
    unittest.main(verbosity=2)
