"""Track runtime input ownership for all callers, including Group batches.

All mutations and cleanup run on the ordered command worker. Poll renewals do
not acquire ownership. Cleanup uses UUID pins and individual input channels;
an operation by another caller replaces ownership only of the channels it sets.
"""

import threading
from contextlib import contextmanager

from endbot_core.control import RuntimeControlError
from endbot_core.operations import INPUT_CHANNELS


def _cleanup_order(items):
    """Composite navigation first, otherwise insertion order: it must end before primitive inputs replace it."""
    return sorted(items, key=lambda item: 0 if item[0][1] == "goto" else 1)


class OwnedInputs:
    def __init__(self, control):
        self.control = control
        self._local = threading.local()
        self._owners = {}
        # The last "unavailable" transport failure cleanup() met; endbotd's start reads it to
        # stop paying a control timeout for each remaining run.
        self.last_unavailable = None
        # Called after a request or cleanup may have changed ownership (endbotd's run journal).
        self.on_change = None

    @contextmanager
    def scope(self, run_id, check, pins=None):
        old = getattr(self._local, "scope", None)
        self._local.scope = (run_id, check, pins or {})
        try:
            yield
        finally:
            self._local.scope = old

    def request(self, method, **params):
        scope = getattr(self._local, "scope", None)
        if scope:
            scope[1]()  # Includes status/profile reads and every batched submission.
            name = params.get("name")
            if isinstance(name, str) and name.casefold() in scope[2] and "expectedIdentityId" not in params:
                params = {**params, "expectedIdentityId": scope[2][name.casefold()]}
            if method in {"move", "action", "flag", "mine", "navigate", "stop"} and "expectedIdentityId" not in params:
                # Pin literal Bot targets too, before submitting a continuing input.
                # This also lets a lost acknowledgement retain cleanup ownership.
                identity = self.control.request("status", name=name)["identityId"]
                params = {**params, "expectedIdentityId": identity}
                scope[1]()
        try:
            result = self.control.request(method, **params)
        except RuntimeControlError as error:
            if scope and error.code in {"unavailable", "protocol"}:
                pending = params["requests"] if method == "groupInputBatch" else [{"method": method, "params": params}]
                for request in pending:
                    target = request["params"]
                    if target.get("expectedIdentityId"):
                        self._record(
                            request["method"],
                            target,
                            {"identityId": target["expectedIdentityId"], "name": target.get("name")},
                            scope,
                            uncertain=True,
                        )
            self._changed()
            raise
        if method == "groupInputBatch":
            for request, response in zip(params["requests"], result["results"]):
                if response.get("ok"):
                    self._record(request["method"], request["params"], response["result"], scope)
        else:
            self._record(method, params, result, scope)
        self._changed()
        return result

    def _changed(self):
        if self.on_change is not None:
            self.on_change()

    @staticmethod
    def _is_stopping(entry) -> bool:
        return len(entry) > 3 and entry[3] is True

    @staticmethod
    def _mark_stopping(entry):
        return (entry[0], entry[1], entry[2], True)

    @classmethod
    def _owned_item(cls, identity, channel, entry):
        item = {"identityId": identity, "channel": channel, "name": entry[1], "loopId": entry[2]}
        if cls._is_stopping(entry):
            item["stopping"] = True
        return item

    def owned(self, run_id):
        """The channels ``run_id`` owns: dicts of identityId, channel, name, loopId and stopping."""
        return [
            self._owned_item(identity, channel, entry)
            for (identity, channel), entry in tuple(self._owners.items())
            if entry[0] == run_id
        ]

    def stopping(self):
        """Stopping entries grouped by their owning run id."""
        grouped = {}
        for (identity, channel), entry in tuple(self._owners.items()):
            if self._is_stopping(entry):
                grouped.setdefault(entry[0], []).append(self._owned_item(identity, channel, entry))
        return grouped

    def has_stopping(self) -> bool:
        """Whether a retry is needed; a concurrent mutation only makes the next poll retry it."""
        try:
            return any(self._is_stopping(entry) for entry in self._owners.values())
        except RuntimeError:
            return True

    def adopt(self, run_id, channels):
        """Own ``channels`` (as ``owned`` lists them) for ``run_id``, so ``cleanup`` stops them."""
        for item in channels:
            entry = (run_id, item.get("name"), item.get("loopId"))
            self._owners[(item["identityId"], item["channel"])] = (
                self._mark_stopping(entry) if item.get("stopping") is True else entry
            )

    def _record(self, method, params, result, scope, *, uncertain=False):
        if not isinstance(result, dict):
            return
        if (method == "navigate" and params.get("mode") == "prepare"
                and type(((result.get("inputs") or {}).get("navigation") or {}).get("job")) is not int):
            # Without its allocated id a prepare cannot be canceled selectively later. Do not turn cleanup
            # into an unconditional navigation stop that can hit someone else's replacement; the runtime's
            # bounded navigation timeout is the backstop for this rare uncertain or malformed answer.
            return
        identity = result.get("identityId") or params.get("expectedIdentityId")
        if not identity:
            return
        if method == "mine" and params.get("mode") == "stop" and params.get("loopId"):
            current = self._owners.get((identity, "mine"))
            if current is not None and current[2] != params["loopId"]:
                return  # A stale mining poll's conditional stop cannot disown a newer job.
        channels = []
        if method == "move":
            channels = ["move"]
            if not uncertain and (params.get("direction") != "stop" or params.get("job") is None):
                # Directional movement and an unconditional stop replace navigation in the runtime. A job-bearing
                # stop can be stale, so keep the goto record conservatively: a later stale stop is harmless.
                self._owners.pop((identity, "goto"), None)
        elif method == "action":
            channels = [params["action"]]
        elif method == "flag":
            channels = [params["flag"]]
        elif method == "navigate" and params.get("mode") in {"prepare", "stop", "finish"}:
            channels = ["goto"]
            if params.get("mode") == "prepare" and not uncertain:
                self._owners.pop((identity, "move"), None)
        elif method == "mine" and params.get("mode") != "continue":
            channels = ["mine"]
            if params.get("mode") != "stop" and not uncertain:
                for cleared in ("goto", "move", "attack", "use", "interact"):
                    self._owners.pop((identity, cleared), None)
        elif method in {"stop", "despawn", "reconnect", "forget", "rename"}:
            channels = list(INPUT_CHANNELS)
        owner = scope[0] if scope else None
        if (
            method in {"stop", "despawn", "reconnect", "forget", "rename"}
            or (method == "move" and params.get("direction") == "stop")
            or (
                method == "action"
                and (params.get("mode") == "stop" or (params.get("mode") == "once" and "holdTicks" not in params))
            )
            or (method == "flag" and not params.get("value"))
            or (method == "mine" and params.get("mode") == "stop")
            or (method == "navigate" and params.get("mode") in {"stop", "finish"})
        ):
            owner = None
        if uncertain and owner is None:
            return  # An unacknowledged stop/one-shot cannot prove an earlier input ended.
        inputs = result.get("inputs") or {}
        for channel in channels:
            if owner is None:
                self._owners.pop((identity, channel), None)
            else:
                self._owners[(identity, channel)] = (
                    owner,
                    result.get("name", params.get("name")),
                    ((inputs.get("navigation") or {}).get("job") if channel == "goto"
                     else inputs.get("movementJob") if channel == "move"
                     else (result.get("mining") or {}).get("loopId")),
                )

    @staticmethod
    def _stop_request(identity, channel, entry):
        params = {"name": entry[1], "expectedIdentityId": identity}
        method = "action"
        if channel == "move":
            method, params["direction"] = "move", "stop"
            if entry[2] is not None:
                params["job"] = entry[2]
        elif channel == "goto":
            method, params["mode"] = "navigate", "stop"
            if entry[2] is not None:
                params["job"] = entry[2]
        elif channel == "mine":
            method, params["mode"] = "mine", "stop"
            if entry[2]:
                params["loopId"] = entry[2]
        elif channel in {"sprint", "sneak"}:
            method, params["flag"], params["value"] = "flag", channel, False
        else:
            params.update(action=channel, mode="stop")
        return method, params

    def cleanup(self, run_id):
        failures = []
        for (identity, channel), entry in _cleanup_order(tuple(self._owners.items())):
            if entry[0] != run_id:
                continue
            key = (identity, channel)
            method, params = self._stop_request(identity, channel, entry)
            try:
                self.control.request(method, **params)
            except (RuntimeError, ValueError) as error:
                failures.append(str(error))
                self._owners[key] = self._mark_stopping(entry)
                if isinstance(error, RuntimeControlError) and error.code == "unavailable":
                    self.last_unavailable = error
                    # One bounded transport failure is enough; do not block ordinary
                    # commands behind a timeout for every member/channel in the run.
                    for remaining, owned in tuple(self._owners.items()):
                        if owned[0] == run_id:
                            self._owners[remaining] = self._mark_stopping(owned)
                    break
            else:
                if self._owners.get(key) == entry:
                    self._owners.pop(key, None)
        self._changed()
        return failures

    def defer(self, run_id) -> None:
        """Mark every entry of ``run_id`` stopping without a request; ``retry_stopping`` stops them later."""
        for key, entry in tuple(self._owners.items()):
            if entry[0] == run_id:
                self._owners[key] = self._mark_stopping(entry)
        self._changed()

    def retry_stopping(self, limit: int = 8) -> int:
        """Retry a bounded number of failed stops; return how many entries were dropped.

        This mutates ownership and therefore runs on the ordered command worker. Entries
        stay stopping after a temporary failure. A Bot the runtime no longer knows, or
        no longer has online, has no inputs left to stop, so its entry is finished too.
        """
        retried = 0
        dropped = 0
        changed = False
        for (identity, channel), entry in _cleanup_order(tuple(self._owners.items())):
            if retried >= limit:
                break
            if not self._is_stopping(entry):
                continue
            retried += 1
            key = (identity, channel)
            method, params = self._stop_request(identity, channel, entry)
            try:
                self.control.request(method, **params)
            except RuntimeControlError as error:
                if error.code in {"not_found", "not_online", "offline"} and self._owners.get(key) == entry:
                    self._owners.pop(key, None)
                    dropped += 1
                    changed = True
                elif error.code == "unavailable":
                    # Retries share the ordered worker with ordinary commands; one
                    # transport timeout is enough evidence to wait for the next poll.
                    break
            except (RuntimeError, ValueError):
                pass
            else:
                if self._owners.get(key) == entry:
                    self._owners.pop(key, None)
                    dropped += 1
                    changed = True
        if changed:
            self._changed()
        return dropped
