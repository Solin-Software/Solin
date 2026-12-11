"""Use Nuitka's PySide6 support with explicit Qt plugin exclusions."""

from nuitka.plugins.standard import PySidePyQtPlugin


class SolinPySide6Plugin(PySidePyQtPlugin.NuitkaPluginPySide6Plugins):
    def getQtPluginsSelected(self):
        # Nuitka 4.4.2 applies exclusions before import discovery, which can
        # add QML back. Honor the exclusions before scanning plugin binaries.
        return super().getQtPluginsSelected() - self.noinclude_qt_plugins
