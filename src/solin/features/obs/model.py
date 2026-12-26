"""Profile preferences for the local OBS Studio connection."""

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class ObsSettings:
    enabled: bool = False
    port: int = 4455
    password: str = field(default="", repr=False)
    default_scene: str = ""
    media_scene: str = ""
    dock: int = 0
    thumbnails: bool = True

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool or type(self.thumbnails) is not bool:
            raise ValueError("Invalid OBS flag")
        if type(self.dock) is not int or self.dock not in (0, 1, 2):
            raise ValueError("Invalid OBS dock")
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("OBS port must be between 1 and 65535.")
        if not all(isinstance(value, str) for value in (self.password, self.default_scene, self.media_scene)):
            raise ValueError("OBS password and scene names must be strings.")
