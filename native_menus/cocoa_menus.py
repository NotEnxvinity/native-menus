# SPDX-License-Identifier: GPL-3.0-or-later
"""
The macOS side: builds real NSMenus in the menu bar from recorder entries.

Nothing in here touches bpy. Clicks are handed to a Python callback that
only queues them; Blender runs them later from a timer.
"""

import sys

import objc
from AppKit import (
    NSApplication,
    NSAttributedString,
    NSColor,
    NSFont,
    NSFontAttributeName,
    NSForegroundColorAttributeName,
    NSMenu,
    NSMenuItem,
    NSMutableParagraphStyle,
    NSObject,
    NSParagraphStyleAttributeName,
    NSTextTab,
)

_STATE_ON = 1
_ALIGN_RIGHT = 2  # NSTextAlignmentRight on macOS

_FIRE_HOOK = "_native_menus_fire"  # sys attribute the target calls into
APP_MENU = "Blender"  # model title routed into the macOS app menu


def _classes():
    """
    Obj-C class names are global to the process and can't be registered twice,
    so reuse them if the add-on was disabled/re-enabled. They hold no Python
    state -- clicks are routed through sys._native_menus_fire.
    """
    try:
        target_cls = objc.lookUpClass("NativeMenusTarget")
    except objc.nosuchclass_error:
        class NativeMenusTarget(NSObject):
            @objc.IBAction
            def fire_(self, sender):
                hook = getattr(sys, _FIRE_HOOK, None)
                if hook is not None:
                    hook(sender.tag())

        target_cls = NativeMenusTarget

    try:
        menu_cls = objc.lookUpClass("NativeMenusPassthroughMenu")
    except objc.nosuchclass_error:
        class NativeMenusPassthroughMenu(NSMenu):
            # Never claim a key press. The shortcuts shown in our menus are for
            # display only; Blender's own keymap still does the work, so
            # there's no double-firing and typing in text fields is safe.
            def performKeyEquivalent_(self, event):
                return False

        menu_cls = NativeMenusPassthroughMenu

    return target_cls, menu_cls


def _clean_separators(entries):
    out = []
    for e in entries:
        if e["kind"] == "sep":
            if out and out[-1]["kind"] != "sep":
                out.append(e)
        else:
            out.append(e)
    while out and out[-1]["kind"] == "sep":
        out.pop()
    return out


def flatten_actions(entries, out=None):
    """Actions in the same order _fill() hands out tags."""
    if out is None:
        out = []
    for e in entries:
        if e["kind"] == "item":
            out.append(e["action"])
        elif e["kind"] == "sub":
            flatten_actions(e["entries"], out)
    return out


class MenuBar:
    def __init__(self):
        self.app = NSApplication.sharedApplication()
        self.main = self.app.mainMenu()
        target_cls, self.menu_cls = _classes()
        self.target = target_cls.alloc().init()
        self.tops = []          # [(title, NSMenuItem, NSMenu)]
        self.hidden = []        # Blender's own items we hid
        self.native_window_items = []
        self.old_help = None
        self.app_menu = None
        self.app_items = []     # our items inside the "Blender" app menu
        self.installed = False

    # --- install / uninstall --------------------------------------------

    def install(self, titles):
        if self.installed or self.main is None:
            return
        # Hide Blender's built-in "Window" menu, but keep copies of its
        # native items (Minimize, Zoom...) to put at the bottom of ours.
        for i in range(1, self.main.numberOfItems()):
            item = self.main.itemAtIndex_(i)
            sub = item.submenu()
            # The menu bar shows the submenu's title; Blender leaves the
            # item's own title empty, so check both.
            if sub is not None and "Window" in (item.title(), sub.title()):
                for j in range(item.submenu().numberOfItems()):
                    self.native_window_items.append(item.submenu().itemAtIndex_(j).copy())
                item.setHidden_(True)  # hidden items still answer their own key equivalents
                self.hidden.append(item)

        for offset, title in enumerate(titles):
            menu = self.menu_cls.alloc().initWithTitle_(title)
            menu.setAutoenablesItems_(False)
            top = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, None, "")
            top.setSubmenu_(menu)
            self.main.insertItem_atIndex_(top, 1 + offset)
            self.tops.append((title, top, menu))

        # The "Blender" app menu: hide its native About item, since ours
        # (from Blender's own logo menu) goes at the top instead.
        first = self.main.itemAtIndex_(0) if self.main.numberOfItems() else None
        self.app_menu = first.submenu() if first is not None else None
        if self.app_menu is not None:
            for j in range(self.app_menu.numberOfItems()):
                item = self.app_menu.itemAtIndex_(j)
                if item.title().startswith("About"):
                    item.setHidden_(True)
                    self.hidden.append(item)

        help_menu = self.menu_for("Help")
        if help_menu is not None:
            self.old_help = self.app.helpMenu()
            self.app.setHelpMenu_(help_menu)  # gives us the native Help search field
        self.installed = True

    def uninstall(self):
        if not self.installed:
            return
        for _title, top, _menu in self.tops:
            idx = self.main.indexOfItem_(top)
            if idx >= 0:
                self.main.removeItemAtIndex_(idx)
        self._clear_app_items()
        for item in self.hidden:
            item.setHidden_(False)
        try:
            self.app.setHelpMenu_(self.old_help)
        except Exception:
            pass
        self.tops.clear()
        self.hidden.clear()
        self.native_window_items.clear()
        self.installed = False

    def menu_for(self, title):
        for t, _top, menu in self.tops:
            if t == title:
                return menu
        return None

    # --- building ------------------------------------------------------

    def rebuild(self, model, style):
        """model: [(title, entries)] in the same order as install(titles)."""
        self._tag = 0
        for title, entries in model:
            if title == APP_MENU:
                self._rebuild_app_menu(entries, style)
                continue
            menu = self.menu_for(title)
            if menu is None:
                continue
            menu.removeAllItems()
            self._fill(menu, entries, style)
            if title == "Window" and self.native_window_items:
                menu.addItem_(NSMenuItem.separatorItem())
                for item in self.native_window_items:
                    menu.addItem_(item.copy())

    def _clear_app_items(self):
        if self.app_menu is None:
            return
        for item in self.app_items:
            idx = self.app_menu.indexOfItem_(item)
            if idx >= 0:
                self.app_menu.removeItemAtIndex_(idx)
        self.app_items = []

    def _rebuild_app_menu(self, entries, style):
        """Put Blender's logo-menu items at the top of the macOS app menu."""
        if self.app_menu is None:
            return
        self._clear_app_items()
        temp = self.menu_cls.alloc().initWithTitle_("temp")
        temp.setAutoenablesItems_(False)
        self._fill(temp, entries, style)
        if temp.numberOfItems():
            temp.addItem_(NSMenuItem.separatorItem())
        items = [temp.itemAtIndex_(i) for i in range(temp.numberOfItems())]
        temp.removeAllItems()
        for i, item in enumerate(items):
            self.app_menu.insertItem_atIndex_(item, i)
        self.app_items = items

    def _fill(self, menu, entries, style):
        items_with_keys = []
        for e in _clean_separators(entries):
            kind = e["kind"]
            if kind == "sep":
                menu.addItem_(NSMenuItem.separatorItem())
            elif kind == "label":
                item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(e["label"], None, "")
                item.setEnabled_(False)
                menu.addItem_(item)
            elif kind == "sub":
                item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(e["label"], None, "")
                sub = self.menu_cls.alloc().initWithTitle_(e["label"])
                sub.setAutoenablesItems_(False)
                self._fill(sub, e["entries"], style)
                item.setSubmenu_(sub)
                menu.addItem_(item)
            elif kind == "item":
                item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(e["label"], "fire:", "")
                item.setTarget_(self.target)
                item.setTag_(self._tag)
                self._tag += 1
                item.setEnabled_(e["enabled"])
                if e.get("checked"):
                    item.setState_(_STATE_ON)
                sc = e.get("shortcut")
                if sc:
                    if style == "NATIVE":
                        item.setKeyEquivalent_(sc["char"])
                        item.setKeyEquivalentModifierMask_(sc["mask"])
                    else:
                        items_with_keys.append((item, e))
                menu.addItem_(item)
        if items_with_keys:
            self._apply_text_shortcuts(items_with_keys)

    @staticmethod
    def _apply_text_shortcuts(pairs):
        """Fallback style: 'Title<tab>Shift-Cmd-S' with a right-aligned tab stop."""
        font = NSFont.menuFontOfSize_(0)
        widest = 0.0
        for _item, e in pairs:
            s = e["label"] + "      " + e["shortcut"]["glyphs"]
            w = NSAttributedString.alloc().initWithString_attributes_(s, {NSFontAttributeName: font}).size().width
            widest = max(widest, w)
        para = NSMutableParagraphStyle.alloc().init()
        tab = NSTextTab.alloc().initWithTextAlignment_location_options_(_ALIGN_RIGHT, widest + 8, {})
        para.setTabStops_([tab])
        for item, e in pairs:
            color = NSColor.labelColor() if e["enabled"] else NSColor.disabledControlTextColor()
            title = NSAttributedString.alloc().initWithString_attributes_(
                e["label"] + "\t" + e["shortcut"]["glyphs"],
                {NSFontAttributeName: font, NSForegroundColorAttributeName: color,
                 NSParagraphStyleAttributeName: para},
            )
            item.setAttributedTitle_(title)

    # --- window lookup -------------------------------------------------

    def key_window_size(self):
        """(width, height, scale) of the focused window's content, or None."""
        win = self.app.keyWindow() or self.app.mainWindow()
        if win is None:
            return None
        frame = win.contentView().frame()
        return frame.size.width, frame.size.height, win.backingScaleFactor()
