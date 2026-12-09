"""Interview turns: one run of the interview command per turn in the background, its status kept on disk, and
each conversation's /state folder."""

import binascii
import json
import shutil
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from . import files
from .builds import deadline_after
from .factories import NO_DEFAULT_ERROR, BadFactory, Factories, NotPrepared, named_factory
from .log import log
from .sandbox import INTERVIEW, DockerError, Sandbox

NO_INTERVIEW = "this factory does not interview, so build straight from the brief"
BROKEN = "reply.json breaks the contract"
# Six options with a 512 KiB picture each come to about 4 MiB of base64; anything far past that is not a reply.
MAX_REPLY_BYTES = 8 * 1024 * 1024
MAX_OPTIONS = 6
MAX_LABEL = 80
MAX_DESCRIPTION = 300
MAX_IMAGE_BYTES = 512 * 1024
# The first bytes of each picture format; a WebP file is a RIFF container, so its own mark sits at offset 8.
SIGNATURES: dict[str, Callable[[bytes], bool]] = {
    "image/jpeg": lambda data: data.startswith(b"\xff\xd8\xff"),
    "image/png": lambda data: data.startswith(b"\x89PNG\r\n\x1a\n"),
    "image/webp": lambda data: data.startswith(b"RIFF") and data[8:12] == b"WEBP",
}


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
    if info.st_size > MAX_REPLY_BYTES:
        raise TurnFailed("reply.json is larger than 8 MiB")
    try:
        document: object = json.loads(path.read_bytes().decode("utf-8"))
    except OSError, UnicodeDecodeError, json.JSONDecodeError:
        raise TurnFailed("reply.json breaks the contract") from None
    if not isinstance(document, dict):
        raise TurnFailed("reply.json breaks the contract")
    reply = cast(dict[str, object], document)
    if reply.get("version") != 1 or type(reply["version"]) is not int:
        raise TurnFailed("reply.json breaks the contract")
    text, kind = reply.get("text"), reply.get("kind")
    if not isinstance(text, str) or not text.strip():
        raise TurnFailed("reply.json breaks the contract")
    kept: dict[str, object] = {"version": 1, "kind": kind, "text": text}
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
        options = reply.get("options")
        if options is not None and options != []:
            kept["options"] = checked_options(options)
    elif kind == "proposal":
        specification = reply.get("specification")
        if not isinstance(specification, str) or not specification.strip():
            raise TurnFailed("reply.json breaks the contract")
        kept["specification"] = specification
    else:
        raise TurnFailed("reply.json breaks the contract")
    return kept


def checked_options(options: object) -> list[dict[str, object]]:
    """A question's options with only the contract's fields. The errors name the rule, never the factory's text.

    Raises:
        TurnFailed: An option breaks the contract.
    """
    if not isinstance(options, list) or len(cast(list[object], options)) > MAX_OPTIONS:
        raise TurnFailed(f"{BROKEN}: options must be a list of at most {MAX_OPTIONS}")
    kept: list[dict[str, object]] = []
    for option in cast(list[object], options):
        if not isinstance(option, dict):
            raise TurnFailed(f"{BROKEN}: every option must be an object")
        fields = cast(dict[str, object], option)
        label = fields.get("label")
        if not isinstance(label, str) or not label.strip() or len(label) > MAX_LABEL:
            raise TurnFailed(f"{BROKEN}: every option needs a label of at most {MAX_LABEL} characters")
        # Picking a card sends its label back as the customer's answer, so two equal labels could not be told apart.
        if any(other["label"] == label for other in kept):
            raise TurnFailed(f"{BROKEN}: option labels must be unique")
        checked: dict[str, object] = {"label": label}
        description = fields.get("description")
        if description is not None:
            if not isinstance(description, str) or len(description) > MAX_DESCRIPTION:
                raise TurnFailed(
                    f"{BROKEN}: an option's description must be text of at most {MAX_DESCRIPTION} characters"
                )
            checked["description"] = description
        image = fields.get("image")
        if image is not None:
            checked["image"] = checked_image(image)
        kept.append(checked)
    return kept


def checked_image(image: object) -> dict[str, object]:
    """An option's image with only media_type and data, once its data decodes to a picture of that type.

    Raises:
        TurnFailed: The image breaks the contract.
    """
    fields = cast(dict[str, object], image) if isinstance(image, dict) else {}
    media_type, data = fields.get("media_type"), fields.get("data")
    if not isinstance(media_type, str) or media_type not in SIGNATURES:
        raise TurnFailed(f"{BROKEN}: an option's image must be a JPEG, PNG or WebP")
    bad_data = f"{BROKEN}: an option's image data must be valid base64"
    if not isinstance(data, str):
        raise TurnFailed(bad_data)
    try:
        picture = binascii.a2b_base64(data, strict_mode=True)
    except ValueError:  # binascii.Error, or text that is not ASCII
        raise TurnFailed(bad_data) from None
    if not 0 < len(picture) <= MAX_IMAGE_BYTES:
        raise TurnFailed(f"{BROKEN}: an option's image must be 1 byte to 512 KiB")
    if not SIGNATURES[media_type](picture):
        raise TurnFailed(f"{BROKEN}: an option's image is not of its media_type")
    return {"media_type": media_type, "data": data}


def history(conversation: dict[str, object]) -> list[list[str]]:
    """What decides whether kept state still fits: who said what, in order. Takes a checked conversation."""
    messages = cast(list[dict[str, str]], conversation["messages"])
    return [[message["role"], message["text"]] for message in messages]


@dataclass
class Turn:
    """A conversation's latest turn. Its status is kept in the turn folder's status.json."""

    folder: Path
    status: str = "running"
    deadline: str | None = None
    reply: dict[str, object] | None = None
    error: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    stop: threading.Event = field(default_factory=threading.Event, repr=False)

    def view(self) -> dict[str, object]:
        """What GET /conversations/{id}/turns/latest answers. Call with the lock held."""
        result: dict[str, object] = {"status": self.status}
        if self.status == "running" and self.deadline is not None:
            result["deadline"] = self.deadline
        if self.reply is not None:
            result["reply"] = self.reply
        if self.error is not None:
            result["error"] = self.error
        return result

    def save(self) -> None:
        """Keep the status on disk, so a restarted runner still answers how the turn ended."""
        record = {"status": self.status, "deadline": self.deadline, "reply": self.reply, "error": self.error}
        partial = self.folder / ".status.json.partial"
        partial.write_text(json.dumps(record), encoding="utf-8")
        partial.replace(self.folder / "status.json")

    def finish(self, status: str, reply: dict[str, object] | None = None, error: str | None = None) -> bool:
        """Record how the running turn ended, on disk first; returns whether that worked. Call with the lock
        held, so nobody sees the status before it is saved.

        When the status cannot be saved the turn fails instead; saving that is best effort, and a restarted
        runner reports a turn still saved as running as failed too.
        """
        self.status, self.reply, self.error = status, reply, error
        try:
            self.save()
        except OSError as failure:
            self.status, self.reply, self.error = "failed", None, f"the turn's status could not be saved: {failure}"
            try:
                self.save()
            except OSError as again:
                log("turn_not_saved", folder=str(self.folder), error=str(again))
            return False
        return True

    @classmethod
    def load(cls, folder: Path) -> Turn:
        """Read a turn back from its status.json.

        Raises:
            OSError, ValueError, KeyError: The record is missing or unreadable.
        """
        record = json.loads((folder / "status.json").read_text(encoding="utf-8"))
        return cls(
            folder=folder,
            status=record["status"],
            deadline=record.get("deadline"),
            reply=record.get("reply"),
            error=record.get("error"),
        )


class Conversations:
    """Every conversation's kept /state folder and latest turn, one subfolder per conversation.

    A conversation's folder holds `state/` (what the factory kept), `state.json` (the ID of the image the
    turn that kept it ran on, and the history that state belongs to) and `turn/` (the latest turn's input,
    output, log and status.json). Each turn runs the factory its body names, or the runner's default.

    Locks, always taken in this order: a conversation's lock (only ever tried, never waited for; held from a
    turn's admission until its end is recorded, and by DELETE), then `_guard` (the maps and `_stopping`), then
    a turn's lock (its status; held while a new turn is written and while a turn's end is decided, saved and
    its state kept). A turn's end releases the conversation's lock before the turn's lock, so once a GET can
    see the end, the next POST or DELETE is accepted.

    remove is how a folder a container may have left unwritable is removed.
    """

    def __init__(
        self,
        folder: Path,
        sandbox: Sandbox,
        factories: Factories,
        turn_seconds: float,
        remove: Callable[[Path], None] = files.remove,
    ):
        self.folder = folder
        self.sandbox = sandbox
        self.factories = factories
        self.turn_seconds = turn_seconds
        self.remove = remove
        self._locks: dict[str, threading.Lock] = {}
        self._turns: dict[str, Turn] = {}
        self._guard = threading.Lock()
        self._stopping = False

    def stop(self) -> None:
        """Refuse new turns and stop every turn still running; it fails and can be sent again."""
        with self._guard:
            self._stopping = True
            turns = list(self._turns.values())
        for turn in turns:
            with turn.lock:
                if turn.status == "running":
                    turn.status, turn.error = "failed", "the runner stopped during the turn"
                    turn.stop.set()
                    try:
                        turn.save()
                    except OSError as error:
                        log("turn_not_saved", folder=str(turn.folder), error=str(error))

    def turn(self, conversation_id: str, body: object) -> tuple[int, dict[str, object]]:
        """POST /conversations/{id}/turns: start the turn in the background, on the factory the body names
        or the default. The factory is taken out of the body before the conversation is checked and kept."""
        try:
            factory = self.factories.resolve(named_factory(body))
        except BadFactory as bad:
            return 400, {"error": str(bad)}
        if factory is None:
            return 400, {"error": NO_DEFAULT_ERROR}
        prepared = self.factories.ready(factory.image)
        if prepared is not None and not prepared.interviews:
            return 404, {"error": NO_INTERVIEW}
        if isinstance(body, dict):
            body = {key: value for key, value in cast(dict[str, object], body).items() if key != "factory"}
        error = conversation_error(body)
        if error is not None:
            return 400, {"error": error}
        conversation = cast(dict[str, object], body)
        # One deadline for the whole turn, preparation included: the one shown is the one enforced.
        ends = time.monotonic() + self.turn_seconds
        turn = Turn(folder=self.folder / conversation_id / "turn", deadline=deadline_after(self.turn_seconds))
        lock = self._lock(conversation_id)
        if not lock.acquire(blocking=False):
            return 409, {"error": "another turn of this conversation is still running"}
        # In memory before on disk, so turns/latest never reads this turn's file as one an earlier run left.
        # Its lock is held until its folder and status are written: a GET or stop() waits for that.
        with self._guard:
            if self._stopping:
                lock.release()
                return 503, {"error": "the runner is stopping"}
            self._turns[conversation_id] = turn
            turn.lock.acquire()
        try:
            self.remove(turn.folder)
            turn.folder.mkdir(parents=True)
            turn.save()
            view = turn.view()
            thread = threading.Thread(
                target=self._run, args=(conversation_id, factory.image, conversation, turn, lock, ends), daemon=True
            )
            thread.start()
        except BaseException:
            turn.status, turn.error = "failed", "the runner could not start the turn"
            turn.lock.release()
            with self._guard:
                if self._turns.get(conversation_id) is turn:
                    del self._turns[conversation_id]
            lock.release()
            raise
        turn.lock.release()
        log("turn_started", conversation=conversation_id)
        return 202, view

    def latest(self, conversation_id: str) -> tuple[int, dict[str, object]]:
        """GET /conversations/{id}/turns/latest."""
        with self._guard:
            turn = self._turns.get(conversation_id)
            if turn is None:
                folder = self.folder / conversation_id / "turn"
                if not (folder / "status.json").exists():
                    return 404, {"error": "this conversation has no turn"}
                try:
                    turn = Turn.load(folder)
                except (OSError, ValueError, KeyError) as error:
                    log("turn_unreadable", conversation=conversation_id, error=str(error))
                    return 500, {"error": "the latest turn's status cannot be read"}
                if turn.status == "running":
                    # Not one of this process's turns, so an earlier run left it.
                    turn.status, turn.error = "failed", "the runner restarted during the turn"
                    try:
                        turn.save()
                    except OSError as error:
                        log("turn_not_saved", folder=str(folder), error=str(error))
                self._turns[conversation_id] = turn
        with turn.lock:
            return 200, turn.view()

    def forget(self, conversation_id: str) -> tuple[int, dict[str, object] | None]:
        """DELETE /conversations/{id}."""
        lock = self._lock(conversation_id)
        if not lock.acquire(blocking=False):
            return 409, {"error": "a turn of this conversation is still running"}
        try:
            # The files go before the cached turn, both under the guard, so no GET can read them back.
            with self._guard:
                self.remove(self.folder / conversation_id)
                self._turns.pop(conversation_id, None)
        finally:
            lock.release()
        return 204, None

    def _lock(self, conversation_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(conversation_id, threading.Lock())

    def _run(
        self,
        conversation_id: str,
        image: str,
        conversation: dict[str, object],
        turn: Turn,
        lock: threading.Lock,
        ends: float,
    ) -> None:
        """Run the turn and end it under its lock: unless stop() failed it first, save how it ended, keep the
        state of a completed turn, and free the conversation before anyone can see the end."""
        started = time.monotonic()
        reply: dict[str, object] | None = None
        image_id = ""
        error: str | None = None
        try:
            reply, image_id = self._run_turn(conversation_id, image, conversation, turn, ends)
        except Exception as failure:  # noqa: BLE001 - a turn thread must always leave a final status
            error = str(failure) if isinstance(failure, TurnFailed) else f"the runner could not run the turn: {failure}"
        with turn.lock:
            try:
                if turn.status == "running":
                    status = "completed" if reply is not None else "failed"
                    if turn.finish(status, reply, error) and reply is not None:
                        self._keep_state(conversation_id, image_id, turn.folder / "state", conversation, reply)
            finally:
                lock.release()
            status, error = turn.status, turn.error
        seconds = round(time.monotonic() - started)
        if status == "completed" and reply is not None:
            log("turn", conversation=conversation_id, seconds=seconds, kind=reply["kind"])
        else:
            log("turn_failed", conversation=conversation_id, seconds=seconds, error=error)

    def _run_turn(
        self, conversation_id: str, image: str, conversation: dict[str, object], turn: Turn, ends: float
    ) -> tuple[dict[str, object], str]:
        """Get the image ready, then one run of its interview command, all ending at ends (time.monotonic());
        returns the checked reply and the ID of the image it ran on.

        Raises:
            TurnFailed: The turn produced no usable reply.
        """
        try:
            prepared = self.factories.prepare(image, ends, turn.stop)
        except NotPrepared as error:
            raise TurnFailed(f"the factory image could not be prepared: {error}") from error
        if prepared is None:
            raise TurnFailed(f"no reply within {self.turn_seconds:g} s")
        if not prepared.interviews:
            raise TurnFailed(NO_INTERVIEW)
        self._prepare(self.folder / conversation_id, prepared.image_id, turn.folder, conversation)
        mounts = {"/input": turn.folder / "input", "/output": turn.folder / "output", "/state": turn.folder / "state"}
        name = self.sandbox.name("turn", conversation_id)
        remaining = ends - time.monotonic()
        if remaining <= 0:
            raise TurnFailed(f"no reply within {self.turn_seconds:g} s")
        try:
            code, timed_out = self.sandbox.run(
                name, prepared.image_id, INTERVIEW, mounts, turn.folder / "factory.log", remaining, turn.stop
            )
        except DockerError as error:
            raise TurnFailed(str(error)) from error
        files.unlock(turn.folder / "state")
        if timed_out:
            raise TurnFailed(f"no reply within {self.turn_seconds:g} s")
        if code != 0:
            raise TurnFailed(f"the interview command exited with code {code}")
        reply = checked_reply(turn.folder / "output" / "reply.json", conversation.get("finish") is True)
        try:
            files.plain_entries(turn.folder / "state")
        except files.NotPlainFiles:
            raise TurnFailed("the state folder holds something other than plain files and folders") from None
        return reply, prepared.image_id

    def _prepare(self, folder: Path, image_id: str, turn: Path, conversation: dict[str, object]) -> None:
        """Give the turn its input and a copy of the kept state, when that state still fits the image image_id.

        Raises:
            TurnFailed: The kept state could not be copied.
        """
        for name in ("input", "output"):
            (turn / name).mkdir()
        (turn / "input" / "conversation.json").write_text(json.dumps(conversation), encoding="utf-8")
        try:
            if self._state_fits(folder, image_id, conversation) and (folder / "state").is_dir():
                shutil.copytree(folder / "state", turn / "state", symlinks=True)
            else:
                (turn / "state").mkdir()
        except OSError as error:
            raise TurnFailed(f"the state folder could not be copied for the turn: {error}") from error

    def _state_fits(self, folder: Path, image_id: str, conversation: dict[str, object]) -> bool:
        """Kept state belongs to one image and one history: another image, or a changed brief or earlier
        answer, starts from an empty folder. So does a factory message after that history: the state was kept
        before the latest reply (a turn's completion is saved before its state is kept)."""
        try:
            record: object = json.loads((folder / "state.json").read_text(encoding="utf-8"))
        except OSError, ValueError:
            return False
        if not isinstance(record, dict):
            return False
        fields = cast(dict[str, object], record)
        saved = fields.get("history")
        if not isinstance(saved, list) or fields.get("image") != image_id:
            return False
        messages = history(conversation)
        kept = len(cast(list[object], saved))
        return messages[:kept] == saved and all(role != "factory" for role, _ in messages[kept:])

    def _keep_state(
        self,
        conversation_id: str,
        image_id: str,
        state: Path,
        conversation: dict[str, object],
        reply: dict[str, object],
    ) -> None:
        """The turn completed on the image image_id, so its copy becomes the kept state, belonging to that image.
        Call with the turn's lock held.

        Without state.json the folder is never used, so a failure halfway leaves an empty folder for the
        next turn, never a mix of two.
        """
        folder = self.folder / conversation_id
        record_path = folder / "state.json"
        try:
            record_path.unlink(missing_ok=True)
            self.remove(folder / "state")
            state.rename(folder / "state")
            saved = history(conversation) + [["factory", str(reply["text"])]]
            record_path.write_text(json.dumps({"image": image_id, "history": saved}), encoding="utf-8")
        except OSError as error:
            log("state_not_kept", conversation=conversation_id, error=str(error))
