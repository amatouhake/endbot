"""Bot and Group ownership by identity (BOT-024 4a, docs/PERMISSIONS.md S2, S7).

The creator is the owner and each Bot or Group is ``shared`` or ``private``. An
identity with no entry is unowned and shared, which is the migration rule for
everything created before ownership existed. The file is separate from the
runtime profiles and ``groups.json`` so a version that does not know it simply
ignores it: after a rollback, private Bots and Groups are shared again.

The store only records owners and visibility and answers who may see or own an item;
its callers refuse operations (S4, S12). The console creates Bots and Groups that stay
unowned. Because the runtime chooses a new Bot's identity, a create first persists a
``pending`` intent by Bot name and finalizes it with that identity in one write; endbotd
resolves any leftover intent at start-up. A change that cannot be saved is not made, except
that ``forget`` always drops its entry and ``hold`` keeps one in memory.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import UUID

from endbot_core.fsutil import atomic_write_text
from endbot_core.i18n import LocalizedError, Text, tr

LOGGER = logging.getLogger(__name__)

FILE_NAME = "ownership.json"
VISIBILITIES = ("shared", "private")
KINDS = ("bots", "groups")
OWNER_PREFIXES = ("xuid:", "player:")
MAX_OWNER_LENGTH = 128
MAX_OWNER_NAME_LENGTH = 64
_BOT_NAME = re.compile(r"[A-Za-z0-9_]{1,16}\Z")


def owner_key(principal) -> str | None:
    """The stable owner identity of a principal: None for the console, else XUID or player UUID.

    This is the same key ``ScriptService.owner_key`` stores for scripts.
    """
    if principal is None:
        return None
    player_id = getattr(principal, "player_id", None)
    xuid = getattr(principal, "xuid", None)
    if player_id is None and xuid is None:
        return None
    if xuid:
        return f"xuid:{xuid}"
    return f"player:{player_id}"


def owner_for_gamertag(resolver, gamertag: str) -> tuple[str, str]:
    """Resolve ``gamertag`` to ``(owner_key, display_name)`` for the console's owner command (4c).

    ``resolver`` is the adapter's lookup (an online player first, then an allowed controller); None or a
    missing result means nobody by that name has joined and holds no controller grant.
    """
    resolved = resolver(gamertag) if resolver is not None else None
    if resolved is None:
        raise LocalizedError(
            "{gamertag} is not a known player; they must have joined or be a controller", gamertag=gamertag
        )
    return resolved


def ownership_label(shown: dict, lang: str = "en") -> str:
    """``owner, visibility`` as a list shows it, like a script's: ``yours`` for the reader's own item."""
    owner = tr(lang, "yours") if shown["own"] else shown["owner"] or tr(lang, "unowned")
    return f"{owner}, {tr(lang, shown['visibility'])}"


def ownership_text(shown: dict, lang: str = "en") -> str:
    """Whose an item is and who sees it, as a status line or a screen states it."""
    visibility = Text(shown["visibility"])
    if shown["own"]:
        return tr(lang, "yours ({visibility})", visibility=visibility)
    if shown["owner"] is None:
        return tr(lang, "no owner ({visibility})", visibility=visibility)
    return tr(lang, "owner {owner} ({visibility})", owner=shown["owner"], visibility=visibility)


def _kind(kind: str) -> str:
    if kind not in KINDS:
        raise ValueError("Ownership kind must be bots or groups")
    return kind


def _identity(identity) -> str:
    try:
        return str(UUID(identity if isinstance(identity, str) else str(identity)))
    except (AttributeError, TypeError, ValueError) as error:
        raise ValueError("Ownership identity must be a UUID") from error


def _is_owner(owner) -> bool:
    if not isinstance(owner, str) or not 0 < len(owner) <= MAX_OWNER_LENGTH:
        return False
    return owner.startswith(OWNER_PREFIXES) and owner not in OWNER_PREFIXES


def _is_owner_name(owner_name) -> bool:
    return owner_name is None or (isinstance(owner_name, str) and len(owner_name) <= MAX_OWNER_NAME_LENGTH)


class OwnershipRefused(LocalizedError):
    """Someone else's private Bot, or an owner-only action on someone else's Bot (4b): the authorization outcome."""

    code = "unauthorized"


class OwnershipUnsaved(LocalizedError):
    """``ownership.json`` could not be written, so the change was not made."""

    code = "unavailable"

    def __init__(self) -> None:
        # The full error names an absolute server path, so it goes to the log only.
        super().__init__("Ownership could not be saved; see the server log")


@dataclass(frozen=True)
class Ownership:
    owner: str
    owner_name: str | None
    visibility: str


@dataclass(frozen=True)
class PendingOwnership:
    """A Bot creator's ownership intent while the runtime has not yet answered with the Bot identity."""

    name: str
    owner: str
    owner_name: str | None
    visibility: str


def _entry(value) -> Ownership:
    if not isinstance(value, dict):
        raise TypeError("Ownership entry must be an object")
    if set(value) - {"owner", "ownerName", "visibility"}:
        raise ValueError("Unknown ownership entry field")
    owner = value.get("owner")
    if not _is_owner(owner):
        raise ValueError("Ownership owner must start with xuid: or player:")
    owner_name = value.get("ownerName")
    if not _is_owner_name(owner_name):
        raise ValueError("Ownership ownerName must be a string of at most 64 characters or null")
    visibility = value.get("visibility")
    if visibility not in VISIBILITIES:
        raise ValueError("Ownership visibility must be shared or private")
    return Ownership(owner, owner_name, visibility)


def _pending_entry(value) -> PendingOwnership:
    if not isinstance(value, dict):
        raise TypeError("Pending ownership entry must be an object")
    if set(value) - {"name", "owner", "ownerName", "visibility"}:
        raise ValueError("Unknown pending ownership entry field")
    name = value.get("name")
    if not isinstance(name, str) or not _BOT_NAME.fullmatch(name):
        raise ValueError("Bot names must contain 1-16 letters, digits, or underscores")
    owner = value.get("owner")
    if not _is_owner(owner):
        raise ValueError("Pending ownership owner must start with xuid: or player:")
    owner_name = value.get("ownerName")
    if not _is_owner_name(owner_name):
        raise ValueError("Pending ownership ownerName must be a string of at most 64 characters or null")
    visibility = value.get("visibility")
    if visibility not in VISIBILITIES:
        raise ValueError("Pending ownership visibility must be shared or private")
    return PendingOwnership(name, owner, owner_name, visibility)


def _load_ownership(path: Path) -> tuple[dict[str, dict[str, Ownership]], dict[str, PendingOwnership]]:
    try:
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("Ownership must be a regular file")
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {kind: {} for kind in KINDS}, {}
    if not isinstance(document, dict) or document.get("version") != 1:
        raise ValueError("Unsupported ownership version")
    if set(document) - {"version", *KINDS, "pending"}:
        raise ValueError("Unknown ownership field")
    entries: dict[str, dict[str, Ownership]] = {}
    for kind in KINDS:
        table = document.get(kind, {})
        if not isinstance(table, dict):
            raise TypeError(f"Ownership {kind} must be an object")
        parsed: dict[str, Ownership] = {}
        for key, value in table.items():
            identity = _identity(key)
            if identity in parsed:
                raise ValueError("Duplicate ownership identity")
            parsed[identity] = _entry(value)
        entries[kind] = parsed
    table = document.get("pending", {})
    if not isinstance(table, dict):
        raise TypeError("Pending ownership must be an object")
    pending: dict[str, PendingOwnership] = {}
    for key, value in table.items():
        entry = _pending_entry(value)
        if key != entry.name.casefold():
            raise ValueError("Pending ownership key must be the casefolded Bot name")
        pending[key] = entry
    return entries, pending


def load_ownership(path: Path) -> dict[str, dict[str, Ownership]]:
    """Read the owned items in ``ownership.json``; a missing file is empty, a bad file is refused."""
    return _load_ownership(path)[0]


class OwnershipStore:
    """Owners and visibility keyed by identity UUID; ``path`` None keeps them in memory only."""

    def __init__(self, path: Path | None = None, *, bots_default: str = "shared",
                 groups_default: str = "shared") -> None:
        for kind, value in (("bots", bots_default), ("groups", groups_default)):
            if value not in VISIBILITIES:
                raise ValueError(f"Ownership {kind}-default must be shared or private")
        self.path = Path(path) if path is not None else None
        self._defaults = {"bots": bots_default, "groups": groups_default}
        self._entries, self._pending = (_load_ownership(self.path) if self.path is not None
                                        else ({kind: {} for kind in KINDS}, {}))

    def get(self, kind: str, identity: str) -> Ownership | None:
        return self._entries[_kind(kind)].get(_identity(identity))

    def has_entries(self, kind: str) -> bool:
        """Whether any item of ``kind`` has an owner; without one nothing can be refused."""
        return bool(self._entries[_kind(kind)])

    def count(self, kind: str, owner: str | None) -> int:
        """How many entries of ``kind`` this owner key owns; pending Bot intents count until resolved."""
        kind = _kind(kind)
        total = sum(1 for entry in self._entries[kind].values() if entry.owner == owner)
        if kind == "bots":
            total += sum(1 for entry in self._pending.values() if entry.owner == owner)
        return total

    def record(self, kind: str, identity: str, principal) -> None:
        """Record ``principal`` as the owner unless it is the console or an entry already exists."""
        kind, identity = _kind(kind), _identity(identity)
        entry = self._new_entry(kind, identity, principal)
        if entry is not None:
            self._change(kind, identity, entry)

    def pending_bots(self) -> tuple[PendingOwnership, ...]:
        """The Bot ownership intents awaiting a runtime identity, in name order."""
        return tuple(self._pending[key] for key in sorted(self._pending))

    def record_pending_bot(self, name: str, principal) -> bool:
        """Persist ``principal``'s intent to own a new Bot ``name``; False means the console records nothing."""
        if not isinstance(name, str) or not _BOT_NAME.fullmatch(name):
            raise ValueError("Bot names must contain 1-16 letters, digits, or underscores")
        owner = owner_key(principal)
        if owner is None:
            return False
        key = name.casefold()
        existing = self._pending.get(key)
        if existing is not None:
            if existing.owner == owner:
                return True
            raise ValueError("A pending ownership intent already exists for this Bot name")
        owner_name = getattr(principal, "name", None)
        if not isinstance(owner_name, str) or len(owner_name) > MAX_OWNER_NAME_LENGTH:
            owner_name = None
        pending = {**self._pending, key: PendingOwnership(name, owner, owner_name, self._defaults["bots"])}
        self._commit(self._entries, pending)
        return True

    def finalize_pending_bot(self, name: str, identity: str) -> bool:
        """Attach a pending intent to the Bot identity the runtime returned, in the same ownership write."""
        if not isinstance(name, str) or not _BOT_NAME.fullmatch(name):
            raise ValueError("Bot names must contain 1-16 letters, digits, or underscores")
        identity = _identity(identity)
        key = name.casefold()
        pending_entry = self._pending.get(key)
        if pending_entry is None:
            return False
        table = dict(self._entries["bots"])
        if identity not in table:
            table[identity] = Ownership(pending_entry.owner, pending_entry.owner_name, pending_entry.visibility)
        entries = {**self._entries, "bots": table}
        pending = {pending_key: value for pending_key, value in self._pending.items() if pending_key != key}
        self._commit(entries, pending)
        return True

    def drop_pending_bot(self, name: str) -> None:
        """Drop a pending intent whose Bot was not created; a failed write is retried at the next start."""
        key = name.casefold() if isinstance(name, str) else ""
        if key not in self._pending:
            return
        pending = {pending_key: value for pending_key, value in self._pending.items() if pending_key != key}
        try:
            self._commit(self._entries, pending)
        except (OSError, ValueError) as error:
            if not isinstance(error, OwnershipUnsaved):
                LOGGER.error("Endbot ownership.json could not be written: %s", error)
            self._pending = pending

    def hold(self, kind: str, identity: str, principal) -> None:
        """As ``record``, in memory only: for a new item whose ``record`` failed, until it has been removed again.

        If it cannot be removed, it stays its creator's and not everyone's, and the next change that is saved
        writes the entry too.
        """
        kind, identity = _kind(kind), _identity(identity)
        entry = self._new_entry(kind, identity, principal)
        if entry is not None:
            self._entries = self._changed(kind, identity, entry)

    def _new_entry(self, kind: str, identity: str, principal) -> Ownership | None:
        owner = owner_key(principal)
        if owner is None or identity in self._entries[kind]:
            return None
        name = getattr(principal, "name", None)
        if not isinstance(name, str) or len(name) > MAX_OWNER_NAME_LENGTH:
            name = None
        return Ownership(owner, name, self._defaults[kind])

    def set_visibility(self, kind: str, identity: str, visibility: str) -> None:
        kind = _kind(kind)
        if visibility not in VISIBILITIES:
            raise ValueError("Ownership visibility must be shared or private")
        identity = _identity(identity)
        entry = self._entries[kind].get(identity)
        if entry is None:
            raise ValueError("Ownership entry does not exist")
        self._change(kind, identity, replace(entry, visibility=visibility))

    def set_owner(self, kind: str, identity: str, owner: str, owner_name: str | None) -> None:
        """Assign an owner (the console's 4c reassignment); validates the stored values."""
        kind = _kind(kind)
        if not _is_owner(owner):
            raise ValueError("Ownership owner must start with xuid: or player:")
        if not _is_owner_name(owner_name):
            raise ValueError("Ownership ownerName must be a string of at most 64 characters or null")
        identity = _identity(identity)
        entry = self._entries[kind].get(identity)
        visibility = entry.visibility if entry is not None else self._defaults[kind]
        self._change(kind, identity, Ownership(owner, owner_name, visibility))

    def forget(self, kind: str, identity: str) -> None:
        """Drop the entry of a Bot or Group that has just been removed.

        A failed write is only logged: the item is gone, so its entry must not count against its owner's limit.
        The next change that is saved leaves it out of the file too.
        """
        kind, identity = _kind(kind), _identity(identity)
        if identity not in self._entries[kind]:
            return
        try:
            self._change(kind, identity, None)
        except (OSError, ValueError) as error:
            if not isinstance(error, OwnershipUnsaved):
                LOGGER.error("Endbot ownership.json could not be written: %s", error)
            self._entries = self._changed(kind, identity, None)

    def forget_missing(self, kind: str, identities) -> tuple[str, ...]:
        """Drop entries of ``kind`` whose identities are absent, returning those removed."""
        kind = _kind(kind)
        existing = {_identity(identity) for identity in identities}
        missing = tuple(sorted(identity for identity in self._entries[kind] if identity not in existing))
        if not missing:
            return ()
        table = {key: value for key, value in self._entries[kind].items() if key in existing}
        self._commit({**self._entries, kind: table}, self._pending)
        return missing

    def visible_to(self, kind: str, identity: str, principal) -> bool:
        """Whether ``principal`` may see the item (4b uses it; S4, S12)."""
        entry = self.get(kind, identity)
        if entry is None or entry.visibility == "shared":
            return True
        key = owner_key(principal)
        return key is None or entry.owner == key

    def is_owner(self, kind: str, identity: str, principal) -> bool:
        """Whether ``principal`` is the console or the item's owner; unowned items count as owned."""
        entry = self.get(kind, identity)
        if entry is None:
            return True
        key = owner_key(principal)
        return key is None or entry.owner == key

    def shown(self, kind: str, identity, principal=None) -> dict:
        """What a surface shows of an item's ownership: the owner's display name, never the owner key.

        ``own`` says whether ``principal`` is the recorded owner. An item with no entry has no owner and is shared.
        """
        try:
            entry = self.get(kind, identity) if identity else None
        except ValueError:
            entry = None  # Not a profile UUID, so nothing can own it.
        if entry is None:
            return {"owner": None, "visibility": "shared", "own": False}
        return {"owner": entry.owner_name or "?", "visibility": entry.visibility,
                "own": entry.owner == owner_key(principal)}

    def _changed(self, kind: str, identity: str, entry: Ownership | None) -> dict[str, dict[str, Ownership]]:
        """The entries with this one set, or removed for None; the current ones are left alone."""
        table = {key: value for key, value in self._entries[kind].items() if key != identity}
        if entry is not None:
            table[identity] = entry
        return {**self._entries, kind: table}

    def _change(self, kind: str, identity: str, entry: Ownership | None) -> None:
        self._commit(self._changed(kind, identity, entry), self._pending)

    def _commit(self, entries: dict[str, dict[str, Ownership]], pending: dict[str, PendingOwnership]) -> None:
        if self.path is not None:
            try:
                self._save(entries, pending)
            except OSError as error:
                LOGGER.error("Endbot ownership.json could not be written: %s", error)
                raise OwnershipUnsaved from error
        self._entries = entries
        self._pending = pending

    def _save(self, entries: dict[str, dict[str, Ownership]], pending: dict[str, PendingOwnership]) -> None:
        if self.path.is_symlink():
            raise ValueError("Ownership must not be a symlink")
        document = {"version": 1}
        for kind in KINDS:
            document[kind] = {
                identity: {"owner": entry.owner, "ownerName": entry.owner_name, "visibility": entry.visibility}
                for identity, entry in sorted(entries[kind].items())
            }
        if pending:
            document["pending"] = {
                key: {
                    "name": entry.name,
                    "owner": entry.owner,
                    "ownerName": entry.owner_name,
                    "visibility": entry.visibility,
                }
                for key, entry in sorted(pending.items())
            }
        atomic_write_text(self.path, json.dumps(document, indent=2) + "\n")
