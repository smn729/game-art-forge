---
name: game-art-forge
description: 游戏美术总控技能——从游戏主题与内容自动推导美术方向（风格/调色板/UI 令牌/组件集/界面清单），生成 Godot 主题与界面规格，跑静态与运行时双闸门；需要贴图质感时统御 game-asset-forge 生成角色/物件/特效/背景/精灵表/分层塔。触发词：自动设计游戏UI、游戏美术流水线、统一游戏画风、生成整套UI主题、美术方向推导、游戏美术缺口、批量优化游戏美术、美术总控、art forge。
---

# game-art-forge

**V1.0.0（2026-12-07 首版）** — 游戏美术的**总监层**，与 `game-asset-forge`（**工厂层**）是上下游关系：

```
game-art-forge（本项目）
  ├─ derive   游戏内容  ──→ design/art-brief.json      美术总纲（风格/令牌/组件/素材缺口）
  ├─ spec     art-brief ──→ design/ui-spec.json         UI 规格（可人工编辑）
  ├─ theme    ui-spec   ──→ ui/theme.tres               Godot 主题（字节确定）
  ├─ fit      Godot 实测 → design/ui-spec.json          按实际文本宽度回填几何（闭环）
  ├─ screen   ui-plan  ──→ design/ui-screens.json + scenes/ui/*.tscn   界面结构
  ├─ wire     theme     ──→ project.godot [gui] theme/custom          接进游戏
  ├─ gate     贴图 + 实测 → rc 0/10/30/40               静态门 + 运行时门
  ├─ assets   art-brief ──→ forge brief ──→ 校验 ──→（显式 --dispatch）烧图
  ├─ land     forge dist ──→ assets/sprites/*.png + asset-manifest.json（幂等）
  └─ review   多游戏批量 ──→ 每轮挑一个量缺口、自动补齐、记账   （长期复查任务）
```

**为什么是一个技能而不是两个**：UI 与游戏资源共用同一份输入（`design/art-contract.json` 的 palette、
`assets/asset-spec.json` 的风格声明、玩法内容）与同一个目标（整个游戏看起来是一套东西）。
拆成两个技能，推导层会各写一份并逐渐漂移。

**为什么不直接复用游戏仓的 `_tools/ui_*.py`**：那批文件从来不是通用件（路径写死 `_tools/`、
依赖 `design_materialize` / `asset_style` / `asset_gate`）。本技能把其中的**纯函数**下放到
`vendor/art_core.py`，把 4 个 Godot 运行时助手放进 `vendor/`，使技能可搬到任何 Godot 项目。
重的素材生成链路不复刻，走 `game-asset-forge` 子进程。

## 0. 开工前必须确认的三件事

1. **这个项目是不是 Godot 4.4.1 / 4.6.3**。`vendor/godot.sh` 只支持这两个版本；其他版本
   需要扩展 `vendor/engine_version.py` 的 `SUPPORTED`，否则 `gate` 直接 ENV_GAP(40)。
2. **参考分辨率**。以 `project.godot` 的 `display/window/size/viewport_*` 为准，**不要猜**。
   实测同一批游戏里 360×640 竖屏与 1280×720 横屏混杂，猜错会让整套 UI 布局差一个量级。
3. **有没有美术契约**。`design/art-contract.json`（首选）→ `design/blueprint.json#art_direction`
   → `assets/asset-spec.json#style`。三者都没有时会用兜底中性调色板并在 `warnings` 里明说，
   不会假装这个游戏有美术方向。

## 1. 用法

```bash
SK=~/.agents/skills/game-art-forge

# 单游戏全流程（写设计文件 + 跑闭环回填 + 双闸门）
python3 $SK/scripts/art_forge_cli.py all --game-dir /path/to/game --write

# 分步
python3 $SK/scripts/art_forge_cli.py derive    --game-dir . --write
python3 $SK/scripts/art_forge_cli.py spec      --game-dir . --write
python3 $SK/scripts/art_forge_cli.py theme     --game-dir .
python3 $SK/scripts/art_forge_cli.py fit       --game-dir . --write
python3 $SK/scripts/art_forge_cli.py selfcheck --game-dir .   # 无 Godot 也能跑
python3 $SK/scripts/art_forge_cli.py screen    --game-dir . --write           # 推导界面 + 生成 .tscn
python3 $SK/scripts/art_forge_cli.py screen    --game-dir . --write --with-gate   # 再让 Godot 真加载
python3 $SK/scripts/art_forge_cli.py wire      --game-dir . --write           # 接进 project.godot
python3 $SK/scripts/art_forge_cli.py gate      --game-dir .

# 批量看缺口
python3 $SK/scripts/art_forge_cli.py survey --games-dir /path/to/games
```

`--write` 是**唯一**会改文件的开关；不加就是只读预览。`all` 不带 `--write` 时
只跑到能跑的地方，不会偷偷写规格。

## 2. 退出码（本层）

| 码 | 含义 | 下一步 |
|---|---|---|
| 0 | PASS | 进下游 |
| 1 | STALE（plan/theme 与上游不一致） | 重跑 theme |
| 10 | PASS_WITH_WARN | 可交付，warnings 进报告 |
| 20 | INPUT_ERROR（参数/缺文件） | 修参数 |
| 30 | HARD_FAIL（工程事实不达标） | 看问题清单 |
| 40 | ENV_GAP（缺 Godot 二进制 / 拿不到实测） | 装引擎或延后 |

**只有 0 与 10 能当成功**。其余一律不得上报「已完成」。

## 2.5 素材阶段（`art_assets.py`）

`art-brief` 只记录「声明了哪些资产、磁盘上还缺哪些」；素材阶段把它翻译成 forge 能吃的
`{id, kind, desc, display_size}`，交 `forge_cli.py init` 做**真实校验**（不调 ComfyUI）。

```bash
python3 $SK/scripts/art_forge_cli.py assets --game-dir .            # 只产出 brief + 校验
python3 $SK/scripts/art_forge_cli.py assets --game-dir . --write    # 写 design/asset-forge-brief.json
python3 $SK/scripts/art_forge_cli.py assets --game-dir . --write --dispatch   # 真的烧图
python3 $SK/scripts/art_forge_cli.py assets --game-dir . --desc-file desc.json
```

**三条不掩盖的边界**：

1. **默认不烧图**。没有 `--dispatch` 就只做 brief 构建与 `forge init` 校验。
   生图/视频是重活，必须显式授权。
2. **自动 desc 是薄弱的**。从 id 生成的 `desc`（`tower-gun` → `tower gun`）只能让 forge 走通
   校验，不构成美术描述。每条自动 desc 都带 `"auto_desc": true`，brief 顶层也列
   `requires_human_desc`，用 `--desc-file` 覆盖后该条不再标 auto。
   **不写「描述已生成」这种话**——它没有。

3. **已在磁盘上的资产不重烧**：`art-brief.assets.on_disk` 里有的直接跳过，
   跳过项记进诊断，不静默丢。

实测（afterlight-survival）：声明 9 件、磁盘 0 件 → 9 件待补，`forge init` 校验 rc=0。


## 2.6 界面结构（`art_screen.py`）

产物两份：`design/ui-screens.json`（可读、可改、可门禁）与 `scenes/ui/*.tscn`（Godot 真加载）。
JSON 是 source of truth，`.tscn` 由它确定性生成——同一个 JSON 必出同一份字节。

**建哪些界面，由证据决定，不靠猜**（`main` 恒定，其余按信号）：

| 界面 | 触发证据 | 结构 |
|---|---|---|
| `main` | 恒定 | Control → CenterContainer → VBox（标题 + 主按钮 + 次按钮） |
| `hud` | 源码出现 score/gold/coin/hp/health/分数/金币/生命 | CanvasLayer(1) → 左上 MarginContainer → 记分 + 血条 |
| `pause` | 源码出现 pause/暂停 | CanvasLayer(10)，默认隐藏，PanelContainer 背板 |
| `gameover` | 源码出现 gameover/death/dead/lose/失败/死亡/结算 | CanvasLayer(11)，默认隐藏，PanelContainer 背板 |

**为什么要扫 `.gd` 源码**：资产 id 与文件名不够。实测 `zombie-nightwatch` 的资产 id 只有
`tower-*-sheet` / `zombie-*-sheet`，真正的 score/pause/gameover 全在 `scripts/main.gd` 里；
只扫文件名的版本给它只建了 `main`，扫源码后正确建出 4 个界面。
扫描有界：跳 `addons`/`.godot`，最多 120 个文件、400KB，`str.count()` 计数（零正则）。

**主题接线的硬约束**：节点必须写 `theme_type_variation = &"Ui<ComponentId>"`，
名字由 `ui_theme_build.pascal_id()` 推导（`button.primary` → `UiButtonPrimary`）。
写错或漏写 → Godot **静默回落**基础类，配色全错且不报错。
所以闸门不只做静态检查，还会让 Godot 真的 `ResourceLoader.load` + `instantiate`，
再用 `Theme.get_type_variation_base()` 逐个验证变体是否注册——`bad_variants` 非空即 HARD。

**布局用容器不用坐标**：`CenterContainer` / `VBoxContainer` / `MarginContainer` 天生不会重叠，
因此不需要在闸门里做几何相交检测（手算坐标那套最容易出重叠与越界）。

**自指防护**：本技能生成的 `.tscn` 会被 `art_derive._find_tscn` 当成「已有界面」读回，
导致每跑一次推导结果都变。修法是在 `scenes/ui/` 放标记文件 `.art-forge-generated`，
`art_derive` 遇到标记目录直接不深入。实测二次跑 shasum 与 mtime 全不变。

结构闸门 S1–S4（`gate_screens`，纯 Python）：

| 编号 | 判据 |
|---|---|
| S1 | 至少有一个界面，且每个界面至少有一个节点 |
| S2 | 根节点 ∈ {Control, CanvasLayer}；节点类型在 Godot Control 白名单内 |
| S3 | 引用的组件必须在 plan 里存在，其变体名必须在 plan 注册 |
| S4 | 可交互节点高度 ≥ `min_target_px`（触控可用性，工程事实） |


## 2.7 接进游戏（`art_wire.py`）

**为什么必须有这一步**：实测 games 仓 14 个目标**没有一个**在 `project.godot` 设过
`gui/theme/custom`。不接这一步，`theme.tres` 就是一堆没人引用的死文件，对画面零影响。

`art_wire.py` 只在 `project.godot` 的 `[gui]` 段写一行：

```ini
[gui]
theme/custom="res://ui/theme.tres"
```

**只动这一行**——先读全文、按 `[section]` 切块、只改目标键，其余字节原样保留。
这样 git diff 里永远只有那一行，不会把 Godot 自己重排过的整份文件差异带进来。幂等：
第二次跑 `changed=False`，文件一个字节都不动。

接线生效的实测证据（zombie-nightwatch 360×640 副本，`--headless --script theme_probe.gd`）：

| | 未接线 | 已接线 |
|---|---|---|
| `ThemeDB.get_project_theme()` | null | 有 |
| 裸 `Label.new()` 的 font_size | 16 | 21（按 360/1080 缩放后的 body） |
| `UiButtonPrimary` normal 底色 | — | `#ffc93c`（= accent 令牌） |
| `UiLabelTitle` font_color | — | `#ffffff`（= text 令牌） |

**注意影响面**：设了项目主题后，游戏里**所有** Control 都会吃到
`default_font`（NotoSansSC）与 `default_font_size`，字号可能比引擎默认 16 大。
这是有意的统一，但也意味着**必须跑一次截图回归**才能判断布局有没有被顶破。
无视觉能力时把截图路径交给人工确认，不要自称已目视通过。

## 2.8 落进游戏仓（art_land.py）

forge 的交付物是 `<批次>/dist/{assets/*.png, manifest.json}`——它只保证「图被批准、双哈希自洽」。
游戏真正吃的是 `assets/sprites/<id>.png` 加 `assets/asset-manifest.json` 里的登记项
（`test/art_test.gd` 就是照这份清单逐个 `ResourceLoader.exists` 的）。两张清单字段不同，
中间不转一次，图永远停在 dist，游戏里什么都不会变。

本阶段只做**清单翻译 + 调用**：把 dist 清单翻成 `assets.py adopt` 认得的 `assets[]`，
写到 `assets/_forge-staging/asset-manifest.json`，再调 `games/_tools/assets.py adopt`。
算 sha256/bytes、按 type 选目录、按 sha 去重、维护 `plan_sha256` 全在那边——不复制一遍逻辑，
它改规则我们跟着改，永远只有一份真相。

**幂等**：先比「id + sha256 是否都已在清单里」，是就不跑 adopt（adopt 会无条件 copy2 并刷
`updated_at`/`added_at`，跑了 mtime 必变）；真的需要写时，写后把时间戳之外完全相同的情况
还原成旧字节。实测二跑清单 sha 与 mtime 都不变。

```bash
python3 scripts/art_land.py --game-dir <游戏> --write
python3 scripts/art_forge_cli.py land --game-dir <游戏> --write
```

`all` 里只有在 `assets/_forge-batches/dist/manifest.json` 存在时才跑 land，没有就打印
「本仓还没有 forge 产物」跳过，不把这个可选阶段算进退出码。

### 2.9 没声明背景就自己补一张

asset-spec 里没有 `background`、磁盘上也没有背景图时，`derive` 会补一条 `bg-main`（写进
`design/art-brief.json` 的 `assets.derived`，并在 warnings 里留痕）。理由是你的边界：
整个游戏美术都由这条流水线负责，没声明不等于不需要。

`desc` 是确定性拼的，第一版只写 `full-screen game background`，生成出来是「一个人站在房间中央」，
压根不是背景 —— 所以至少要显式写空场景。但**否定词不稳**：实测堆了
`no text, no letters, no numbers, no signage` 之后，模型照样在暗底上画了「57 HORANVIK」大字；
换成正面具体描述（`empty distant city skyline at night, layered building silhouettes fading into haze,
wide establishing shot`）一次就对了。

经验：**先给具体空场景，再补否定**；游戏名不要写进 desc（写进去更容易被画成标题字）。
一条背景打回两三轮是正常的，别指望第一版就过。

已经声明了背景的游戏不会被补（`declared_by_kind` 里有 `background` 就跳过），
所以这是「兜底」，不会覆盖任何人的美术决定。

### 2.7.1 玩法元数据要进 brief

`game.json` 的 `genre` / `tags` / `name` / `purpose` 是最直接的界面线索，但旧版只在内部
`haystack` 里用、**没写进 brief**，于是 `art_screen` 拿不到——一个「合成类」游戏只能建出
`main` 一个界面（hud / pause / gameover 全靠扫 `.gd` 关键词，骨架期没有代码可扫）。

现在 brief 顶层有 `game` 段：

```json
"game": {"genre": "puzzle", "tags": ["合成", "分数", "生命"], "name": "…", "purpose": "…", "stage": "…"}
```

`art_screen._signals()` 会把这些拼进搜索文本。实测 bare2（只有 game.json、无 `.gd`）：
加 `tags: ["合成","分数","生命"]` 后建出 `main + hud`；旧版只有 `main`。

**注意**：12 个真游戏的 `game.json` 目前**都没有** `genre`/`tags` 字段，所以对它们这条链路
仍然只能靠扫 `.gd`——要享受它得先补元数据。

### 2.8.1 没有中文字体就早停

字体是主题的硬前置：没有它 `default_font` 为空、`ui_audit` 必判 HARD。旧行为是
**跑完 derive/spec/texture/theme/fit/screen/wire 六个阶段后才在最后一步炸**。

现在 `art_derive` 扫不到 `assets/fonts/*.otf` 就写一条 warning，`art_forge_cli all`
看到它立刻停下并打印修法：

```
derive: 缺中文字体，停止（主题的 default_font 会是空的）
修法：cp _tools/fonts/NotoSansSC-Regular.otf <游戏>/assets/fonts/
```

实测：空白游戏（只有 `project.godot` + `game.json`）→ derive 点名 → 停 → 补字体后
`all` 全 PASS_WITH_WARN。省掉一整轮白跑。

### 2.8.2 没有任何美术声明时，从素材取色

游戏既无 `art-contract`、又无 `blueprint.art_direction`、又无 `asset-spec.style` 时，旧版直接套
中性兜底调色板 —— 于是做出「近黑 UI 压在暖奶油背景上」这种割裂感。i-am-rich-and-good 实测：
UI `bg` 亮度 **0.007**，而它自己的背景主色 `#E9B289` 亮度 **0.51**，差 73 倍。

现在最后一道是从**已有素材**取色（`art_core.sample_palette_from_assets`）：

| 规则 | 值 |
|---|---|
| 扫哪些目录 | `assets/backgrounds`（优先）、`assets/sprites` |
| 每张图 | 缩到 64×64，只统计 `alpha ≥ 200` 的像素 |
| 量化 | PIL `MEDIANCUT`，8 色，文件按路径排序 → 同仓两次结果完全一致 |
| 来源标注 | `source="assets-sampled"`，`palette.origin` 保持 `derived.palette`，并写一条 warning |

**显式声明永远优先**：这条只在三处声明都没有时才生效，不会覆盖人的美术决定（T55 有断言）。

实测效果：6 个令牌到画面色的平均距离 **54.6 → 36.2**（`bg` 从 71.5 降到 0.0，即直接取自画面）。

### 2.8.3 panel 必须取低彩度暗色（排序 bug）

`derive_tokens` 给 panel 算的排序键是 `(彩度, |亮度-bg|, hex)`，但 `candidates.sort()` 只写在
「主路径没找到候选」的回退分支里 —— **主路径算出了键却从不排序**，panel 实际按调色板顺序取
第一张暗色，「低彩度优先」形同虚设。

后果（i-am-rich 实测）：取到饱和红 `#B22720` → 压成玫瑰灰 `#805452`（太亮）→ `danger` 被 WCAG
对比度校正一路压到近黑 `#280000`。修好排序后 panel=`#465273`（中性暗蓝）、danger=`#FF837C`。

### 2.8.4 流水线中间产物不得进导出包

`game-asset-forge` 的批次目录（`assets/_forge-batches/` —— raw/staged/dist 三份同图副本）、
审图页（`reports/*.html`，最大见过 8.7MB）、生图参考图（`assets/refs/`）、规格
（`assets/ui/ui-plan.json`）都躺在 `res://` 下，而 `export_presets.cfg` 的 `exclude_filter`
**默认是空的** —— 它们被原样打进 web 包。

```bash
python3 scripts/art_forge_cli.py export --game-dir <游戏> --write   # 已并入 all
```

只增不减：保留各游戏已有过滤项（如 `zombie-nightwatch` 的 `addons/gdUnit4/*,test/*`），
只把本流水线的 5 项并进去；多 preset 逐段处理；不动 `encryption_exclude_filters`；幂等。

实测包体：`afterlight-survival` **20.0MB → 4.0MB（-80%）**、`stack-runner` **6.4 → 1.0MB（-84%）**、
`hop-runner` **4.2 → 1.0MB（-77%）**、`zombie-nightwatch` **42.6 → 28.8MB（-32%）**。
重建后 hop/stack/zombie e2e **8/8 通过**，afterlight 渲染正常。

### 2.9.0 style_anchor 要把 spec 写了的画风都翻出来

出图模型靠 `style_anchor` 一句约束画风。旧版只读 `name` + `outline`，于是
dodge-runner / neon-breaker 这种**只写 palette/outline/shading/light、没写 name** 的 spec
只拼出一句「描边 #0B1020」——没有任何画风信息。

现在读六个字段：

| 字段 | 例子 |
|---|---|
| `name` | 粗墨线末日美漫（Pulp Comic） |
| `shading` | `flat`→扁平色块、`cel`→赛璐璐分色、`gradient`→渐变、`painted`→厚涂；**不在词表里就原样用** |
| `light.direction` | `none`→无写实光照、`top`→顶部主光、`topleft`→左上主光 |
| `outline_color` / `outline_weight_pct` | 描边 #111116 4.0% |
| `pixel_art` | 像素风 |

两条约束：`name` 里已经写过的事实不重复；一个字段都没有时返回空串（不编造风格）。

### 2.9.1 spec 里写着的人话别丢

`asset-spec.json` 的每条资产除了尺寸，常带着作者写的描述字段：`shape` / `note` / `desc`。
推导层要原样带出去当出图描述，优先级：

```
--desc-file（人现场写的） > 推导层 derived（背景等自动拼的） > spec 的 desc/shape/note > id 拼词（标 auto_desc）
```

**2026-12-08 实测**：merge-watermelon 的 spec 每条都有 `"shape": "grape 扁平矢量水果"`，
但推导层只透传 `type/display_size/frame_size/animation`，13 件资产全被判成「空 desc」，
下游只能拿 id 拼出 `grape` 这种不构成美术描述的词。补上 `shape/note/desc` 后 0 件空 desc。

### 2.9.2 音频与字体不是「翻译失败」

`asset-spec.json` 里 `type: sfx / bgm / font` 是合法声明，但不归本流水线生成。
它们归到 `diagnostics.not_image` 并打印一行「非图像资产 N 件（sfx）—— 合法声明，但不由本流水线生成」，
**不进** `skipped_kind`、**不进** forge brief。混进 `skipped_kind` 会让人以为类型没配、翻译失败。

真未知类型（如 `quantum-hologram`）仍然进 `skipped_kind`，这是要人补 `KIND_MAP` 的信号。

### 2.9.3 字体与音频按「类型级就绪」判断

`on_disk` 只扫 `sprites / backgrounds / ui` 会把字体与音频误判成缺失——
merge-watermelon 报「磁盘缺 cjk-font, bgm-main」，而 `assets/fonts/NotoSansSC-Regular.otf`
与 `assets/audio/bgm-main.mp3` 都在。现在扫五类：

| 类别 | 目录 | 后缀 |
|---|---|---|
| sprites | `assets/sprites` `assets/characters` `assets/items` | png/jpg/jpeg/webp/svg |
| backgrounds | `assets/backgrounds` `assets/bg` | 同上 |
| ui | `assets/ui` | 同上 |
| fonts | `assets/fonts` `assets/misc` | otf/ttf/woff/woff2 |
| audio | `assets/audio` `assets/sfx` `assets/music` | mp3/ogg/wav/flac |

字体与音频是「一两个文件代表整类」，id 与文件名常常对不上（spec 写 `cjk-font`，
磁盘是 `NotoSansSC-Regular.otf`）。所以对它们用**类型级就绪**：该类型只要有文件在盘上就算就绪。

### 2.10 已有素材要认领，别当成空仓

`asset-spec.json` 缺失或不完整时，推导层不会假装这个游戏没有美术。它按**证据**认领：

| 证据 | 处理 |
|---|---|
| 脚本/场景里写了 `res://assets/sprites/x.png`，文件也在盘上 | 登记为 sprite（不会重烧） |
| 同上，但文件缺失 | 登记为 sprite，记「需要生成」，warnings 点名 |
| `assets/asset-manifest.json` 里登记过、文件在盘 | 登记（背景 / sprite 按目录判） |
| 只有一个 PNG 躺在 `assets/sprites/`，没人引用、清单也没它 | **不登记**（可能是废弃素材，不替人做主） |

字符串里拼出来的路径（`"res://assets/sprites/%s.png" % id`）一律跳过——那不是具体资产，
登记进来只会造出 `%s` 这种幽灵条目（zombie-nightwatch 实测撞到过）。

2026-12-07 实测：i-am-rich-and-good 有 4 张卡牌图被脚本引用、清单里也早有记录，
但 `asset-spec.json` 不存在 → 改之前推导层报「一件都没声明」，明明有素材却像空仓。
改之后 `declared` 从 0 变成 5，且没有触发任何重烧。

### 2.11 出图尺寸按 spec 走

`asset-spec.json` 里写了 `display_size`（或 `frame_size`）的，出图就按它来；没写才按参考分辨率推。
2026-12-07 实测：afterlight-survival 的 spec 明写 `[384,384]`，下游没读，按高度比算成 59×59，
成品主体只占 14%~23%，`assets.py review` 连报 6 条「主体太小」。
现在优先级：`display_size` > `frame_size` > 参考分辨率推算。

### 2.12 贴图后端（ui_texture.py，可选）

默认全 `StyleBoxFlat`（零拉伸风险）。需要贴图质感时加 `--textured`：

```bash
python3 scripts/art_forge_cli.py all --game-dir <游戏> --write --textured
```

链路：`art_spec --textured` 给圆角容器打 `backend=textured` 与 `artifact=res://assets/ui/ui/<id>-normal.png`
→ `ui_spec` 按该 kind 的真实状态展开 `state_artifacts`、按 `圆角+描边+1` 算 `nine_slice`
→ `ui_texture` 逐状态确定性渲染九宫格 PNG → `ui_theme_build` 写 `StyleBoxTexture`
→ `ui_gate` 验切边/四角 alpha → `ui_audit` **U11** 验运行时真是 `StyleBoxTexture` 且纹理已加载。

四条实测教训：
1. `state_artifacts` 的状态必须按 kind 过滤——给 progress 塞 `pressed`/`read_only` 会被校验器判 HARD（32 条）。
2. `nine_slice` 只能由 `ui_spec` 算，因为只有它同时知道圆角与描边；`art_spec` 只写 `true`（自动）。
3. 静态闸门看不出「贴图退化成 Flat」，故加 U11 运行时校验；负对照：计划 textured + 主题 procedural → 7 条 U11。
4. 新贴图必须先被 Godot 导入（生成 `.import`），`texture` 阶段落盘后自动跑一遍 `godot_import.py`；
   漏了这步 `theme` 会以「资源未导入」整批 HARD（dodge-runner 一次报 26 条）。

**后端是粘性的**：`art_spec` 会读既有 `design/ui-spec.json` 的 `backend`，切过 `textured` 的组件在不带
`--textured` 重跑时**保持贴图**。没有这条，`art_review` 每轮跑 `all --write`（不带 `--textured`）都会把
8 个游戏静默打回 StyleBoxFlat —— 26 张 PNG 变孤儿，主题退回无质感版，而人完全看不出来。要降级必须显式
`--procedural`。

**材质（`--material grain`）**：默认 `none` 渲染结果与 StyleBoxFlat **逐像素等价**——那只是「真贴图」，
不是质感。`grain` 叠一层确定性噪声 + 顶部微高光，这才是贴图后端存在的理由。

```bash
python3 scripts/art_forge_cli.py all --game-dir <游戏> --write --material grain --seed 5
```

三条实现约束（都是实测踩出来的）：
1. **噪声均值必须以实际均值为中性**，不能减固定的 128。噪声分布本身有偏（实测 126.2），
   减 128 会让深色面板整体变暗（21 → 18）——那是变色不是材质。
2. **必须用 numpy 有符号加法**，不能用 PIL 的 `ImageChops.add`：它是 uint8 饱和运算，
   深色面板加负值直接截到 0，均值整体上移（21 → 25）。
3. **强度要够**。初版 strength=0.10 时中心区 std 只有 0.83，肉眼完全看不出，等于白做；
   0.35 时 std 约 12.7，近看有材质、远看仍是同一块面板。

不做：label / separator 的贴图（label 的贴图就是字，separator 是一条线）。AI 生成的 UI 贴图源
（`texture_source: forge`）尚未接，需 game-asset-forge 先扩 `ui_component` kind。

## 3. 统御 game-asset-forge 的契约

`assets` 阶段用**子进程**调 `~/.agents/skills/game-asset-forge/scripts/forge_cli.py`，
不 import 它的 `batch_runner`：

- 它是独立仓，有自己的 `runtime.json`、状态机与 `12 RUNNING_IN_BG` 异步契约；
  import 内部模块会把两层焊死，也破坏它的发布契约。
- 子进程 + 退出码是它**已经公布的**接口，换实现不影响本层。

退出码映射（照实处理，不掩盖）：

| forge rc | 本层行为 |
|---|---|
| 0 COMPLETED | 采纳产物，进下游 |
| 10 WAITING_REVIEW | 挂起为 `AWAITING_HUMAN`，打印审图页路径，**不重试** |
| 11 NEEDS_HUMAN_FIX | 同上，附问题清单 |
| 12 RUNNING_IN_BG | 轮询 `status`，**不重复派发** |
| 13 自己续跑 | 继续轮询 |
| 20 输入非法 | 本层参数错，不改素材状态 |
| 30 ComfyUI 不可达 | 环境问题，不改素材状态 |
| 31 运行时错 | 记录并上报 |

## 4. 「自动设计」到底自动在哪

**确定性推导**（不是 LLM 抽卡，同一输入必出同一字节）：

- **UI 令牌 6 键**：从调色板按角色派——`bg` 取最暗并去饱和（≤0.20）、`text` 取最亮并去饱和（≤0.10）、
  `panel` 取暗色里彩度最低的一档再压到 ≤0.18、`accent` 取暖色（20°–70°）里彩度×明度最高、
  `danger` 取红区（345°–15°）、`ok` 取绿区（90°–160°）。**角色色必须中性，饱和度留给强调色**。
- **WCAG 自动校正**：`text` 同时对 `bg` 与 `panel` 不足 4.5:1 时，按固定 6% 步进调亮度直到达标。
- **显式契约不被篡改**：`art-contract.ui_theme` 声明的 6 色原样保留；不达标只记 warning，
  由人决定，不替人改艺术契约。
- **字号按参考分辨率缩放**：1080p 的 36/72/28 是锚，按 `ref_h/1080` 缩放，正文不低于 16px。
  （踩过的坑：把 36px 抄到 360×640 竖屏，Godot 实测按钮最小宽 200px > 固定宽 137px，文本溢出。）
- **组件集按证据收敛**：基础 10 件恒定；`hp/health/生命`、`coin/score/金币`、`pause/暂停`
  等玩法信号命中才追加对应变体件。
- **界面清单**：读 `.tscn` 根节点（`Control`/`CanvasLayer`）；很多游戏界面是代码 `new` 出来的，
  另用 `Control.new(` 等 API 信号探测，两者都记为事实。

**闭环回填**（这是「自动优化」的关键）：`fit` 阶段跑 `ui_audit --json` 拿到 Godot 实测的
每个控件最小尺寸，只在**内容撑破固定尺寸**时放大，然后重建 plan 与 theme，再测一次直到收敛。
它必须配两条硬约束，否则会无限膨胀：

1. **只增不减**：`art_spec` 生成时对既有尺寸取 `max(推导值, 既有值)`，
   否则每次重新推导都会把放大过的尺寸压回去。
2. **不加 padding**：audit 的 `min` 是 `max(控件当前尺寸, 内容最小尺寸)`，
   在它上面再加余量，下次量出来又更大（实测 231→235→239 一直长）。

## 4.5 长期复查（`art_review.py`）

Owner 要的「复查的、需要长期执行的任务」由这个脚本承担：

```bash
python3 $SK/scripts/art_review.py --games-dir /path/to/games --rounds 3
python3 $SK/scripts/art_review.py --games-dir /path/to/games --status    # 只看账本
python3 $SK/scripts/art_review.py --games-dir ... --only <game>          # 只推一个
```

每轮：扫全部 Godot 项目 → 量缺口 → 按优先级挑一个 → 跑 `all --write` → 按退出码记账 →
原子写回 `<games-dir>/.art-forge-state.json`。

**「该游戏美术完成」的判定**（三条同时成立）：有 `art-brief.json`、有 `ui-spec.json`、
有 `theme.tres`，且闸门 rc ∈ {0, 10}。背景贴图缺失只记缺口、**不阻断完成**——
补素材要烧算力，属于人决定的事。

**防状态漂移**：状态以磁盘事实重算，记录只是投影。记录说 done 但磁盘缺件，
状态显示为 `stale(done但缺件)` 并被重新挑中。

## 5. 闸门

| 门 | 判什么 | 谁能跑 |
|---|---|---|
| `selfcheck` | 令牌对比度、可点面积、几何是否装得下 | 纯 Python，无 Godot 依赖 |
| `ui_gate` | 贴图尺寸/九宫格/元数据块/角落 alpha | 纯 Python（Pillow） |
| `ui_audit` | 主题真在 Godot 里下发、变体 StyleBox 颜色、命中区、文本是否溢出 | 需要 Godot 二进制 |

**只判工程事实，不判审美、不出质量分**。画风统一、像不像、界面美不美只能人看。

## 5. 长期复查（art_review.py）

> **达标是自证的**：`measure()` 除了看三件产物在不在，还会跑 `ui_theme_build --check`（主题是否过期）
> 与 `art_wire.check_wired()`（主题有没有接进 `project.godot`）。两件都不需要 Godot，纯读文件。
> 为什么必须查：主题过期 = 游戏吃的是旧样式；没接线 = `theme.tres` 是死文件。这两种状态下
> 账本以前会写 `done`，等于把假绿钉进历史。2026-12-07 硬化后 11 个游戏复测仍全绿（不是运气，是验过）。



**`--with-visual`：截图回归也进账本。** 闸门只证明产物合规（尺寸/透明度/哈希都对），证明不了画面。
加这个开关后每轮顺带跑 `just visual`，三种结果分开记：

| `visual.py` 报什么 | 账本记 | 算达标吗 |
|---|---|---|
| `PASS grid=0.0%` | `pass` | 算 |
| `FAIL grid=9.0%` | `fail`（缺口写「截图回归失败：…」） | **不算**，也不提交 |
| `godot_lock.py: 已有 Godot 实例在运行` | `gap`（「锁被占用，本轮没测到画面」） | 算，但不冒充结论 |

**截图链必须完整：主题 ≤ 构建包 ≤ `ready.png`。** 任何一环倒挂，结论都不代表当前美术。

为什么必须查：`visual.py` **只比对已有的 `ready.png`，不会自己截图**；而旧版 `--with-visual`
只跑 `just visual`。实测 i-am-rich-and-good 换了整套令牌后 `visual` 仍报 `PASS grid=0.0%` ——
`ready.png` 停在 03:12、主题 18:40，两个旧文件互相比。全量核查 12 仓时发现 **11 个「构建包旧于主题」、
1 个「截图旧于构建」**，没有一仓的结论能代表当前主题。

现在 `visual_probe` 做三件事：①`build_is_stale()` 判链，旧了就 `just build`；②`just e2e` 重新抓
`ready.png` 并核对 mtime 确实前进；③才跑 `just visual`。重建失败或截图没更新 → **`gap`，不是 `pass`**。
极简仓没有 `build`/`e2e` recipe 时继续测，但把「无法确认」写进 detail，不假装验过。

**基线比主题还老时，差异不可归因。** 12 仓里 **6 仓基线早于主题**（`dodge-runner` 11-23、
`hop-runner` 11-24、`probe-ld` 11-26、`zombie-nightwatch` 12-07 17:32、`i-am-rich` 01:39、
`math-gate` 22:57，而主题都是 12-07 23:5x）。`probe-ld` 新抓图 diff **95.6%**，可它同时有 42 个
别的会话未提交的改动 —— 这个差异既可能来自主题，也可能来自这十几天里的任何一次改动。

所以 `baseline_is_stale()` 为真且判定 FAIL 时，**降为 `gap`** 并写明两边时间戳 + 「确认画面正确后
跑 `just visual-update` 重建基线」。

**gap 要分两类**，不能一视同仁：

| 类型 | 例子 | 记 | 算达标吗 |
|---|---|---|---|
| 结构性 | 基线过期、差异无法归因 | `unverified` + 缺口 | **不算**——修好基线之前永远给不出结论 |
| 环境型 | Godot 锁被占、本轮没测到 | `gap` + 缺口 | 算——下一轮会自己好 |

不区分的话，要么让账本随环境抖动（把锁冲突算成未验），要么把「永远验不了」冒充成通过
（probe-ld 降级后一度被判 `done`）。

**画面是纯色时不能判美术。** 游戏启动即崩（web 端常见 `RuntimeError: memory access out of bounds`）
时 canvas 是一片纯色，`visual.py` 只会报「截图回归失败」—— 把**引擎崩溃**记成**美术回归**。

所以 `visual_probe` 读 e2e 自己写下的 `.e2e/last-run.json`，看「canvas 真的渲染出内容」那条是否 FAIL；
命中就返回 `gap` + `structural`（→ `unverified`），detail 写「画面不可用，先确认该游戏能正常启动」。

**不能只看整图是否纯色**：e2e 抓的是整页 2560×1800（含页面底色与边框），canvas 纯色时整图并不纯。

**归因必须重复验证**：我曾据「拆掉主题接线后 e2e 8/8 通过」断定「主题接线让 probe-ld 崩溃」；
重复跑同一配置后，未接线也 5 项失败 —— 那次通过是单次偶然。单次 PASS/FAIL 不足以判定因果。

**已知的画面结论不因快路径消失**：`fail`/`gap` 是事实，无论本轮带不带 `--with-visual` 都必须留在
缺口里。只有 `status == "skip"` 才表示「从没测过」。旧版只在 `with_visual` 时加缺口，于是
`--status` 会把记录里已知的「截图回归失败」丢掉，`done` 反而算成 True。

> 锁冲突是环境忙，不是画面结论。2026-12-07 实测：另一会话的 `probe_arm2.gd` 让 mota-preview 的 build 直接 exit 75，
> 此时 visual/e2e 的输出无论说什么都不能当成「画面变了」。基线文件（`.e2e/baseline.*`）在提交白名单里——
> 不提交它，「画面稳定」的证据就只活在当前这台机器上。

| `GAP —— 没有 ready.png` | `gap`（缺口写「截图回归未验」） | 算，但在表里露出来 |

默认不开（慢，每个游戏 30~60s）；要按「截图回归稳定」这个标准验收时才开。



一个游戏补完就换下一个，不靠人记进度。账本在 `<games-dir>/.art-forge-state.json`，
但**状态每次都从磁盘重算**，账本只是给人看的投影（记录说 done、磁盘缺件 → 标 `stale`）。

```bash
python3 scripts/art_review.py --games-dir /path/to/games --status
python3 scripts/art_review.py --games-dir /path/to/games --rounds 5
```

- 扫描跳过 `.` 与 `_` 开头的目录——`_tools` / `_ui_kit` / `_fixture_*` 不是游戏，
  算进账本会让「还剩几个」永远骗人。
- 「完成」= `design/art-brief.json` + `design/ui-spec.json` + `ui/theme.tres` 都在，
  且 `all` 的 rc ∈ {0,10}。素材缺口（无背景贴图、声明了 sprites 但磁盘 0 件）只记不阻塞，
  因为补素材要烧算力，那是人决定的事。
- **提交条件**：`status ∈ {done, unverified}`。`unverified` 只在闸门通过时产生（差别仅是
  截图回归没法判），它的美术产物同样是完整合规的，不提交就只活在产出那台机器上——
  **zombie-siege 的 26 张 UI 贴图就是这样整批没入库的**，新 clone 后 `theme.tres` 引用的贴图全缺失。
  `blocked` / `error` / `env_gap` 一律不提交。
- **只收本流水线生成的文件**：`design/art-*.json`、`assets/ui/ui-plan.json`、
  `ui/theme.*`、`scenes/ui/`；`project.godot` 只在「已被跟踪且 diff 只有 `[gui]`/`theme/custom`」时收。
- **贴图按声明收，不 glob 目录**：`assets/ui/ui/*.png` 只取 `ui-plan.json` 的
  `components[].artifact` 与 `state_artifacts` 里写过的路径，且必须在磁盘上真实存在
  （`panel`/`progress` 的 `artifact` 是引导锚点，实际件在 `state_artifacts`）。
  同名 `.import` 一并收，被 `.gitignore` 排除的用 `git check-ignore` 过滤掉
  （`git add` 碰到被忽略的路径会整条失败）。不 glob 的理由与排除 `assets/sprites` 同源：
  那个目录里可能有别人的图。
  绝不 `git add assets/sprites`——那目录里可能有别人正在改的素材。
  （2026-12-07 实测踩过：整目录 add 把另一个会话未提交的 17 个素材文件一起提交了，已 `git reset` 回退。）
- 仓库一次提交都没有时，只把这几个美术文件做成首个提交，不 add 整份游戏。

### 5.0 截图回归靠什么判定

`just visual` 比的是 `ready.png`（任何输入之前抓的确定性起始帧）与基线。交互检查走的是共用检查器
`_tools/e2e.py`，它的「点哪里」有两个来源：

| 来源 | 何时用 | 说明 |
|---|---|---|
| 游戏自报 `render_game_to_text().test_actions` / `test_keys` | 游戏实现了探针 | 按游戏自己声明的坐标与键位派发 |
| 盲点 canvas 几何中心 / 硬编码 Space | 没实现探针 | 老游戏回落路径，不放松约束 |

**为什么需要协议驱动**：盲点中心等于假设「按钮在正中央」。i-am-rich-and-good 的按钮在右上角、
卡牌在 y=350，中心落在空档位上，于是「输入链路正常」被误判成「断了」（2026-12-08 实测 4 pass / 3 fail）。
坐标还要注意 stretch：画布被拉伸成 1280×900 而游戏视口是 640×480，直接点会偏一倍。

**起始帧只记录不判定**：e2e 会在 `ready.png` 之后 0.6s 再抓一张算 drift，写进 `.e2e/last-run.json`。
它测的是「同一次运行内画面有没有动」，**不是**「起始帧每次运行是否一致」——合法的 ready 态装饰动画
会让画面微动（stack-runner 漂浮微尘 0.07%），而 L4 基线比对容忍 12%；共享底座 `game_shell.gd` 的
`_ready()` 直接进 `PLAYING`，把它设成 HARD 等于让新游戏出生即 FAIL。真正的「跨运行起始帧一致性」
是另一个量（`Page.reload` 后再抓一帧比结构指纹），尚未实现。

**探针写法**（GDScript，Web 专用）：

```gdscript
func _install_web_probe() -> void:
    if not OS.has_feature("web"): return
    var window = JavaScriptBridge.get_interface("window")
    if window == null: return
    JavaScriptBridge.eval(
        "window.render_game_to_text = function(){ return window.__GAME_STATE__ || '{}'; };")
    window.__GAME_READY__ = true

func _update_web_probe(delta: float) -> void:
    if not OS.has_feature("web"): return
    _probe_accum += delta
    if _probe_accum < 0.1: return
    _probe_accum = 0.0
    JavaScriptBridge.eval("window.__GAME_STATE__ = " + JSON.stringify({
        "viewport_w": 640, "viewport_h": 480,
        "test_actions": [{"kind": "tap", "pos": [478, 34], "intent": "buy_pack"}],
        "test_keys": [{"key": "b", "code": "KeyB", "vk": 66, "label": "B 买卡包"}],
    }) + ";")
```

`viewport_w/h` 必须写真实视口，e2e 靠它把坐标映射到页面。

### 5.0.0 批量跑要轮流挑，别让一个游戏吃掉整批

`--rounds N --force` 的排序键是 **`(本批已跑次数, 优先级, last_run, id)`**。

初版只有 `(优先级, last_run, id)`，于是 `--rounds 12 --force` 实测 **12 轮全打在同一个
`unverified` 游戏上**（afterlight-survival），其余 11 个一次没碰——跑完一轮 `last_run`
变了，但优先级没变，下一轮还是它。

`rounds_this_batch` 与 `_last_target` 是**本批临时数据**，落盘前清掉；账本只记游戏真实进展。

### 5.0.0.1 「这一轮没测」不等于「没验过」

`--rounds N` 的快路径不跑 `just visual`（每个游戏 30~60s）。旧行为是直接把这一轮的
`visual` 写成 `skip` 落进账本，于是下一轮 `--status` 看到 `skip` 就把 skeleton 游戏判成
`unverified`——**跑了 12 轮 `--force` 之后 i-am-rich-and-good 从 `done` 掉档**（2026-12-08 实测）。

现在 `measure(prior_visual=...)`：当前没测时沿用上一次的实测结论（pass / fail 都沿用），
带 `carried_over: true` 标记；只有真的测了才覆盖。

顺带把 `--status` 也改成**不重跑** visual（12 个游戏要十分钟），直接沿用账本结论——
实测从「十分钟」降到 **2.1 秒**。

### 5.0.1 基线必须是自己游戏的画面

视觉基线是「这个游戏自己的画面」。一旦串成别的游戏的截图，`just visual` 就是在拿两个游戏的画面互比，
表现成「截图回归失败」，看起来像画风回归，实际是基线本身张冠李戴。

`art_review` 会把所有 `.e2e/baseline.png` 缩成 32×32 灰度指纹两两比对，相似度 ≥99% 判为雷同，
相关游戏记 `unverified`、缺口写「基线图与 X 雷同（疑似跨游戏污染）」。

**2026-12-08 实测**：merge-watermelon / neon-breaker / stack-runner 三仓的基线两两 97.7%~99.6% 相同
（merge 与 stack 的早期版本 sha 完全相同 `95c85736`），而三者视口一个竖屏 360×640、两个横屏 1280×720 ——
同一张画面不可能同时是这三者。重建后内容区相同度降到 0.0%~2.5%，且竖屏内容宽 720px、横屏铺满 2560px。

### 5.0.0.2 仓库不可自包含要露出来

截图回归这条链是 `build → e2e → visual`。四个构建入口（`project.godot` / `justfile` /
`export_presets.cfg` / `scenes/main.tscn`）里任何一个没入库，fresh clone 就跑不起来 ——
「截图回归稳定」在版本控制层面不可复现。

实测最直接的证据：在 `probe-ld` 上用 `git worktree add HEAD` 建干净副本，`just` 直接报
`no justfile found`。该仓有 1150 个未跟踪文件，`scripts/` 一个都没入库。

`missing_from_git()` 逐个查 `git ls-files`，命中就在缺口里写
「仓库不可自包含（… 未入库）：新 clone 无法构建，截图回归不可复现」。

**非硬缺口**：不阻塞美术判定、不触发 `unverified`。但**必须出现在缺口里** —— 否则这件事
只活在当次会话的记忆里，下一轮没人知道。

**不代签**：这些未跟踪文件是整份游戏，提交哪些属于 Owner / 游戏作者的决定；本流水线只提交
自己产出的东西（见 §5.0.0 提交白名单）。

### 5.0.1.1 按钮文字色不是 text 令牌

按钮的文字色由 `_pick_font_on(按钮底色)` 在 `bg`/`text` 两个令牌里挑对比度更高的那个 ——
亮金按钮配深色字、暗按钮配浅色字。12 仓主按钮实测 **4.83~13.63**，全部达标。

**别拿全局 `text` 令牌去比 `accent`**：那样会得出「12/12 仓按钮文字不可读（最低 1.25）」的
假结论（2026-12-08 我就这么误报过一次）。要看的是主题里真正写下去的
`UiButtonPrimary/colors/font_color`，或直接跑 `_pick_font_on`。

### 5.0.2 素材像素要撑得起声明尺寸

`display_size` 是**显示多大**，文件像素小于它就只能放大显示，必糊。`art_review` 会量：

| 情形 | 判定 |
|---|---|
| 文件像素 ≥ 声明 | 正常（多了只是余量，缩小显示无损） |
| 需要放大 ≤ 1.5x | 容忍（背景 1024→1280 无害） |
| 需要放大 > 1.5x | 记缺口「素材像素小于声明（N 件，最严重 X 需放大 M x）」 |

两个必须避开的误判：
- **精灵表按 `frame_size` 算**，不能拿整张表的像素比（1152×2688 的表每帧只有 384）。
- **先查 `pack_manifest.json` 登记的 sheet**，别拿遗留静图当实际素材。probe-ld 的 `runner.png` 是 59px 遗留产物，
  游戏实际吃 `runner-sheet.png`（每帧 384）—— 查错文件会得出假缺口。

**2026-12-08 实测**：afterlight-survival 的 spec 写 384/512，磁盘上 9 件全是 59×59
（v1.8.1 修 `display_size` 优先级之前生成的旧产物），需放大 6.5~8.7 倍。这批要重烧才能消。

### 5.1 达标分档（stage / 基线）

账本里的 `done` 只有一种含义：**美术齐、主题最新、已接线、闸门过、截图回归实测通过**。其余分档：

| 情形 | status | 缺口写法 | 含义 |
|---|---|---|---|
| `game.json.stage == "skeleton"` | `unverified` | 「截图回归未验（stage=skeleton，玩法未实现，等逻辑补齐后建基线）」 | 美术做完了，玩法还没写，交互检查必然零变化 |
| 非 skeleton 但有 `ready.png` 无 `baseline.json` | `unverified` | 「截图回归未验（基线从未建立）」 | e2e 跑得动，但从没建过基线 |
| 截图回归 FAIL | `blocked` | 「截图回归失败：…」 | 画面真的变了，要人看 |
| 连 `ready.png` 都没有 | 不变 | — | 单独记在 `base=no_ready` 列 |

**stage 只是元数据，可能滞后**：`game.json.stage` 写 `skeleton` 但截图回归实测已经 PASS 时，不记未验 ——
i-am-rich-and-good 玩法早就写完、stage 还停在骨架值。判断依据永远是实测结论，不是自报标签。
同理 `--status` 对账本里已记 `visual=pass` 的游戏会带上重量，否则会用「没测」把实测结果判回未验。

`unverified` 与 `blocked` 必须分开：前者是「没法验」，后者是「验出来坏了」。混在一起会让人误以为要返工美术。
状态表新增 `base` 列（`ok` / `never` / `no_ready`），用来区分「偶发没测到」与「基线从来没建过」。

## 6. 已知边界（照实说）

- **素材生成需显式 `--dispatch`**，且需要人工补 `desc`；自动 desc 只够过校验。
- **不生成贴图 UI**：默认 `backend=procedural`（StyleBoxFlat），零九宫格拉伸风险。
  切 `texture` 需要 `game-asset-forge` 扩一个 UI 组件类 kind——**尚未实现**。
- **界面结构只到「结构」这一层**：产出 `ui-screens.json` + `scenes/ui/*.tscn`
  （main/hud/pause/gameover 四类，按源码证据建）。不做完整界面编排——按钮点了要调什么、
  界面之间怎么切换，那属于游戏逻辑，本层不接管，也不该猜。
- **接进游戏要跑 `wire`**：不设 `project.godot` 的 `gui/theme/custom`，主题就是死文件。
  接线后所有 Control 都吃 `default_font`/`default_font_size`，**布局可能被顶破**，
  必须跑一次截图回归才算验完。
- **不做像素级水印擦除**：只做 PNG 元数据块剥离（`tEXt`/`iTXt`/`zTXt`/`eXIf`），
  与 `game-asset-forge` 最后一环一致。
- **需要 Godot**。`vendor/engine_version.py` 的 `SUPPORTED` 是 `4.4.1` / `4.6.3`；
  本层本身能在更新的引擎上跑（实测 4.7.2 下 `derive/spec/theme/fit/screen/gate` 全绿），
  但**宿主游戏的 `just build` 会先做版本断言**——引擎版本不在它的白名单里就拒跑，
  于是 R19「构建产物不陈旧」必然失败，截图回归也就无从谈起。
  2026-12-07 实测：本机只装了 4.7.2，`games/_tools/build.py` 只认 4.4.1/4.6.3，
  所以**任何游戏都还跑不了 build**（与美术改动无关，是环境漂移）。
  应用美术成果到真实游戏前，先确认这一点。
- **`wire` 会顺手查引擎对齐**：读 `game.json` 的 pin（`engine_version`/`godot`），
  再跑一次 `godot.sh --version` 拿真实版本，不一致就 **WARN(10)** 并点明
  「build.py 会拒绝构建」。为什么放这里：`build.py` 拿 pin 去断言二进制，
  不一致直接 exit 2，之后 R19 与截图回归全链失效——**美术做得再好也落不了地**，
  所以这一层不许报 PASS 蒙混。
  2026-12-07 实测：12 个游戏里 11 个 pin `4.4.1`、3 个 pin `4.6.3`，
  而本机只剩 `4.7.2`——**没有一个游戏能构建**（与美术无关，是环境漂移）。
- 同一时刻机器上只能跑一个 Godot（`vendor/godot_lock.py`），锁被占用时本层退避重试
  8 次 × 5 秒，仍占用才报 ENV_GAP；版本探测只要 3 次 × 5 秒。

## 7. 目录

```
scripts/
  art_forge_cli.py     唯一入口（derive/spec/theme/fit/screen/wire/gate/selfcheck/assets/survey/all）
  art_screen.py        界面结构：ui-screens.json + scenes/ui/*.tscn + 结构闸门
  art_wire.py          把主题接进 project.godot（[gui] theme/custom）
  screen_check_script.gd  Godot 实载 .tscn + 变体注册校验
  art_derive.py        内容 → art-brief（确定性推导）
  art_spec.py          art-brief → ui-spec.json（只增不减）
  art_fit.py           Godot 实测 → 回填几何（闭环、幂等）
  art_assets.py        art-brief → forge brief（kind 映射 / 缺件筛选 / 描述留痕）
  art_land.py          forge dist → 游戏 assets/ + asset-manifest.json（翻译清单后调 assets.py adopt）
  art_review.py        长期复查：每轮推进一个游戏 + 状态账本
  ui_spec.py           规格校验 → ui-plan.json
  ui_theme_build.py    plan → theme.tres（字节确定）
  ui_gate.py           静态贴图门
  ui_audit.py + .gd    Godot 实测门
vendor/
  art_core.py          颜色/对比度/PNG 元数据/美术源（纯函数）
  godot.sh             Godot 启动（机器级单实例锁）
  godot_lock.py        单实例锁实现
  godot_import.py      导入判定
  engine_version.py    版本路由（4.4.1 / 4.6.3）
tests/
  test_art_derive.py   推导层 15 组回归（脚本式）
  test_ui_pipeline.py  规格/主题/闸门 12 条（pytest）
```

## 8. 验收

### 8.1 技能自身

```bash
cd ~/.agents/skills/game-art-forge
python3 tests/test_art_derive.py        # 期望 RESULT: PASS（63 组）
python3 -m pytest tests/ -q             # 期望 12 passed

# 真项目端到端（幂等：连跑两轮 spec sha 必须一致）
python3 scripts/art_forge_cli.py all --game-dir /path/to/game --write
python3 scripts/art_forge_cli.py all --game-dir /path/to/game --write

# 全量账本
python3 scripts/art_review.py --games-dir <games> --status
```

### 8.2 美术能不能用：三类硬指标 + 一条明确不判的

自动化只判**工程事实**，「好不好看」永远要人看。可判的三类：

| 指标 | 判据 | 为什么 |
|---|---|---|
| 文字可读 | `text/outline ≥ 4.5` **且** `max(text/背景, outline/背景) ≥ 3.0` | 背景是游戏自己的美术图，不是主题的 bg 令牌 |
| 素材齐全 | 声明清单 ⊂ 磁盘 | 声明了不落地等于没做 |
| 导出纯净 | pck 不含 `reports/`、`_forge-batches/`、`refs/` | 中间产物会让 web 包膨胀数倍 |

**文字可读那条最容易判错。** 只算「text 对 bg 令牌」会漏掉真正的问题 ——
实测 hop-runner 白字压近白背景 1.04、probe-ld 1.33、merge-watermelon 1.53，
四个游戏的 HUD 根本读不出来，而令牌对的对比度全是达标的。
必须拿**游戏自己背景图的主色**去比，`outline` 作为背板参与判定。

**不判的**：画风是否统一、像不像、好不好看。这些只能在审图页看，别写进闸门假装能判。

## 6. 硬规定：分辨率归一、阶段留档、基准动作完整周期

### 6.1 输入分辨率归一（所有 ComfyUI 工作流）
- 参考图与视频进模型前必须在工作流内归一，禁止原始大图（如 1720² 设计图）或过小图直喂。
- 参考图：ResizeImageMaskNode，按短边 512、双边对齐 32 归一（如 512x928），crop center 保比例。
- 视频：SCAIL 用 FitVideo custom 384×512（默认固定，短边 384 且双边多重 32；512p 仅明确要终版质量时临时改）；其它视频输入同理先归一再进模型。
- 归一是非破坏步骤：素材归档保留原分辨率母带，工作流内缩放不改归档文件。

### 6.2 阶段留档（每个素材的资源）
- 每个素材在工程目录建 asset_archive/<slug>/，按阶段分目录：01_design / 02_orbit_views / 03_guides / 04_scail_outputs / 05_matte_frames / 06_sprite_preview / tools / workflows，并写 MANIFEST.md（来源、参数、校验值）。
- /tmp 不是归档；阶段产物先入档再进下一阶段。新增动作/场景沿用同一素材目录追加，不另起炉灶。

### 6.3 3D基准动作视频：完整周期与固化参数
- 帧映射必须按循环长度取模 src=fs+(i%loop_len)，禁止依赖动作外推（实测外推保持末帧不动）。
- 母带渲 2 个完整循环；进生成模型的输入截取恰好 1 个完整循环；验收：循环重复帧像素差 <0.5、第二圈与周期内帧差 >0 且接缝步差正常。
- 固化光照框架（女魔法师跑步 v4 已批准）：Cycles GPU；世界 LightPath（相机纯绿、漫射灰 0.85 强度 0.9）+ SUN 直射 0.7/12 度；无点光源；材质纯漫反射（roughness 1、specular 0）。逐素材数值记入其 03_guides/GUIDE_SPEC.md。

### 6.4 抠图（动态精灵）
- 默认 BiRefNet-HR（MIT）语义抠图 + refine_foreground 开；RMBG-2.0（CC BY-NC）仅内部测试。
- 禁止按颜色距离抠图（银发等近背景色主体会缺损）；只出 alpha，不缩放、不对齐、不改帧尺寸。

### 6.5 基础动作视频：带模型材质 + 直射光对齐镜头（2026-12-10 Owner 定）
- 基础动作（guide）视频必须保留模型原有材质与纹理渲染，禁止素体/粘土覆盖（clay override 自本条起废止于新基准视频；旧归档粘土版保留作历史对照，文件名加 `_clay` 后缀）。
- 直射光（SUN）方向固定沿相机光轴：从镜头朝向被摄模型直射（SUN 旋转与相机一致，正面照明）；漫射与 SUN 的强度/角度保持冻结规格数值不动（guide 参考值：漫射 0.9、SUN 0.7 / 12°），只改方向，不改强度。
- 下游注意：带材质 guide 在替换生成（如 SCAIL）时可能带入服装颜色倾向，成片验收时必须核查服装是否被目标角色设定覆盖，未覆盖时回报而不是默认接受。

### 6.6 视频生成前后重启 ComfyUI + 20 分钟熔断（2026-12-10 Owner 定）
- 每次视频生成（SCAIL / H3 视频等）**之前和之后都必须重启 ComfyUI**，释放显存与内存缓存后再开工/收尾；不得带着上一轮模型驻留进入下一轮视频任务。
- 单次视频生成**超过 20 分钟直接停止**（中断该任务），按失败处理并保留现场证据（队列/日志/已生成文件状态），不允许继续空等或静默续跑。
- 重启方法沿用既定流程：`pkill -f '[m]ain.py.*12345'`（方括号防自伤）→ `(bash /tmp/start_cache.sh >/tmp/start_cacheN.log 2>&1 </dev/null &)`（`--cache-none` 改 `--cache-lru 16384` 的副本）→ 轮询 `/system_stats` 至就绪 → 抽查关键节点在 `object_info` 中（生成前）。
- 实测依据：SCAIL 同一工作流在内存被缓存撑满（RSS ~30GB、可用内存 ~100MB）时耗时 12:57，正常内存下约 6:42；显存/内存不释放会持续劣化后续生成。
- 本条只约束视频生成；图片生成维持各自既有重启纪律，不与本条混同。

## 9. AI 生成游戏精灵流水线（2026-12-10 验证定案）

已验证链路（样本：Mixamo Jody + Running → 女魔法师精灵跑步，复现材料在工作区 `asset_archive/jody/` 与 `asset_archive/mage/`）：
Mixamo 原配角色+动画 → Blender 带材质基准视频（§6.3/§6.5/§6.6）→ SCAIL-2 replacement（目标角色四视图）→ BiRefNet-HR 抠图（§6.4）→ 动态精灵（原分辨率帧序列 + 预览 GIF）。

### 9.1 模型与动画获取（Mixamo）
- 浏览器登录态下载：角色 FBX Binary + T-pose（内嵌纹理）；动画 Without Skin + 24fps + In Place + Keyframe Reduction none（原生 select 设置 Skin=false、FPS=24）。
- Chrome 后台/隐藏窗口会拦截保存下载（生成完成也无文件落盘）：兜底法 = 页面内挂 XHR 钩子记录请求与响应 → 点下载触发 `POST /api/v1/animations/export` → `GET /api/v1/characters/<uuid>/monitor` 返回 `job_result` 签名 S3 地址（5 分钟有效）→ 立刻 curl 拉文件。monitor 必须走页面自身 XHR（自带 OAuth 头），裸 fetch 会 401。
- 落盘校验：文件头 `Kaydara FBX Binary` + sha256 记入资产 manifest（官方不提供校验值时标注未校验官方值）。

### 9.2 绑定验证门（硬）
- 动画 FBX 导入后 Action 名形如 `Armature.NNN|mixamo.com|Layer0`：按导入批次集合差捕获新 Action，禁止按名字猜；同名 mixamorig 骨骼时直接把 Action 赋给角色 Armature，删除动画自带 Armature 对象只留 Action。
- 带材质渲 3 个相位帧自检（25%/50%/75%）：膝盖朝向、脚踝方向、摆臂、服装完整；不对即停。禁止用约束重定向凑合（Fab→Xbot 实测 LOCAL 拷贝使四肢轴向全错，样本已废弃）。

### 9.3 基准视频渲染
- `scripts/render_action_guide.py`（参数化：`--character/--animation/--out-dir/--ortho/--loops/--seg-start/--seg-len/--clay`，Blender 内运行）。
- 冻结项：§6.3 完整周期取模 + §6.5 带材质 + 直射光对齐镜头（脚本内 SUN 旋转复制相机旋转，强度 0.7/12° 不动）、漫射 0.9、LightPath 绿幕、768x1024、ortho = 身高/0.69。
- 验收三差值：循环重复帧差 <0.5、第二圈运动差 >1、接缝步差正常无跳变（≈0 为无缝循环）、四角均匀绿。
- 非精确周期长动作（Idle 类）：用 `--seg-start/--seg-len` 只渲一个子周期段（段内取模）；子周期须用姿态空间自相关 + 接缝像素差双指标选优（lag 主峰 + seam 最小），把 start/len/seam 与中位步差比写进规格留档；motion>1 门只对行走/跑步动作标定，未标定动作如实记录数值不改门。
- 帧数权威源是动作周期本身（`loop_len` 或选定子段长），最终精灵帧数与之一致；SCAIL 输出帧数（截尾后）只是中间量，不得反过来用它截短 guide 周期（截短=源头切断周期，接缝先天失配；拉长只能重复帧，必闪）。
### 9.10 网格 + 权重变形（2026-12-11 实测通过）
刚性部件只能绕关节整体旋转，接缝会撕裂。真正的 2D 变形走 Godot `Polygon2D` + `Skeleton2D` 蒙皮：
- **三个必查坑（2026-12-11 全部实测确认）**：
  1. `AnimationPlayer.root_node` 必须 `".."`（指向 rig 根）。写 `"."` 解析成 player 自己，所有轨道错过，现象是「动画完全不动」——极易误判为「AnimationPlayer 驱动不了 Bone2D」。隔离验证：`".."` 下 rotation 精确到关键帧值。
  2. `Bone2D.rest` 默认是**全零矩阵**（det=0，报 `Condition "det == 0" is true`）。手写 .tscn **必须**写 `rest = Transform2D(1,0,0,1,rx,ry)`：基向量保持单位、只带局部偏移，行列式恒 1，不引入旋转，因此不覆盖动画。零长度骨骼（spine/hip 等顶点重合的）还要补 1px 偏移。
  3. **`Polygon2D` 的内置骨骼权重在手写场景里不可用**：`set_bone_weights` 索引的是空数组、`bones` 不能按文档直接赋值。实测骨骼转了但多边形一像素不动。改为**驱动脚本自己算蒙皮**：每帧 `bone.global_transform * inv_rest * v` 混合后写回 `poly.polygon`（实测 743250 px 变化）。
- **袍子/裙摆这类大片凹形衣料必须用 Sprite2D，不能 Polygon2D**：三角化会在腰部留下接缝线 + 两侧台阶缺口（实测）。Sprite2D 是连续矩形贴图，撕不开；每件绑一根骨骼（袍身/领口/双袖→spine，裙摆→hem），也符合「布料不该随四肢变形」。
- GDScript 坑：`Array[Transform2D]` 非法（值类型不能做泛型元素）；`cols: Array = []` 漏 `var` 会被当表达式语句；同一函数定义两次后者静默覆盖前者。
- **`scripts/rig_mesh.py`**：每部件追踪轮廓 → 抽稀到预算顶点（小部件 56、主部件 132）→ 每顶点取最近 2 根骨骼段做反距离权重（幂 2）归一化。输出 `mesh.json`。
- **轮廓必须用 Moore 8 邻域顺序边界追踪**（裁决 `.omo/drafts/2d-rig-mesh-verdict-2026-12-11.md`）。按质心极角排序只对星形/凸形成立；躯干腰线、头发分叉、肩部凹口这类凹形部件在同一极角上有多个边界点，排序后**必然自交**，Godot 三角化时炸成放射状尖刺（实测头部/躯干大量拉丝）。追踪结果已是有序点列，**抽稀只能保序**（弧长/固定步长），严禁再按极角重排。内置 `ring_is_simple()` 自交检测，检出就降顶点数重试；实测 18/18 部件 simple。
- **Godot 4.8 的 `Polygon2D` 没有 `weights` 属性**：权重必须用 `set_bone_weights(slot, per_vertex_array)` **逐槽**设置（4 槽/顶点，扁平 `PackedInt32Array` / `PackedFloat32Array`，写成嵌套数组是 Parse Error）。导出时把权重存进 `metadata/skin_weights`，运行时按槽拆列再设置。
- **蒙皮要求骨骼变换非退化**：零长度骨骼会让皮肤矩阵 `det == 0`，求逆爆掉。网格场景给每根骨骼补 `rest = Transform2D(1,0,0,1,1,0)`（纯缩放，不是旋转，不会覆盖动画）。
- 顶点预算：小部件（手/脚/肩/颈/头/发）24~64，主部件（躯干/大腿/小腿/前臂）64~160。当前 56/132 实测轮廓平滑且总顶点仅 1692。

### 9.9 2D 骨骼流水线（2026-12-11 实测，一键可跑）
**一条命令跑完整链路**：`scripts/rig_pipeline.py --body <A-pose RGBA> --out DIR [--outfit <A-pose 服装 RGBA>]`
八步：`apose → split → animate → gate → outfit → export → merge_outfit → export_outfit`，任一步失败即停并写 `pipeline.json`（含每步耗时与返回码）。mage 实测 14.4s 全绿。
| 脚本 | 职责 |
|---|---|
| `rig_pipeline.py` | 编排 + 失败即停 + pipeline.json |
| `rig_apose.py` | A-pose 关节检测（手臂轴线最小二乘拟合）、hair/hem 次级骨 |
| `rig_bone_split.py` | 按最近骨骼段切分 + 头发按颜色切分 + 兜底填充 |
| `rig_mesh.py` | 轮廓追踪 + 蒙皮权重（网格变形的关键一步） |
| `rig_animate.py` | idle/walk/run 模板 + 次级跟随轨道 |
| `rig_gate.py` | 四项硬门禁（退出码 0/1） |
| `rig_outfit.py` | 服装层对齐/切分/绑骨/合并 |
| `rig_export.py` | Godot 4.8 .tscn（`--append` 追加服装层） |
| `rig_driver.gd` | 运行时自采样关键帧驱动骨骼 + 部件重投影 |
导出坑：`--append` 追加的 `ext_resource` 声明**必须插到文件头部**（插到尾部直接 Parse Error）；服装块只能用 outfit 自己的 piece 列表（误用顶层 `parts` 会导出 18 个错 sprite）。

### 9.9 2D 骨骼流水线（2026-12-11 实测）
- **绑骨输入必须是 A-pose（硬性前提，踩过的坑）**：站姿双臂贴身时，手臂与躯干之间没有背景像素，任何旋转都会撕裂腋下露洞——这不是算法缺陷，是输入姿态问题。流程：先用 `comfy-image-edit` 把定妆图改成 A-pose（双臂外展约 35–40°、肘直、掌心向下、手臂与躯干间有清晰背景间隙、其余完全一致），再 BiRefNet-HR 抠图。验收：alpha 剖面在手臂高度出现 3~5 个独立连通块（证明已分离）。
- `scripts/rig_apose.py`（A-pose 专用）：逐行取手臂独立连通块圆心 → 最小二乘拟合手臂轴线 → 肩/肘/腕沿该线推出；腿部按左右半区在膝/踝高度取质心。实测比按比例猜准得多。
- `scripts/rig_bone_split.py`：按「像素归属最近骨骼段」分区，边界落在两骨骼中垂线（解剖式），支持 A-pose rig（从骨骼层级推线段）、叶骨补合成尾段、自动识别中轴骨（torso/spine/chest/hip）。覆盖率 ~1.0001（无重叠无遗漏）。
### 9.9 2D 骨骼流水线（2026-12-11 最小闭环实测通过）
- 三段脚本：`scripts/rig_split.py`（部件切分 + 关节推导 + rig.json）→ `scripts/rig_export.py`（Godot .tscn）→ `rig_driver.gd`（运行时驱动）。
- **Godot 4.8 API 事实（实测，勿凭记忆写）**：`Sprite2D` **没有** `bone_path` 属性；`BoneAttachment2D` 类不存在；Sprite2D 挂在 Bone2D 下会继承整条骨骼链而错位。正确做法：部件 Sprite2D 留在 `Parts/` 下按画布坐标摆放，运行时脚本按 `sprite.global_transform = bone.global_transform * rest_offset` 重投影。rest_offset 在 `_ready` 里用 `bone.global_transform.affine_inverse() * sprite.global_transform` 捕获，静止姿态因此逐像素精确（实测静止/恢复帧 sha256 完全一致）。
- **.tscn 骨骼父路径必须写完整链** `Skeleton2D/root/hip/...`；只写直接父名会让 Godot 只加载前两级（实测只有 root+hip 被创建）。
- **部件贴图是全画布尺寸**（2048² 透明图，只有该部件像素不透明），Sprite2D 位置必须 (0,0)，不是部件 bbox 原点。
- **刚性部件必须关节重叠**：切分时相邻部件在关节处互相重叠约 1.4% 身高（实测 25px/1788px），否则旋转即露洞。`rig_split.py` 已内置 `OV`。覆盖率会因此 >1（实测 1.099），属预期。
- **关节混合（已实现）**：`scripts/rig_blend.py` 生成每部件到关节的距离权重场（smoothstep，半径默认 3.5% 身高），`rig_blend.gdshader` 按 `src = mix(T_own^-1(T_parent(p)), p, w)` 做像素级混合。驱动端判断"是否变形"必须比较**当前 global_transform 与 rest 捕获**，不能用 `bone.rotation`（rest 旋转在 rest 矩阵里，rotation 属性恒为 0——踩过）。
- **当前能力边界（实测，勿夸大）**：刚性 + 1.4% 关节重叠 + 混合 shader 可让躯干/大腿接缝平滑、肩部摆动自然（跨步帧与静止帧平均像素差 1.626）；但部件外缘在关节外侧仍有可见硬边与细缝，因为切分边界是矩形而非解剖曲线。要彻底消除需按解剖轮廓切分或引入三角网格权重，**尚未实现**。
- **动画（`scripts/rig_animate.py`）**：idle 48f/2s、walk 24f/1s、run 18f/0.75s 模板，骨骼旋转关键帧 + root 起伏；输出 `animations.json`（引擎无关）与 Godot `AnimationLibrary`。循环接缝比实测 idle 1.0 / walk 1.25 / run 1.07（门禁 ≤3）。A-pose 手臂外展约 40°，需 `POSE_OFFSET` 左臂 -38°、右臂 +38° 才能垂下（Godot 2D 顺时针为正）。
- **AnimationPlayer 可以用（上轮的「不能用」结论是错的，已纠正）**。三个真实坑：
  1. **`Bone2D.rest` 会静默覆盖动画**：`rest` 是骨骼静止变换，赋值后骨骼按该矩阵重算局部旋转，动画的 `rotation` 被吃掉。导出时**绝不要给骨骼写 `rest`**（最小场景实测：同一条轨道在无 `rest` 的 Bone2D 上 rot 0→1.2，有 rest 时恒为 0）。
  2. **`root_node` 相对 AnimationPlayer 自身解析**：player 在 `MageRig/APTest/AP` 时要写 `../..`；写 `..` 或 `"."` 无效（`"."` 会报 invalid root_node）。轨道路径则从 `root_node` 起算，写成 `Skeleton2D/<链>:rotation`。
  3. **手写 `Animation` 的 `.tres` 不可靠**：`tracks/N/type` 必须是数字枚举，写成 `"value"` 会**静默加载成空库**（`get_animation_list()` 返回空、不报错）。改为生成 `build_anim_library.gd`，由 Godot 自己 `ResourceSaver.save` 序列化（实测 3 动作/43 轨道/err=0）。
  `rig_driver.gd` 现在只负责每帧按 `bone.global_transform * rest_offset` 重投影部件（因为 Sprite2D 无 `bone_path`、挂 Bone2D 下会继承整条链），动画由真正的 `AnimationPlayer` 播放。
- **肩部尖刺已修复**：`rig_apose.py` 增加 `shoulder_l/shoulder_r` 横骨，肩/斜方肌区域归横向肩骨而非竖直脊柱骨，否则脊柱骨会斜切出三角形尖刺（实测修复后平滑）。
- **换装（`scripts/rig_outfit.py`，已验证）**：服装层也必须先改图为 A-pose；按身体高度缩放对齐（实测 scale 0.97）后按**服装结构**切分（body/skirt/collar/sleeve），**绝不能按身体骨骼段切**（会把裙摆撕开、袖子断在手肘、身体从缝里露出）；**整件袍子绑同一根骨骼**（collar 绑 neck + bodice 绑 spine 会在颈部拉开横向断层），全部绑 `spine` 可保持连续，代价是袖子随身体摆动（刚性布料首版取舍）；服装 sprite 设 `z_index=10` 盖住身体。实测同一 rig 同一动画换装零重做。
- **量化门禁（`scripts/rig_gate.py`，四项硬门，退出码 0/1）**：
  | 门 | 指标 | 阈值 | mage 实测 |
  |---|---|---|---|
  | 关节位置 | 关节到所属部件像素最近距离 + 侧向偏移 | ≤12px（肩骨 30px） | 14/14 PASS |
  | 接缝 | 相邻部件重叠 / 较小者 | ≤0.25 | 27 对 PASS |
  | 穿洞 | 轮廓内无归属像素 / 覆盖率 | ≤0.2% / 0.999~1.35 | 0px / 1.0 PASS |
  | 循环闭合 | wrap 步长 / 中位步长 | ≤3.0 | 1.25 PASS |
  门禁判定三个坑：① 关节天然落在两部件**边界**上（像素归属互斥），不能用「点在部件内」判定，要用「到部件像素最近距离」；② 肩（锁骨）骨横跨斜方肌，质心必然偏内，侧向阈值须单独放宽；③ 腕关节不能用手臂拟合线外推（会跑到手掌外），必须取手部最外连通块质心。
- **正面视角动画的角度上限（Gemini 裁决，`.omo/drafts/2d-rig-anim-front-view-verdict-2026-12-11.md`）**：正面视角下 Z 轴旋转读作左右摆，大角度必然交叉成 X。walk thigh ≤±8°、run ≤±15°，shin 再减半（walk ±6.5°、run ±11°），foot ≤±2.5°（鞋是横向宽形状，绕踝转几度就甩很远，实测会脱开）。帧数不变（24/18/48）。
- **次级运动**：`rig_apose.py` 产出 `hair`/`hem` 骨骼；头发按**颜色**（亮 + 低饱和 sat<0.10）从 body 切出独立部件；`rig_animate.py` 的 `SECONDARY = {跟随骨: (驱动骨, 相位滞后, 振幅系数)}` 生成跟随轨道（hair→head 0.10/1.6，hem→spine 0.14/1.2）。
- **切分必须兜底填充**：按颜色/特殊骨骼切分后一定会有未归属像素（实测头发切分在头顶留 28k px 洞）。`rig_bone_split.py` 末尾做多源 BFS 把未归属像素归给最近部件，覆盖率恒为 1.0。
- **锁骨骨骼的双重身份**：段要从脊柱中线横到肩关节才能覆盖斜方肌（否则 28k px 洞），但**骨骼本身必须留在肩关节**（写成段起点会让关节跑到身体中心，侧向误差 141px）；门禁对 shoulder 的侧向阈值须放开，只查最近距离。
- **neck 段要短**：neck 的自然段（neck→head 原点，35px）会吞掉整个头（重叠 87%），改为肩线上方 45px 的短段。
- 已知缺陷（未解决）：run 最后一帧腿部仍有轻微交叉；袖子随身体而非手臂摆动（刚性布料取舍）；body 层无独立衣摆，hem 为占位骨。
- 验收：静止帧 sha256 幂等 + 跨步帧像素差 >1 + 覆盖率 1.0~1.1 + Godot 加载零 ERROR + 循环接缝比 ≤3。
- 验收：静止帧 sha256 幂等 + 跨步帧变化 + 覆盖率≈1.0~1.1 + Godot 加载零 ERROR。

### 9.8 2D 骨骼身体/服装分层（2026-12-11 定案）
- 原则：2D 骨骼要「身体层可绑骨 + 服装层可换装」，两层必须**分别生成**。原立绘里被服装遮挡的身体像素并不存在，任何分割（BodySegment/ClothesSegment/SAM2）都只能抠出服装轮廓，袍下身体是洞，一驱动骨骼就穿帮。禁止用分割当分层。
- 路线：`comfy-image-edit`（H3-Image 图生图，Q6_K + 4B 编码器，6 步）从定妆图改出两层——
  身体层 prompt 要点：Remove the long outer robe and wide sleeves entirely / Keep only the same woman's body underneath / fitted dark underlayer bodysuit covering torso and legs / same face and same standing pose / full body head to toe visible；
  服装层 prompt 要点：Show only the outer garment as a separate object / empty hollow garment shell with no body inside / front view, flat lay, centered。
- 生成后各自 BiRefNet-HR 语义抠图（§6.4 只出 alpha、原分辨率不缩放），入档 `07_rig_layers/`（body_layer_raw/rgba、robe_layer_raw/rgba、对照图）。
- 反例留档（2026-12-11 复验，勿再尝试）：Qwen-Image-Layered 的 GGUF 量化版本**内容不是 layered 模型**——ModelScope unsloth 的 Q5_K_M(15G) 与 Q6_K(17G) 头部 `general.architecture` 均为 `qwen_image`，tensor 结构（img_in.weight [64,3072]、proj_out.weight [3072,64]）是普通 Qwen-Image，缺 layered 的 RGBA 通道结构。实测 861s 出紫噪全损。要用 layered 只能走官方 safetensors（bf16 40.9G / fp8mixed 20.5G，后者 24G 卡吃紧）。当前生产路线是改图分层。ModelScope 取官方：`https://modelscope.cn/models/Comfy-Org/Qwen-Image-Layered_ComfyUI/resolve/master/split_files/diffusion_models/qwen_image_layered_fp8mixed.safetensors`。
- 换装收益：动作绑在身体层上，换装只替换 robe 层贴图，动作零重做；这是 2D 骨骼相对视频生成管线的核心优势。

- 服务器编码（PNG 帧序列 → mp4）：用 `/usr/bin/ffmpeg`（6.1.1，已实测含 libx264/libx264rgb/aac/libmp3lame，2026-12-10 核验，不要误判缺库）；参数顺序硬规则：全部 `-i` 输入写完之后再写 `-map/-c:v/-crf/-pix_fmt` 等输出选项——把 `-c:v libx264` 写到第二个 `-i lavfi` 之前会被当成输入解码器，误报 `Unknown decoder 'libx264'`（实测教训，非缺库）。标准命令：`ffmpeg -y -framerate 24 -i frame_%04d.png -f lavfi -i anullsrc=channel_layout=stereo:sample_rate=44100 -map 0:v -map 1:a -shortest -c:v libx264 -crf 14 -pix_fmt yuv420p out.mp4`（静音 AAC 防 VHS 抽音轨失败）。裁剪已有 mp4 同样遵守输入在前、输出选项在后，`-vf trim=end_frame=M,setpts=PTS-STARTPTS` 写在输出段，裁后 ffprobe 验帧数 == M 再上传。

### 9.4 SCAIL 替换生成
- ComfyUI-SCAIL2-Easy multi_ref 工作流（服务器 `workflows/` + 归档 submit JSON 为蓝本）；权重 `wan2.1_14B_SCAIL_2_int8_convrot`（nvfp4 在 AMD 实测不可用）、`sage_attention=disabled`（AMD 硬性）、Lightx2v rank64 替 rank128、DPO LoRA、steps 8 / simple / euler / denoise 1 / shift 5、WanChunkFeedForward 2/4096。
- 输入归一按 §6.1：四视图经 ResizeImageMaskNode 短边 512 且多重 32、guide 经 FitVideo custom 384×512（视频分辨率默认值固定 384×512，Owner 2026-12-10 定；512p 仅明确要终版质量时临时改）。
- 参考图只用同一条转台视频帧四视图（正/背/左右），光影与背景一致；禁止基准设计图作 SCAIL 参考。
- replacement 模式：输出黑底（与 guide 绿幕无关），prompt 写明 pure black background + 主体替换描述 + static side camera / running cycle 保持。
- 帧数可预算（源码定案）：SCAIL2-Easy nodes.py 以 `_wan_frame_count_floor` 把 generation_length 向下取整到 ≡1 (mod 4) 时间网格；单 chunk（输入 ≤ chunk_frames 默认 81）时输出准确 O = 1+((M−1)//4)*4（五点实测全中：18→17、25→25、28→25、38→37、56→53）；多 chunk（M>81）每 chunk 有 overlap 舍弃，预算不适用，先把输入控制在单 chunk 内。流程：先 `scripts/frame_window.py --budget --cycle N` 算最小输入 M（使预测 O ≥ N+前预留8+后预留3），按数裁 guide 到恰好 M 帧再生成；生成后程序断言实测 O == 预测 O（不一致 exit 2，属配置/版本漂移停报），并按尾窗 [O−N−3, O−3) 取帧（前后各预留至少 3 帧，前部最大化越过暖机区 ~8 帧），跑接缝门。禁止手数帧数、禁止按输出帧数倒推截短 guide。
- 归档 UI 工作流的 reference_3 归一节点接线缺失（已知坑）：以 API JSON（点分键 `resize_type.*`）为执行源，提交前逐路核验四路参考图都过 ResizeImageMaskNode。
- 输出在服务器 `/tmp/comfy_output/SCAIL2/`（非 `~/ComfyUI/output`）；提交包装 `{"prompt":…,"client_id":…}`；轮询用 `scripts/poll_prompt.py`；生成前后重启与 20 分钟熔断按 §6.6。
- 输出帧数由预算公式决定（见上条），不是「guide 帧数−1」的经验值；实测帧数与预测不一致时按 exit 2 停报，不要按经验值放行。

### 9.5 抠图与精灵交付
- `scripts/biref_matte_batch.py`：BiRefNet-HR（MIT）、refine_foreground=True、输出 0 = RGBA；上传用唯一文件名（防 ComfyUI 重名自动加 `(1)` 导致用错帧）；断点续跑跳过已存在 >1000B。
- 只出 alpha（§6.4）：原分辨率、不缩放、不对齐；GIF（duration 42ms、loop=0、棋盘格）仅预览，交付以 RGBA 帧序列为准。

### 9.6 验收清单（六项全过才算完成）
1. 基准视频周期三差值达标（§9.3）。
2. 目标角色身份一致（发型/服装/配饰与四视图参考一致）。
3. 服装核查：未把 guide 模型服装颜色/款式带入成片（§6.5 下游核查）。
4. 抠图完整性：银白发等近背景色部位无缺损，边缘无背景色晕。
5. 阶段留档完整（§6.2）：源模型+动画、脚本、guide、SCAIL 输出、抠图帧、精灵、manifest 含哈希与许可。
6. 循环接缝：最终精灵的接缝差（末帧→首帧像素差）≤ 3× 中位步差，且首帧步差（f01→f02）≤ 3× 中位步差；不过不得直接交付，按 §9.4 截尾对策或 guide 接缝帧融合处理后复验。

### 9.7 已知边界（照实说）
- Mixamo 动画库无目标动作（如跑步）时用同套装内完整周期动作替代（Walking 25f / Idle 201f 已备），在规格文档中记录替换。
- Idle 类无精确子周期（Mixamo Idle 姿态慢漂移，无严格周期段）：接缝只能最小化不能归零。首帧闪烁主因三层叠加——guide 段接缝失配（实测 seam/中位步差 6.1×）× SCAIL 截尾缺帧（28→25）× chunk 起始暖机（前 5 帧步差显著偏高），原始输出接缝差可达中位步差的 20×；对策见 §9.4 与验收门 §9.6-6。
- 角色类资产禁止单图三维重建（Trellis 人物实测破碎）；本流水线只用现成原配模型摆拍。
- Mixamo 许可：模型文件不可单独再分发；商用项目细则以 Mixamo 条款为准，manifest 必须记录来源与哈希。
