"""Transient media overrides never replace the persisted return scene."""

from dataclasses import dataclass, field

BUSES = {"projection": "baseId", "program": "programId"}


def contains_content(document: dict, key: str) -> bool:
    scenes = {scene["id"]: scene for scene in document["scenes"]}
    pending = [key]
    visited = set()
    while pending:
        current = pending.pop()
        if current in visited or current not in scenes:
            continue
        visited.add(current)
        for layer in scenes[current]["layers"]:
            if not layer["visible"]:
                continue
            if layer["kind"] == "content":
                return True
            if layer["kind"] == "scene":
                pending.append(layer["sourceId"])
    return False


@dataclass(frozen=True)
class Selection:
    """Commit the transient part of a take only after both durable routes are saved."""

    routes: dict[str, str]
    overrides: dict[str, str]
    previous: dict[str, tuple[str, str]]
    suspended: dict[str, str]
    generation: int
    program_take: str


@dataclass
class SceneRoutes:
    linked: bool = field(default=False, kw_only=True)
    _epoch: int | None = None
    _suspended: dict[str, str] = field(default_factory=dict)
    _generation: int = 0
    _collection: str = ""
    _overrides: dict[str, str] = field(default_factory=dict)
    _previous: dict[str, tuple[str, str]] = field(default_factory=dict)

    @property
    def _visual(self) -> bool:
        return self._epoch is not None

    def presentation(self, epoch: int | None, *, entering: bool = False) -> bool:
        """A confirmed visual owns overrides until another presentation or idle."""
        if not entering and epoch == self._epoch:
            return False
        self._epoch = epoch
        self._overrides.clear()
        self._previous = {bus: (base, "") for bus, (base, _) in self._previous.items()}
        self._generation += 1
        return True

    def reconcile(self, doc: dict) -> None:
        if self._collection != doc["collectionId"]:
            self._suspended.clear()
            self._previous.clear()
            self._overrides.clear()
            self._collection = doc["collectionId"]
        ids = {scene["id"] for scene in doc["scenes"]}
        self._suspended = {bus: key for bus, key in self._suspended.items() if key in ids}
        self._overrides = {
            bus: key for bus, key in self._overrides.items() if key in ids and doc["automatic"]
        }
        self._previous = {
            bus: (base, override if doc["automatic"] and override in ids else "")
            for bus, (base, override) in self._previous.items()
            if base in ids
        }

    def replace(self, key: str, replacement: str) -> None:
        """Follow the operator's explicit replacement even for a transient on-air scene."""
        if replacement:
            for bus in BUSES:
                if self._suspended.get(bus) == key:
                    self._suspended[bus] = replacement
                if self._overrides.get(bus) == key:
                    self._overrides[bus] = replacement

    def resolve(self, doc: dict, bus: str) -> str:
        return self._destination(doc, doc[BUSES[bus]], self._overrides.get(bus, ""))

    def _destination(self, doc: dict, base: str, override: str) -> str:
        if self._visual and doc["automatic"]:
            return override or doc["mediaId"] or base
        return base

    def visual_route(self, doc: dict, bus: str, target: str) -> bool | None:
        """Gate only a media-driven change on decoder readiness."""
        if not target or not doc["automatic"]:
            return None
        base = doc[BUSES[bus]]
        other = base if self._visual else doc["mediaId"] or base
        return self._visual if target != other else None

    def can_return(self, doc: dict, bus: str) -> bool:
        return bool(self._visual and doc["automatic"] and contains_content(doc, self.resolve(doc, bus)))

    def automation(self, doc: dict, enabled: bool, program: str) -> Selection:
        """Freeze the effective outputs in manual mode without losing their return scenes."""
        suspended = {}
        if enabled:
            routes = {name: self._suspended.get(bus) or doc[name] for bus, name in BUSES.items()}
        else:
            # A rejected PTZ take can leave Program on the previous scene.
            # Linked outputs follow the gate together, including while suspending automation.
            projection = program if self.linked else self.resolve(doc, "projection")
            routes = {"baseId": projection, "programId": program}
            if self._visual:
                suspended = {bus: doc[name] for bus, name in BUSES.items()}
        return Selection(routes, {}, self._previous.copy(), suspended, self._generation, "")

    def select(self, doc: dict, bus: str, key: str, *, return_only: bool = False) -> Selection:
        routes = {field: doc[field] for field in BUSES.values()}
        overrides, previous = self._overrides.copy(), self._previous.copy()
        suspended = self._suspended.copy()
        program_take = ""
        parts = {scene["id"] for scene in doc["scenes"] if scene.get("part")}
        if return_only:
            for output in BUSES if self.linked else (bus,):
                overrides[output] = self.resolve(doc, output)
                routes[BUSES[output]] = key
        else:
            automatic = self._visual and doc["automatic"]
            transient = automatic and contains_content(doc, key)
            for output, name in BUSES.items():
                if key in parts:
                    if routes[name] not in parts:
                        previous.setdefault(output, (routes[name], overrides.get(output, "")))
                else:
                    restore = previous.pop(output, None)
                    if not self.linked and output != bus:
                        if restore and self.resolve(doc, output) in parts:
                            routes[name], overrides[output] = restore
                            if output == "program":
                                program_take = self._destination(doc, *restore)
                        continue
                suspended.pop(output, None)
                if output == "program":
                    program_take = key
                if not transient:
                    routes[name] = key
                if automatic:
                    overrides[output] = key
        return Selection(routes, overrides, previous, suspended, self._generation, program_take)

    def commit(self, selection: Selection) -> None:
        self._suspended = selection.suspended
        # Media may have ended while SQLite was committing the new base scenes.
        if selection.generation == self._generation:
            self._overrides = selection.overrides
            self._previous = selection.previous
        else:
            self._previous = {bus: (base, "") for bus, (base, _) in selection.previous.items()}
