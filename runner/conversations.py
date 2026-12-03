"""Interview turns: one run of the interview command per turn, and each conversation's /state folder."""

from __future__ import annotations

import json
import shutil
import stat
import threading
import time
from pathlib import Path
from typing import cast

from . import files
from .log import log
from .sandbox import INTERVIEW, DockerError, Sandbox


class TurnFailed(Exception):
    """The interview turn produced no usable reply; the message says why."""


def conversation_error(conversation: object) -> str | None:
    """Why conversation.json breaks the interview contract, or None. The same checks as the factory's."""
    if not isinstance(conversation, dict):
        return "expected an object with protocol_version 1"
    fields = cast(dict[str, object], conversation)
    if fields.get("protocol_version") != 1 or type(fields["protocol_version"]) is not int:
        return "expected an object with protocol_version 1"
    if not isinstance(fields.get("finish", False), bool):
        return "finish must be true or false"
    messages = fields.get("messages")
    if not isinstance(messages, list) or not messages:
        return "messages must be a non-empty list"
    entries = cast(list[object], messages)
    for message in entries:
        if not isinstance(message, dict) or cast(dict[str, object], message).get("role") not in ("customer", "factory"):
            return "every message needs the role customer or factory"
        text = cast(dict[str, object], message).get("text")
        if not isinstance(text, str) or not text.strip():
            return "every message needs a non-empty text"
    if cast(dict[str, object], entries[0])["role"] != "customer":
        return "the first message must be the customer's brief"
    return None


def checked_reply(path: Path, finish: bool) -> dict[str, object]:
    """Read reply.json and keep only the contract's fields, so a reply cannot carry anything else.

    Raises:
        TurnFailed: The reply is missing or breaks the contract.
    """
    try:
        info = path.lstat()
    except OSError:
        info = None
    # A link could point anywhere on this machine, so only a regular file counts.
    if info is None or not stat.S_ISREG(info.st_mode):
        raise TurnFailed("reply.json is missing or not a regular file")
    try:
        document: object = json.loads(path.read_bytes().decode("utf-8"))
    except OSError, UnicodeDecodeError, json.JSONDecodeError:
        raise TurnFailed("reply.json breaks the contract") from None
    if not isinstance(document, dict):
        raise TurnFailed("reply.json breaks the contract")
    reply = cast(dict[str, object], document)
    if reply.get("protocol_version") != 1 or type(reply["protocol_version"]) is not int:
        raise TurnFailed("reply.json breaks the contract")
    text, kind = reply.get("text"), reply.get("kind")
    if not isinstance(text, str) or not text.strip():
        raise TurnFailed("reply.json breaks the contract")
    kept: dict[str, object] = {"protocol_version": 1, "kind": kind, "text": text}
    if kind == "question":
        if finish:
            raise TurnFailed("a question after the customer asked to build")
        suggestions = reply.get("suggestions")
        if suggestions is not None:
            if not isinstance(suggestions, list) or not all(
                isinstance(item, str) for item in cast(list[object], suggestions)
            ):
                raise TurnFailed("reply.json breaks the contract")
            kept["suggestions"] = suggestions
    elif kind == "proposal":
        specification = reply.get("specification")
        if not isinstance(specification, str) or not specification.strip():
            raise TurnFailed("reply.json breaks the contract")
        kept["specification"] = specification
    else:
        raise TurnFailed("reply.json breaks the contract")
    return kept


def history(conversation: dict[str, object]) -> list[list[str]]:
    """What decides whether kept state still fits: who said what, in order. Takes a checked conversation."""
    messages = cast(list[dict[str, str]], conversation["messages"])
    return [[message["role"], message["text"]] for message in messages]


class Conversations:
    """Every conversation's kept /state folder, one subfolder per conversation.

    A conversation's folder holds `state/` (what the factory kept), `state.json` (the image and history
    that state belongs to) and `turn/` (the latest turn's input, output and log).
    """

    def __init__(self, folder: Path, sandbox: Sandbox, turn_seconds: float):
        self.folder = folder
        self.sandbox = sandbox
        self.turn_seconds = turn_seconds
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def turn(self, conversation_id: str, body: object) -> tuple[int, dict[str, object]]:
        """POST /conversations/{id}/turns."""
        if not self.sandbox.interviews:
            return 404, {"error": "this factory does not interview, so build straight from the brief"}
        error = conversation_error(body)
        if error is not None:
            return 400, {"error": error}
        conversation = cast(dict[str, object], body)
        lock = self._lock(conversation_id)
        if not lock.acquire(blocking=False):
            return 409, {"error": "another turn of this conversation is still running"}
        started = time.monotonic()
        try:
            reply = self._run_turn(conversation_id, conversation)
        except TurnFailed as failure:
            log(
                "turn_failed",
                conversation=conversation_id,
                seconds=round(time.monotonic() - started),
                error=str(failure),
            )
            return 502, {"error": str(failure)}
        finally:
            lock.release()
        log("turn", conversation=conversation_id, seconds=round(time.monotonic() - started), kind=reply["kind"])
        return 200, reply

    def forget(self, conversation_id: str) -> tuple[int, dict[str, object] | None]:
        """DELETE /conversations/{id}."""
        lock = self._lock(conversation_id)
        if not lock.acquire(blocking=False):
            return 409, {"error": "a turn of this conversation is still running"}
        try:
            files.remove(self.folder / conversation_id)
        finally:
            lock.release()
        return 204, None

    def _lock(self, conversation_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(conversation_id, threading.Lock())

    def _run_turn(self, conversation_id: str, conversation: dict[str, object]) -> dict[str, object]:
        """One run of the interview command. A failed turn leaves the kept state as it was.

        Raises:
            TurnFailed: The turn produced no usable reply.
        """
        folder = self.folder / conversation_id
        turn = folder / "turn"
        self._prepare(folder, turn, conversation)
        mounts = {"/input": turn / "input", "/output": turn / "output", "/state": turn / "state"}
        name = self.sandbox.name("turn", conversation_id)
        try:
            code, timed_out = self.sandbox.run(name, INTERVIEW, mounts, turn / "factory.log", self.turn_seconds)
        except DockerError as error:
            raise TurnFailed(str(error)) from error
        files.unlock(turn / "state")
        if timed_out:
            raise TurnFailed(f"no reply within {self.turn_seconds:g} s")
        if code != 0:
            raise TurnFailed(f"the interview command exited with code {code}")
        reply = checked_reply(turn / "output" / "reply.json", conversation.get("finish") is True)
        try:
            files.plain_entries(turn / "state")
        except files.NotPlainFiles:
            raise TurnFailed("the state folder holds something other than plain files and folders") from None
        self._keep_state(conversation_id, folder, turn / "state", conversation, reply)
        return reply

    def _prepare(self, folder: Path, turn: Path, conversation: dict[str, object]) -> None:
        """Give the turn its input and a copy of the kept state, when that state still fits.

        Raises:
            TurnFailed: The kept state could not be copied.
        """
        files.remove(turn)
        for name in ("input", "output"):
            (turn / name).mkdir(parents=True)
        (turn / "input" / "conversation.json").write_text(json.dumps(conversation), encoding="utf-8")
        try:
            if self._state_fits(folder, conversation) and (folder / "state").is_dir():
                shutil.copytree(folder / "state", turn / "state", symlinks=True)
            else:
                (turn / "state").mkdir()
        except OSError as error:
            raise TurnFailed(f"the state folder could not be copied for the turn: {error}") from error

    def _state_fits(self, folder: Path, conversation: dict[str, object]) -> bool:
        """Kept state belongs to one image and one history: another image, or a changed brief or earlier
        answer, starts from an empty folder."""
        try:
            record: object = json.loads((folder / "state.json").read_text(encoding="utf-8"))
        except OSError, ValueError:
            return False
        if not isinstance(record, dict):
            return False
        fields = cast(dict[str, object], record)
        saved = fields.get("history")
        return (
            isinstance(saved, list)
            and fields.get("image") == self.sandbox.image_id
            and history(conversation)[: len(cast(list[object], saved))] == saved
        )

    def _keep_state(
        self, conversation_id: str, folder: Path, state: Path, conversation: dict[str, object], reply: dict[str, object]
    ) -> None:
        """The turn worked, so its copy becomes the kept state.

        Without state.json the folder is never used, so a failure halfway leaves an empty folder for the
        next turn, never a mix of two.
        """
        record_path = folder / "state.json"
        record_path.unlink(missing_ok=True)
        files.remove(folder / "state")
        try:
            state.rename(folder / "state")
            saved = history(conversation) + [["factory", str(reply["text"])]]
            record_path.write_text(json.dumps({"image": self.sandbox.image_id, "history": saved}), encoding="utf-8")
        except OSError as error:
            log("state_not_kept", conversation=conversation_id, error=str(error))
