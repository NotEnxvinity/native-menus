# Native Menus

Puts Blender's top bar menus — **File, Edit, Render, Window, Help** — in the real macOS menu bar, the way a Mac app should.

- Real `NSMenu`s, built live from Blender's own menus, so menu entries added by other add-ons show up too
- Shortcuts shown on the right (⌘S, ⇧⌘S, F12…), read from *your* keymap
- Display-only shortcuts: Blender still handles every key press, so nothing fires twice
- Items Blender won't run right now are greyed out, and checkboxes show their state
- Blender's logo menu (Splash Screen, About Blender…) lives in the macOS "Blender" app menu
- Native Help menu search finds any menu item
- Collapses Blender's own top bar menus (optional)
- Turn it off and everything goes back to how it was

## Install

Requires Blender 4.2 or newer on macOS.

1. Download `native_menus-x.y.z.zip` from [Releases](../../releases)
2. In Blender: **Edit → Preferences → Get Extensions → ⌄ (top right) → Install from Disk…**
3. Pick the zip. That's it. PyObjC is bundled, so there's nothing to pip install.

## Preferences

- **Hide Blender's Top Bar Menus**: collapses the in-window menus into Blender's single menu icon
- **Shortcut Style**: *Native* (default) lets macOS draw the shortcuts. *Text* is a fallback that draws them as plain text, in case Native ever grabs a key press it shouldn't.

## How it works

Blender menus aren't stored anywhere as data: each one is a Python `draw()` function. Native Menus runs each top bar menu's `draw()` with a fake layout that records every `operator()`, `menu()`, `prop()` and `separator()` call, then builds a native menu from that. Clicks are queued and run from a Blender timer, with a proper window context, so nothing runs while Blender is in the middle of something.

Menus that are written in C (like Undo History) fall back to popping up Blender's own version of that menu.

## Building

Publishing a GitHub release builds the installable zip automatically (see `.github/workflows/build.yml`): it downloads the PyObjC wheels listed in `blender_manifest.toml` into `native_menus/wheels/` and attaches `native_menus-<version>.zip` to the release.

## License

GPL-3.0-or-later. Bundles [PyObjC](https://github.com/ronaldoussoren/pyobjc) (MIT).
