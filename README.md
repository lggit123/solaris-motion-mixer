# Solaris Motion Mixer

[中文文档](README_zh.md)

A lightweight, native-first **NLA (Non-Linear Animation) scheduler and rigid-body transform mixer** for **Houdini Solaris (LOPs / OpenUSD)**.

[![Solaris Motion Mixer Demo Preview](docs/images/demo_preview_en.gif)](https://github.com/lggit123/solaris-motion-mixer/releases/download/v2.0.1/solaris_motion_mixer_demo_en.mp4)

> ▶ **[Watch Full 1080p Demo Video — English (56s MP4)](https://github.com/lggit123/solaris-motion-mixer/releases/download/v2.0.1/solaris_motion_mixer_demo_en.mp4)** · [中文演示视频 (47s MP4)](https://github.com/lggit123/solaris-motion-mixer/releases/download/v2.0.1/solaris_motion_mixer_demo_zh.mp4)
> Furniture assembly & batch hardware workflow: USD collections (`/Cabinet.collection:dowels`) + `%attribequals` prep, one-panel NLA choreography, `Ctrl+K` segment cutting, native `Transform` offset layers, and **MM Box** live Bezier easing.

## Why Solaris Motion Mixer?

- **Built for USD-native batch workflows (e.g., product & furniture assembly)** — Drive dozens of parts or hardware pieces with a handful of upstream `Transform` LOPs using standard Solaris USD patterns (collections, `%attribequals(...)`), then choreograph, stagger, cut, and layer all timing inside one panel.
- **Native USD & Houdini parameters as the single source of truth** — No hidden JSON blobs, no external project files, no manual "Update" button. Everything lives on standard HDA parameters and native `Transform` LOPs, so Undo/Redo, `.hip` save/reopen, upstream regeneration, and USD ROP composition preservation work natively.
- **Two clean LOP nodes (search `mm` in Tab menu)**:
  - **`mm_layer`** — Non-linear retiming, easing, reversing, segment cutting/merging, multi-object staggering, per-prim time curves, and internal native `Transform` offset layers. Its parameter pane exposes only `Target`, keeping all timing edits in the timeline panel.
  - **`mm_stage`** — Stacks multiple animated USD transform streams by local delta (`D_k(t) = L_k(clamp(t, a_k, b_k)) * inverse(L_k(a_k))`) while preserving input 0's `xformOpOrder`, pivots, inverses, resets, references, payloads, and variants.
- **Purpose-built NLA Timeline + MM Box**:
  - Live hover cursors, drag value HUD, hold extension lines, real multi-object stagger tails, and inline speed readouts (`36 · 1.1×`).
  - Magnetic snapping with full-height alignment guides (playhead, other clip edges, playback range, native bookmarks, and `1.0×` native speed; hold `Alt` to toggle).
  - Compact single-child ancestor grouping, collapsed group summary bars with whole-group drag, marquee multi-selection, batch editing, and sequence/chain staggering.
  - Built-in English and Chinese UI.

![Solaris Motion Mixer Timeline](docs/images/timeline_en.png)

![MM Box](docs/images/mmbox_en.png)

---

## Requirements

- **Houdini 22.0+** (tested on Houdini 22.0.466, Python 3.13, OpenUSD 26.05, NumPy 2.3+)
- Linux, Windows, or macOS

---

## Installation

### Option 1: One-command installer (Recommended)

Clone or download this repository anywhere on your machine, then run:

```bash
python3 install.py
```

Optional flags:

```bash
# Force Chinese or English UI persistently
python3 install.py --lang zh
python3 install.py --lang en

# Target a custom Houdini preference directory
python3 install.py --houdini-dir ~/houdini22.0

# Uninstall
python3 install.py --uninstall
```

Restart Houdini after installing.

### Option 2: Portable manual package install

1. Place this `solaris-motion-mixer` folder inside your Houdini `packages/` directory (e.g. `~/houdini22.0/packages/solaris-motion-mixer`).
2. Copy `solaris_motion_mixer.json` directly into `~/houdini22.0/packages/`.
3. Restart Houdini.

---

## Quick Start

1. In `/stage` (Solaris), press `Tab` and type **`mm`** to create **`mm_layer`** (and **`mm_stage`** when merging multiple animation streams).
2. Connect your animated USD input to `mm_layer` and select the node.
3. Open a Python Panel pane and choose **Motion Mixer v2** (and optionally **MM Box** docked next to your Animation Editor).
4. Select one or more prims in the Scene Viewer and click **`+item`** in the top-left header to add them to the timeline.
5. Drag clips to move, drag edges (or `Shift + Middle-drag`) to retime, drag top triangles to adjust ease-in/ease-out, and right-click rows/clips to cut segments, add native offset layers, or add time curves.

---

## Gestures & Shortcuts

| Action | Control |
| --- | --- |
| Move clip / Resize edges / Adjust ease | Left-drag clip body / edges / top triangles |
| Proportional scale from opposite edge | `Shift + Middle-drag` on clip |
| Toggle snapping temporarily while dragging | Hold `Alt` |
| Multi-select clips | `Ctrl + Click` or Left-drag marquee on blank timeline |
| Pan / Zoom timeline | Middle-drag or `Shift + Wheel` / Right-drag or `Ctrl + Wheel` |
| Fit full range / Fit selected clips | Double-click ruler or `Home` / `F` |
| Align selected clip start / end to playhead | `[` / `]` |
| Cut selected clips at playhead | `Ctrl + K` |
| Clear selection / Cancel drag | `Esc` |
| Add keyframe on layer / curve row | `Alt + Left-click` on layer timeline |
| Delete selected timeline keyframes | `Delete` / `Backspace` |

---

## Language Switching

UI language is automatically detected in this priority order:

1. `MOTION_MIXER_V2_LANG` (`en` or `zh`)
2. `HOUDINI_UI_LANGUAGE` / `HOUDINI_LANG`
3. System locale (`LC_ALL`, `LC_MESSAGES`, `LANG`)

To persist a language choice, re-run `python3 install.py --lang en` (or `--lang zh`) and restart Houdini.

---

## Development & Tests

Run the self-contained headless test suite (English + Chinese locales) using Houdini's `hython`:

```bash
python3 scripts/run_tests.py
```

Rebuild the English and Chinese HDA libraries from source:

```bash
hython scripts/build_hdas.py
```

## License

[MIT](LICENSE)
