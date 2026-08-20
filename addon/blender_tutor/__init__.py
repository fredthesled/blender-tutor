# SPDX-License-Identifier: GPL-2.0-or-later
#
# Blender Tutor — guided click-here/drag-this tutorial overlays.
#
# Loads a tutorial .json (a list of steps), then walks the user through it:
#   * dims the whole Blender window EXCEPT the UI element the step points at
#   * pulses a highlight frame + anchor ring on the target
#   * shows an instruction card with the step text
#   * auto-advances when a per-step "check" expression detects the action
#
# Targets are SEMANTIC (area type -> region type -> fractional anchor) and are
# resolved live on every redraw, so the overlay adapts to any window size,
# monitor, layout arrangement, or UI scale (screen-dimension-agnostic).
#
# Blender 5.x. No dependencies outside bundled Python.

import bpy
import blf
import gpu
import json
import math
import time
import textwrap
from gpu_extras.batch import batch_for_shader
from bpy.app.handlers import persistent
from bpy_extras.io_utils import ImportHelper

VERSION = "0.2.0"

# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

_S = {
    "tut": None,          # loaded tutorial dict
    "path": "",           # json path (for reload)
    "idx": 0,             # current step index; == len(steps) means finished
    "active": False,      # overlay running
    "handlers": [],       # [(SpaceType, region_type, handle), ...]
    "timer_on": False,
    "flash_until": 0.0,   # success flash deadline
    "flash_text": "",
    "err": "",            # last check-eval error (debug)
    "popout": None,       # window pointer of the popped-out card window
    "video_win": None,    # window pointer of the video player window
}

_VIDEO_SCENE = "Tutor Video Player"

_SPACE_NAMES = (
    "SpaceView3D", "SpaceProperties", "SpaceOutliner", "SpaceImageEditor",
    "SpaceNodeEditor", "SpaceSequenceEditor", "SpaceClipEditor",
    "SpaceTextEditor", "SpaceConsole", "SpaceInfo", "SpaceFileBrowser",
    "SpaceSpreadsheet", "SpaceDopeSheetEditor", "SpaceGraphEditor",
    "SpaceNLA", "SpacePreferences",
)
_REGION_TYPES = (
    "WINDOW", "HEADER", "TOOL_HEADER", "TOOLS", "UI", "NAVIGATION_BAR",
    "CHANNELS", "FOOTER", "EXECUTE", "ASSET_SHELF", "ASSET_SHELF_HEADER",
)

# Colors
_ACCENT = (1.00, 0.62, 0.15)
_OK = (0.30, 0.85, 0.42)
_WARN = (1.00, 0.75, 0.25)
_DIM = (0.0, 0.0, 0.0, 0.45)
_CARD_BG = (0.070, 0.070, 0.085, 0.94)
_TEXT = (0.93, 0.93, 0.96)
_GRAY = (0.62, 0.63, 0.68)


def _scale():
    try:
        return bpy.context.preferences.system.ui_scale
    except Exception:
        return 1.0


# ---------------------------------------------------------------------------
# Check-expression helpers (also usable by tutorial authors)
# ---------------------------------------------------------------------------

def _screen():
    # Always the MAIN window's screen: timers have no context.screen, and in
    # secondary windows (card popout, preferences) target resolution must
    # still refer to the main layout.
    wm = bpy.context.window_manager
    if wm and wm.windows:
        return wm.windows[0].screen
    return getattr(bpy.context, "screen", None)


def _areas_of(atype):
    scr = _screen()
    if not scr:
        return []
    return sorted([a for a in scr.areas if a.type == atype],
                  key=lambda a: a.width * a.height, reverse=True)


def h_area(atype):
    ars = _areas_of(atype)
    return ars[0] if ars else None


def h_space(atype):
    a = h_area(atype)
    return a.spaces.active if a else None


def h_prop_tab():
    sp = h_space('PROPERTIES')
    return getattr(sp, "context", "") if sp else ""


def h_obj(name):
    return bpy.data.objects.get(name)


def h_active():
    try:
        return bpy.context.view_layer.objects.active
    except Exception:
        return None


def h_selected():
    try:
        return [o for o in bpy.context.view_layer.objects if o.select_get()]
    except Exception:
        return []


def h_mode():
    try:
        return bpy.context.mode
    except Exception:
        return ""


def h_modifier(oname, mtype):
    o = bpy.data.objects.get(oname)
    if not o:
        return None
    for m in o.modifiers:
        if m.type == mtype:
            return m
    return None


def h_has_mod(oname, mtype):
    return h_modifier(oname, mtype) is not None


def h_region_open(atype, rtype):
    a = h_area(atype)
    if not a:
        return False
    for r in a.regions:
        if r.type == rtype and r.width > 1 and r.height > 1:
            return True
    return False


def _bm_of(o):
    # Live topology while the user is in Edit Mode (o.data is stale there).
    if o and o.type == 'MESH' and o.mode == 'EDIT':
        try:
            import bmesh
            return bmesh.from_edit_mesh(o.data)
        except Exception:
            return None
    return None


def h_vcount(oname):
    o = bpy.data.objects.get(oname)
    if not o or o.type != 'MESH':
        return 0
    bm = _bm_of(o)
    return len(bm.verts) if bm else len(o.data.vertices)


def h_selcount(oname):
    o = bpy.data.objects.get(oname)
    if not o or o.type != 'MESH':
        return 0
    bm = _bm_of(o)
    if bm:
        return sum(1 for v in bm.verts if v.select)
    return sum(1 for v in o.data.vertices if v.select)


def h_vspan(oname, axis=0):
    o = bpy.data.objects.get(oname)
    if not o or o.type != 'MESH':
        return 0.0
    bm = _bm_of(o)
    vs = bm.verts if bm else o.data.vertices
    cs = [v.co[axis] for v in vs]
    return (max(cs) - min(cs)) if cs else 0.0


def h_vzmax(oname):
    o = bpy.data.objects.get(oname)
    if not o or o.type != 'MESH':
        return 0.0
    bm = _bm_of(o)
    vs = bm.verts if bm else o.data.vertices
    return max((v.co.z for v in vs), default=0.0)


def h_matfaces(oname, mat_index):
    o = bpy.data.objects.get(oname)
    if not o or o.type != 'MESH':
        return 0
    bm = _bm_of(o)
    faces = bm.faces if bm else o.data.polygons
    return sum(1 for f in faces if f.material_index == mat_index)


def h_view_persp():
    sp = h_space('VIEW_3D')
    r3d = getattr(sp, "region_3d", None)
    return r3d.view_perspective if r3d else ''


def h_shading():
    sp = h_space('VIEW_3D')
    sh = getattr(sp, "shading", None)
    return sh.type if sh else ''


# --- Properties nav-bar tab geometry --------------------------------------
# Icon column layout measured empirically (Blender 5.1, values per 1.0
# ui_scale): first icon center sits _TAB_TOP_PAD below the region top, icons
# repeat every _TAB_PITCH, and an extra _TAB_GAP separator follows the tabs
# named in _TAB_GAP_AFTER.
_TAB_ORDER = ('TOOL', 'RENDER', 'OUTPUT', 'VIEW_LAYER', 'SCENE', 'WORLD',
              'COLLECTION', 'OBJECT', 'MODIFIER', 'PARTICLES', 'PHYSICS',
              'CONSTRAINT', 'BONE', 'BONE_CONSTRAINT', 'DATA', 'MATERIAL',
              'TEXTURE')
_TAB_GAP_AFTER = ('TOOL', 'WORLD', 'OBJECT')
_TAB_TOP_PAD = 21.0
_TAB_PITCH = 26.8
_TAB_GAP = 7.2


def _prop_tab_rect(tab):
    """(rect, center) in window coords for a Properties tab icon, or
    (None, None) when it can't be computed (no Properties area / tab not
    available for the current context)."""
    a = h_area('PROPERTIES')
    if not a:
        return None, None
    nav = next((r for r in a.regions
                if r.type == 'NAVIGATION_BAR' and r.width > 1), None)
    if nav is None:
        return None, None
    vis = None
    try:
        sp = a.spaces.active
        items = [e.identifier for e in sp.bl_rna.properties['context'].enum_items]
        if items and tab in items:
            iset = set(items)
            vis = [t for t in _TAB_ORDER if t in iset]
            if tab not in vis:
                vis = items
    except Exception:
        pass
    if vis is None:
        # static fallback: the tab set of a plain mesh object
        vis = [t for t in _TAB_ORDER
               if t not in ('COLLECTION', 'BONE', 'BONE_CONSTRAINT')]
    if tab not in vis:
        return None, None
    i = vis.index(tab)
    gaps = sum(1 for t in vis[:i] if t in _TAB_GAP_AFTER)
    s = _scale()
    top = nav.y + nav.height
    cy = top - (_TAB_TOP_PAD + i * _TAB_PITCH + gaps * _TAB_GAP) * s
    cx = nav.x + nav.width / 2
    half = _TAB_PITCH * s * 0.5
    return [nav.x, cy - half, nav.x + nav.width, cy + half], (cx, cy)


def h_skinmin(oname):
    """Smallest Skin-modifier vertex radius (999.0 if no skin data)."""
    o = bpy.data.objects.get(oname)
    if not o or o.type != 'MESH':
        return 999.0
    bm = _bm_of(o)
    if bm is not None:
        lay = bm.verts.layers.skin.active
        if lay is None:
            return 999.0
        return min((v[lay].radius[0] for v in bm.verts), default=999.0)
    sv = o.data.skin_vertices
    if not sv:
        return 999.0
    return min((d.radius[0] for d in sv[0].data), default=999.0)


_EVAL_BUILTINS = {k: __builtins__[k] if isinstance(__builtins__, dict)
                  else getattr(__builtins__, k)
                  for k in ("any", "all", "len", "abs", "min", "max", "round",
                            "sum", "sorted", "enumerate", "range", "getattr",
                            "hasattr", "isinstance", "str", "int", "float",
                            "bool", "list", "dict", "set", "tuple", "True",
                            "False", "None")
                  if (isinstance(__builtins__, dict) and k in __builtins__)
                  or hasattr(__builtins__, k)}


def _eval_ns():
    return {
        "__builtins__": _EVAL_BUILTINS,
        "bpy": bpy, "C": bpy.context, "D": bpy.data,
        "area": h_area, "space": h_space, "prop_tab": h_prop_tab,
        "obj": h_obj, "active": h_active, "selected": h_selected,
        "mode": h_mode, "modifier": h_modifier, "has_mod": h_has_mod,
        "region_open": h_region_open, "vcount": h_vcount,
        "selcount": h_selcount, "vspan": h_vspan, "vzmax": h_vzmax,
        "matfaces": h_matfaces, "view_persp": h_view_persp,
        "skinmin": h_skinmin, "shading": h_shading,
    }


def _run_check(expr):
    try:
        result = bool(eval(expr, _eval_ns()))
        _S["err"] = ""
        return result
    except Exception as e:
        _S["err"] = f"{type(e).__name__}: {e}"
        return False


# ---------------------------------------------------------------------------
# Tutorial access
# ---------------------------------------------------------------------------

def _steps():
    t = _S["tut"]
    return t["steps"] if t else []


def _cur_step():
    st = _steps()
    i = _S["idx"]
    return st[i] if 0 <= i < len(st) else None


def _finished():
    return _S["tut"] is not None and _S["idx"] >= len(_steps())


def load_tutorial(path):
    with open(path, "r", encoding="utf-8") as f:
        tut = json.load(f)
    if not isinstance(tut.get("steps"), list) or not tut["steps"]:
        raise ValueError("tutorial json needs a non-empty 'steps' list")
    _S["tut"] = tut
    _S["path"] = path
    _S["idx"] = 0
    _S["err"] = ""
    return tut


def version_mismatch():
    t = _S["tut"]
    if not t or not t.get("blender"):
        return False
    try:
        return int(str(t["blender"]).split(".")[0]) != bpy.app.version[0]
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Semantic target resolution (live, per-redraw -> dimension-agnostic)
# ---------------------------------------------------------------------------

def _resolve_target(step):
    """Return (rect, anchor, found). rect/anchor in window coords, or None."""
    tgt = step.get("target") if step else None
    if not tgt:
        return None, None, True
    if tgt.get("tab"):
        rect, anchor = _prop_tab_rect(tgt["tab"])
        if rect is not None:
            return rect, anchor, True
        # tab math unavailable — degrade to the whole icon column
        tgt = {"area": "PROPERTIES", "region": "NAVIGATION_BAR"}
    ars = _areas_of(tgt.get("area", ""))
    if not ars:
        return None, None, False
    a = ars[0]
    rect = [a.x, a.y, a.x + a.width, a.y + a.height]
    rtype = tgt.get("region")
    if rtype:
        for r in a.regions:
            if r.type == rtype and r.width > 1 and r.height > 1:
                rect = [r.x, r.y, r.x + r.width, r.y + r.height]
                break
    sub = tgt.get("sub")  # fractional [fx0, fy0, fx1, fy1] inside rect
    if sub and len(sub) == 4:
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        rect = [rect[0] + sub[0] * w, rect[1] + sub[1] * h,
                rect[0] + sub[2] * w, rect[1] + sub[3] * h]
    anc = step.get("anchor")
    if anc and len(anc) == 2:
        ax = rect[0] + anc[0] * (rect[2] - rect[0])
        ay = rect[1] + anc[1] * (rect[3] - rect[1])
        anchor = (ax, ay)
    else:
        anchor = ((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2)
    return rect, anchor, True


def _card_region_ptr():
    """Largest WINDOW region, VIEW_3D strongly preferred, as pointer id."""
    scr = _screen()
    if not scr:
        return None
    best, score = None, -1
    for a in scr.areas:
        for r in a.regions:
            if r.type == 'WINDOW' and r.width > 120 and r.height > 120:
                s = r.width * r.height * (3.0 if a.type == 'VIEW_3D' else 1.0)
                if s > score:
                    best, score = r, s
    return best.as_pointer() if best else None


# ---------------------------------------------------------------------------
# GPU drawing primitives
# ---------------------------------------------------------------------------

def _quad(sh, x0, y0, x1, y1, color):
    if x1 <= x0 or y1 <= y0:
        return
    batch = batch_for_shader(sh, 'TRI_FAN',
                             {"pos": [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]})
    sh.uniform_float("color", color)
    batch.draw(sh)


def _frame(sh, x0, y0, x1, y1, t, color):
    # Drawn inward so it stays visible when the rect equals the whole region
    # (outward quads would be clipped by the region scissor).
    _quad(sh, x0, y0, x1, y0 + t, color)                  # bottom
    _quad(sh, x0, y1 - t, x1, y1, color)                  # top
    _quad(sh, x0, y0 + t, x0 + t, y1 - t, color)          # left
    _quad(sh, x1 - t, y0 + t, x1, y1 - t, color)          # right


def _ring(sh, cx, cy, radius, color, width):
    pts = []
    n = 40
    for i in range(n + 1):
        a = i / n * 2 * math.pi
        pts.append((cx + math.cos(a) * radius, cy + math.sin(a) * radius))
    gpu.state.line_width_set(width)
    batch = batch_for_shader(sh, 'LINE_STRIP', {"pos": pts})
    sh.uniform_float("color", color)
    batch.draw(sh)
    gpu.state.line_width_set(1.0)


def _isect(a, b):
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        return None
    return [x0, y0, x1, y1]


def _wrap_px(text, size, maxw):
    lines = []
    blf.size(0, size)
    for para in text.split("\n"):
        cur = ""
        for wd in para.split():
            trial = (cur + " " + wd).strip()
            if not cur or blf.dimensions(0, trial)[0] <= maxw:
                cur = trial
            else:
                lines.append(cur)
                cur = wd
        lines.append(cur)
    return lines or [""]


def _text(x, y, size, color, s):
    blf.size(0, size)
    blf.color(0, color[0], color[1], color[2], color[3] if len(color) > 3 else 1.0)
    blf.position(0, x, y, 0)
    blf.draw(0, s)


# ---------------------------------------------------------------------------
# The draw callback (registered per space type x region type)
# ---------------------------------------------------------------------------

def _draw_cb():
    try:
        if not _S["active"] or _S["tut"] is None:
            return
        region = bpy.context.region
        if region is None:
            return
        # Self-heal: if anything killed the check timer (File > New used to!),
        # bring it back — draw callbacks always keep running.
        if not bpy.app.timers.is_registered(_tick):
            bpy.app.timers.register(_tick, first_interval=0.3)

        win = bpy.context.window
        wm = bpy.context.window_manager
        if not (wm and wm.windows and win):
            return
        wptr = win.as_pointer()

        step = _cur_step()
        finished = _finished()
        rect, anchor, found = (None, None, True) if finished else _resolve_target(step)

        pop = _S.get("popout")
        if pop and wptr == pop:
            # The popped-out card window: card only, fitted to the window.
            s = _scale()
            sh = gpu.shader.from_builtin('UNIFORM_COLOR')
            gpu.state.blend_set('ALPHA')
            if region.type == 'WINDOW':
                _draw_card(sh, region, step, finished, found, s, time.time(),
                           pop_fit=True)
            gpu.state.blend_set('NONE')
            return
        if wptr != wm.windows[0].as_pointer():
            return  # other secondary windows (preferences, render): nothing

        s = _scale()
        sh = gpu.shader.from_builtin('UNIFORM_COLOR')
        gpu.state.blend_set('ALPHA')

        rr = [region.x, region.y, region.x + region.width, region.y + region.height]
        ox, oy = region.x, region.y
        t = time.time()
        pulse = (math.sin(t * 4.5) + 1) / 2

        dim_on = bpy.context.scene.tutor_dim if hasattr(bpy.context.scene, "tutor_dim") else True

        # The 3D viewport is color-managed and blends our quad lighter than
        # plain UI regions do — compensate so the dim looks even everywhere.
        area = bpy.context.area
        dim_a = 0.62 if (area and area.type == 'VIEW_3D'
                         and region.type == 'WINDOW') else _DIM[3]
        dim_col = (_DIM[0], _DIM[1], _DIM[2], dim_a)

        # --- dim mask with cutout -------------------------------------------
        if dim_on and rect is not None and found:
            hole = _isect(rect, rr)
            if hole is None:
                _quad(sh, 0, 0, region.width, region.height, dim_col)
            else:
                hx0, hy0, hx1, hy1 = [v for v in hole]
                lx0, ly0, lx1, ly1 = hx0 - ox, hy0 - oy, hx1 - ox, hy1 - oy
                # four strips around the hole (region-local)
                _quad(sh, 0, 0, lx0, region.height, dim_col)
                _quad(sh, lx1, 0, region.width, region.height, dim_col)
                _quad(sh, max(lx0, 0), 0, min(lx1, region.width), ly0, dim_col)
                _quad(sh, max(lx0, 0), ly1, min(lx1, region.width), region.height, dim_col)
                # pulsing highlight frame on the hole edges
                fa = 0.55 + 0.40 * pulse
                _frame(sh, lx0, ly0, lx1, ly1, max(2.0, 2.5 * s),
                       (_ACCENT[0], _ACCENT[1], _ACCENT[2], fa))
                # anchor ring
                if anchor:
                    ax, ay = anchor[0] - ox, anchor[1] - oy
                    if -40 < ax < region.width + 40 and -40 < ay < region.height + 40:
                        rad = (13 + 7 * pulse) * s
                        _ring(sh, ax, ay, rad,
                              (_ACCENT[0], _ACCENT[1], _ACCENT[2], 0.95), 2.5 * s)
                        _quad(sh, ax - 2 * s, ay - 2 * s, ax + 2 * s, ay + 2 * s,
                              (_ACCENT[0], _ACCENT[1], _ACCENT[2], 0.95))

        # --- instruction card (optional; one region only) -------------------
        card_on = (getattr(bpy.context.scene, "tutor_card", True)
                   and not _S.get("popout"))
        if card_on and region.as_pointer() == _card_region_ptr():
            _draw_card(sh, region, step, finished, found, s, t)

        gpu.state.blend_set('NONE')
    except Exception:
        # Draw callbacks must never raise — Blender would spam the console.
        try:
            import traceback
            _S["err"] = traceback.format_exc(limit=1)
            gpu.state.blend_set('NONE')
        except Exception:
            pass


def _draw_card(sh, region, step, finished, found, s, now, pop_fit=False):
    tut = _S["tut"]
    n = len(_steps())
    idx = _S["idx"]

    size_hdr = 12 * s
    size_body = 15.5 * s
    size_meta = 11.5 * s
    pad = 14 * s

    if pop_fit:
        cw = max(200, region.width - 24 * s)
    else:
        cw = min(640 * s, region.width - 60 * s)
    if cw < 200:
        return
    inner = cw - 2 * pad

    if finished:
        body = tut.get("outro", "Tutorial complete! Great work.")
    else:
        body = step.get("text", "")
    body_lines = _wrap_px(body, size_body, inner)

    hint = "" if finished else step.get("hint", "")
    hint_lines = _wrap_px(hint, size_meta, inner) if hint else []

    missing = ""
    if not finished and not found:
        missing = step.get("missing",
                           "This step needs a %s editor — open one to continue."
                           % step.get("target", {}).get("area", "?"))
    miss_lines = _wrap_px(missing, size_meta, inner) if missing else []

    if finished:
        footer = "You can close the tutor from the sidebar:  N ▸ Tutor ▸ Stop"
    elif step.get("check"):
        footer = "auto-advances when done   ·   Ctrl+Alt+→ skip   ·   Ctrl+Alt+← back"
    else:
        footer = "press  Ctrl+Alt+→  to continue   ·   Ctrl+Alt+← back"

    lh_body = size_body * 1.45
    lh_meta = size_meta * 1.5
    ch = (pad + size_hdr * 1.6 + 6 * s
          + len(body_lines) * lh_body + 4 * s
          + (len(hint_lines) * lh_meta + 4 * s if hint_lines else 0)
          + (len(miss_lines) * lh_meta + 6 * s if miss_lines else 0)
          + lh_meta + pad + 4 * s)

    cx0 = (region.width - cw) / 2
    if pop_fit:
        cy1 = min(region.height - 14 * s, region.height / 2 + ch / 2)
        cy0 = max(8 * s, cy1 - ch)
    else:
        cy1 = region.height - 18 * s
        cy0 = cy1 - ch
        # if the anchor sits under the card, move it to the region's bottom
        if not finished and found:
            r2, a2, _ = _resolve_target(step)
            if a2:
                axl, ayl = a2[0] - region.x, a2[1] - region.y
                if (cx0 - 30 * s < axl < cx0 + cw + 30 * s
                        and cy0 - 30 * s < ayl < cy1 + 30 * s):
                    cy0 = 56 * s
                    cy1 = cy0 + ch

    # backdrop + border + progress
    _quad(sh, cx0, cy0, cx0 + cw, cy1, _CARD_BG)
    _frame(sh, cx0, cy0, cx0 + cw, cy1, 1.5 * s,
           (_ACCENT[0], _ACCENT[1], _ACCENT[2], 0.55))
    frac = min(1.0, (idx if not finished else n) / max(1, n))
    _quad(sh, cx0, cy0, cx0 + cw * frac, cy0 + 4 * s,
          (_ACCENT[0], _ACCENT[1], _ACCENT[2], 0.9))

    # text top-down
    ty = cy1 - pad - size_hdr
    title = tut.get("title", "Tutorial")
    hdr_l = "BLENDER TUTOR  ·  " + title.upper()
    hdr_r = "FINISHED" if finished else f"STEP {idx + 1} / {n}"
    _text(cx0 + pad, ty, size_hdr, (_ACCENT[0], _ACCENT[1], _ACCENT[2], 0.95), hdr_l)
    blf.size(0, size_hdr)
    rw = blf.dimensions(0, hdr_r)[0]
    _text(cx0 + cw - pad - rw, ty, size_hdr,
          (_OK if finished else _GRAY) + (1.0,), hdr_r)
    ty -= size_hdr * 0.6 + 6 * s

    col = _OK + (1.0,) if finished else _TEXT + (1.0,)
    for ln in body_lines:
        ty -= lh_body
        _text(cx0 + pad, ty, size_body, col, ln)
    if hint_lines:
        ty -= 4 * s
        for ln in hint_lines:
            ty -= lh_meta
            _text(cx0 + pad, ty, size_meta, _GRAY + (1.0,), ln)
    if miss_lines:
        ty -= 6 * s
        for ln in miss_lines:
            ty -= lh_meta
            _text(cx0 + pad, ty, size_meta, _WARN + (1.0,), "⚠ " + ln)
    ty -= 4 * s + lh_meta
    _text(cx0 + pad, ty, size_meta, _GRAY + (0.9,), footer)

    # success flash chip
    if now < _S["flash_until"]:
        msg = _S["flash_text"] or "✓ step done"
        blf.size(0, size_body)
        mw = blf.dimensions(0, msg)[0]
        bx1 = cx0 + cw
        by0 = cy1 + 10 * s
        _quad(sh, bx1 - mw - 24 * s, by0, bx1, by0 + size_body * 2.0,
              (_OK[0] * 0.25, _OK[1] * 0.30, _OK[2] * 0.25, 0.95))
        _frame(sh, bx1 - mw - 24 * s, by0, bx1, by0 + size_body * 2.0,
               1.5 * s, _OK + (0.9,))
        _text(bx1 - mw - 12 * s, by0 + size_body * 0.55, size_body,
              _OK + (1.0,), msg)


# ---------------------------------------------------------------------------
# Engine control: handlers, timer, stepping
# ---------------------------------------------------------------------------

def _redraw_all():
    wm = bpy.context.window_manager
    if not wm:
        return
    for w in wm.windows:
        for a in w.screen.areas:
            a.tag_redraw()


def _workspace():
    ws = getattr(bpy.context, "workspace", None)
    if ws:
        return ws
    wm = bpy.context.window_manager
    if wm and wm.windows:
        return wm.windows[0].workspace
    return None


def _set_status():
    try:
        ws = _workspace()
        if not ws:
            return
        if not _S["active"] or _S["tut"] is None:
            ws.status_text_set(None)
            return
        n = len(_steps())
        if _finished():
            ws.status_text_set("Tutor · tutorial complete 🎉")
        else:
            st = _cur_step()
            short = st.get("text", "")[:90]
            ws.status_text_set(
                f"Tutor · step {_S['idx'] + 1}/{n} · {short}")
    except Exception:
        pass


def advance(manual=False):
    if _S["tut"] is None or _finished():
        return
    if not manual:
        _S["flash_until"] = time.time() + 1.0
        _S["flash_text"] = f"✓ step {_S['idx'] + 1} done"
    _S["idx"] += 1
    _S["err"] = ""
    _set_status()
    _redraw_all()


def go_back():
    if _S["tut"] is None or _S["idx"] <= 0:
        return
    _S["idx"] -= 1
    _S["err"] = ""
    _set_status()
    _redraw_all()


@persistent
def _on_load_post(_dummy):
    # File > New / Open must not kill a running tutorial: re-arm the check
    # timer and refresh the status bar.
    if _S["active"]:
        if not bpy.app.timers.is_registered(_tick):
            bpy.app.timers.register(_tick, first_interval=0.5)
        _set_status()


def _tick():
    if not _S["active"]:
        _S["timer_on"] = False
        return None
    wm = bpy.context.window_manager
    for key in ("popout", "video_win"):
        ptr = _S.get(key)
        if ptr and (not wm or all(w.as_pointer() != ptr for w in wm.windows)):
            _S[key] = None  # user closed that window
    step = _cur_step()
    if step and step.get("check"):
        if _run_check(step["check"]):
            advance(manual=False)
    _redraw_all()  # keeps the pulse animating in every editor
    return 0.2


def _ensure_sidebar():
    # The N-sidebar hosts the Tutor panel — open it so guidance is visible
    # even with the overlay card turned off.
    try:
        scr = _screen()
        wm = bpy.context.window_manager
        for a in scr.areas:
            if a.type == 'VIEW_3D':
                ui = next((r for r in a.regions if r.type == 'UI'), None)
                if ui is not None and ui.width <= 1:
                    winr = next((r for r in a.regions if r.type == 'WINDOW'),
                                None)
                    with bpy.context.temp_override(window=wm.windows[0],
                                                   screen=scr, area=a,
                                                   region=winr):
                        bpy.ops.screen.region_toggle(region_type='UI')
                break
    except Exception:
        pass


def start():
    if _S["tut"] is None:
        raise RuntimeError("no tutorial loaded")
    if not _S["active"]:
        _install_handlers()
        _S["active"] = True
    if not bpy.app.timers.is_registered(_tick):
        bpy.app.timers.register(_tick, first_interval=0.2)
    _S["timer_on"] = True
    _ensure_sidebar()
    _set_status()
    _redraw_all()


def stop():
    _S["active"] = False
    _remove_handlers()
    try:
        ws = _workspace()
        if ws:
            ws.status_text_set(None)
    except Exception:
        pass
    _redraw_all()


def _install_handlers():
    _remove_handlers()
    for sname in _SPACE_NAMES:
        st = getattr(bpy.types, sname, None)
        if st is None:
            continue
        for rt in _REGION_TYPES:
            try:
                h = st.draw_handler_add(_draw_cb, (), rt, 'POST_PIXEL')
                _S["handlers"].append((st, rt, h))
            except Exception:
                pass


def _remove_handlers():
    for st, rt, h in _S["handlers"]:
        try:
            st.draw_handler_remove(h, rt)
        except Exception:
            pass
    _S["handlers"] = []


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------

class TUTOR_OT_load(bpy.types.Operator, ImportHelper):
    """Load a tutorial .json and start the guided overlay"""
    bl_idname = "tutor.load_tutorial"
    bl_label = "Load Tutorial…"
    filename_ext = ".json"
    filter_glob: bpy.props.StringProperty(default="*.json", options={'HIDDEN'})

    def execute(self, context):
        try:
            tut = load_tutorial(self.filepath)
        except Exception as e:
            self.report({'ERROR'}, f"Could not load tutorial: {e}")
            return {'CANCELLED'}
        start()
        self.report({'INFO'},
                    f"Tutorial '{tut.get('title', '?')}' — {len(tut['steps'])} steps")
        return {'FINISHED'}


class TUTOR_OT_start(bpy.types.Operator):
    """Start (or resume) the loaded tutorial overlay"""
    bl_idname = "tutor.start"
    bl_label = "Start"

    @classmethod
    def poll(cls, context):
        return _S["tut"] is not None and not _S["active"]

    def execute(self, context):
        start()
        return {'FINISHED'}


class TUTOR_OT_stop(bpy.types.Operator):
    """Stop the tutorial overlay (progress is kept)"""
    bl_idname = "tutor.stop"
    bl_label = "Stop"

    @classmethod
    def poll(cls, context):
        return _S["active"]

    def execute(self, context):
        stop()
        return {'FINISHED'}


class TUTOR_OT_next(bpy.types.Operator):
    """Next step (skips the auto-check)"""
    bl_idname = "tutor.next_step"
    bl_label = "Next Step"

    @classmethod
    def poll(cls, context):
        return _S["tut"] is not None and not _finished()

    def execute(self, context):
        advance(manual=True)
        return {'FINISHED'}


class TUTOR_OT_prev(bpy.types.Operator):
    """Previous step"""
    bl_idname = "tutor.prev_step"
    bl_label = "Previous Step"

    @classmethod
    def poll(cls, context):
        return _S["tut"] is not None and _S["idx"] > 0

    def execute(self, context):
        go_back()
        return {'FINISHED'}


class TUTOR_OT_restart(bpy.types.Operator):
    """Restart this tutorial from step 1"""
    bl_idname = "tutor.restart"
    bl_label = "Restart"

    @classmethod
    def poll(cls, context):
        return _S["tut"] is not None

    def execute(self, context):
        _S["idx"] = 0
        _set_status()
        _redraw_all()
        return {'FINISHED'}


class TUTOR_OT_reload(bpy.types.Operator):
    """Re-read the tutorial json from disk, keeping the current step"""
    bl_idname = "tutor.reload"
    bl_label = "Reload File"

    @classmethod
    def poll(cls, context):
        return bool(_S["path"])

    def execute(self, context):
        keep = _S["idx"]
        try:
            load_tutorial(_S["path"])
        except Exception as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        _S["idx"] = min(keep, len(_steps()))
        _redraw_all()
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Panel
# ---------------------------------------------------------------------------

def _video_is_url(tut=None):
    tut = tut or _S["tut"]
    return bool(tut) and str(tut.get("video", "")).startswith("http")


def _stream_url(u):
    """Chromeless autoplay embed for YouTube URLs; other URLs unchanged."""
    import re
    m = re.search(r"(?:youtube\.com/watch\?v=|youtu\.be/)([\w-]{6,})", u)
    if m:
        return f"https://www.youtube.com/embed/{m.group(1)}?autoplay=1"
    return u


def _video_path():
    """Absolute path of a LOCAL tutorial video file, or ''. Relative paths
    resolve against the tutorial json's own folder. URLs return ''."""
    tut = _S["tut"]
    if not tut or not tut.get("video") or _video_is_url(tut):
        return ""
    import os
    p = str(tut["video"]).replace("/", os.sep)
    if not os.path.isabs(p):
        p = os.path.join(os.path.dirname(_S["path"] or ""), p)
    return p if os.path.isfile(p) else ""


def _seq_strips(se):
    # Blender 5.x renamed sequences -> strips; support both.
    return getattr(se, "strips", None) if hasattr(se, "strips") else se.sequences


class TUTOR_OT_open_source(bpy.types.Operator):
    """Open the original tutorial (the source this walkthrough was compiled from) in your web browser"""
    bl_idname = "tutor.open_source"
    bl_label = "Open Source Tutorial"

    @classmethod
    def poll(cls, context):
        t = _S["tut"]
        return bool(t and str(t.get("source", "")).startswith("http"))

    def execute(self, context):
        bpy.ops.wm.url_open(url=_S["tut"]["source"])
        return {'FINISHED'}


class TUTOR_OT_play_video(bpy.types.Operator):
    """Play the original tutorial video: URLs stream in a minimal browser player (internet required); local files play inside Blender"""
    bl_idname = "tutor.play_video"
    bl_label = "Play Video"

    @classmethod
    def poll(cls, context):
        return _S["tut"] is not None and bool(_S["tut"].get("video")) \
            and not _S.get("video_win")

    def execute(self, context):
        if _video_is_url():
            bpy.ops.wm.url_open(url=_stream_url(_S["tut"]["video"]))
            return {'FINISHED'}
        path = _video_path()
        if not path:
            src = str(_S["tut"].get("source", ""))
            if src.startswith("http"):
                bpy.ops.wm.url_open(url=src)
                self.report({'WARNING'},
                            "Video file not found locally — opened the "
                            "original in your browser instead")
                return {'FINISHED'}
            self.report({'ERROR'}, "Video file not found")
            return {'CANCELLED'}
        try:
            # probe size/length via a movieclip, build a dedicated scene
            mc = bpy.data.movieclips.load(path)
            size, dur, fps = tuple(mc.size), mc.frame_duration, mc.fps
            bpy.data.movieclips.remove(mc)

            vs = bpy.data.scenes.get(_VIDEO_SCENE)
            if vs is None:
                vs = bpy.data.scenes.new(_VIDEO_SCENE)
            vs.render.resolution_x = size[0] or 1280
            vs.render.resolution_y = size[1] or 720
            vs.render.fps = max(1, round(fps)) if fps else 30
            vs.frame_start = 1
            vs.frame_end = max(2, dur)
            vs.frame_set(1)
            vs.sync_mode = 'AUDIO_SYNC'
            if vs.sequence_editor is None:
                vs.sequence_editor_create()
            se = vs.sequence_editor
            col = _seq_strips(se)
            for st in list(col):
                col.remove(st)
            col.new_movie("tutor_video", path, 1, 1)
            try:
                col.new_sound("tutor_audio", path, 2, 1)
            except Exception:
                pass  # silent videos are fine

            bpy.ops.wm.window_new()
            win = context.window_manager.windows[-1]
            win.scene = vs
            area = win.screen.areas[0]
            area.type = 'SEQUENCE_EDITOR'
            sp = area.spaces.active
            sp.view_type = 'PREVIEW'
            _S["video_win"] = win.as_pointer()

            region = next((r for r in area.regions if r.type == 'WINDOW'),
                          None)
            with bpy.context.temp_override(window=win, screen=win.screen,
                                           area=area, region=region,
                                           scene=vs):
                if not bpy.context.screen.is_animation_playing:
                    bpy.ops.screen.animation_play()
            return {'FINISHED'}
        except Exception as e:
            self.report({'ERROR'}, f"Could not play video: {e}")
            return {'CANCELLED'}


class TUTOR_OT_close_video(bpy.types.Operator):
    """Stop the tutorial video and close its window"""
    bl_idname = "tutor.close_video"
    bl_label = "Close Video"

    @classmethod
    def poll(cls, context):
        return bool(_S.get("video_win"))

    def execute(self, context):
        ptr = _S.get("video_win")
        _S["video_win"] = None
        try:
            for w in context.window_manager.windows:
                if w.as_pointer() == ptr:
                    with bpy.context.temp_override(window=w, screen=w.screen,
                                                   scene=w.scene):
                        if w.screen.is_animation_playing:
                            bpy.ops.screen.animation_cancel(
                                restore_frame=False)
                        bpy.ops.wm.window_close()
                    break
        except Exception:
            pass
        return {'FINISHED'}


class TUTOR_OT_popout(bpy.types.Operator):
    """Open the tutorial card in its own window — drag it anywhere, even to another monitor"""
    bl_idname = "tutor.popout"
    bl_label = "Pop Out Card"

    @classmethod
    def poll(cls, context):
        return _S["tut"] is not None and not _S.get("popout")

    def execute(self, context):
        try:
            bpy.ops.wm.window_new()
            win = context.window_manager.windows[-1]
            try:
                win.screen.areas[0].type = 'INFO'
            except Exception:
                pass
            _S["popout"] = win.as_pointer()
            _redraw_all()
            return {'FINISHED'}
        except Exception as e:
            self.report({'ERROR'}, f"Could not open window: {e}")
            return {'CANCELLED'}


class TUTOR_OT_close_popout(bpy.types.Operator):
    """Close the popped-out card window"""
    bl_idname = "tutor.close_popout"
    bl_label = "Close Popout"

    @classmethod
    def poll(cls, context):
        return bool(_S.get("popout"))

    def execute(self, context):
        pop = _S.get("popout")
        _S["popout"] = None
        try:
            for w in context.window_manager.windows:
                if w.as_pointer() == pop:
                    with bpy.context.temp_override(window=w):
                        bpy.ops.wm.window_close()
                    break
        except Exception:
            pass
        _redraw_all()
        return {'FINISHED'}


class TUTOR_PT_panel(bpy.types.Panel):
    bl_label = "Blender Tutor"
    bl_idname = "TUTOR_PT_panel"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tutor"

    def draw(self, context):
        lay = self.layout
        tut = _S["tut"]

        if tut is None:
            col = lay.column()
            col.scale_y = 1.4
            col.operator("tutor.load_tutorial", icon='FILE_FOLDER')
            lay.label(text="Load a tutorial .json to begin.", icon='INFO')
            return

        box = lay.box()
        box.label(text=tut.get("title", "Tutorial"), icon='BOOKMARKS')
        author = tut.get("author", "")
        if author:
            sub = box.column()
            sub.active = False
            sub.scale_y = 0.8
            for ln in textwrap.wrap("by " + author, width=38)[:3]:
                sub.label(text=ln)
        if str(tut.get("source", "")).startswith("http") or tut.get("video"):
            row = box.row(align=True)
            row.operator("tutor.open_source", text="Source", icon='URL')
            if tut.get("video"):
                if _S.get("video_win"):
                    row.operator("tutor.close_video", text="Close Video",
                                 icon='X')
                else:
                    row.operator("tutor.play_video",
                                 text="Stream Video" if _video_is_url(tut)
                                 else "Play Video",
                                 icon='PLAY')
        if version_mismatch():
            box.label(text=f"Written for Blender {tut.get('blender')} — "
                           f"you run {bpy.app.version_string.split()[0]}",
                      icon='ERROR')

        n = len(_steps())
        if _finished():
            box.label(text=f"Complete — {n}/{n} steps", icon='CHECKMARK')
            for ln in textwrap.wrap(tut.get("outro", ""), width=36)[:8]:
                box.label(text=ln)
        else:
            st = _cur_step()
            box.label(text=f"Step {_S['idx'] + 1} of {n}")
            for ln in textwrap.wrap(st.get("text", ""), width=36)[:12]:
                box.label(text=ln)
            hint = st.get("hint", "")
            if hint:
                sub = box.column()
                sub.active = False
                for j, ln in enumerate(textwrap.wrap(hint, width=34)[:6]):
                    sub.label(text=ln, icon='INFO' if j == 0 else 'BLANK1')
            if st.get("target") and not _resolve_target(st)[2]:
                miss = st.get("missing",
                              "Open a %s editor to continue."
                              % st.get("target", {}).get("area", "?"))
                for j, ln in enumerate(textwrap.wrap(miss, width=34)[:5]):
                    box.label(text=ln, icon='ERROR' if j == 0 else 'BLANK1')
            if st.get("check"):
                box.label(text="Auto-advances when done", icon='REC')
            else:
                box.label(text="Manual step — Next when ready",
                          icon='MOUSE_LMB')

        row = lay.row(align=True)
        row.operator("tutor.prev_step", text="", icon='TRIA_LEFT')
        row.operator("tutor.next_step", text="Next / Skip", icon='TRIA_RIGHT')
        sub = lay.column()
        sub.active = False
        sub.label(text="Ctrl+Alt+→ next  ·  Ctrl+Alt+← back")

        row = lay.row(align=True)
        if _S["active"]:
            row.operator("tutor.stop", icon='PAUSE')
        else:
            row.operator("tutor.start", icon='PLAY')
        row.operator("tutor.restart", text="", icon='FILE_REFRESH')

        if _S.get("popout"):
            lay.operator("tutor.close_popout", icon='WINDOW')
        else:
            lay.operator("tutor.popout", icon='WINDOW')

        col = lay.column(align=True)
        col.prop(context.scene, "tutor_dim", text="Dim other panels")
        col.prop(context.scene, "tutor_card", text="Overlay card in viewport")
        lay.operator("tutor.load_tutorial", text="Load Another…",
                     icon='FILE_FOLDER')
        if getattr(context.scene, "tutor_debug", False):
            lay.separator()
            lay.prop(context.scene, "tutor_debug")
            if _S["err"]:
                for ln in textwrap.wrap(_S["err"], width=38)[:6]:
                    lay.label(text=ln, icon='CANCEL')
            lay.operator("tutor.reload", icon='FILE_REFRESH')


# ---------------------------------------------------------------------------
# Keymap + registration
# ---------------------------------------------------------------------------

_classes = (TUTOR_OT_load, TUTOR_OT_start, TUTOR_OT_stop, TUTOR_OT_next,
            TUTOR_OT_prev, TUTOR_OT_restart, TUTOR_OT_reload,
            TUTOR_OT_open_source, TUTOR_OT_play_video, TUTOR_OT_close_video,
            TUTOR_OT_popout, TUTOR_OT_close_popout, TUTOR_PT_panel)
_keymaps = []


def _register_keys():
    wm = bpy.context.window_manager
    kc = wm.keyconfigs.addon if wm else None
    if not kc:
        return
    km = kc.keymaps.new(name='Window', space_type='EMPTY')
    for idname, key in (("tutor.next_step", 'RIGHT_ARROW'),
                        ("tutor.prev_step", 'LEFT_ARROW')):
        kmi = km.keymap_items.new(idname, key, 'PRESS', ctrl=True, alt=True)
        _keymaps.append((km, kmi))


def _unregister_keys():
    for km, kmi in _keymaps:
        try:
            km.keymap_items.remove(kmi)
        except Exception:
            pass
    _keymaps.clear()


def register():
    for c in _classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.tutor_dim = bpy.props.BoolProperty(
        name="Dim other panels", default=True,
        description="Darken everything except the step's target")
    bpy.types.Scene.tutor_card = bpy.props.BoolProperty(
        name="Overlay card in viewport", default=False,
        description="Also show the instruction card at the top of the "
                    "viewport (the Tutor sidebar always shows the step)")
    bpy.types.Scene.tutor_debug = bpy.props.BoolProperty(
        name="Tutor debug", default=False)
    for h in list(bpy.app.handlers.load_post):
        if (getattr(h, "__name__", "") == "_on_load_post"
                and "blender_tutor" in getattr(h, "__module__", "")):
            bpy.app.handlers.load_post.remove(h)
    bpy.app.handlers.load_post.append(_on_load_post)
    _register_keys()


def unregister():
    stop()
    _unregister_keys()
    for h in list(bpy.app.handlers.load_post):
        if (getattr(h, "__name__", "") == "_on_load_post"
                and "blender_tutor" in getattr(h, "__module__", "")):
            bpy.app.handlers.load_post.remove(h)
    for attr in ("tutor_dim", "tutor_card", "tutor_debug"):
        try:
            delattr(bpy.types.Scene, attr)
        except Exception:
            pass
    for c in reversed(_classes):
        try:
            bpy.utils.unregister_class(c)
        except Exception:
            pass


if __name__ == "__main__":
    register()
