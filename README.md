# Blender Tutor

Guided, in-viewport tutorial overlays for **Blender 5.x**. Feed it a tutorial as a
step file and it walks you through the real UI: everything except the control you
need is dimmed, the target gets a pulsing highlight frame and anchor ring, an
instruction card explains the step — and most steps **auto-advance the moment
Blender's state shows you did it** (modifier added, mode changed, vertices moved,
material assigned, …).

Pairs with an AI assistant (Claude + [blender-mcp](https://github.com/ahujasid/blender-mcp))
that *compiles* any web tutorial — blog post, manual page, article — into a step
file, translating outdated hotkeys/menus to your Blender version along the way.
The add-on itself has **no dependencies** and works standalone.

```
tutor/
├─ addon/blender_tutor/        # the extension (single-file add-on + manifest)
├─ addon/blender_tutor-0.1.1.zip
├─ tutorials/                  # compiled tutorial step files (.json)
│  ├─ demo-smooth-cube.json        6-step engine demo
│  ├─ low-poly-landscape.json      24 steps, compiled from a 2017 Medium article
│  └─ low-poly-tree.json           18 steps, compiled from a YouTube video transcript
└─ shots/                      # verification screenshots
```

## Install

Blender 5.0+ · `Edit ▸ Preferences ▸ Get Extensions ▸ ⌄ (top-right) ▸ Install from Disk…`
→ pick `blender_tutor-0.1.1.zip`. (Drag-and-dropping the zip onto Blender works too.)

## Use

1. In the 3D viewport press **N** → **Tutor** tab → **Load Tutorial…** → pick a `.json`.
2. The **Tutor sidebar panel is the guide**: step count, instruction text,
   hints, whether the step auto-advances or waits for you, and the hotkeys.
   Follow the highlight in the UI — steps with a detector advance the moment
   you complete them.
3. **Ctrl+Alt+→ / Ctrl+Alt+←** — next (or skip) / back, from any editor.
4. Progress also mirrors into the status bar at the bottom of the window.
5. Prefer floating instructions? **Pop Out Card** opens the instruction card
   in its own OS window — drag it to a second monitor. There's also an
   *Overlay card in viewport* toggle (off by default) for the classic
   in-viewport card, and *Dim other panels* to switch the mask off.

The overlay is **screen-dimension-agnostic**: targets are semantic
("the Properties editor's icon column"), resolved live every frame from your
actual layout, and all sizes scale with your UI Scale preference. Resize,
re-arrange, or run on any monitor — the mask follows. If a tutorial targets an
editor you don't have open, the card tells you to open one instead of pointing
at nothing.

## Tutorial file format

```jsonc
{
  "title": "Low Poly Mountain Landscape",
  "source": "https://…",                 // where it was compiled from
  "author": "…",                          // credit the original author!
  "blender": "5.1",                       // version it was authored against
  "video": "https://youtube.com/watch?v=…",   // optional; see below
  "outro": "shown on the finish card",
  "steps": [
    {
      "text": "Click 'Add Modifier', then Generate ▸ Subdivision Surface.",
      "target": {"area": "PROPERTIES", "region": "WINDOW"},   // optional
      "anchor": [0.5, 0.94],              // optional, fraction of target rect
      "sub": [0.0, 0.8, 1.0, 1.0],        // optional sub-rect of the target
      "check": "has_mod('Cube', 'SUBSURF')",   // optional auto-advance detector
      "hint": "smaller gray line under the text",              // optional
      "missing": "shown if the target editor isn't open"       // optional
    }
  ]
}
```

If the file's `blender` major version doesn't match the running Blender, the
panel shows a soft warning — the tutorial still runs.

**Credit & the Source/Video buttons.** Compiled tutorials must credit the
original: name the work, author, year, and platform in `author` AND in the
first step's text. When `source` is a URL the Tutor panel shows a **Source**
button that opens the original in the browser. The optional `video` field adds
a play button: a **URL streams** in a minimal browser player (YouTube URLs get
a chromeless autoplay embed; internet required, nothing is downloaded), while
a **local file path** (relative to the .json) plays *inside Blender* in a
floating Video Sequencer preview window — useful for offline or self-recorded
material. Never download or redistribute someone else's video with a tutorial.

### Targets (semantic, never pixels)

- `area`: `VIEW_3D`, `PROPERTIES`, `OUTLINER`, `NODE_EDITOR`, `IMAGE_EDITOR`,
  `DOPESHEET_EDITOR`, … (largest matching area wins)
- `region` (within the area): `WINDOW`, `HEADER`, `TOOL_HEADER`, `TOOLS` (left
  toolbar), `UI` (N-sidebar), `NAVIGATION_BAR` (Properties icon column)
- `{"tab": "MODIFIER"}` — **exact Properties tab icon** (`MODIFIER`,
  `MATERIAL`, `WORLD`, `DATA`, …). The engine computes the icon's true
  position from Blender's live tab list, so the ring lands ON the icon at any
  window size or UI scale. Always prefer this over nav-bar fractions.
- `anchor`: where the pulsing ring sits inside the target, `[0..1, 0..1]`
  from bottom-left. Keep it approximate and put precision in the text.
- No `target` → an info step: no dimming.

### Check expressions

Evaluated every 0.2 s with `bpy / C / D` plus these helpers (all live-state,
Edit-Mode safe — mesh helpers read the bmesh while you edit):

| helper | meaning |
|---|---|
| `active()`, `selected()`, `mode()` | active object / selected objects / `C.mode` string |
| `obj(name)` | `bpy.data.objects.get(name)` |
| `has_mod(name, TYPE)`, `modifier(name, TYPE)` | modifier presence / instance |
| `prop_tab()` | which Properties tab is open (`'MODIFIER'`, `'MATERIAL'`, …) |
| `area(TYPE)`, `space(TYPE)`, `region_open(TYPE, REGION)` | layout queries |
| `vcount(name)`, `selcount(name)` | live vertex count / selected-vertex count |
| `vspan(name, axis)`, `vzmax(name)` | live bounds extent / highest vertex Z |
| `matfaces(name, slot_index)` | faces assigned to a material slot |
| `view_persp()` | `'CAMERA'` when looking through the camera (Numpad 0) |
| `skinmin(name)` | smallest Skin-modifier vertex radius (detects skin-thinning) |
| `shading()` | viewport shading type: `'SOLID'`, `'MATERIAL'`, `'RENDERED'`, … |

A failing/erroring check just doesn't advance (enable the `tutor_debug` scene
property to see the error in the panel). Steps that are artistic judgment calls
("shape it until you like it") should simply omit `check`.

### Authoring rules

1. **Semantic targets only** — never absolute pixels; they must survive any layout.
2. **Stamp `blender`** with the version you authored/verified against, and
   **credit `source`/`author`** for compiled tutorials.
3. Phrase hotkeys for the **default keymap** and put menu paths in the text as
   ground truth (menus work in every keymap).
4. When compiling an old tutorial, **translate the interaction model**
   (e.g. 2.7's right-click-select / `W` specials menu / `Ctrl+Tab` face mode →
   left-click select / right-click context menu / `3` face mode, X-Ray `Alt+Z`).
5. Give steps whose target editor might be closed a `missing` string.
6. **Teach every hotkey the first time it appears.** "Press G then Z" teaches
   nothing — "press G (grab — moves the selection with your mouse) then Z
   (locks the move to the vertical axis)" teaches the vocabulary. Later steps
   can use the bare key.
7. **Every action's result must be visible when performed.** If a step's
   effect only shows under certain conditions (material colors need Material
   Preview shading, modifier results need the viewport toggle on), add the
   enabling step FIRST — never let the learner do something correctly and
   see nothing change.

## Compiling a tutorial with Claude

Give Claude (with blender-mcp connected) a URL and ask for a tutor file. The
pipeline: fetch the page → extract every concrete action → adapt to the running
Blender version → write steps with detectable `check`s → load it live:

```python
import bl_ext.user_default.blender_tutor as bt
bt.load_tutorial(r"D:\BLENDER\tutor\tutorials\my-tutorial.json")
bt.start()
```

Text/blog tutorials work out of the box. YouTube tutorials are compiled from
the video's transcript via a local `tools/yt-dlp.exe`
(one-time download from the [official yt-dlp releases](https://github.com/yt-dlp/yt-dlp/releases)):

```
tools\yt-dlp.exe --write-auto-subs --skip-download --sub-langs en --sub-format vtt -o "tools\%(id)s" <video-url>
```

then Claude reads the `.vtt`, extracts the demonstrated actions, and compiles
steps the same way.

## Building from source

Use Blender's official (validating) extension builder:

```
blender --command extension build --source-dir addon/blender_tutor --output-filepath addon/blender_tutor-0.1.1.zip
```

## License

GPL-2.0-or-later (Blender add-on convention). Compiled tutorial step files
inherit nothing from the add-on — but derived step text should always credit
the original tutorial's author in `source`/`author`/intro text.
