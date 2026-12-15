# SPDX-License-Identifier: GPL-3.0-or-later
"""
Turns Blender's Python menus into plain data.

Blender menus aren't stored anywhere as data -- each one is a draw() function
that calls layout.operator(), layout.menu(), layout.separator() and so on.
So we hand draw() a fake layout that writes down every call instead of
drawing anything, and get back a list of entries we can turn into an NSMenu.

Entry shapes:
    {"kind": "sep"}
    {"kind": "label", "label": str}
    {"kind": "sub",   "label": str, "entries": [...]}
    {"kind": "item",  "label": str, "action": tuple, "enabled": bool,
                      "checked": bool | None, "shortcut": None (filled later)}

Actions:
    ("op", idname, props_dict, exec_context)
    ("toggle", data, prop_name)
    ("set", data, prop_name, value)
    ("call_menu", menu_idname)     # fallback: pop Blender's own menu
    ("call_panel", panel_idname)
"""

import inspect
import os
import traceback
import types

import bpy

MAX_DEPTH = 5
RECENT_MENU = "TOPBAR_MT_file_open_recent"

_op_name_cache = {}


def _iface(text):
    try:
        return bpy.app.translations.pgettext_iface(text)
    except Exception:
        return text


def _tidy(label):
    # Mac menus use a real ellipsis character.
    return label.replace("...", "\u2026").strip()


def get_op(idname):
    try:
        mod, name = idname.split(".", 1)
        return getattr(getattr(bpy.ops, mod), name)
    except Exception:
        return None


def op_label(idname):
    if idname in _op_name_cache:
        return _op_name_cache[idname]
    label = idname
    op = get_op(idname)
    if op is not None:
        try:
            label = op.get_rna_type().name or idname
        except Exception:
            pass
    _op_name_cache[idname] = label
    return label


def op_poll(idname, exec_ctx):
    op = get_op(idname)
    if op is None:
        return False
    try:
        return bool(op.poll(exec_ctx)) if exec_ctx else bool(op.poll())
    except Exception:
        try:
            return bool(op.poll())
        except Exception:
            return True  # can't tell; let the click try


class OpProps:
    """Stands in for the OperatorProperties that layout.operator() returns."""

    def __init__(self):
        object.__setattr__(self, "_d", {})

    def __setattr__(self, key, value):
        self._d[key] = value

    def __getattr__(self, key):
        if key.startswith("__"):
            raise AttributeError(key)
        return self._d.get(key)


class Recorder:
    """A fake UILayout. Every row/column/box shares the same entry list."""

    def __init__(self, entries, depth, seen, operator_context="INVOKE_REGION_WIN", enabled=True):
        d = self.__dict__
        d["_entries"] = entries
        d["_depth"] = depth
        d["_seen"] = seen
        d["operator_context"] = operator_context
        d["enabled"] = enabled
        d["active"] = True

    # Any layout method we don't know (template_*, etc.) is a harmless no-op
    # that returns a child layout, so menus never crash on us.
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *a, **k: self._child()

    def _child(self):
        return Recorder(self._entries, self._depth, self._seen, self.operator_context, self.enabled)

    def column(self, *a, **k):
        return self._child()

    row = box = split = column_flow = grid_flow = menu_pie = panel = column

    # --- items -----------------------------------------------------------

    def _add_item(self, label, action, enabled=True, checked=None):
        self._entries.append({
            "kind": "item",
            "label": _tidy(label),
            "action": action,
            "enabled": bool(enabled and self.enabled),
            "checked": checked,
            "shortcut": None,
        })

    def operator(self, operator, text=None, text_ctxt="", translate=True, icon="NONE",
                 emboss=True, depress=False, icon_value=0, **_kw):
        props = OpProps()
        label = text if text else _iface(op_label(operator))
        ctx = self.operator_context
        self._add_item(label, ("op", operator, props._d, ctx), op_poll(operator, ctx))
        return props

    def _op_enum_items(self, operator, prop):
        op = get_op(operator)
        if op is None:
            return None, []
        try:
            rna_prop = op.get_rna_type().properties[prop]
            return rna_prop, list(rna_prop.enum_items)
        except Exception:
            return None, []

    def operator_menu_enum(self, operator, property, text="", icon="NONE", **_kw):
        rna_prop, items = self._op_enum_items(operator, property)
        label = text or (rna_prop.name if rna_prop else op_label(operator))
        if not items:
            # Dynamic enum -- let Blender show its own popup.
            self._add_item(label, ("op", operator, {}, "INVOKE_DEFAULT"), op_poll(operator, None))
            return
        ctx = self.operator_context
        sub = []
        for it in items:
            sub.append({
                "kind": "item", "label": _tidy(_iface(it.name)),
                "action": ("op", operator, {property: it.identifier}, ctx),
                "enabled": self.enabled, "checked": None, "shortcut": None,
            })
        self._entries.append({"kind": "sub", "label": _tidy(_iface(label)), "entries": sub})

    def operator_enum(self, operator, property, **_kw):
        _rna, items = self._op_enum_items(operator, property)
        for it in items:
            self._add_item(_iface(it.name), ("op", operator, {property: it.identifier}, self.operator_context))

    def menu(self, menu, text="", text_ctxt="", translate=True, icon="NONE", icon_value=0, **_kw):
        result = build_menu(menu, self._depth + 1, self._seen, self.operator_context)
        if result is False:  # menu's poll() said hide it
            return
        if result is None:
            label = text or _menu_label(menu)
            self._add_item(label, ("call_menu", menu))
            return
        label, entries = result
        self._entries.append({"kind": "sub", "label": _tidy(text or label), "entries": entries})

    def menu_contents(self, menu, **_kw):
        result = build_menu(menu, self._depth + 1, self._seen, self.operator_context)
        if result:
            self._entries.extend(result[1])

    def popover(self, panel, text="", **_kw):
        cls = getattr(bpy.types, panel, None)
        label = text or getattr(cls, "bl_label", panel)
        self._add_item(label, ("call_panel", panel))

    def label(self, text="", text_ctxt="", translate=True, icon="NONE", icon_value=0, **_kw):
        if text:
            self._entries.append({"kind": "label", "label": _tidy(text)})

    def separator(self, *a, **k):
        self._entries.append({"kind": "sep"})

    separator_spacer = separator

    # --- properties --------------------------------------------------------

    @staticmethod
    def _rna_prop(data, prop):
        try:
            return data.bl_rna.properties[prop]
        except Exception:
            return None

    def _enum_entries(self, data, prop, rna_prop):
        out = []
        try:
            current = getattr(data, prop)
        except Exception:
            current = None
        for it in rna_prop.enum_items:
            out.append({
                "kind": "item", "label": _tidy(_iface(it.name)),
                "action": ("set", data, prop, it.identifier),
                "enabled": self.enabled, "checked": it.identifier == current, "shortcut": None,
            })
        return out

    def prop(self, data, property, text=None, **_kw):
        rna_prop = self._rna_prop(data, property)
        if rna_prop is None:
            return
        label = text if text else _iface(rna_prop.name)
        if rna_prop.type == "BOOLEAN" and not getattr(rna_prop, "is_array", False):
            try:
                value = bool(getattr(data, property))
            except Exception:
                value = False
            self._add_item(label, ("toggle", data, property), not rna_prop.is_readonly, value)
        elif rna_prop.type == "ENUM" and not rna_prop.is_enum_flag:
            self._entries.append({"kind": "sub", "label": _tidy(label),
                                  "entries": self._enum_entries(data, property, rna_prop)})
        # numbers/strings don't make sense in a Mac menu -- skip them

    def prop_menu_enum(self, data, property, text="", **_kw):
        rna_prop = self._rna_prop(data, property)
        if rna_prop is not None and rna_prop.type == "ENUM":
            self._entries.append({"kind": "sub", "label": _tidy(text or _iface(rna_prop.name)),
                                  "entries": self._enum_entries(data, property, rna_prop)})

    def props_enum(self, data, property, **_kw):
        rna_prop = self._rna_prop(data, property)
        if rna_prop is not None and rna_prop.type == "ENUM":
            self._entries.extend(self._enum_entries(data, property, rna_prop))

    def prop_enum(self, data, property, value, text="", **_kw):
        rna_prop = self._rna_prop(data, property)
        label = text
        if not label and rna_prop is not None:
            for it in rna_prop.enum_items:
                if it.identifier == value:
                    label = _iface(it.name)
        try:
            checked = getattr(data, property) == value
        except Exception:
            checked = None
        self._add_item(label or value, ("set", data, property, value), True, checked)


class _MenuSelf:
    """
    Stands in for the Menu instance (`self`) inside draw(). Methods from the
    real class are bound to this proxy, so self.layout is our Recorder.
    """

    def __init__(self, cls, layout):
        self.__dict__["_cls"] = cls
        self.__dict__["layout"] = layout

    def __getattr__(self, name):
        cls = self.__dict__["_cls"]
        for klass in cls.__mro__:
            if name in klass.__dict__:
                raw = klass.__dict__[name]
                if isinstance(raw, (staticmethod, classmethod)):
                    return getattr(cls, name)
                if inspect.isfunction(raw):
                    return types.MethodType(raw, self)
                return getattr(cls, name)
        return getattr(cls, name)


def _menu_label(name):
    cls = getattr(bpy.types, name, None)
    return _iface(getattr(cls, "bl_label", name) or name)


def _recent_files():
    entries = []
    try:
        path = bpy.utils.user_resource("CONFIG", path="recent-files.txt")
        if path and os.path.isfile(path):
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    fp = line.strip()
                    if not fp:
                        continue
                    entries.append({
                        "kind": "item", "label": os.path.basename(fp),
                        "action": ("op", "wm.open_mainfile",
                                   {"filepath": fp, "display_file_selector": False}, "INVOKE_DEFAULT"),
                        "enabled": os.path.exists(fp), "checked": None, "shortcut": None,
                    })
    except Exception:
        traceback.print_exc()
    if not entries:
        entries.append({"kind": "label", "label": _iface("No Recent Files")})
    entries.append({"kind": "sep"})
    entries.append({
        "kind": "item", "label": _tidy(_iface(op_label("wm.clear_recent_files")) + "..."),
        "action": ("op", "wm.clear_recent_files", {}, "INVOKE_DEFAULT"),
        "enabled": True, "checked": None, "shortcut": None,
    })
    return _menu_label(RECENT_MENU) if hasattr(bpy.types, RECENT_MENU) else _iface("Open Recent"), entries


def build_menu(name, depth=0, seen=frozenset(), operator_context="INVOKE_REGION_WIN"):
    """
    Returns (label, entries), None if the menu can't be read from Python
    (caller falls back to popping Blender's own menu), or False if the menu's
    poll() says it shouldn't be shown.
    """
    if name == RECENT_MENU:
        return _recent_files()
    if depth > MAX_DEPTH or name in seen:
        return None
    cls = getattr(bpy.types, name, None)
    if cls is None or not hasattr(cls, "draw"):
        return None
    poll = None
    for klass in cls.__mro__:
        if klass is bpy.types.Menu:
            break
        if "poll" in klass.__dict__:
            poll = getattr(cls, "poll")
            break
    if poll is not None:
        try:
            if not poll(bpy.context):
                return False
        except Exception:
            pass

    entries = []
    rec = Recorder(entries, depth, seen | {name}, operator_context)
    try:
        cls.draw(_MenuSelf(cls, rec), bpy.context)
    except Exception:
        print(f"[Native Menus] couldn't read {name}:")
        traceback.print_exc()
        if not entries:
            return None
    return _iface(getattr(cls, "bl_label", name)), entries
