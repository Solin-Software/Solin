"""Messages of Qt's own controls that Solin translates in its catalogs.

Qt leaves most of them in English in several languages. The contexts and sources belong to Qt,
so check them after an upgrade.
"""

from PySide6.QtCore import QT_TRANSLATE_NOOP

MESSAGES = (
    # Context menu of text fields
    QT_TRANSLATE_NOOP("UndoAction", "Undo"),
    QT_TRANSLATE_NOOP("RedoAction", "Redo"),
    QT_TRANSLATE_NOOP("CutAction", "Cut"),
    QT_TRANSLATE_NOOP("CopyAction", "Copy"),
    QT_TRANSLATE_NOOP("PasteAction", "Paste"),
    QT_TRANSLATE_NOOP("DeleteAction", "Delete"),
    QT_TRANSLATE_NOOP("SelectAllAction", "Select All"),
)
