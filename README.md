# 🐍 NEON SNAKE

基于 Python + Pygame 的完整流程贪吃蛇。保留经典玩法的同时，扩展为多界面、四模式、带道具与 AI 自动寻路的单文件游戏；排行榜、成就与录像使用 SQLite 持久化，并可打包为免 Python 环境的 Windows 可执行文件。

## 📸 截图

游戏中（AI 演示模式，底栏显示寻路状态）：

![游戏中界面](docs/screenshot-play.png)

结算界面（最终得分 / 最高纪录 / 时长 / 结束原因）：

![游戏结束界面](docs/screenshot-gameover.png)

## 🚀 快速开始

### 方式 A：免 Python 运行（适合发给朋友）

1. 下载发布页的 `NeonSnake-免Python运行包.zip`，或按下方「打包 exe」自行生成。
2. 解压到桌面或任意**可写文件夹**（不要直接在压缩包里双击）。
3. 双击 `NeonSnake.exe` 即可开始，无需安装 Python 或 pygame。

- 仅支持 **Windows 64 位**；首次启动需解压运行库，约数秒属正常现象。
- SmartScreen 提示「未知发布者」时，点「更多信息 → 仍要运行」；杀毒软件误报时加信任即可。

### 方式 B：源码运行

```bash
pip install pygame
python snake.py
```

环境要求：Python 3.9+，pygame 2.6.1 已验证（代码只用 typing 旧式泛型，兼容 3.9）。无音频设备时音效自动静默降级，不影响游戏。

## ✨ 功能特性

### 游戏流程与模式

- 完整状态机：`MENU / READY / PLAYING / PAUSED / SETTINGS / LEADERBOARD / ACHIEVEMENTS / SKINS / REPLAY / GAME_OVER / WON`；开局有 3-2-1 倒计时。
- 四种玩法：**经典**（随分数加速）、**障碍**（随机墙壁，出生点安全）、**限时**（60 秒倒计时，黄金食物奖励时间）、**生存**（持续加速，危险区逐步收缩）。
- 难度三档（轻松 / 标准 / 硬核），速度四档微调（-2 / 0 / +2 / +4），分辨率三档（20 / 24 / 30px 格子），运行中切换即时生效。
- 主菜单 9 项：开始游戏、游戏模式、AI 演示、皮肤选择、设置、排行榜、成就、录像回放、退出。

### 食物与道具

- 普通食物 +10；限时黄金食物 +30；减速冰晶、加速闪电、护盾（抵挡死亡）。
- 护盾触发后**立即改向到安全格继续移动并获得数步短暂无敌**，而非原地等死；HUD 显示剩余护盾数量。
- 护盾改向与无敌逃生若踩到食物，会和普通移动一样统一结算：计分、黄金食物加时、生存模式收缩、道具生成阈值、通关判定、连击都不会漏掉。
- 独立的 `Food` / `PowerUp` / `EffectManager`，道具逻辑不堆在 `step()` 分支里；三类移动共用 `_advance_to()` 入口。

### AI 自动寻路与录像回放

- **寻路算法与策略难度解耦**：算法（BFS 最短路 / A\* 启发式 / 哈密顿安全回路）只生成候选路径；四档策略（保守求生 / 均衡 / 激进抢分 / 长期规划）用不同的「食物收益 × α + 可用空间 × β − 碰撞风险 × γ + 路径一致性 × δ」权重在安全候选中择优。长期规划**不再覆盖**用户选择的算法。
- **路径缓存**：目标不变且路径有效时跟随缓存路径，不再每步重搜；只有目标变化、路径失效或受阻时才重新规划。搜索避开边界、障碍、危险区与蛇身。
- **安全评估区分增长与否**：不增长时检查能否到达即将腾空的尾格；增长时改为用 BFS 统计移动后的可达自由格，要求足以容纳增长后的蛇身（另留 2 格机动余量）。这修掉了「蛇身稍长就因到不了旧尾而拒绝吃食物」的回归。无路可走时选空位最多的安全方向绕行。
- 底栏实时显示 `AI 算法 / 状态（跟随路径/重新规划/受阻绕行）/ 路径长度 / 探索节点 / 重规划次数`；演示模式叠加搜索格、规划路径与目标圈。
- **游戏中按 `F1` 或 `Tab` 可随时关闭 AI 并接管，再按一次恢复上次的 AI 类型**（AI 自动 / AI 演示）。
- 录像按逻辑步记录 `{"frame": n, "action": "UP"}`，连同 seed、配置与规则版本（`RULE_VERSION = "2.3"`）存入 SQLite `replays` 表。食物候选使用稳定排序，回放可做到得分、步数、蛇身与食物位置完全一致。
- **规则版本历史**：v2.2 变更了生存模式收缩、护盾与连击规则；**v2.3 又统一了护盾逃生时的食物/道具结算、改写了 AI 增长安全评估与策略权重**，故提升至 2.3。v2.2 及更早的录像因规则版本不符会被拒绝回放（游戏内提示），不会错位重放。
- **录像可靠性**：加载时校验 `rule_version`，版本不符拒绝回放；`action` 序列超过 `MAX_ACTIONS=20000` 的录像标记为「不完整」并拒绝播放（列表中标红且提示「录像不完整，无法播放」）。重开/返回菜单会丢弃未完成的录像。
- **回放结果校验**：回放结束时比对最终得分、步数与结束状态，界面提示「回放验证成功 / 回放结果与原局不一致」。
- **回放控制**：回放中 `←` 单步推进（**须先暂停**，否则提示先暂停）、`→` 切换快进（1x/4x）、`Enter`/`空格` 暂停继续；录像列表用 `Delete` 删除选中项。

### 排行榜、成就与皮肤

- SQLite 替代内存/JSON 保存成绩：`player_records(id, player_name, score, duration, game_mode, control_mode, created_at)`；另有 `achievements`、`stats`、`replays` 表。旧的 `snake_data.json` 成绩会自动迁移；旧库缺列时自动 `ALTER TABLE` 补列，不破坏既有数据。
- **排行榜按 `control_mode` 隔离**：AI / 演示成绩单独存储，不会污染玩家榜；旧记录默认归为 `player`。
- **中途切换控制方式记为 `mixed`**：游戏内按 `F1`/`Tab` 切换AI与玩家时，录像器记录实际用过的所有方式，两种都出现过则单独存入混合榜，不会混入玩家榜或纯 AI 榜。排行榜页面可用 `←`/`→` 或鼠标按钮在 **玩家 / AI / 演示 / 混合** 之间筛选；结算界面的「最高纪录」也按本局实际记录类型查询。
- 六项成就：第一次吃食物、首次 100 分、蛇长 50 节、经典 500 分、**连续吃 10 个食物**（`combo_10` 用真实连击判定）、限时模式零死亡通关。成就页对未解锁项显示达成条件与解锁进度。
- 累计局数、累计食物、最佳分数、最佳生存时间、平均分统计；排行榜显示玩家名，设置中可编辑玩家名（最多 12 字符）。
- **统计口径**：`games_played` 等统计从「启用 SQLite 的新局」开始累计；由旧 `snake_data.json` 迁移来的历史成绩只有榜单记录、不含历史对局统计，因此可能出现「榜单有多条成绩但 `games_played` 较小」的情况，这是口径差异而非数据损坏。
- 六套皮肤同时切换蛇身、食物与棋盘配色；设置中可关闭粒子特效或开启「减少动态效果」。

### 画面、音效与工程

- 蛇身插值与转向弹性、对象池粒子、动态环境光、扩散环与危险区遮罩缓存、分数动画、速度条高亮、屏幕震动与死亡渐隐。
- 程序化合成音效，无需音频文件；`M` 键随时静音；`master_volume × sfx_volume²` 总线增益，起音/收音包络防爆音，触发带节流。
- 单文件分层：`Config` → 规则层（`Direction / Snake / SnakeGame / Food / PowerUp / EffectManager / PathFinder / AiController`）→ 数据层（`SqliteStore / Leaderboard / AchievementSystem / SettingsStore / ReplayStore`）→ 音频层 `Sfx` → 渲染/UI 层 → 驱动层 `main`。**规则层不依赖 pygame**，可在无窗口环境下直接做逻辑测试。
- 60 FPS 单一循环：排空事件 → 钳制 dt → 固定步长推进 → 绘制 → 一次 `flip()`；单帧最多补跑若干步防止追帧「死亡螺旋」。

## ⌨️ 操作说明

| 场景 | 按键 | 作用 |
| --- | --- | --- |
| 游戏中（玩家控制） | 方向键 / WASD | 转向；键位方案可在设置中改为仅 WASD 或 IJKL |
| 游戏中 | `F1` / `Tab` | 切换 AI 自动寻路 ↔ 玩家控制；两种都用过时本局记为 `mixed` |
| 游戏中 | `ESC` / `P` | 暂停 |
| 暂停界面 | `ESC` | 继续游戏；界面另有「重新开始 / 返回菜单」按钮 |
| 菜单 / 各界面 | `↑` `↓` 或 `W` `S` | 选择项；鼠标也可直接点击 |
| 菜单 / 各界面 | `Enter` / `空格` | 确认 |
| 设置界面 | `←` `→` 或 `A` `D` | 调整当前数值项（含寻路算法 / AI 策略） |
| 录像列表 | `Delete` / `Backspace` | 删除选中的录像 |
| 排行榜界面 | `←` / `→` | 切换玩家 / AI / 演示 / 混合榜 |
| 录像回放中 | `←` / `→` | 单步推进（需先暂停）/ 切换快进（1x↔4x） |
| 录像回放中 | `Enter` / `空格` | 暂停 / 继续回放 |
| 任意时刻 | `M` | 音效开 / 关 |
| 设置-控制页 | `Enter` | 进入/结束玩家名编辑 |

所有菜单与按钮均支持鼠标点击；按 `ESC` 从子界面返回上一级。

## 💾 存档与数据位置

- 源码运行：保存在 `snake.py` 同目录。
- 打包运行：保存在 `NeonSnake.exe` 同目录；若该目录不可写（如 Program Files），自动回退到 `%APPDATA%\NeonSnake`。
- 涉及文件：`snake.db`（成绩 / 成就 / 统计 / 录像）、`snake_settings.json`（设置）、`logs/error.log`（数据库与存档异常日志）。
- 换电脑时复制这两个文件即可带走进度。**这些文件含个人数据，已加入 `.gitignore`，不会提交到仓库。**

## 🧪 无头自检与启动参数

```bash
# Linux / macOS / Git Bash
SDL_VIDEODRIVER=dummy SDL_AUDIODRIVER=dummy python snake.py --frames 120 --state playing --shot frame.png
```

```powershell
# Windows PowerShell
$env:SDL_VIDEODRIVER="dummy"; $env:SDL_AUDIODRIVER="dummy"; python snake.py --frames 120 --state playing --shot frame.png
```

成功时输出 `RUN OK frames=120`。常用参数：

| 参数 | 作用 |
| --- | --- |
| `--frames N` | 运行 N 帧后退出；`--shot FILE` 保存最后一帧 PNG（需配合正数 `--frames`） |
| `--state NAME` | 直接显示指定界面：`menu / modes / settings / leaderboard / achievements / skins / replay / playing / paused / gameover` |
| `--ai` | 以 AI 自动模式启动 |
| `--demo` | 以 AI 演示模式启动（显示搜索过程） |
| `--replay N` | 播放指定 ID 的录像；`N=0` 播放最新一条 |

无参数启动为常规玩家控制模式。

### 回归测试

项目自带无头测试（标准库 `unittest`，无需 pytest），覆盖生存模式空闲格不变量、设置左右键、录像版本校验与截断、护盾无敌、AI 尾格判断与路径缓存、排行榜隔离、UI 边界，以及本次修复的 AI 增长安全评估 / 护盾逃生拾取 / 四档策略分化 / mixed 控制模式 / 设置非法值校验（`tests/test_v22_regressions.py`）：

```bash
python -m unittest discover -s tests -v
```

全部通过时末尾显示 `OK`。测试使用临时数据库，不改动真实存档。

## 📦 打包 exe

```bash
pip install pyinstaller
python -m PyInstaller --onefile --windowed --clean --noconfirm --name NeonSnake snake.py
```

产物在 `dist/NeonSnake.exe`。与 `README.txt` 一起压缩成 `NeonSnake-免Python运行包.zip` 即可发送给朋友。`dist/`、`build/` 与 zip 为本地构建产物，已加入 `.gitignore`；通用的 `*.spec` 被忽略，但本项目专用的 `NeonSnake.spec` 通过 `!NeonSnake.spec` 例外纳入版本控制，方便复现打包。

## ⚠️ 必要注意事项

- **字体**：刻意不使用 `pygame.font.match_font()` / `SysFont()`。pygame 2.6.1 在 Windows 上会扫描注册表字体项，`sysfont.py` 假定其值为字符串，遇到 REG_DWORD 会抛 `TypeError`。代码改为按字体文件路径加载（`_font_directories()` + `FONT_FILENAMES`），全部找不到时回退 pygame 自带字体——中文可能显示为方块，但不会崩溃。
- **音效**：全部程序化合成，无外部音频资源；无音频设备/远程桌面时自动禁用，不影响游戏。
- **SQLite**：需要对存档目录有写权限；若不可写会自动回退到用户目录，排行榜仍可用。启动时做 `PRAGMA integrity_check`；查询/写入失败会写入 `logs/error.log` 并在游戏内提示，不再静默吞掉异常。
- **设置的健壮性**：加载时逐字段做类型与范围校验（`master_volume` / `sfx_volume` 0–1，难度/键位/分辨率/AI 档位/回放速度均在合法集合内），非法值回退默认并写回文件，避免损坏的 JSON 导致 `IndexError`。
- **回放确定性**：依赖随机种子、稳定候选排序与规则版本号；游戏逻辑变更后应提升 `RULE_VERSION`（当前为 2.3），v2.2 及更早的录像会被拒绝回放。
- **结算统计口径**：「平均速度」按 `总步数 ÷ 总时长` 计算，不是结束瞬间的当前速度；旧版 JSON 迁移只导入榜单成绩，不推算历史局数。
- **逻辑测试**：未安装 pygame 时仍可 `import snake` 测试规则层，但运行窗口必须安装 pygame。
- 运行 `python -m unittest discover -s tests -v` 做回归自检；测试不依赖真实存档。
