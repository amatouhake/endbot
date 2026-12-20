"""Shared Bot groups; no world state or runtime credentials are stored."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import UUID, uuid4

from endbot_core.commands import (
    ERROR,
    BotCommandService,
    CommandResult,
    _language,
    _tokens,
    error_code,
    parse_command,
    reply,
    sighted_action,
    strip_colors,
)
from endbot_core.control import RuntimeControlError, bot_profiles
from endbot_core.fsutil import atomic_write_text
from endbot_core.group_forms import GroupListView, GroupView, ResultView
from endbot_core.group_results import PAGE_SIZE, MemberResult, ResultStore
from endbot_core.i18n import LocalizedError, Text, localize_error, tr
from endbot_core.ownership import VISIBILITIES, OwnershipRefused, owner_for_gamertag, owner_key, ownership_label

GROUP_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,15}\Z")
# Indexes stay under 10 digits: a larger number is never a member and must not reach int().
GROUP_TARGET = re.compile(r"#([A-Za-z_][A-Za-z0-9_]{0,15})(?:\[([1-9][0-9]{0,8})\])?\Z")
LOGGER = logging.getLogger(__name__)
GROUP_INPUT_OPERATIONS = frozenset({"move", "look", "action", "flag", "stop", "hotbar", "drop", "swap", "hold"})
HISTORY_ERROR = "Result history must be a positive integer (1 = latest)"
PAGE_ERROR = "Page must be a positive integer"


def _code(rows) -> str:
    """A Group outcome's code: "ok" when every member accepted, else the first other member's code."""
    return next((row.code for row in rows if row.outcome != "accepted"), "ok")


class _GroupCanceled(ValueError):
    code = "unauthorized"


class _MissingProfile(ValueError):
    """A member UUID with no runtime profile; the membership is kept."""

    code = "missing_profile"

    def __init__(self):
        super().__init__("missing Bot profile; membership retained")


def group_name(value: str) -> str:
    if not isinstance(value, str) or not GROUP_NAME.fullmatch(value):
        raise ValueError(
            "Group names must start with a letter/underscore and contain 1-16 letters, digits or underscores"
        )
    return value


def group_reference(value: str) -> str:
    """Parse a whole-group command reference; persistence keeps the bare name."""
    if not value.startswith("#") or not GROUP_NAME.fullmatch(value[1:]):
        raise LocalizedError("Group syntax: #group (for example #miners)")
    return value[1:]


@dataclass(frozen=True)
class Group:
    identity: str
    name: str
    members: tuple[str, ...] = ()


class GroupStore:
    """One plugin-owned atomic file. Publish memory changes only after a successful save."""

    def __init__(self, path: Path):
        self.path = path
        self.groups: tuple[Group, ...] = ()
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("Groups must be stored in a regular file")
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        if (not isinstance(document, dict) or document.get("version") != 1
                or not isinstance(document.get("groups"), list)):
            raise ValueError("Invalid groups file")
        groups = []
        for row in document["groups"]:
            if not isinstance(row, dict) or not isinstance(row.get("members"), list):
                raise ValueError("Invalid group entry")  # noqa: TRY004 - persisted JSON schema validation
            try:
                identity = str(UUID(row["identityId"]))
                name = group_name(row["name"])
                members = tuple(str(UUID(member)) for member in row["members"])
            except (KeyError, TypeError, AttributeError) as error:
                raise ValueError("Invalid group entry") from error
            if len(set(members)) != len(members):
                raise ValueError("Duplicate group member")
            groups.append(Group(identity, name, members))
        if len({group.name.casefold() for group in groups}) != len(groups):
            raise ValueError("Duplicate group name")
        if len({group.identity for group in groups}) != len(groups):
            raise ValueError("Duplicate group identity")
        self.groups = tuple(groups)

    def get(self, name: str) -> Group:
        group_name(name)
        for group in self.groups:
            if group.name.casefold() == name.casefold():
                return group
        raise LocalizedError("Group {name} does not exist", name=name)

    def _save(self, groups: tuple[Group, ...]) -> None:
        if self.path.is_symlink():
            raise ValueError("Groups file must not be a symlink")
        document = {"version": 1, "groups": [
            {"identityId": group.identity, "name": group.name, "members": list(group.members)} for group in groups
        ]}
        atomic_write_text(self.path, json.dumps(document, indent=2) + "\n")
        self.groups = groups

    def create(self, name: str, identity: str | None = None) -> Group:
        group_name(name)
        if any(group.name.casefold() == name.casefold() for group in self.groups):
            raise LocalizedError("Group {name} already exists", name=name)
        identity = str(uuid4()) if identity is None else str(UUID(identity))
        if any(group.identity == identity for group in self.groups):
            raise ValueError("Group identity already exists")
        group = Group(identity, name)
        self._save((*self.groups, group))
        return group

    def delete(self, name: str) -> None:
        group = self.get(name)
        self._save(tuple(entry for entry in self.groups if entry.identity != group.identity))

    def add(self, name: str, identity: str) -> None:
        group = self.get(name)
        identity = str(UUID(identity))
        if identity in group.members:
            raise ValueError("Bot is already a group member")
        self._replace(replace(group, members=(*group.members, identity)))

    def remove(self, name: str, identity: str) -> None:
        group = self.get(name)
        identity = str(UUID(identity))
        if identity not in group.members:
            raise ValueError("Bot is not a group member")
        self._replace(replace(group, members=tuple(member for member in group.members if member != identity)))

    def _replace(self, group: Group) -> None:
        self._save(tuple(group if entry.identity == group.identity else entry for entry in self.groups))

    def select(self, target: str) -> tuple[Group, tuple[tuple[int, str], ...], bool]:
        match = GROUP_TARGET.fullmatch(target)
        if match is None:
            raise ValueError("Group target syntax: #group or #group[1] (one-based)")
        group = self.get(match[1])
        indexed = match[2] is not None
        if indexed:
            index = int(match[2])
            if index > len(group.members):
                raise LocalizedError("{target}: member index is out of range", target=target)
            members = ((index, group.members[index - 1]),)
        else:
            members = tuple(enumerate(group.members, start=1))
        return group, members, indexed


class _VisibleGroups:
    """A GroupStore as one principal sees it: another person's private Group resolves as not found (S4)."""

    def __init__(self, store: GroupStore, visible):
        self._store, self._visible = store, visible

    @property
    def groups(self) -> tuple[Group, ...]:
        return tuple(group for group in self._store.groups if self._visible(group))

    def get(self, name: str) -> Group:
        group = self._store.get(name)
        if not self._visible(group):
            raise LocalizedError("Group {name} does not exist", name=name)
        return group

    def select(self, target: str):
        group, members, indexed = self._store.select(target)
        if not self._visible(group):
            raise LocalizedError("Group {name} does not exist", name=GROUP_TARGET.fullmatch(target)[1])
        return group, members, indexed

    def create(self, name: str, identity: str | None = None) -> Group:
        # Names are server-wide; a hidden Group holding this one is not confirmed to exist (S4).
        if any(group.name.casefold() == name.casefold() and not self._visible(group) for group in self._store.groups):
            raise LocalizedError("Group name {name} is not available", name=name)
        return self._store.create(name, identity=identity)

    def delete(self, name: str) -> None:
        self._store.delete(self.get(name).name)

    def add(self, name: str, identity: str) -> None:
        self._store.add(self.get(name).name, identity)

    def remove(self, name: str, identity: str) -> None:
        self._store.remove(self.get(name).name, identity)


class _MemberControl:
    """Pin name-based IPC to a UUID and recheck controller authority before every request."""

    def __init__(self, control, identity: str, authorize):
        self.control, self.identity, self.authorize = control, identity, authorize

    def request(self, operation, **parameters):
        self.authorize()
        if "name" not in parameters:
            return self.control.request(operation, **parameters)  # capabilities and other whole-runtime methods
        pinned = parameters.get("expectedIdentityId", self.identity)
        if pinned != self.identity:
            raise RuntimeControlError("identity_changed", "Bot identity changed; group operation canceled")
        if "expectedIdentityId" not in parameters:
            parameters = {**parameters, "expectedIdentityId": self.identity}
        return self.control.request(operation, **parameters)


class _BatchReplyControl:
    """Render a completed batch member through the ordinary command reply path."""

    # The batch already ran, with whatever its requests carried (an entity repeat's sight list).
    replay = True

    def __init__(self, method, response):
        self.method, self.response = method, response

    def request(self, operation, **parameters):
        if operation != self.method:
            raise RuntimeError("Unexpected request while rendering group input result")
        if not self.response.get("ok"):
            error = self.response["error"]
            raise RuntimeControlError(error["code"], error["message"])
        return self.response["result"]


class GroupCommandService(BotCommandService):
    """Shared groups reuse existing Bot actions for each operation."""

    def __init__(self, control, world, groups: GroupStore | None, authorize, limits=None, capacity=None,
                 ownership=None, resolve_owner=None):
        super().__init__(control, world, limits=limits, capacity=capacity, ownership=ownership,
                         resolve_owner=resolve_owner)
        self.groups, self.authorize = groups, authorize
        self._groups_open = True
        self.results = ResultStore()

    def close(self):
        self.cancel_groups()
        super().close()

    def cancel_groups(self):
        self._groups_open = False

    def _store(self, sender=None) -> GroupStore:
        """The Groups ``sender`` may see: someone else's private Group is not there (S4)."""
        if self.groups is None:
            raise LocalizedError(
                "Groups are unavailable because the groups file could not be loaded; see the server log"
            )
        if self.ownership is None or not self.ownership.has_entries("groups") or owner_key(sender) is None:
            return self.groups
        return _VisibleGroups(self.groups, lambda group: self.ownership.visible_to("groups", group.identity, sender))

    def visible_groups(self, sender) -> tuple[Group, ...]:
        """The Groups a menu or script parameter offers ``sender``; empty when the store did not load."""
        return self._store(sender).groups if self.groups is not None else ()

    def group_owned(self, group, sender) -> dict | None:
        """A Group's owner name, visibility and whether it is ``sender``'s; None while ownership is not kept."""
        return None if self.ownership is None else self.ownership.shown("groups", group.identity, sender)

    def _check(self, sender):
        if not self._groups_open or not self.authorize(sender):
            raise _GroupCanceled("Bot control permission was revoked; command canceled")

    def _form_group(self, sender, group):
        guard = getattr(sender, "group_guard", None)
        if guard is not None and (
            guard.identity != group.identity or guard.name.casefold() != group.name.casefold()
            or (guard.members is not None and guard.members != group.members)
        ):
            raise LocalizedError("Group changed while the menu was open; reopen the menu")
        if guard is not None and guard.result_id is not None:
            self.results.find(sender, group, guard.result_id)

    @staticmethod
    def _positive(tail, index, message):
        """``tail[index]`` as a positive integer; 1 when omitted."""
        if len(tail) <= index:
            return 1
        value = tail[index]
        if not value.isascii() or not value.isdecimal() or len(value) > 9 or int(value) < 1:
            raise LocalizedError(message)
        return int(value)

    def _menu(self, sender, group=None, page=1):
        if getattr(sender, "player_id", None) is None:
            detail = tr(_language(sender), "menu is available only to players; use /bot help")
            return CommandResult(True, (reply(detail),))
        if group is None:
            return CommandResult(True, view=GroupListView(self._store(sender).groups))
        self._form_group(sender, group)
        if page > max(1, (len(group.members) + PAGE_SIZE - 1) // PAGE_SIZE):
            raise LocalizedError("Group member page is out of range")
        profiles = self._profiles(sender)
        manageable = self.ownership is None or self.ownership.is_owner("groups", group.identity, sender)
        members = tuple({**profiles.get(identity, {"name": "?", "connectionState": "missing"}),
                         "identityId": identity, "index": index,
                         "removable": manageable or self._removable(sender, group, identity, profiles)}
                        for index, identity in enumerate(group.members, 1))
        available = tuple(sorted((bot for identity, bot in profiles.items() if identity not in group.members),
                                 key=lambda bot: bot["name"].casefold()))
        return CommandResult(True, view=GroupView(group.identity, group.name, members, available, page,
                                                  manageable=manageable, owned=self.group_owned(group, sender)))

    @staticmethod
    def _group_data(group) -> dict:
        """The Group a menu outcome belongs to, for menu_views to guard and link its screen."""
        return {"identity": group.identity, "name": group.name, "members": list(group.members)}

    def _operation_menu(self, sender, group):
        if getattr(sender, "player_id", None) is None:
            return self._menu(sender)
        self._form_group(sender, group)
        profiles = self._profiles(sender)
        online = sum(profiles.get(identity, {}).get("connectionState") == "online" for identity in group.members)
        summary = tr(_language(sender), "Members {count}, online {online}", count=len(group.members), online=online)
        return CommandResult(True, data={"menu": "groupOperations", "group": self._group_data(group),
                                         "summary": summary, "members": len(group.members), "online": online})

    def _result(self, sender, group, history, *, menu=False):
        self._form_group(sender, group)
        guard = getattr(sender, "group_guard", None)
        result = (self.results.find(sender, group, guard.result_id)
                  if guard is not None and guard.result_id is not None else self.results.get(sender, group, history))
        records = self.results.history(sender, group)
        history = records.index(result) + 1
        lines = result.lines(history, len(records), _language(sender))
        if menu:
            if getattr(sender, "player_id", None) is None:
                raise ValueError("Use /botgroup result #group [history] from the console")
            return CommandResult(True, view=ResultView(result, history, records,
                                 return_to_operations=bool(guard and guard.operation_menu),
                                 return_to_management=bool(guard and guard.return_to_management)))
        # The same rows as fields, for a page that lays them out itself (the web).
        statuses = {"accepted": "accepted", "failed": "failed", "skipped": "not run", "unknown": "acceptance unknown"}
        lang = _language(sender)
        data = {"target": result.target, "operation": result.operation, "history": history, "total": len(records),
                "rows": [{"index": row.index, "name": row.name, "outcome": row.outcome, "code": row.code,
                          "status": tr(lang, statuses[row.outcome]), "detail": strip_colors(row.detail)}
                         for row in result.rows]}
        return CommandResult(True, tuple(reply(line) for line in lines), data=data)

    def _profiles(self, sender, *, batch=False) -> dict[str, dict]:
        self._check(sender)
        try:
            capabilities = self.control.request("capabilities")
        except RuntimeControlError as error:
            if error.code != "unknown_method":
                raise
            raise LocalizedError("Groups require the matching updated Endbot runtime") from error
        if (capabilities.get("identityPinnedRequests") is not True
                or (batch and capabilities.get("groupInputBatch") is not True)):
            raise LocalizedError("Groups require the matching updated Endbot runtime")
        self._check(sender)
        profiles = {bot["identityId"]: bot for bot in bot_profiles(self.control)}
        self._check(sender)
        return profiles

    @staticmethod
    def _error(error, target=None, lang="en"):
        return CommandResult(True, (reply(localize_error(error, lang), target, ERROR),), accepted=False,
                             code=error_code(error))

    def _group_visibility(self, sender, reference, visibility, lang):
        """`visibility #group shared|private`: the owner or the console; an unowned Group is refused (4c)."""
        group = self._store(sender).get(group_reference(reference))
        self._check(sender)
        self._form_group(sender, group)
        entry = self.ownership.get("groups", group.identity) if self.ownership is not None else None
        if entry is None:
            raise OwnershipRefused(
                "Group {name} has no owner; the console can assign one with /botgroup owner #{name} <GamerTag>",
                name=group.name,
            )
        if not self.ownership.is_owner("groups", group.identity, sender):
            raise OwnershipRefused(
                "Only {owner} or the console can change the visibility of Group {name}",
                owner=entry.owner_name or "?",
                name=group.name,
            )
        self.ownership.set_visibility("groups", group.identity, visibility)
        return CommandResult(True, (reply(tr(lang, "Group {name} is now {visibility}", name=group.name,
                                              visibility=Text(visibility)), f"#{group.name}"),))

    def _owner_only(self, sender, group, template):
        """Deleting or emptying a Group stays with its owner and the console; an unowned Group has no such limit."""
        if self.ownership is None or self.ownership.is_owner("groups", group.identity, sender):
            return
        entry = self.ownership.get("groups", group.identity)
        raise OwnershipRefused(template, owner=entry.owner_name or "?", name=group.name)

    def _removable(self, sender, group, identity: str, profiles=None) -> bool:
        """Whether ``sender`` may take this member out without owning the Group: their own Bot, and not the last one.

        A member whose Bot is gone is nobody's, so it stays with the Group's owner and the console.
        """
        if len(group.members) < 2:
            return False
        profiles = self._profiles(sender) if profiles is None else profiles
        return identity in profiles and self.ownership.shown("bots", identity, sender)["own"]

    def _may_remove(self, sender, group, identity: str) -> None:
        """Members leave a Group by its owner or the console; anyone else takes out only a Bot of their own."""
        if self.ownership is None or self.ownership.is_owner("groups", group.identity, sender):
            return
        if identity not in group.members:
            return  # The store gives the ordinary answer for a Bot that is not a member.
        if group.members == (identity,):
            # Taking out the last member empties the Group, which is as final for its owner as a delete.
            self._owner_only(sender, group, "Only {owner} or the console can remove the last member of Group {name}")
        if not self._removable(sender, group, identity):
            self._owner_only(sender, group,
                             "Only {owner} or the console can remove a Bot that is not yours from Group {name}")

    def _group_owner(self, sender, reference, gamertag, lang):
        """`owner #group <GamerTag>`: the console reassigns a Group's owner (4c)."""
        if getattr(sender, "player_id", None) is not None:
            raise OwnershipRefused("Only the console can change owners")
        if self.ownership is None:
            raise LocalizedError("Ownership is unavailable; see the server log")
        group = self._store(sender).get(group_reference(reference))
        self._check(sender)
        self._form_group(sender, group)
        owner, owner_name = owner_for_gamertag(self.resolve_owner, gamertag)
        self.ownership.set_owner("groups", group.identity, owner, owner_name)
        return CommandResult(True, (reply(tr(lang, "Group {name} now belongs to {owner}", name=group.name,
                                              owner=owner_name), f"#{group.name}"),))

    def execute_group(self, arguments, sender=None):
        """Arguments following /botgroup. Runs on the same authorized, ordered worker as /bot."""
        lang = _language(sender)
        try:
            self._check(sender)
            tokens = _tokens(arguments)
            operation = tokens[0].lower() if tokens else "menu"
            tail = tokens[1:]
            if operation == "help" and not tail:
                return CommandResult(True, tuple(reply(line) for line in (
                    "/botgroup list [#group] | create #group | delete #group",
                    "/botgroup add #group <bot> | remove #group <bot-or-#group[index]>",
                    "/botgroup visibility #group shared|private | owner #group <GamerTag> (console)",
                    "/botgroup result #group [history] | menu [#group [page|result [history]]]",
                    "/bot #group <operation> | /bot #group[1] <operation> (one-based)",
                )))
            if operation == "menu" and not tail:
                return self._menu(sender)
            if operation in {"result", "menu"} and tail:
                group = self._store(sender).get(group_reference(tail[0]))
                if operation == "result" and len(tail) in {1, 2}:
                    return self._result(sender, group, self._positive(tail, 1, HISTORY_ERROR))
                if operation == "menu":
                    if len(tail) in {2, 3} and tail[1] == "result":
                        return self._result(sender, group, self._positive(tail, 2, HISTORY_ERROR), menu=True)
                    if len(tail) in {1, 2}:
                        return self._menu(sender, group, self._positive(tail, 1, PAGE_ERROR))
            if operation == "list" and not tail:
                names = []
                for group in self._store(sender).groups:
                    owned = self.group_owned(group, sender)
                    label = "" if owned is None else f"; {ownership_label(owned, lang)}"
                    names.append(f"#{group.name} ({len(group.members)}{label})")
                return CommandResult(True, (reply(", ".join(names) or tr(lang, "no groups")),))
            if operation in {"create", "delete", "list"} and len(tail) == 1:
                name = group_reference(tail[0])
                if operation == "create":
                    # Ownership reaches disk first: a crash before the Group write leaves at most a
                    # dangling entry, which start-up reconciliation removes, never an unowned Group.
                    identity = str(uuid4())
                    if self.ownership is not None:
                        self.ownership.record("groups", identity, sender)
                    try:
                        group = self._store(sender).create(name, identity=identity)
                    except (OSError, ValueError):
                        if self.ownership is not None:
                            self.ownership.forget("groups", identity)
                        raise
                    return CommandResult(True, (reply(tr(lang, "group created"), f"#{group.name}"),))
                if operation == "delete":
                    group = self._store(sender).get(name)
                    self._form_group(sender, group)
                    self._owner_only(sender, group, "Only {owner} or the console can delete Group {name}")
                    self._store(sender).delete(name)
                    if self.ownership is not None:
                        self.ownership.forget("groups", group.identity)
                    return CommandResult(True, (reply(tr(lang, "group deleted; Bots retained"), f"#{name}"),))
                group = self._store(sender).get(name)
                self._form_group(sender, group)
                profiles = self._profiles(sender)
                rows = []
                for index, identity in enumerate(group.members, start=1):
                    bot = profiles.get(identity)
                    label = (f"{bot['name']} [{tr(lang, bot['connectionState'])}]" if bot
                             else tr(lang, "missing Bot profile"))
                    rows.append(reply(label, f"#{group.name}[{index}]"))
                return CommandResult(True, tuple(rows) or (reply(tr(lang, "no members"), f"#{group.name}"),))
            if operation in {"add", "remove"} and len(tail) == 2:
                name, target = group_reference(tail[0]), tail[1]
                group = self._store(sender).get(name)
                self._form_group(sender, group)
                if operation == "remove" and target.startswith("#"):
                    selected_group, selected, indexed = self._store(sender).select(target)
                    if not indexed or selected_group.identity != group.identity:
                        raise ValueError("Remove requires a Bot name or one indexed member of this group")
                    identity = selected[0][1]
                else:
                    profiles = self._profiles(sender)
                    bot = next((bot for bot in profiles.values() if bot["name"].casefold() == target.casefold()), None)
                    if bot is None:
                        raise LocalizedError("Bot {name} does not exist; add an existing profile", name=target)
                    identity = bot["identityId"]
                    guard = getattr(sender, "group_guard", None)
                    if operation == "add" and guard is not None and guard.candidates:
                        candidates = {name.casefold(): identity for name, identity in guard.candidates}
                        if candidates.get(target.casefold()) != identity:
                            raise LocalizedError("Bot changed while the menu was open; reopen the menu")
                if operation == "remove":
                    self._may_remove(sender, group, str(UUID(identity)))
                self._check(sender)
                getattr(self._store(sender), operation)(name, identity)
                template = "add: {target}" if operation == "add" else "remove: {target}"
                return CommandResult(True, (reply(tr(lang, template, target=target), f"#{group.name}"),))
            if operation == "visibility" and len(tail) == 2 and tail[1].lower() in VISIBILITIES:
                return self._group_visibility(sender, tail[0], tail[1].lower(), lang)
            if operation == "owner" and len(tail) == 2:
                return self._group_owner(sender, tail[0], tail[1], lang)
            raise ValueError("Invalid group command; use /botgroup help")
        except OSError as error:
            # The full error names an absolute server path; players get a fixed message.
            LOGGER.error("Endbot groups.json could not be written: %s", error)
            return self._error(LocalizedError("Groups could not be saved; see the server log"), lang=lang)
        except (RuntimeError, ValueError) as error:
            return self._error(error, lang=lang)

    @staticmethod
    def _row(index, identity, name, *, result=None, error=None, outcome=None, lang="en"):
        reason = "other"
        if error is not None:
            reason = getattr(error, "group_reason", None) or getattr(error, "code", "other")
            if reason == "not_found" and isinstance(error, LocalizedError):
                reason = "other"  # Something else was not found; a lost profile comes from the runtime.
            code = "unavailable" if outcome == "unknown" else error_code(error)
            if isinstance(error, _GroupCanceled):
                reason, outcome = "canceled", "skipped"
            detail = localize_error(error, lang)
        else:
            code = result.code
            detail = " ".join(result.messages or ())
        detail = strip_colors(detail).replace("\n", " ").replace("\r", " ")
        detail = detail.removeprefix("Endbot: ").removeprefix(f"{name}: ")
        return MemberResult(index, identity, name, outcome or ("failed" if error else "accepted"), reason, detail,
                            result.data if result is not None else None, code)

    def _execute_inputs(self, command, sender, members):
        profiles, prepared, requests = {}, [], []
        lang = _language(sender)
        try:
            profiles = self._profiles(sender, batch=True)
            # An entity repeat, or an attack without a target, starts with what each member sees (#306 B3): one
            # world call for the Group.
            sights = (self.world.entity_sight([identity for _, identity in members])
                      if command.operation == "action" and self.world is not None
                      and sighted_action(command.parameters) else None)
            for index, identity in members:
                self._check(sender)
                bot = profiles.get(identity)
                if bot is None:
                    error = _MissingProfile()
                    prepared.append(self._row(index, identity, "?", error=error, lang=lang))
                    continue
                member = replace(command, name=bot["name"])
                try:
                    # Before the batch is sent: another person's private member is refused alone (S11).
                    self.owner_check(member, sender, identity)
                    if command.operation == "look" and "yaw" not in command.parameters:
                        # Every `look at ...` form becomes this member's own angles before the batch.
                        pinned = _MemberControl(self.control, identity, lambda: self._check(sender))
                        yaw, pitch = self._look_angles(pinned, identity, member.name, command.parameters, sender)
                        member = replace(member, parameters={"yaw": yaw, "pitch": pitch})
                    sight = {}
                    if sights is not None:
                        if not isinstance(sights, dict) or not isinstance(sights.get(identity), list):
                            raise ValueError("Bot is not present in the world")
                        sight = {"visible": [str(value) for value in sights[identity]]}
                    requests.append({"method": member.operation, "params": {
                        **member.parameters, **sight, "name": member.name, "expectedIdentityId": identity,
                    }})
                    prepared.append((index, identity, member))
                except (RuntimeError, ValueError) as error:
                    prepared.append(self._row(index, identity, member.name, error=error, lang=lang))
            self._check(sender)
        except (RuntimeError, ValueError) as error:
            return [self._row(index, identity, profiles.get(identity, {}).get("name", "?"),
                              error=error, outcome="skipped", lang=lang) for index, identity in members]
        try:
            responses = self.control.request("groupInputBatch", requests=requests)["results"] if requests else []
            if len(responses) != len(requests):
                raise RuntimeError("Invalid group input batch response")
        except (RuntimeError, ValueError, KeyError, TypeError) as error:
            # A lost response cannot establish whether already-sent inputs ran.
            return [entry if isinstance(entry, MemberResult) else self._row(
                entry[0], entry[1], entry[2].name, error=error, outcome="unknown", lang=lang) for entry in prepared]
        responses, rows = iter(responses), []
        for entry in prepared:
            if isinstance(entry, MemberResult):
                rows.append(entry)
                continue
            index, identity, member = entry
            try:
                result = self._execute(member, sender, lang, owner_checked=True,
                                       control=_BatchReplyControl(member.operation, next(responses)))
                rows.append(self._row(index, identity, member.name, result=result))
            except (RuntimeError, ValueError) as error:
                rows.append(self._row(index, identity, member.name, error=error, lang=lang))
            except Exception as error:  # noqa: BLE001 - the batch already ran; keep every member's row
                rows.append(self._row(index, identity, member.name, error=error, outcome="unknown", lang=lang))
        return rows

    def _finish(self, sender, group, target, operation, rows, *, indexed=False, query=False):
        if query:
            # A query's payload is its result, not an acknowledgement. Do not
            # replace operation history or apply its saved-detail truncation.
            return CommandResult(True, tuple(
                reply(row.detail, f"#{group.name}[{row.index}] {row.name}",
                        ERROR if row.outcome != "accepted" else "") for row in rows),
                                 accepted=all(row.outcome == "accepted" for row in rows), code=_code(rows),
                                 data={"results": [{"index": row.index, "identityId": row.identity,
                                                    "name": row.name, "ok": row.outcome == "accepted",
                                                    "code": row.code,
                                                    "reason": row.reason if row.outcome != "accepted" else None,
                                                    "data": row.data} for row in rows]})
        rows = [replace(row, detail=row.detail[:512]) for row in rows]
        record = self.results.save(sender, group, target, operation, rows)
        if indexed:
            row = rows[0]
            messages = (reply(row.detail, f"{target} {row.name}", ERROR if row.outcome != "accepted" else ""),)
        else:
            messages = tuple(reply(line, target) for line in record.summary(_language(sender)))
        actor = getattr(sender, "name", None) or "console"
        actor = strip_colors(str(actor)).replace("\n", " ").replace("\r", " ")[:32]
        if indexed:
            actor += f" {rows[0].name}"
        logs = tuple(reply(f"{actor}: {line}", target) for line in record.summary("en"))
        if indexed:
            # The console sees only the log; keep the member's own reply there too.
            logs += (reply(strip_colors(rows[0].detail), f"{target} {rows[0].name}"),)
        jobs = [{"identityId": row.identity, "name": row.name, **row.data["job"]}
                for row in rows if isinstance(row.data, dict) and "job" in row.data]
        return CommandResult(True, messages, log_level="info", log_messages=logs,
                             accepted=all(row.outcome == "accepted" for row in rows), code=_code(rows),
                             data={**({"jobs": jobs} if jobs else {}),
                                   "accepted": sum(row.outcome == "accepted" for row in rows),
                                   "failed": sum(row.outcome == "failed" for row in rows),
                                   "notRun": sum(row.outcome == "skipped" for row in rows),
                                   "unknown": sum(row.outcome == "unknown" for row in rows)})

    def execute(self, arguments, sender=None):
        try:
            tokens = _tokens(arguments)
            if not tokens or not tokens[0].startswith("#"):
                guard = getattr(sender, "group_guard", None)
                command = parse_command(arguments)
                if guard is not None and command.name:
                    self._check(sender)
                    self._form_group(sender, self._store(sender).get(guard.name))
                    if guard.bot_identity is not None:
                        if command.name.casefold() != guard.bot_name.casefold():
                            raise ValueError("Menu Bot changed; reopen the menu")
                        if command.operation == "inventory":
                            command = replace(command, parameters={"identityId": guard.bot_identity})
                        result = self._execute(command, sender, _language(sender), control=_MemberControl(
                            self.control, guard.bot_identity, lambda: self._check(sender)))
                        if isinstance(result.data, dict) and result.data.get("menu") == "bot":
                            group = self._group_data(self._store(sender).get(guard.name))
                            result = replace(result, data={**result.data, "group": group})
                        return result
                result = super().execute(arguments, sender)
                if isinstance(result.data, dict) and result.data.get("menu") == "bots":
                    self._check(sender)
                    # A store that failed to load disables groups, never the Bot list.
                    groups = self.visible_groups(sender)
                    targets = [{"identity": group.identity, "name": group.name, "count": len(group.members)}
                               for group in groups]
                    result = replace(result, data={**result.data, "groups": targets})
                return result
            command = parse_command(arguments)
            group, members, indexed = self._store(sender).select(tokens[0])
            self._check(sender)
            self._form_group(sender, group)
            if not indexed and command.operation == "menu":
                return self._operation_menu(sender, group)
            if not indexed and command.operation in {"rename", "forget"}:
                raise LocalizedError("{operation} requires one Bot; use #group[1] or a Bot name",
                                     operation=command.operation)
            if not members:
                raise ValueError("Group has no members")
            query = command.operation in {"status", "inventory", "recipe", "container", "entities", "entity", "target",
                                          "block", "blocks"} or (
                command.operation in {"hotbar", "radius"} and not command.parameters)
            # hold best reads each member's own inventory and sight, so it runs member by member.
            if not indexed and command.operation in GROUP_INPUT_OPERATIONS and not command.parameters.get("best"):
                rows = self._execute_inputs(command, sender, members)
                return self._finish(sender, group, tokens[0], " ".join(tokens[1:])[:128], rows, query=query)
            lang = _language(sender)
            target, operation = tokens[0], " ".join(tokens[1:])[:128]
            try:
                profiles = self._profiles(sender)
            except (RuntimeError, ValueError) as error:
                rows = [self._row(index, identity, "?", error=error, outcome="skipped", lang=lang)
                        for index, identity in members]
                return self._finish(sender, group, target, operation, rows, indexed=indexed, query=query)
            rows, canceled = [], None
            for index, identity in members:
                name = "?"
                if canceled is not None:
                    rows.append(self._row(index, identity, name, error=canceled, lang=lang))
                    continue
                try:
                    bot = profiles.get(identity)
                    if bot is None:
                        raise _MissingProfile()
                    name = bot["name"]
                    member = replace(command, name=name)
                    if command.operation == "inventory":
                        self._check(sender)
                        # Preserve the group's UUID pin even though this query
                        # reads BDS directly instead of using runtime IPC.
                        member = replace(member, parameters={"identityId": identity})
                    result = self._execute(
                        member, sender, lang,
                        control=_MemberControl(self.control, identity, lambda: self._check(sender)),
                    )
                    if command.operation == "menu":
                        if isinstance(result.data, dict) and result.data.get("menu") == "bot":
                            result = replace(result, data={**result.data, "group": self._group_data(group),
                                                           "member": {"identityId": identity, "name": name}})
                        return result
                    rows.append(self._row(index, identity, name, result=result))
                except (RuntimeError, ValueError) as error:
                    uncertain = isinstance(error, RuntimeControlError) and error.code == "unavailable"
                    outcome = "unknown" if uncertain else None
                    rows.append(self._row(index, identity, name, error=error, outcome=outcome, lang=lang))
                    try:
                        self._check(sender)
                    except _GroupCanceled as error:
                        canceled = error
                except Exception as error:  # noqa: BLE001 - keep earlier members' results and audit entry
                    # The request may already have run before the failure.
                    rows.append(self._row(index, identity, name, error=error, outcome="unknown", lang=lang))
            return self._finish(sender, group, target, operation, rows, indexed=indexed, query=query)
        except (RuntimeError, ValueError) as error:
            return self._error(error, arguments[0] if arguments else None, _language(sender))
