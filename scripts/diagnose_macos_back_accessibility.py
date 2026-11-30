"""Inspect which AppKit object provides the Back accessibility semantics."""

from ctypes import c_void_p

import AppKit
import objc
from PySide6.QtWidgets import QApplication, QMainWindow

from solin.ui.titlebar_macos import MacTitleBar


def read(obj, selector, *args):
    try:
        return getattr(obj, selector)(*args)
    except Exception as error:
        return f"{type(error).__name__}: {error}"


def describe(label, obj, depth=0):
    if obj is None or isinstance(obj, str):
        print(f"{label}: {obj}")
        return
    role = read(obj, "accessibilityRole")
    legacy_role = read(obj, "accessibilityAttributeValue_", AppKit.NSAccessibilityRoleAttribute)
    element = read(obj, "isAccessibilityElement")
    ignored = read(obj, "accessibilityIsIgnored")
    enabled = read(obj, "isAccessibilityEnabled")
    label_value = read(obj, "accessibilityLabel")
    legacy_label = read(obj, "accessibilityAttributeValue_", AppKit.NSAccessibilityTitleAttribute)
    actions = read(obj, "accessibilityActionNames")
    print(
        f"{label}: {type(obj).__name__} role={role!r} legacy_role={legacy_role!r} "
        f"element={element!r} ignored={ignored!r} enabled={enabled!r} "
        f"label={label_value!r} legacy_title={legacy_label!r} actions={actions!r}"
    )
    if depth:
        for selector in ("accessibilityChildren", "accessibilityVisibleChildren"):
            children = read(obj, selector)
            if children is None or isinstance(children, str):
                print(f"{label}.{selector}: {children}")
                continue
            for index, child in enumerate(children):
                describe(f"{label}.{selector}[{index}]", child, depth - 1)


app = QApplication([])
window = QMainWindow()
window.setWindowTitle("Back accessibility")
window.resize(600, 400)
qt_view = objc.objc_object(c_void_p=c_void_p(int(window.winId())))
native_window = qt_view.window()
calls = []
adapter = MacTitleBar(window, lambda: calls.append("back"))
assert adapter.install()
window.show()
window.activateWindow()
native_window.makeKeyAndOrderFront_(None)
app.processEvents()
toolbar = native_window.toolbar()
item = next(item for item in toolbar.visibleItems() if item.isNavigational())
container = item.view()
container.superview().layoutSubtreeIfNeeded()
button = container.subviews()[0]
symbol = button.image()

text_button = AppKit.NSButton.buttonWithTitle_target_action_("Back", None, None)
image_button = AppKit.NSButton.buttonWithImage_target_action_(symbol, None, None)
bezel_button = AppKit.NSButton.buttonWithImage_target_action_(symbol, None, None)
bezel_button.setBezelStyle_(AppKit.NSBezelStyleToolbar)
controls = (("standard text", text_button), ("standard image", image_button), ("toolbar bezel", bezel_button))
for name, control in controls:
    describe(name, control)
    describe(f"{name} cell", control.cell())

for enabled in (False, True):
    adapter.set_back_available(enabled)
    app.processEvents()
    print(f"\nApp back enabled={enabled}, width={container.bounds().size.width}")
    describe("button", button)
    describe("button cell", button.cell())
    describe("container", container)
    describe("container host", container.superview())
    describe("toolbar item", item)
    describe("button unignored descendant", AppKit.NSAccessibilityUnignoredDescendant(button))
    describe("native toolbar AX subtree", read(native_window, "accessibilityToolbar"), 3)
    print("direct modern press:", read(button, "accessibilityPerformPress"), calls)
    print("direct legacy press:", read(button, "accessibilityPerformAction_", AppKit.NSAccessibilityPressAction), calls)

window.close()
