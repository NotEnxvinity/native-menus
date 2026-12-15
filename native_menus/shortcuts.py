# SPDX-License-Identifier: GPL-3.0-or-later
"""
Finds the keyboard shortcut for a menu item in the user's keymap, so the
native menu can show it on the right (display only -- Blender still handles
the actual key press).
"""

import bpy

# Keymaps Blender's top bar actions usually live in, best first.
_KEYMAP_PRIORITY = {"Window": 0, "Screen": 1, "Screen Editing": 2, "Frames": 3}

# NSEvent modifier flags
SHIFT = 1 << 17
CONTROL = 1 << 18
OPTION = 1 << 19
COMMAND = 1 << 20
NUMPAD = 1 << 21

# Blender key type -> (Cocoa key equivalent char, display glyph)
_SPECIAL = {
    "ZERO": ("0", "0"), "ONE": ("1", "1"), "TWO": ("2", "2"), "THREE": ("3", "3"),
    "FOUR": ("4", "4"), "FIVE": ("5", "5"), "SIX": ("6", "6"), "SEVEN": ("7", "7"),
    "EIGHT": ("8", "8"), "NINE": ("9", "9"),
    "COMMA": (",", ","), "PERIOD": (".", "."), "SLASH": ("/", "/"),
    "BACK_SLASH": ("\\", "\\"), "MINUS": ("-", "-"), "EQUAL": ("=", "="),
    "PLUS": ("+", "+"), "SEMI_COLON": (";", ";"), "QUOTE": ("'", "'"),
    "LEFT_BRACKET": ("[", "["), "RIGHT_BRACKET": ("]", "]"),
    "ACCENT_GRAVE": ("`", "`"),
    "SPACE": (" ", "Space"), "TAB": ("\t", "\u21e5"), "RET": ("\r", "\u21a9"),
    "NUMPAD_ENTER": ("\x03", "\u2324"), "ESC": ("\x1b", "\u238b"),
    "BACK_SPACE": ("\x08", "\u232b"), "DEL": ("\uf728", "\u2326"),
    "UP_ARROW": ("\uf700", "\u2191"), "DOWN_ARROW": ("\uf701", "\u2193"),
    "LEFT_ARROW": ("\uf702", "\u2190"), "RIGHT_ARROW": ("\uf703", "\u2192"),
    "HOME": ("\uf729", "\u2196"), "END": ("\uf72b", "\u2198"),
    "PAGE_UP": ("\uf72c", "\u21de"), "PAGE_DOWN": ("\uf72d", "\u21df"),
    "INSERT": ("\uf727", "Ins"),
}
for _n in range(1, 25):
    _SPECIAL[f"F{_n}"] = (chr(0xF704 + _n - 1), f"F{_n}")
_NUMPAD = {f"NUMPAD_{i}": str(i) for i in range(10)}
_NUMPAD.update({"NUMPAD_PERIOD": ".", "NUMPAD_SLASH": "/", "NUMPAD_ASTERIX": "*",
                "NUMPAD_MINUS": "-", "NUMPAD_PLUS": "+"})


def _on(flag):
    # KeyMapItem modifiers are ints (1 = held, 0 = not, -1 = any)
    return flag is True or flag == 1


def _key(kmi_type):
    """-> (char, glyph, extra_mask) or None if a menu can't show it."""
    if len(kmi_type) == 1 and kmi_type.isalpha():
        return kmi_type.lower(), kmi_type.upper(), 0
    if kmi_type in _SPECIAL:
        c, g = _SPECIAL[kmi_type]
        return c, g, 0
    if kmi_type in _NUMPAD:
        c = _NUMPAD[kmi_type]
        return c, c, NUMPAD
    return None


def build_index():
    """idname -> [(priority, kmi), ...] for every usable keyboard binding."""
    index = {}
    wm = bpy.context.window_manager
    kc = wm.keyconfigs.user or wm.keyconfigs.active
    if kc is None:
        return index
    for km in kc.keymaps:
        if km.is_modal:
            continue
        prio = _KEYMAP_PRIORITY.get(km.name, 10)
        for kmi in km.keymap_items:
            try:
                if not kmi.active or kmi.map_type != "KEYBOARD" or kmi.value != "PRESS":
                    continue
                if kmi.any or kmi.key_modifier != "NONE" or _on(getattr(kmi, "hyper", 0)):
                    continue
            except Exception:
                continue
            index.setdefault(kmi.idname, []).append((prio, kmi))
    for lst in index.values():
        lst.sort(key=lambda t: t[0])
    return index


def _props_match(kmi, props):
    p = kmi.properties
    if p is None:
        return not props
    for k, v in props.items():
        if not hasattr(p, k):
            return False
        try:
            if getattr(p, k) != v:
                return False
        except Exception:
            return False
    # A binding that sets an extra property to a non-default value is a
    # different action (e.g. Save As vs Save Copy).
    try:
        for rp in p.bl_rna.properties:
            ident = rp.identifier
            if ident == "rna_type" or ident in props or not p.is_property_set(ident):
                continue
            if getattr(rp, "is_array", False):
                return False
            if getattr(p, ident) != getattr(rp, "default", None):
                return False
    except Exception:
        pass
    return True


def lookup(index, idname, props):
    """-> {"char", "mask", "glyphs"} or None."""
    for _prio, kmi in index.get(idname, ()):
        if not _props_match(kmi, props):
            continue
        k = _key(kmi.type)
        if k is None:
            continue
        char, glyph, mask = k
        mods = ""
        if _on(kmi.ctrl):
            mask |= CONTROL
            mods += "\u2303"
        if _on(kmi.alt):
            mask |= OPTION
            mods += "\u2325"
        if _on(kmi.shift):
            mask |= SHIFT
            mods += "\u21e7"
        if _on(kmi.oskey):
            mask |= COMMAND
            mods += "\u2318"
        return {"char": char, "mask": mask, "glyphs": mods + glyph}
    return None


def attach(entries, index):
    """Fill in "shortcut" for every operator item, recursively."""
    for e in entries:
        kind = e["kind"]
        if kind == "sub":
            attach(e["entries"], index)
        elif kind == "item" and e["action"][0] == "op":
            _, idname, props, _ctx = e["action"]
            e["shortcut"] = lookup(index, idname, props)
