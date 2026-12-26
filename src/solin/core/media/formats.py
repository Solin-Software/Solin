"""File extensions accepted before a reader verifies the contents."""

VIDEO_EXTENSIONS = frozenset(
    [
        ".mp4",
        ".mkv",
        ".avi",
        ".mov",
        ".webm",
        ".wmv",
        ".flv",
        ".m4v",
        ".mpeg",
        ".mpg",
        ".ts",
        ".mts",
        ".m2ts",
        ".3gp",
        ".ogv",
    ]
)
AUDIO_EXTENSIONS = frozenset([".mp3", ".aac", ".wav", ".ogg", ".flac", ".m4a", ".wma", ".opus"])
IMAGE_EXTENSIONS = frozenset(
    [".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tiff", ".tif", ".ico", ".svg", ".avif"]
)
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS | IMAGE_EXTENSIONS
