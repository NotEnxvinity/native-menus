# SPDX-License-Identifier: GPL-3.0-or-later
"""
Native Menus -- puts Blender's top bar menus (File, Edit, Render, Window,
Help) in the real macOS menu bar, with their shortcuts shown on the right.
"""

import sys
import traceback

import bpy
from bpy.app.handlers import persistent

from . import recorder, shortcuts

# Blender's logo menu (Splash Screen, About...) goes into the macOS app menu.
APP_MENU = ("TOPBAR_MT_blender", "Blender")

TOP_MENUS = [
    ("TOPBAR_MT_file", "File"),
    ("TOPBAR_MT_edit", "Edit"),
    ("TOPBAR_MT_render", "Render"),
    ("TOPBAR_MT_window", "Window"),
    ("TOPBAR_MT_help", "Help"),
]

TICK = 0.1            # how often queued clicks get run (seconds)
REFRESH_EVERY = 10    # rebuild menus every N ticks (~1s)

_bar = None
_queue = []
_actions = []
_last_sig = None
_force = True
_tick_count = 0
_first_tick = True
_hide_ticks = 0
_status = "Not started"
_seen_errors = set()


def _log_once(msg):
    if msg not in _seen_errors:
        _seen_errors.add(msg)
        print("[Native Menus]", msg)
        traceback.print_exc()


def _prefs():
    try:
        return bpy.context.preferences.addons[__package__].preferences
    except Exception:
        return None


# --- top bar hiding --------------------------------------------------------

def _apply_hide(hide):
    """Flip Blender's 'Show Menus' toggle on every top bar."""
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type != "TOPBAR":
                continue
            for target in (area, getattr(area.spaces, "active", None)):
                if target is not None and hasattr(target, "show_menus"):
                    try:
                        target.show_menus = not hide
                    except Exception:
                        pass
            area.tag_redraw()


# --- picking a window / context -------------------------------------------

def _pick_window():
    wm = bpy.context.window_manager
    wins = list(wm.windows)
    if not wins:
        return None
    if len(wins) > 1 and _bar is not None:
        size = _bar.key_window_size()
        if size:
            w, h, scale = size
            for win in wins:
                for s in (scale, 1.0):
                    if abs(win.width - w * s) < 3 and abs(win.height - h * s) < 3:
                        return win
    return bpy.context.window or wins[0]


def _override(win):
    screen = win.screen
    kw = {"window": win, "screen": screen}
    area = next((a for a in screen.areas if a.type == "TOPBAR"), None)
    if area is not None:
        region = next((r for r in area.regions if r.type == "HEADER"), None)
        kw["area"] = area
        if region is not None:
            kw["region"] = region
    return kw


# --- running clicks --------------------------------------------------------

def _on_click(tag):
    # Called from Cocoa. Don't touch bpy here -- just queue it.
    if 0 <= tag < len(_actions):
        _queue.append(_actions[tag])


def _run(action):
    win = _pick_window()
    if win is None:
        return
    kind = action[0]
    with bpy.context.temp_override(**_override(win)):
        if kind == "op":
            _, idname, props, ctx = action
            op = recorder.get_op(idname)
            if op is None:
                return
            try:
                op(ctx or "INVOKE_DEFAULT", **props)
            except RuntimeError as err:
                # Some operators are picky about the region; try the plain way.
                if "context" in str(err).lower() or "poll" in str(err).lower():
                    op("INVOKE_DEFAULT", **props)
                else:
                    raise
        elif kind == "toggle":
            _, data, prop = action
            setattr(data, prop, not getattr(data, prop))
        elif kind == "set":
            _, data, prop, value = action
            setattr(data, prop, value)
        elif kind == "call_menu":
            bpy.ops.wm.call_menu("INVOKE_DEFAULT", name=action[1])
        elif kind == "call_panel":
            bpy.ops.wm.call_panel("INVOKE_DEFAULT", name=action[1])
    global _force
    _force = True  # state probably changed (checkmarks, undo, etc.)


# --- building the menus ------------------------------------------------------

def _sig(entries):
    out = []
    for e in entries:
        k = e["kind"]
        if k == "sub":
            out.append(("sub", e["label"], _sig(e["entries"])))
        elif k == "item":
            sc = e.get("shortcut")
            out.append(("item", e["label"], e["enabled"], e.get("checked"),
                        sc["glyphs"] if sc else None))
        else:
            out.append((k, e.get("label")))
    return tuple(out)


def _refresh():
    global _last_sig, _force, _actions, _status
    win = _pick_window()
    if win is None:
        return
    with bpy.context.temp_override(**_override(win)):
        model = []
        for idname, title in [APP_MENU] + TOP_MENUS:
            result = recorder.build_menu(idname)
            entries = result[1] if result else [
                {"kind": "label", "label": "(couldn't read this menu)"}]
            model.append((title, entries))
        index = shortcuts.build_index()
    for _title, entries in model:
        shortcuts.attach(entries, index)

    prefs = _prefs()
    style = prefs.shortcut_style if prefs else "NATIVE"
    sig = (style, tuple((t, _sig(e)) for t, e in model))

    from .cocoa_menus import flatten_actions
    new_actions = []
    for _title, entries in model:
        flatten_actions(entries, new_actions)

    if _force or sig != _last_sig:
        _bar.rebuild(model, style)
        _last_sig = sig
        _force = False
    # Always swap in fresh actions: they hold live Blender data references
    # that go stale when a file is loaded, even if the menus look the same.
    _actions = new_actions
    _status = "Running"


def _tick():
    global _tick_count, _first_tick, _hide_ticks
    if _bar is None:
        return None
    try:
        if _first_tick:
            _first_tick = False
            _hide_ticks = 5
        if _hide_ticks > 0:
            _hide_ticks -= 1
            prefs = _prefs()
            if prefs is None or prefs.hide_topbar_menus:
                _apply_hide(True)
        while _queue:
            action = _queue.pop(0)
            try:
                _run(action)
            except Exception:
                _log_once(f"menu action failed: {action[:2]}")
        _tick_count += 1
        if _force or _tick_count >= REFRESH_EVERY:
            _tick_count = 0
            _refresh()
    except Exception:
        _log_once("refresh failed")
    return TICK


@persistent
def _on_load_post(*_args):
    # Screens can still be settling during load_post, so re-hide on the
    # next few timer ticks instead of right here.
    global _force, _hide_ticks
    _force = True
    _hide_ticks = 5


# --- preferences -------------------------------------------------------------

def _upd_hide(self, _context):
    _apply_hide(self.hide_topbar_menus)


def _upd_style(_self, _context):
    global _force
    _force = True


class NativeMenusPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    hide_topbar_menus: bpy.props.BoolProperty(
        name="Hide Blender's Top Bar Menus",
        description="Collapse File/Edit/Render/Window/Help in Blender's own top bar, "
                    "since they're in the macOS menu bar now",
        default=True,
        update=_upd_hide,
    )
    shortcut_style: bpy.props.EnumProperty(
        name="Shortcut Style",
        items=[
            ("NATIVE", "Native", "macOS draws the shortcuts (looks exactly like other Mac apps)"),
            ("TEXT", "Text", "Fallback: shortcuts drawn as text, in case Native misbehaves"),
        ],
        default="NATIVE",
        update=_upd_style,
    )

    def draw(self, _context):
        layout = self.layout
        layout.prop(self, "hide_topbar_menus")
        layout.prop(self, "shortcut_style")
        layout.label(text=f"Status: {_status}")


# --- register ----------------------------------------------------------------

def register():
    global _bar, _status, _first_tick, _force, _last_sig
    bpy.utils.register_class(NativeMenusPreferences)

    if sys.platform != "darwin":
        _status = "macOS only -- doing nothing on this system"
        return
    try:
        from .cocoa_menus import MenuBar
        _bar = MenuBar()
        _bar.install([title for _id, title in TOP_MENUS])
    except Exception as err:
        _bar = None
        _status = f"Couldn't start: {err}"
        traceback.print_exc()
        return

    setattr(sys, "_native_menus_fire", _on_click)
    _first_tick = True
    _force = True
    _last_sig = None
    _status = "Starting..."
    bpy.app.handlers.load_post.append(_on_load_post)
    bpy.app.timers.register(_tick, first_interval=0.3, persistent=True)


def unregister():
    global _bar
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    if _on_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load_post)
    if hasattr(sys, "_native_menus_fire"):
        delattr(sys, "_native_menus_fire")
    if _bar is not None:
        try:
            _bar.uninstall()
        except Exception:
            traceback.print_exc()
        _bar = None
        try:
            _apply_hide(False)
        except Exception:
            pass
    _queue.clear()
    _actions.clear()
    bpy.utils.unregister_class(NativeMenusPreferences)
