# Solaris Motion Mixer（动作混合器 v2）

[English README](README.md)

面向 **Houdini Solaris (LOPs / OpenUSD)** 的轻量级**非线性刚体动画排程与混合工具**。

[![Solaris Motion Mixer 演示视频](docs/images/demo_poster_zh.jpg)](https://github.com/lggit123/solaris-motion-mixer/releases/download/v2.0.1/solaris_motion_mixer_demo_zh.mp4)

> ▶ **[观看 1080p 演示视频 — 中文版（47s MP4）](https://github.com/lggit123/solaris-motion-mixer/releases/download/v2.0.1/solaris_motion_mixer_demo_zh.mp4)** · **[英文完整版：含 Ctrl+K 切断、叠加层与 MM Box（56s MP4）](https://github.com/lggit123/solaris-motion-mixer/releases/download/v2.0.1/solaris_motion_mixer_demo_en.mp4)**
> 以家具组装与大量五金安装为例：利用 USD 集合与 `%attribequals` 语法快速准备局部动作，在一个面板内完成排程、接龙、错开、切断与缓动微调。

## 核心特性

- **天然契合 USD 批量装配场景（如家具/工业拆装动画）** — 上游用 USD 集合（`/Cabinet.collection:dowels`）和 `%attribequals(...)` 语法，几个原生 `Transform` LOP 即可驱动几十件零件与五金的局部安装动作；下游在 Motion Mixer 单面板内完成全部时间排程、接龙、错开、切段与叠层微调。
- **原生节点参数即唯一真源** — 不保存隐藏数据块或外部工程文件，无需手动点击“更新”。所有排程数据保存在 HDA 参数与原生 `Transform` LOP 上，撤销/重做、`.hip` 存档重开、上游动画重新生成及 USD ROP 组合结构均完全原生兼容。
- **两个简洁 LOP 节点（Tab 菜单输入 `mm` 即可搜到）**：
  - **`mm_layer`** — 非线性重定时、缓入缓出、倒放、切段合并、多物体错开、逐 prim 时间曲线以及 HDA 内部原生 `Transform` 叠加层。参数面板仅明文显示 `Target`，全部时间编辑在时间线面板完成。
  - **`mm_stage`** — 按局部增量叠加多条 USD 变换动画流（`D_k(t) = L_k(clamp(t, a_k, b_k)) * inverse(L_k(a_k))`），完整保留输入 0 的 `xformOpOrder`、pivot、inverse、reset、reference、payload 与 variant。
- **成熟 NLA 交互体验 + MM 工具箱**：
  - 悬停光标提示、拖动实时数值 HUD、段前/段后保持延伸线、多物体错开真实尾带、条内时长与速度倍率（`36 · 1.1×`）。
  - 拖动自动吸附与全高对齐参考线（吸附播放头、其他片段端点、播放范围、原生书签及 `1.0×` 原速时长；按住 `Alt` 临时切换）。
  - 单链空祖先自动合并、折叠组汇总包络条（支持整组拖动）、空白处框选多条时间条、批量编辑、起点递进与接龙（前末+N）错开模式、复制/粘贴时间设置。
  - 内置中英文双语界面。

![Solaris Motion Mixer 时间线](docs/images/timeline_zh.png)

![MM 工具箱](docs/images/mmbox_zh.png)

---

## 环境要求

- **Houdini 22.0+**（已在 Houdini 22.0.466、Python 3.13、OpenUSD 26.05、NumPy 2.3+ 验证）
- 支持 Linux / Windows / macOS

---

## 安装方式

### 方式一：一键安装脚本（推荐）

克隆或下载解压本仓库到任意目录，运行：

```bash
python3 install.py
```

常用参数：

```bash
# 持久指定中文或英文界面
python3 install.py --lang zh
python3 install.py --lang en

# 指定自定义 Houdini 配置目录
python3 install.py --houdini-dir ~/houdini22.0

# 卸载
python3 install.py --uninstall
```

安装完成后重启 Houdini 即可。

### 方式二：便携手动安装

1. 将整个 `solaris-motion-mixer` 文件夹放入 Houdini 的 `packages/` 目录（例如 `~/houdini22.0/packages/solaris-motion-mixer`）。
2. 将 `solaris_motion_mixer.json` 复制到 `~/houdini22.0/packages/` 根目录。
3. 重启 Houdini。

---

## 快速上手

1. 在 `/stage`（Solaris）按 `Tab` 输入 **`mm`**，创建 **`mm_layer`**（需要合并多条动画流时创建 **`mm_stage`**）。
2. 将上游 USD 动画接入 `mm_layer` 并选中该节点。
3. 打开 Python Panel，选择 **Motion Mixer v2**（可在动画编辑器旁另开 **MM Box / MM 工具箱** 辅助批量调关键帧缓动）。
4. 在视口选中一个或多个物体，点击面板左上角 **`+item`** 添加到时间线。
5. 拖动条身移动、拖动两端或 `Shift + 中键` 伸缩时长、拖动顶部小三角调缓入缓出；右键片段可切段、合并、添加原生叠加层或时间曲线、复制/粘贴时间设置。

---

## 手势与快捷键速查

| 操作 | 方式 |
| --- | --- |
| 移动片段 / 伸缩时长 / 调缓入缓出 | 左键拖动条身 / 两端 / 顶部三角 |
| 以较远端为支点等比缩放 | `Shift + 中键` 拖动片段 |
| 拖动时临时切换吸附 | 按住 `Alt` |
| 多选时间条 | `Ctrl + 左键` 或时间线空白处左键拖框 |
| 平移 / 缩放时间轴 | 中键拖动或 `Shift + 滚轮` / 右键拖动或 `Ctrl + 滚轮` |
| 适配全范围 / 适配选中片段 | 双击标尺或 `Home` / `F` |
| 选中片段起点 / 终点对齐播放头 | `[` / `]` |
| 在播放头切断选中片段 | `Ctrl + K` |
| 清除选择 / 取消拖动 | `Esc` |
| 在叠加层 / 时间曲线行加关键帧 | `Alt + 左键` 点击层时间区 |
| 删除选中的时间线关键帧 | `Delete` / `Backspace` |

---

## 中英文切换

界面语言按以下优先级自动读取：

1. `MOTION_MIXER_V2_LANG`（`zh` 或 `en`）
2. `HOUDINI_UI_LANGUAGE` / `HOUDINI_LANG`
3. 系统语言 `LC_ALL` / `LC_MESSAGES` / `LANG`

如需持久切换，运行 `python3 install.py --lang zh`（或 `--lang en`）后重启 Houdini 即可。

---

## 开发与测试

使用 Houdini 的 `hython` 运行自包含无界面测试套件（中英文双环境）：

```bash
python3 scripts/run_tests.py
```

重新构建中英文 HDA：

```bash
hython scripts/build_hdas.py
```

## 开源协议

[MIT](LICENSE)
