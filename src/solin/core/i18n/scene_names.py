"""Translated defaults for new scene collections."""

from PySide6.QtCore import QCoreApplication

from solin.core.scenes.presets import SceneSeedNames


def scene_seed_names() -> SceneSeedNames:
    return SceneSeedNames(
        content_source=QCoreApplication.translate("_Scenes", "Solin Content"),
        default_camera_source=QCoreApplication.translate("_Scenes", "Default camera"),
        no_signal_source=QCoreApplication.translate("_Scenes", "No signal background"),
        content_scene=QCoreApplication.translate("_Scenes", "Media"),
        camera_scene=QCoreApplication.translate("_Scenes", "Camera"),
        content_camera_pip_scene=QCoreApplication.translate("_Scenes", "Content + camera"),
        no_signal_scene=QCoreApplication.translate("_Scenes", "No signal"),
        content_layer=QCoreApplication.translate("_Scenes", "Solin Content"),
        camera_layer=QCoreApplication.translate("_Scenes", "Camera"),
        background_layer=QCoreApplication.translate("_Scenes", "Background"),
    )
