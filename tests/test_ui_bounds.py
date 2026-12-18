"""UI 边界测试：各分辨率下所有界面按钮必须落在窗口内。

用 SDL dummy driver 无窗口渲染，不依赖真实显示器。
运行：python -m unittest tests.test_ui_bounds -v
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pygame  # noqa: E402

pygame.init()

import snake as S  # noqa: E402


class UiBoundsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._stores = []

    def build_ui(self, cell_size):
        config = S.Config()
        config.resolution_index = {20: 0, 24: 1, 30: 2}[cell_size]
        config.cell_size = cell_size
        screen = pygame.display.set_mode(config.screen_size)
        renderer = S.Renderer(config, screen)
        ui = S.UI(config, screen, renderer)
        return config, screen, renderer, ui

    def check_buttons(self, ui, w, h, label):
        for b in ui.buttons:
            x, y, bw, bh = b.rect
            self.assertGreaterEqual(x, 0, f"{label}: {b.action} x<0")
            self.assertGreaterEqual(y, 0, f"{label}: {b.action} y<0")
            self.assertLessEqual(x + bw, w, f"{label}: {b.action} 右侧溢出")
            self.assertLessEqual(y + bh, h, f"{label}: {b.action} 底部溢出 {y+bh}>{h}")

    def test_all_resolutions_menus_within_bounds(self):
        for size in (20, 24, 30):
            config, screen, renderer, ui = self.build_ui(size)
            w, h = config.screen_size
            store = S.SqliteStore(Path(os.devnull))
            lb = S.Leaderboard(store)
            settings = S.SettingsStore(S.JsonStore(Path(os.devnull)))
            game = S.SnakeGame(config)
            game.high_score = 0

            ui.draw_menu()
            self.check_buttons(ui, w, h, f"{size}px 主菜单")

            ui.draw_settings(settings)
            self.check_buttons(ui, w, h, f"{size}px 设置-游戏页")
            for page in range(5):
                ui.settings_page = page
                ui.draw_settings(settings)
                self.check_buttons(ui, w, h, f"{size}px 设置页{page}")

            ui.draw_game_over(game, lb, False)
            self.check_buttons(ui, w, h, f"{size}px 结算页")

            game.pause()
            ui.draw_pause(game)
            self.check_buttons(ui, w, h, f"{size}px 暂停页")
            store.close()

    def test_replay_list_renders_with_old_and_new_versions(self):
        """录像列表含旧版本录像时必须能渲染（曾因 S.RULE_VERSION 未定义崩溃）。"""
        import tempfile
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            db = S.SqliteStore(Path(d) / "replays.db")
            rs = S.ReplayStore(db)
            for version, score in (("2.1", 360), ("2.2", 160)):
                rs.save(S.ReplayEntry(
                    seed=7, mode="classic", score=score, duration=12.0, steps=100,
                    rule_version=version, player_name="TEST", control_mode="player",
                    actions=[{"frame": 1, "action": "UP"}],
                ))
            config, screen, renderer, ui = self.build_ui(20)
            # 关键：这两行在修复前会抛 NameError: name 'S' is not defined
            ui.draw_replays(rs)
            self.assertEqual(len(ui.buttons), 3, "两条录像 + 返回按钮")
            self.check_buttons(ui, *config.screen_size, "20px 录像列表")
            db.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
