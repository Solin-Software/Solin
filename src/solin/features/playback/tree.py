"""Build playback occurrences from a complete immutable media tree."""

from collections.abc import Iterator

from solin.core.jw.music import SONG_SYMBOLS
from solin.core.media.framing import ImageTransform

from ..media_tree.domain import Node
from .queue import Track


def tree_tracks(
    nodes: tuple[Node, ...], missing: frozenset[str], context: str, drafts: dict[str, ImageTransform]
) -> Iterator[Track]:
    # Materialize the full preorder on the playback worker, including folded groups.
    for node in nodes:
        if node.kind == "media" and not node.unsupported and node.path not in missing and not node.pending:
            yield Track(
                node.id,
                node.path,
                node.title,
                node.duration,
                node.media_type,
                node.artwork,
                drafts.get(node.id, node.framing),
                context,
                start_trim_ticks=node.details.start_trim_ticks,
                end_trim_ticks=node.details.end_trim_ticks,
                base_duration_ticks=node.details.base_duration_ticks,
                checksum=node.details.checksum,
                song=node.details.key_symbol.casefold() in SONG_SYMBOLS and node.details.track > 0,
            )
