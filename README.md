# game-art-forge

游戏美术总控：从游戏内容自动推导美术方向，产出 Godot 主题与界面规格，跑工程闸门；
需要贴图质感时统御 [`game-asset-forge`](../game-asset-forge) 生成素材。

V1.0.0 · 2026-12-07

## 它解决什么

一个 Godot 游戏要做到「整套美术是一套东西」，过去需要人写 `design/ui-spec.json`、
人手挑 6 个 UI 令牌、手算组件尺寸、手动跑三个闸门。12 个存量游戏里 **0 个有 ui-spec、
0 个有 theme.tres**——不是不想做，是每次都要手写一遍。

这个技能把那一步变成一条命令：

```bash
python3 scripts/art_forge_cli.py all --game-dir /path/to/game --write
```

幂等。连跑两轮 `design/ui-spec.json` 的 sha256 不变。

## 与 game-asset-forge 的关系

```
game-art-forge   美术总监：决定画什么、什么颜色、多大、合不合规
      │
      │ subprocess + 退出码契约
      ▼
game-asset-forge 工厂：真的去 ComfyUI 烧图、过素材闸门、出审图页
```

**为什么是子进程而不是 import**：`game-asset-forge` 是独立 git 仓，有自己的
`runtime.json`、状态机与 `12 RUNNING_IN_BG` 异步执行契约。import 它的内部模块
会把两层焊死，也绕过了它已经公布的接口。

## 阶段

| 阶段 | 输入 | 输出 | 需要 Godot |
|---|---|---|---|
| `derive` | game.json / art-contract / blueprint / asset-spec / .tscn / .gd | `design/art-brief.json` | 否 |
| `spec` | art-brief | `design/ui-spec.json` → `assets/ui/ui-plan.json` | 否 |
| `theme` | ui-plan | `ui/theme.tres` + `ui/theme.manifest.json` | 否 |
| `screen` | ui-plan + brief | `design/ui-screens.json` + `scenes/ui/*.tscn` | 生成否 / 闸门**是** |
| `wire` | texture | 九宫格贴图（--textured 时） |
| theme | `project.godot` 的 `[gui] theme/custom` | 否 |
| `fit` | Godot 实测最小尺寸 | 回填 `design/ui-spec.json` | **是** |
| `selfcheck` | art-brief | 令牌对比度 / 可点面积报告 | 否 |
| `gate` | theme + 贴图 | ui_gate + ui_audit 结论 | 部分是 |
| `assets` | art-brief | forge brief + `forge init` 校验（`--dispatch` 才烧图） | 否 |
| `land` | forge `dist/manifest.json` | `assets/sprites/*.png` + `assets/asset-manifest.json`（幂等） | 否 |
| `survey` | 一个 games 目录 | 每个游戏的缺口表 | 否 |
| `review` | 一个 games 目录 | 每轮推进一个游戏 + 状态账本 | 部分是 |

## 关键实现约束（都是踩过的坑）

### 1. 参考分辨率必须读 `project.godot`

实测 12 个游戏里 `360×640` 竖屏与 `1280×720` 横屏混杂。按画风名猜分辨率，
整套 UI 布局会差一个数量级。

### 2. 字号按参考分辨率缩放

1080p 的 36/72/28 只是锚点。把 36px 抄到 360×640 竖屏，Godot 实测按钮最小宽 200px，
固定宽 137px → 文本溢出（U10 HARD）。

### 3. 角色色必须中性

`bg` / `panel` / `text` 是承载内容的表面，饱和度留给 `accent` / `danger` / `ok`。
不这么做，会从调色板里挑出紫色当面板、荧光绿当正文（实测 `probe-ld` 的
`['#6EE7A8','#3FB37A','#E67E22','#F1C40F','#3D4A6B','#9AA7C7']` 全是高饱和色）。

### 4. 闭环回填的两条硬约束

`fit` 读 Godot 实测的 `min` 尺寸回填几何，必须：

- **只增不减**：`art_spec` 生成时对既有尺寸取 `max(推导值, 既有值)`。
  否则每次重新推导都把放大过的尺寸压回去，第二轮又开始「需要放大」。
- **不加 padding**：audit 的 `min` 是 `max(控件当前尺寸, 内容最小尺寸)`。
  在它上面再加余量，下次量出来又更大——实测 231→235→239 无限膨胀。

### 5. 显式艺术契约不被篡改

`art-contract.ui_theme` 声明了 6 个令牌就原样使用。对比度不达标只记 `warnings`，
不替人改艺术契约。

### 6. Godot 单实例锁

机器级只能跑一个 Godot（`vendor/godot_lock.py`）。锁被别的进程占着时
退避重试 8 次 × 5 秒，仍占用才报 `ENV_GAP(40)`——不把别人的锁当成自己的失败。

## 退出码

| 码 | 含义 | 能当成功吗 |
|---|---|---|
| 0 | PASS | 能 |
| 1 | STALE | 不能（重跑 theme） |
| 10 | PASS_WITH_WARN | 能，warnings 进报告 |
| 20 | INPUT_ERROR | 不能 |
| 30 | HARD_FAIL | 不能 |
| 40 | ENV_GAP | 不能 |

## 验收

```bash
python3 tests/test_art_derive.py      # RESULT: PASS（18 组）
python3 -m pytest tests/ -q           # 12 passed
```

真实项目端到端（2026-12-07 实测）：

| 游戏 | 参考分辨率 | 结果 |
|---|---|---|
| zombie-nightwatch | 360×640 | PASS（首轮放大 6 组件，第二/三轮无改动） |
| merge-watermelon | 360×640 | PASS |
| math-gate-runner | 1280×720 | PASS |
| afterlight-survival | 1280×720 | ENV_GAP（`engine_version=4.6.3`，本机只装 4.4.1） |

## 素材阶段

`art_assets.py` 把 art-brief 翻译成 forge brief：kind 映射（9 个别名 → 5 个 forge kind）、
只补磁盘上没有的、`display_size` 按参考分辨率推、`style_anchor` 取游戏自己的风格名 + 描边。

```bash
python3 scripts/art_forge_cli.py assets --game-dir .            # 只校验
python3 scripts/art_forge_cli.py assets --game-dir . --write --dispatch   # 真烧图
```

**默认不烧图**。**自动 desc 很薄**（`tower-gun` → `tower gun`），每条标 `auto_desc: true`，
用 `--desc-file` 补人工描述。

实测 afterlight-survival：声明 9 件、磁盘 0 件 → 9 件待补，`forge init` 校验 rc=0。

## 长期复查

```bash
python3 scripts/art_review.py --games-dir /path/to/games --rounds 3
```

每轮挑一个游戏跑完整流程并记账，状态落 `<games-dir>/.art-forge-state.json`。
完成判定：`art-brief.json` + `ui-spec.json` + `theme.tres` 三件齐，且闸门 rc ∈ {0,10}。
背景贴图缺失记缺口但不阻断——补素材要烧算力，人决定。

2026-12-07 实测（3 个游戏的副本）：3 轮 3/3 完成，剩余缺口只有「无背景贴图」。

## 已知边界

- **不生成贴图 UI**：默认 `backend=procedural`（StyleBoxFlat，零九宫格拉伸风险）。
  切 `texture` 需要 `game-asset-forge` 扩 UI 组件类 kind——**尚未实现**。
- **不生成 `.tscn` 界面**：当前只产出规格与主题。
- **不做像素级水印擦除**：只做 PNG 元数据块剥离（`tEXt`/`iTXt`/`zTXt`/`eXIf`）。
- **不判审美**：闸门只判工程事实，不出质量分。画风统一、好不好看只能人看。

## 自研留痕（现成优先）

调研过的候选与自己写的理由：

| 环节 | 现成方案 | 结论 |
|---|---|---|
| 九宫格生成器 | `slheavner/rounded-rect-9patch`（MIT，14★）、`vindolin/ninepatch`（MIT，22★）、`rokucommunity/ninepatcher`（MIT，4★） | 没有一个同时满足「商用许可 + 近两年维护 + 500★」；且 **StyleBoxFlat 可完全替代贴图九宫格**，直接绕开 |
| 设计令牌格式 | W3C DTCG + `style-dictionary`（4927★，Apache-2.0，活跃） | 引入 Node 工具链只为一个 JSON → JSON 的转换，不划算；令牌结构对齐 DTCG 命名（`bg/panel/text/accent/danger/ok`），将来可换 |
| 颜色/对比度 | 自己写 30 行（`vendor/art_core.py`） | 纯胶水（WCAG 公式是规范原文），免检 |
| 主题生成 | Godot `Theme` + `StyleBoxFlat` | 官方能力，直接用 |
| Godot 启动/锁/导入 | `games/_tools/godot.sh` 等 4 个文件 | 直接拷入 `vendor/`（引擎级管道，换项目也要有） |
| 素材生成 | `game-asset-forge` | 直接统御 |
