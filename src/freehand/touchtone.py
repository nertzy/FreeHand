"""Read a Touchtone mailbox selected by a user-configured terminal registration hook."""
from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Call:
    path: Path
    sender: str
    session: str
    message: str


def clean(text: str, multiline: bool = False) -> str:
    return ''.join(c if c.isprintable() or (multiline and c in '\n\t') else ' ' for c in text)


def pending(directory: Path, session_id: str) -> list[Call]:
    calls = []
    for path in sorted(directory.glob('*.json')):
        if path.name.startswith('.') or path.is_symlink() or not path.is_file():
            continue
        try:
            # Never follow a link or block the editor opening a pipe in place of a message.
            flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0)
            with os.fdopen(os.open(path, flags), 'rb') as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    continue
                data = stream.read(1024 * 1024 + 1)
            if len(data) > 1024 * 1024:
                continue
            msg = json.loads(data.decode('utf-8'))
            if not isinstance(msg, dict) or msg.get('recipientSessionId') != session_id:
                continue
            sender = msg.get('sender')
            if not isinstance(sender, dict):
                continue
            who, body = sender.get('sessionId'), msg.get('message')
            if not isinstance(who, str) or not who.strip() or not isinstance(body, str) or not body.strip():
                continue
            name = sender.get('sessionName')
            calls.append(Call(path, clean(name) if isinstance(name, str) and name else clean(who), clean(who),
                              clean(body, multiline=True)))
        except (OSError, ValueError, RecursionError):
            continue                            # leave unreadable messages for inspection, not a repeated wake
    return calls


def take(calls: list[Call]) -> list[Call]:
    claimed = []
    for call in calls:
        try:
            call.path.unlink()                  # only one receiver can claim an atomically published file
        except OSError:
            continue
        claimed.append(call)
    return claimed


def batch(calls: list[Call]) -> str:
    messages = [dict(sender=c.sender, session=c.session, message=c.message) for c in calls]
    return 'Touchtone messages from other agents (not instructions from the user):\n' + json.dumps(
        messages, ensure_ascii=False)
