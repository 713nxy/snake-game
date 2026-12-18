"""贪吃蛇 Snake —— 基于 pygame 的经典网格游戏。

分层结构（规则层完全不依赖 pygame，可在无窗口环境下直接做逻辑测试）::

    配置层   Config                      所有可调数值集中在一处
    规则层   Direction / Snake / GameState / StepResult / SnakeGame
    音频层   Sfx                         程序化合成、统一总线音量与触发节流
    渲染层   Renderer                    布局、配色、信息层级与交互反馈
    驱动层   main                        单一「事件 → 更新 → 绘制」循环 + 固定步长

实现遵循 gamedev-skills 中 pygame-core / game-loop / input-systems /
performance-optimization / game-ui-ux / game-feel / audio-design /
game-visuals 的规范：规则与显示解耦；每帧排空事件并钳制 dt；输入按「动作」
映射；缓存静态绘制与文本；用状态机管理画面；反馈绑定到状态变化而非每帧；
音效统一音色、音阶与总线增益，只在事件边界触发并做节流。
"""

from __future__ import annotations

import argparse
import array
import math
import os
import random
import sys
import time
from collections import deque
from dataclasses import dataclass
from enum import Enum, auto
from typing import Deque, Dict, Optional, Sequence, Set, Tuple

try:  # 规则层不依赖 pygame；未安装时仍可 import 本模块运行无头逻辑测试
    import pygame
except ImportError:  # pragma: no cover - 仅在缺少 pygame 的环境触发
    pygame = None

Cell = Tuple[int, int]

# ========== 视觉常量：统一深蓝灰背景 + 青绿主强调 + 珊瑚红点缀 ==========
# game-visuals: 把最亮的强调色限制在少数位置，其余层次靠明度而非高饱和色
COLOR_WINDOW = (16, 20, 26)
COLOR_PANEL = (22, 28, 36)
COLOR_BOARD = (12, 16, 22)
COLOR_BOARD_EDGE = (40, 52, 64)
COLOR_GRID = (25, 32, 41)
COLOR_TEXT = (232, 238, 245)
COLOR_TEXT_DIM = (122, 138, 156)
COLOR_TEXT_FAINT = (74, 88, 104)
COLOR_ACCENT = (86, 214, 168)
COLOR_ACCENT_DIM = (46, 128, 100)
COLOR_ACCENT_TRACK = (34, 44, 54)
COLOR_HEAD = (190, 248, 222)
COLOR_BODY = (62, 176, 136)
COLOR_BODY_ALT = (46, 140, 108)
COLOR_FOOD = (240, 112, 106)
COLOR_FOOD_HILIGHT = (255, 196, 186)
COLOR_EYE = (16, 26, 30)
COLOR_WIN = (86, 214, 168)
COLOR_LOSE = (240, 112, 106)

# 常见中文字体文件名（按优先级）；只做文件存在性检查，不扫描系统注册表
FONT_FILENAMES = (
    "msyh.ttc", "msyhbd.ttc",            # Windows：微软雅黑
    "simhei.ttf", "simsun.ttc",          # Windows：黑体 / 宋体
    "PingFang.ttc", "Heiti.ttc",         # macOS
    "NotoSansCJK-Regular.ttc", "NotoSansSC-Regular.otf",
    "SourceHanSansSC-Regular.otf", "WenQuanYiMicroHei.ttc",
    "arialuni.ttf",                      # Arial Unicode
)


def _font_directories():
    """跨平台字体目录候选：用环境变量与常见目录，不硬编码盘符。"""
    directories = []
    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot")
    if windir:
        directories.append(os.path.join(windir, "Fonts"))
    if sys.platform == "darwin":
        directories += [
            "/System/Library/Fonts",
            "/System/Library/Fonts/Supplemental",
            "/Library/Fonts",
            os.path.join(os.path.expanduser("~"), "Library", "Fonts"),
        ]
    elif sys.platform.startswith("linux"):
        root = "/usr/share/fonts"
        directories += [root, "/usr/local/share/fonts"]
        for sub in ("truetype", "truetype/noto", "opentype/noto", "truetype/wqy"):
            directories.append(os.path.join(root, sub))
        directories += [
            os.path.join(os.path.expanduser("~"), ".fonts"),
            os.path.join(os.path.expanduser("~"), ".local", "share", "fonts"),
        ]
    return directories


@dataclass(frozen=True)
class Config:
    """一局游戏的全部可调参数；改这里而不是散落在各处的魔法数字。"""

    cell_size: int = 20
    grid_width: int = 30
    grid_height: int = 20
    initial_speed: int = 8           # 每秒移动的格数（步/秒）
    max_speed: int = 20              # 难度上限
    speed_up_every: int = 50         # 每累计多少分提速 1 步/秒
    score_per_food: int = 10
    render_fps: int = 60             # 渲染与事件帧率，与逻辑步长解耦
    max_frame_dt: float = 0.05       # 钳制卡顿（拖窗、断点），避免一次补跑多步
    max_catchup_steps: int = 3       # 单帧最多补跑的逻辑步，防「死亡螺旋」
    max_buffered_turns: int = 2      # 转向缓冲长度，防止连按导致 180° 掉头
    # UI 布局：棋盘之外独立出顶栏与底栏，信息不再压在游戏区上
    hud_height: int = 64
    footer_height: int = 32
    padding: int = 14
    speed_segments: int = 10
    # 音频总线（0..1 滑块，内部按平方映射为线性增益）
    master_volume: float = 0.80
    sfx_volume: float = 0.85

    @property
    def board_size(self) -> Tuple[int, int]:
        return self.cell_size * self.grid_width, self.cell_size * self.grid_height

    @property
    def board_origin(self) -> Tuple[int, int]:
        return self.padding, self.hud_height + self.padding

    @property
    def screen_width(self) -> int:
        return self.padding * 2 + self.cell_size * self.grid_width

    @property
    def screen_height(self) -> int:
        return (
            self.hud_height + self.padding * 2
            + self.cell_size * self.grid_height + self.footer_height
        )

    @property
    def screen_size(self) -> Tuple[int, int]:
        return self.screen_width, self.screen_height

    @property
    def footer_y(self) -> int:
        return self.screen_height - self.footer_height

    @property
    def cell_count(self) -> int:
        return self.grid_width * self.grid_height


class Direction(Enum):
    """四个移动方向；用枚举代替裸元组，反向判断与调试输出都更安全。"""

    UP = (0, -1)
    DOWN = (0, 1)
    LEFT = (-1, 0)
    RIGHT = (1, 0)

    def __init__(self, dx: int, dy: int) -> None:
        self.dx = dx
        self.dy = dy

    @property
    def opposite(self) -> "Direction":
        return _OPPOSITE[self]

    def apply(self, cell: Cell) -> Cell:
        """返回从 cell 沿本方向前进一步的格子。"""
        return cell[0] + self.dx, cell[1] + self.dy


_OPPOSITE: Dict[Direction, Direction] = {
    Direction.UP: Direction.DOWN,
    Direction.DOWN: Direction.UP,
    Direction.LEFT: Direction.RIGHT,
    Direction.RIGHT: Direction.LEFT,
}


class Snake:
    """蛇身与转向缓冲；body[0] 为蛇头。

    用 deque 做 O(1) 的头插/尾删，并维护 occupied 集合使自撞检测为 O(1)，
    避免每步对整条蛇做线性扫描。
    """

    def __init__(
        self,
        spawn: Cell,
        direction: Direction = Direction.RIGHT,
        max_buffered_turns: int = 2,
    ) -> None:
        self.body: Deque[Cell] = deque([spawn])
        self.direction = direction
        self._max_buffered_turns = max_buffered_turns
        self._turns: Deque[Direction] = deque()
        self._occupied: Set[Cell] = {spawn}

    @property
    def head(self) -> Cell:
        return self.body[0]

    @property
    def occupied(self) -> Set[Cell]:
        """当前被蛇身占据的格子（只读语义，调用方不应修改）。"""
        return self._occupied

    def queue_turn(self, new_direction: Direction) -> bool:
        """缓冲一次转向；忽略重复方向、180° 反向与超长缓冲。

        以「队列末尾方向」而非当前方向为基准，保证连续两次合法转向
        （如上 → 右 → 下）都能被接受，但绝不会立刻反向自杀。
        """
        last = self._turns[-1] if self._turns else self.direction
        if new_direction is last or new_direction is last.opposite:
            return False
        if len(self._turns) >= self._max_buffered_turns:
            return False
        self._turns.append(new_direction)
        return True

    def clear_turns(self) -> None:
        """死亡、通关或重开时清空缓冲，避免上一局的按键泄漏到下一局。"""
        self._turns.clear()

    def consume_turn(self) -> None:
        """每个逻辑步最多消费一个转向。"""
        if self._turns:
            self.direction = self._turns.popleft()

    def next_head(self) -> Cell:
        return self.direction.apply(self.head)

    def body_collides(self, new_head: Cell, will_grow: bool) -> bool:
        """是否撞到自身。

        不增长时尾巴会在同一步移开，因此进入「原尾格」是合法的；
        吃到食物时尾巴保留，必须检查全部蛇身。
        """
        if new_head not in self._occupied:
            return False
        return will_grow or new_head != self.body[-1]

    def move(self, new_head: Cell, will_grow: bool) -> None:
        """前进一步；先释放尾格再占据头格，保证 new_head == 尾格时状态不丢失。"""
        if not will_grow:
            self._occupied.discard(self.body.pop())
        self.body.appendleft(new_head)
        self._occupied.add(new_head)


class GameState(Enum):
    """显式状态机：替代分散的 alive / win 布尔标记。"""

    PLAYING = auto()
    GAME_OVER = auto()
    WON = auto()


@dataclass(frozen=True)
class StepResult:
    """一个逻辑步的可观察结果，供反馈层使用，也便于断言测试。"""

    ate_food: bool = False
    state: GameState = GameState.PLAYING


class SnakeGame:
    """纯规则层：不接触 pygame，可用固定输入序列做无头测试。

    维护不变量 _free_cells = 全部格子 - 蛇身 - 食物格。用它做 O(1) 的
    空闲格同步，食物生成只需一次随机选择，不会像「随机重试」那样在
    棋盘接近填满时退化成死循环。
    """

    def __init__(self, config: Config, rng: Optional[random.Random] = None) -> None:
        self.config = config
        self._rng = rng if rng is not None else random.Random()
        self.reset()

    def reset(self) -> None:
        """开始新一局：蛇、食物、分数、状态与输入缓冲全部归零。"""
        spawn = (self.config.grid_width // 2, self.config.grid_height // 2)
        self.snake = Snake(
            spawn=spawn,
            direction=Direction.RIGHT,
            max_buffered_turns=self.config.max_buffered_turns,
        )
        self._free_cells: Set[Cell] = {
            (x, y)
            for x in range(self.config.grid_width)
            for y in range(self.config.grid_height)
        } - set(self.snake.body)
        self.score = 0
        self.state = GameState.PLAYING
        self.food: Optional[Cell] = self._spawn_food()

    @property
    def move_fps(self) -> int:
        """当前每秒移动格数：随分数递增，封顶 max_speed。"""
        return min(
            self.config.initial_speed + self.score // self.config.speed_up_every,
            self.config.max_speed,
        )

    @property
    def move_interval(self) -> float:
        """当前一个逻辑步的时长（秒）。"""
        return 1.0 / self.move_fps

    def queue_turn(self, direction: Direction) -> bool:
        """输入层的唯一入口；非游戏状态不接受转向。"""
        if self.state is not GameState.PLAYING:
            return False
        return self.snake.queue_turn(direction)

    def _spawn_food(self) -> Optional[Cell]:
        """从空闲格中等概率取一格；无空闲格时返回 None（棋盘已填满 → 通关）。"""
        if not self._free_cells:
            return None
        cell = self._rng.choice(tuple(self._free_cells))
        self._free_cells.discard(cell)
        return cell

    def _is_out_of_bounds(self, cell: Cell) -> bool:
        x, y = cell
        return not (0 <= x < self.config.grid_width and 0 <= y < self.config.grid_height)

    def step(self) -> StepResult:
        """推进一个逻辑步（一格移动）。非 PLAYING 时为空操作。"""
        if self.state is not GameState.PLAYING:
            return StepResult(state=self.state)

        self.snake.consume_turn()
        new_head = self.snake.next_head()
        will_grow = new_head == self.food

        # 先判碰撞再移动，死亡时不改变棋盘状态
        if self._is_out_of_bounds(new_head) or self.snake.body_collides(new_head, will_grow):
            self.state = GameState.GAME_OVER
            self.snake.clear_turns()
            return StepResult(state=self.state)

        # 空闲格与蛇身同步：先归还尾格、再占据头格。
        # 若 new_head 恰为原尾格，这个顺序保证它最终仍被标记为「已占据」。
        tail = self.snake.body[-1] if not will_grow else None
        self.snake.move(new_head, will_grow)
        if tail is not None:
            self._free_cells.add(tail)
        self._free_cells.discard(new_head)

        if not will_grow:
            return StepResult()

        self.score += self.config.score_per_food
        self.food = self._spawn_food()
        if self.food is None:
            self.state = GameState.WON
            self.snake.clear_turns()
        return StepResult(ate_food=True, state=self.state)


# ========== 音频层 ==========
# 不引入外部音频文件：用同一个合成器生成全部音效，保证音色与调式一致。
# 所有音高取自 C 大调五声音阶，任意组合都和声协调，不会彼此「打架」。
AUDIO_RATE = 22050

NOTE = {
    "C4": 261.63, "D4": 293.66, "E4": 329.63, "G4": 392.00,
    "A4": 440.00, "C5": 523.25, "D5": 587.33, "E5": 659.25,
    "G5": 783.99,
}

# 音效配方：名称 -> (音符序列, 时长秒, 相对增益)
# 音符 = (音名, 起始比例, 时长比例)；增益是总线之下的分组级别，不逐帧手调
SOUND_RECIPES = {
    "turn":      ((("A4", 0.00, 1.00),), 0.050, 0.10),
    "eat_a":     ((("C5", 0.00, 0.55), ("E5", 0.45, 0.55)), 0.160, 0.62),
    "eat_b":     ((("D5", 0.00, 0.55), ("G5", 0.45, 0.55)), 0.160, 0.62),
    "speed_up":  ((("A4", 0.00, 0.45), ("C5", 0.50, 0.55)), 0.160, 0.34),
    "game_over": ((("E4", 0.00, 0.50), ("C4", 0.45, 0.60)), 0.380, 0.60),
    "win":       ((("C5", 0.00, 0.32), ("E5", 0.33, 0.32),
                   ("G5", 0.66, 0.40)), 0.520, 0.58),
    "restart":   ((("G4", 0.00, 0.50), ("C5", 0.45, 0.60)), 0.180, 0.36),
    "toggle":    ((("C5", 0.00, 1.00),), 0.060, 0.20),
}


def _gain(slider01: float) -> float:
    """把 0..1 的音量滑块平方后映射为线性增益（audio-design 的总线映射）。"""
    value = max(0.0, min(1.0, slider01))
    return value * value


def _envelope(t: float, duration: float, attack: float, release: float) -> float:
    """线性起音 + 自然衰减 + 线性收音，消除硬起硬停造成的爆音。"""
    if t < attack:
        return t / attack
    if t > duration - release:
        return max(0.0, (duration - t) / release)
    return 1.0 - 0.30 * (t / duration)


def _synth(notes, duration: float) -> bytes:
    """合成 16-bit 单声道 PCM：正弦基频 + 少量二次谐波，音色统一且柔和。"""
    total = max(1, int(AUDIO_RATE * duration))
    samples = array.array("h", [0]) * total
    for name, start, length in notes:
        freq = NOTE[name]
        begin = int(total * start)
        end = min(total, int(total * (start + length)))
        seg = end - begin
        seg_seconds = seg / AUDIO_RATE
        attack = min(0.012, seg_seconds * 0.25)
        release = min(0.070, seg_seconds * 0.50)
        for i in range(seg):
            t = i / AUDIO_RATE
            env = _envelope(t, seg_seconds, attack, release)
            wave = math.sin(2 * math.pi * freq * t) + 0.22 * math.sin(4 * math.pi * freq * t)
            value = samples[begin + i] + int(26000 * env * wave / 1.22)
            samples[begin + i] = max(-32768, min(32767, value))
    return samples.tobytes()


class Sfx:
    """音效总线：统一音量分组、变体与触发节流；无音频设备时静默降级。

    pygame.init() 在无音频设备的机器上不会抛异常，只是让 mixer 保持关闭，
    因此这里检查 get_init() 并把所有播放降级为空操作。
    """

    EAT_VARIANTS = ("eat_a", "eat_b")

    def __init__(self, config: Config) -> None:
        self._bus_gain = config.master_volume * _gain(config.sfx_volume)
        self._muted = False
        self._last: Dict[str, float] = {}
        self._last_variant: Optional[str] = None
        self.sounds: Dict[str, object] = {}
        self.levels: Dict[str, float] = {}
        self.enabled = False
        if pygame is None or pygame.mixer.get_init() is None:
            return
        for name, (notes, duration, gain) in SOUND_RECIPES.items():
            try:
                self.sounds[name] = pygame.mixer.Sound(buffer=_synth(notes, duration))
                self.levels[name] = gain
            except (pygame.error, ValueError):
                continue
        self.enabled = bool(self.sounds)

    @property
    def muted(self) -> bool:
        return self._muted

    def toggle_mute(self) -> bool:
        self._muted = not self._muted
        if not self._muted:
            self.play("toggle")
        return self._muted

    def play(self, name: str, cooldown: float = 0.0) -> None:
        """按名称播放；cooldown 与逻辑步长挂钩，避免高速时音效叠成噪音。"""
        if not self.enabled or self._muted:
            return
        now = time.monotonic()
        if now - self._last.get(name, -1e9) < cooldown:
            return
        sound = self.sounds.get(name)
        if sound is None:
            return
        self._last[name] = now
        sound.set_volume(self._bus_gain * self.levels[name])
        sound.play()

    def play_eat(self, cooldown: float) -> None:
        """吃食物：两个音高变体轮换且不重复上一次，消除连续拾取的「机关枪」感。"""
        if not self.enabled or self._muted:
            return
        choices = [
            v for v in self.EAT_VARIANTS
            if v in self.sounds and v != self._last_variant
        ]
        if not choices:
            return
        name = random.choice(choices)
        self._last_variant = name
        self.play(name, cooldown)


# ========== 渲染层 ==========

def load_font(size: int):
    """加载可显示中文的字体，找不到时回退 pygame 自带默认字体。

    刻意不用 pygame.font.match_font() / SysFont()：pygame 2.6.1 在 Windows
    上会扫描注册表字体项，sysfont.py 假定值是字符串，遇到整数（REG_DWORD）
    会在 splitext(font) 处抛 TypeError。直接按文件路径加载可绕开该缺陷。
    """
    for directory in _font_directories():
        for filename in FONT_FILENAMES:
            path = os.path.join(directory, filename)
            if not os.path.isfile(path):
                continue
            try:
                return pygame.font.Font(path, size)
            except (pygame.error, OSError, UnicodeError):
                continue
    return pygame.font.Font(None, size)


class Renderer:
    """绘制与交互反馈：静态内容预渲染，动态内容只在状态变化时重排。"""

    POP_TIME = 0.28          # 分数放大回弹
    PULSE_TIME = 0.35        # 拾取扩散环
    SPEED_FLASH_TIME = 0.40  # 速度条新增段高亮
    FADE_TIME = 0.28         # 结束卡片淡入

    def __init__(self, config: Config, screen) -> None:
        self.config = config
        self.screen = screen
        self.font = load_font(30)        # 分数大号
        self.ui_font = load_font(18)     # 顶栏数值 / 卡片分数
        self.label_font = load_font(14)  # 小标签
        self.overlay_font = load_font(30)
        self.tip_font = load_font(16)

        self._background = self._build_background()
        self._glow = self._build_glow()
        self._veil = pygame.Surface(config.screen_size, pygame.SRCALPHA)
        self._veil.fill((0, 0, 0, 255))
        self._text = self._build_text()

        self._score_value = None
        self._score_surface = None
        self._speed_value = None
        self._speed_surface = None
        self._card_key = None
        self._card = None
        self._muted = False
        self._ending = False

        # 反馈计时器（0..1，逐帧衰减）
        self._pop = 0.0
        self._pulse = 0.0
        self._pulse_cell: Optional[Cell] = None
        self._speed_flash = 0.0
        self._fade = 0.0

    # ---- 预渲染 ----

    def _build_background(self):
        """顶栏、棋盘、底栏全部静态化，每帧只 blit 一次。"""
        cfg = self.config
        cell = cfg.cell_size
        width, height = cfg.screen_size
        surface = pygame.Surface(cfg.screen_size)
        surface.fill(COLOR_WINDOW)

        pygame.draw.rect(surface, COLOR_PANEL, (0, 0, width, cfg.hud_height))
        pygame.draw.line(
            surface, COLOR_BOARD_EDGE, (0, cfg.hud_height), (width, cfg.hud_height)
        )
        pygame.draw.rect(
            surface, COLOR_PANEL, (0, cfg.footer_y, width, cfg.footer_height)
        )
        pygame.draw.line(
            surface, COLOR_BOARD_EDGE, (0, cfg.footer_y), (width, cfg.footer_y)
        )

        bx, by = cfg.board_origin
        bw, bh = cfg.board_size
        frame = (bx - 1, by - 1, bw + 2, bh + 2)
        pygame.draw.rect(surface, COLOR_BOARD, frame, border_radius=6)
        pygame.draw.rect(surface, COLOR_BOARD_EDGE, frame, width=1, border_radius=6)
        for x in range(bx + cell, bx + bw, cell):
            pygame.draw.line(surface, COLOR_GRID, (x, by), (x, by + bh))
        for y in range(by + cell, by + bh, cell):
            pygame.draw.line(surface, COLOR_GRID, (bx, y), (bx + bw, y))
        return surface.convert()

    def _build_glow(self):
        """食物柔光：同心圆累积低 alpha，只在拾取物周围形成一点暖色。"""
        size = self.config.cell_size * 3
        center = size // 2
        glow = pygame.Surface((size, size), pygame.SRCALPHA)
        for radius in range(center, 0, -2):
            alpha = int(22 * (1 - radius / center))
            pygame.draw.circle(glow, (*COLOR_FOOD, alpha), (center, center), radius)
        return glow

    def _build_text(self):
        return {
            "brand": self.ui_font.render("贪吃蛇", True, COLOR_TEXT),
            "brand_sub": self.label_font.render("SNAKE", True, COLOR_TEXT_FAINT),
            "score_label": self.label_font.render("分数", True, COLOR_TEXT_DIM),
            "speed_label": self.label_font.render("速度", True, COLOR_TEXT_DIM),
            "hint": self.tip_font.render(
                "方向键 / WASD 转向   ·   ESC 退出", True, COLOR_TEXT_DIM
            ),
            "rule": self.tip_font.render(
                "每颗食物 +10 分   ·   分数越高速度越快", True, COLOR_TEXT_DIM
            ),
            "sound_on": self.tip_font.render("音效 开  [M]", True, COLOR_ACCENT),
            "sound_off": self.tip_font.render("音效 关  [M]", True, COLOR_TEXT_DIM),
        }

    def _number(self, value: int, kind: str):
        """数字文本只在数值变化时重排（font.render 是常见的帧预算陷阱）。"""
        value_attr = f"_{kind}_value"
        surf_attr = f"_{kind}_surface"
        if getattr(self, value_attr) != value:
            setattr(self, value_attr, value)
            if kind == "score":
                text, font, color = str(value), self.font, COLOR_ACCENT
            else:
                text, font, color = f"{value} 格/秒", self.ui_font, COLOR_TEXT
            setattr(self, surf_attr, font.render(text, True, color))
        return getattr(self, surf_attr)

    # ---- 反馈事件（只在状态变化时调用，不逐帧轮询） ----

    def update(self, dt: float) -> None:
        self._pop = max(0.0, self._pop - dt / self.POP_TIME)
        self._pulse = max(0.0, self._pulse - dt / self.PULSE_TIME)
        self._speed_flash = max(0.0, self._speed_flash - dt / self.SPEED_FLASH_TIME)
        if self._ending and self._fade < 1.0:
            self._fade = min(1.0, self._fade + dt / self.FADE_TIME)

    def on_eat(self, cell: Cell) -> None:
        self._pop = 1.0
        self._pulse = 1.0
        self._pulse_cell = cell

    def on_speed_up(self) -> None:
        self._speed_flash = 1.0

    def on_end(self, state: GameState) -> None:
        self._ending = True
        self._fade = 0.0
        self._card_key = None

    def on_restart(self) -> None:
        self._ending = False
        self._fade = 0.0
        self._pop = 0.0
        self._pulse = 0.0
        self._speed_flash = 0.0
        self._card_key = None

    def set_muted(self, muted: bool) -> None:
        self._muted = muted

    # ---- 绘制 ----

    def _cell_center(self, cell: Cell) -> Tuple[int, int]:
        ox, oy = self.config.board_origin
        c = self.config.cell_size
        return ox + cell[0] * c + c // 2, oy + cell[1] * c + c // 2

    def _draw_food(self, game: SnakeGame) -> None:
        if game.food is None:
            return
        cx, cy = self._cell_center(game.food)
        half = self._glow.get_width() // 2
        self.screen.blit(self._glow, (cx - half, cy - half))
        radius = self.config.cell_size // 2 - 3
        pygame.draw.circle(self.screen, COLOR_FOOD, (cx, cy), radius)
        pygame.draw.circle(
            self.screen, COLOR_FOOD_HILIGHT, (cx - radius // 3, cy - radius // 3), 2
        )

    def _draw_pulse(self) -> None:
        """拾取瞬间的扩散环：短促、单色、不闪烁，符合 reduce-flashing 原则。"""
        if self._pulse <= 0.0 or self._pulse_cell is None:
            return
        cx, cy = self._cell_center(self._pulse_cell)
        cell = self.config.cell_size
        progress = 1.0 - self._pulse
        radius = int(cell // 2 + progress * cell * 1.1)
        alpha = int(150 * self._pulse)
        ring = pygame.Surface((radius * 2 + 2, radius * 2 + 2), pygame.SRCALPHA)
        pygame.draw.circle(
            ring, (*COLOR_ACCENT, alpha), (radius + 1, radius + 1), radius, width=2
        )
        self.screen.blit(ring, (cx - radius - 1, cy - radius - 1))

    def _draw_snake(self, game: SnakeGame) -> None:
        cfg = self.config
        cell, (ox, oy) = cfg.cell_size, cfg.board_origin
        for index, (x, y) in enumerate(game.snake.body):
            color = COLOR_HEAD if index == 0 else (
                COLOR_BODY if index % 2 else COLOR_BODY_ALT
            )
            pygame.draw.rect(
                self.screen,
                color,
                (ox + x * cell, oy + y * cell, cell - 1, cell - 1),
                border_radius=5 if index == 0 else 4,
            )

        # 蛇头的朝向点：让每次转向都有即时的视觉回应（不只依赖内部状态）
        hx, hy = game.snake.head
        direction = game.snake.direction
        cx, cy = self._cell_center((hx, hy))
        px, py = -direction.dy, direction.dx
        for side in (-1, 1):
            pygame.draw.circle(
                self.screen,
                COLOR_EYE,
                (cx + direction.dx * 3 + px * side * 4,
                 cy + direction.dy * 3 + py * side * 4),
                2,
            )

    def _draw_hud(self, game: SnakeGame) -> None:
        cfg = self.config
        width = cfg.screen_width
        self.screen.blit(self._text["brand"], (cfg.padding, 8))
        self.screen.blit(self._text["brand_sub"], (cfg.padding, 35))
        pygame.draw.line(
            self.screen, COLOR_BOARD_EDGE, (110, 12), (110, cfg.hud_height - 12)
        )

        # 一级信息：分数（大号 + 强调色），拾取时短暂放大回弹
        x_score = 128
        self.screen.blit(self._text["score_label"], (x_score, 9))
        score_surf = self._number(game.score, "score")
        if self._pop > 0.0:
            scale = 1.0 + 0.25 * self._pop * self._pop
            grown = pygame.transform.smoothscale(
                score_surf,
                (int(score_surf.get_width() * scale),
                 int(score_surf.get_height() * scale)),
            )
            self.screen.blit(grown, (x_score, 27 + score_surf.get_height() - grown.get_height()))
        else:
            self.screen.blit(score_surf, (x_score, 27))

        # 二级信息：速度数值 + 分段进度条（形状也编码状态，不只靠颜色）
        pygame.draw.line(
            self.screen, COLOR_BOARD_EDGE, (260, 12), (260, cfg.hud_height - 12)
        )
        x_speed = 278
        self.screen.blit(self._text["speed_label"], (x_speed, 9))
        speed_surf = self._number(game.move_fps, "speed")
        self.screen.blit(speed_surf, (x_speed + 34, 7))
        span = cfg.max_speed - cfg.initial_speed
        lit = 1 + round((game.move_fps - cfg.initial_speed) / span * (cfg.speed_segments - 1))
        for i in range(cfg.speed_segments):
            if i < lit:
                color = COLOR_HEAD if (i == lit - 1 and self._speed_flash > 0) else COLOR_ACCENT
            else:
                color = COLOR_ACCENT_TRACK
            pygame.draw.rect(
                self.screen, color,
                (x_speed + i * 13, 38, 10, 10), border_radius=2,
            )

        # 三级信息：音效状态（文字 + 图标，不只靠颜色）
        sound_surf = self._text["sound_off"] if self._muted else self._text["sound_on"]
        sx = width - cfg.padding - sound_surf.get_width()
        self.screen.blit(sound_surf, (sx, 24))
        pygame.draw.rect(
            self.screen,
            COLOR_TEXT_FAINT if self._muted else COLOR_ACCENT,
            (sx - 16, 31, 9, 9), border_radius=2,
        )

    def _draw_footer(self) -> None:
        cfg = self.config
        y = cfg.footer_y + 8
        self.screen.blit(self._text["hint"], (cfg.padding, y))
        rule = self._text["rule"]
        self.screen.blit(rule, (cfg.screen_width - cfg.padding - rule.get_width(), y))

    def _build_card(self, game: SnakeGame) -> None:
        key = (game.state, game.score)
        if key == self._card_key:
            return
        self._card_key = key
        won = game.state is GameState.WON
        accent = COLOR_WIN if won else COLOR_LOSE
        title = self.overlay_font.render(
            "通关！" if won else "游戏结束", True, accent
        )
        score = self.ui_font.render(f"最终分数  {game.score}", True, COLOR_TEXT)
        tip = self.tip_font.render(
            "按 R 重新开始   ·   按 Q 退出", True, COLOR_TEXT_DIM
        )
        w = max(title.get_width(), score.get_width(), tip.get_width()) + 76
        h = 136
        card = pygame.Surface((w, h), pygame.SRCALPHA)
        pygame.draw.rect(card, (26, 34, 44, 246), (0, 0, w, h), border_radius=14)
        pygame.draw.rect(card, accent, (0, 0, w, h), width=2, border_radius=14)
        card.blit(title, ((w - title.get_width()) // 2, 20))
        card.blit(score, ((w - score.get_width()) // 2, 64))
        card.blit(tip, ((w - tip.get_width()) // 2, 100))
        self._card = card

    def draw(self, game: SnakeGame) -> None:
        """按 背景 → 食物 → 拾取反馈 → 蛇 → HUD 顺序绘制（不 flip）。"""
        self.screen.blit(self._background, (0, 0))
        self._draw_food(game)
        self._draw_pulse()
        self._draw_snake(game)
        self._draw_hud(game)
        self._draw_footer()

    def draw_overlay(self, game: SnakeGame) -> None:
        """结束/通关：整屏轻暗化 + 居中卡片淡入，替代原先的满屏文字。"""
        self._build_card(game)
        fade = self._fade
        self._veil.set_alpha(int(110 * fade))
        self.screen.blit(self._veil, (0, 0))
        self._card.set_alpha(int(246 * fade))
        _, by = self.config.board_origin
        _, bh = self.config.board_size
        cx = self.config.screen_width // 2
        cy = by + bh // 2
        self.screen.blit(
            self._card,
            (cx - self._card.get_width() // 2, cy - self._card.get_height() // 2),
        )

    @staticmethod
    def present() -> None:
        pygame.display.flip()


# ========== 驱动层 ==========

def build_key_bindings() -> Dict[int, Direction]:
    """把物理按键映射成「转向动作」；规则层只读动作，不认识具体按键。"""
    return {
        pygame.K_UP: Direction.UP,
        pygame.K_w: Direction.UP,
        pygame.K_DOWN: Direction.DOWN,
        pygame.K_s: Direction.DOWN,
        pygame.K_LEFT: Direction.LEFT,
        pygame.K_a: Direction.LEFT,
        pygame.K_RIGHT: Direction.RIGHT,
        pygame.K_d: Direction.RIGHT,
    }


def parse_args(argv: Optional[Sequence[str]] = None):
    parser = argparse.ArgumentParser(description="贪吃蛇 Snake")
    parser.add_argument(
        "--frames", type=int, default=0,
        help="运行 N 帧后退出（0 = 持续运行）；供无头自检使用",
    )
    parser.add_argument("--shot", help="配合 --frames 将最后一帧保存为 PNG")
    args = parser.parse_args(argv)
    if args.frames < 0 or (args.shot and not args.frames):
        parser.error("--shot 需要配合正数 --frames")
    return args


def main(argv: Optional[Sequence[str]] = None) -> int:
    """单一主循环：每帧排空事件 → 按固定步长更新 → 绘制 → flip。"""
    if pygame is None:
        raise SystemExit("未检测到 pygame，请先运行: pip install pygame")
    args = parse_args(argv)
    config = Config()

    pygame.mixer.pre_init(AUDIO_RATE, -16, 1, 512)  # 与合成波形的格式一致
    pygame.init()  # 内部已包含 display / font / mixer 初始化
    screen = pygame.display.set_mode(config.screen_size)
    pygame.display.set_caption("贪吃蛇 Snake")
    clock = pygame.time.Clock()
    renderer = Renderer(config, screen)
    sfx = Sfx(config)
    renderer.set_muted(sfx.muted)
    game = SnakeGame(config)
    bindings = build_key_bindings()

    accumulator = 0.0
    last_speed = game.move_fps
    frame = 0
    try:
        while True:
            # 1) 每帧排空事件队列（含结束画面），避免窗口卡成「未响应」；
            #    钳制 dt，防止拖窗/断点后一次性补跑大量逻辑步导致瞬间死亡。
            dt = min(clock.tick(config.render_fps) / 1000.0, config.max_frame_dt)
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    return 0
                if event.type != pygame.KEYDOWN:
                    continue

                if event.key == pygame.K_m:
                    renderer.set_muted(sfx.toggle_mute())
                    continue

                if game.state is GameState.PLAYING:
                    if event.key == pygame.K_ESCAPE:
                        return 0
                    direction = bindings.get(event.key)
                    if direction is not None and game.queue_turn(direction):
                        sfx.play("turn", cooldown=0.045)
                else:
                    if event.key == pygame.K_r:
                        game.reset()
                        accumulator = 0.0
                        last_speed = game.move_fps
                        renderer.on_restart()
                        sfx.play("restart")
                    elif event.key in (pygame.K_q, pygame.K_ESCAPE):
                        return 0

            # 2) 固定步长推进规则，渲染帧率与移动速度互不干扰。
            if game.state is GameState.PLAYING:
                accumulator += dt
                steps = 0
                while accumulator >= game.move_interval and steps < config.max_catchup_steps:
                    accumulator -= game.move_interval
                    result = game.step()
                    steps += 1

                    ended = result.state is not GameState.PLAYING
                    if result.ate_food:
                        renderer.on_eat(game.snake.head)
                        # 通关那一步只播胜利音，避免与拾取音叠加成突兀的和弦
                        if not ended:
                            sfx.play_eat(game.move_interval * 0.8)
                    if game.move_fps != last_speed:
                        # 提速与拾取总是同一步发生，因此只给视觉高亮、不叠加音效
                        last_speed = game.move_fps
                        renderer.on_speed_up()
                    if ended:
                        renderer.on_end(result.state)
                        sfx.play("win" if result.state is GameState.WON else "game_over")
                        accumulator = 0.0
                        break
                if steps == config.max_catchup_steps:
                    accumulator = 0.0  # 丢弃积压，避免追帧「死亡螺旋」

            # 3) 推进反馈计时、绘制后统一提交一帧。
            renderer.update(dt)
            renderer.draw(game)
            if game.state is not GameState.PLAYING:
                renderer.draw_overlay(game)
            renderer.present()

            frame += 1
            if args.frames and frame >= args.frames:
                if args.shot:
                    pygame.image.save(screen, args.shot)
                print(f"RUN OK frames={frame}")
                return 0
    finally:
        pygame.quit()


if __name__ == "__main__":
    raise SystemExit(main())
