"""The /cd command: switching a session's working directory mid-conversation."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from fakes import FakeResponses, call, say, transcript
from freehand import inputs, session, ui
from repl_driver import Driver, wait_until


def said(drv: Driver, text: str) -> None:
    wait_until(lambda: text in drv.out, what=f"{text!r} on screen")


def asked(drv: Driver, title: str) -> None:
    wait_until(lambda: drv.app.asking == title, what=f"the question {title!r}")


def back(drv: Driver) -> None:
    wait_until(lambda: drv.app.asking is None and drv.app.prompt.app.is_running, what="the input")


def test_cd_switches_workdir_updates_hooks_notifies_model_and_supports_dash(tmp_path, isolated_home):
    first = (tmp_path / "first").resolve()
    second = (tmp_path / "second").resolve()
    first.mkdir()
    second.mkdir()
    (second / "AGENTS.md").write_text("SECOND_PROJECT_RULE\n", encoding="utf-8")
    user_skill = isolated_home / "skills" / "global-skill"
    user_skill.mkdir(parents=True)
    (user_skill / "SKILL.md").write_text("---\nname: global-skill\ndescription: User skill\n---\n", encoding="utf-8")
    proj_skill = second / ".agents" / "skills" / "repo-skill"
    proj_skill.mkdir(parents=True)
    (proj_skill / "SKILL.md").write_text("---\nname: repo-skill\ndescription: Second repo skill\n---\n",
                                         encoding="utf-8")
    session.set_trust(first, True)
    session.set_trust(second, True)

    hook_log = tmp_path / "hooks.jsonl"
    hook_script = tmp_path / "log_hook.py"
    hook_script.write_text(
        f"import json, os, sys\n"
        f"ev = json.loads(sys.stdin.read())\n"
        f"with open({str(hook_log)!r}, 'a', encoding='utf-8') as f:\n"
        "    rec = {'event': ev['event'], 'payload_cwd': ev.get('cwd'), 'prev_cwd': ev.get('previous_cwd'), 'pid': ev.get('pid'), 'proc_cwd': os.getcwd()}\n"
        "    f.write(json.dumps(rec) + '\\n')\n",
        encoding="utf-8",
    )
    session.save_setting("hooks", {"post_bash": [f"{sys.executable} {hook_script}"], "on_cwd_change": [f"{sys.executable} {hook_script}"]})

    srv = FakeResponses([
        [call("bash", 1, command="pwd")],
        [say("in first")],
        [call("bash", 2, command="pwd")],
        [say("in second")],
    ])
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(first, interactive=True)
        drv = Driver(d, first, width=300)
        drv.turn("where am I?")

        drv.send("/cd \r")
        said(drv, f"Working directory: {ui.short_path(first)}")
        drv.send("/cd -\r")
        said(drv, "No previous directory.")

        drv.send("/cd ../second\r")
        said(drv, f"Working directory: {ui.short_path(second)} · model notified")

        assert drv.app.cwd == second
        assert drv.app.agent.cfg["workdir"] == str(second)
        assert drv.app.renderer.workdir == second
        assert drv.app.snaps.workdir == second
        assert drv.app.prompt.files.root == second
        assert isinstance(drv.app.prompt.buffer.history, inputs.ProjectHistory)
        assert drv.app.prompt.buffer.history.cwd == str(second)
        assert json.loads((d / "config.json").read_text(encoding="utf-8"))["workdir"] == str(second)
        assert session.info(d)["cwd"] == str(second)
        assert any(s["path"] == d for s in session.for_cwd(second))

        drv.turn("where now?")
        outs = [item["output"] for item in transcript(d) if item.get("type") == "function_call_output"]
        assert str(first) in outs[0]
        assert str(second) in outs[1]

        # Model received cd_context with new env, project AGENTS.md, and project skill (not duplicated user skill)
        req_texts = [
            c.get("text", "")
            for item in srv.requests[2]["input"]
            if item.get("role") == "user"
            for c in item.get("content", [])
            if isinstance(c, dict)
        ]
        cd_msgs = [t for t in req_texts if f"Working directory changed to {second}." in t]
        assert len(cd_msgs) == 1
        assert "SECOND_PROJECT_RULE" in cd_msgs[0]
        assert "repo-skill" in cd_msgs[0]
        assert "global-skill" not in cd_msgs[0]

        records = [json.loads(line) for line in hook_log.read_text(encoding="utf-8").splitlines()]
        post = [r for r in records if r["event"] == "post_bash"]
        assert [Path(r["payload_cwd"]).resolve() for r in post] == [first, second]
        assert [Path(r["proc_cwd"]).resolve() for r in post] == [first, second]

        drv.send("/cd -\r")
        said(drv, f"Working directory: {ui.short_path(first)} · model notified")
        assert drv.app.cwd == first
        records = [json.loads(line) for line in hook_log.read_text(encoding="utf-8").splitlines()]
        cwd_events = [r for r in records if r["event"] == "on_cwd_change"]
        assert [Path(r["payload_cwd"]).resolve() for r in cwd_events] == [second, first]
        assert [Path(r["prev_cwd"]).resolve() for r in cwd_events] == [first, second]
        import os
        assert all(r["pid"] == os.getpid() for r in cwd_events)
        drv.quit()
    finally:
        srv.close()


def test_cd_handles_errors_quoted_paths_and_trust_prompt(tmp_path):
    first = (tmp_path / "first").resolve()
    spaced = (tmp_path / "my folder").resolve()
    afile = (tmp_path / "note.txt").resolve()
    first.mkdir()
    spaced.mkdir()
    afile.write_text("hi", encoding="utf-8")
    (spaced / "AGENTS.md").write_text("UNTRUSTED_RULE\n", encoding="utf-8")
    session.set_trust(first, True)

    srv = FakeResponses([[say("hi")], [say("ok")]])
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(first, interactive=True)
        drv = Driver(d, first, width=300)
        drv.turn("start")

        drv.send("/cd nope\r")
        said(drv, "No such directory:")
        assert drv.app.cwd == first

        drv.send(f"/cd {afile}\r")
        said(drv, "Not a directory:")
        assert drv.app.cwd == first

        # Cancel trust prompt: directory does not change
        drv.send('/cd "../my folder"\r')
        asked(drv, "Do you trust the files in this folder?")
        drv.send("\x1b")
        back(drv)
        said(drv, "Cancelled.")
        assert drv.app.cwd == first

        # Pick "No" (second option): switches without injecting untrusted AGENTS.md
        drv.send('/cd "../my folder"\r')
        asked(drv, "Do you trust the files in this folder?")
        drv.send("\x1b[B\r")
        back(drv)
        said(drv, f"Working directory: {ui.short_path(spaced)} · model notified")
        assert drv.app.cwd == spaced
        assert drv.app.trusted() is False
        assert session.trust(spaced) is False

        drv.turn("check")
        req_texts = [
            c.get("text", "")
            for item in srv.requests[1]["input"]
            if item.get("role") == "user"
            for c in item.get("content", [])
            if isinstance(c, dict)
        ]
        cd_msgs = [t for t in req_texts if f"Working directory changed to {spaced}." in t]
        assert len(cd_msgs) == 1
        assert "UNTRUSTED_RULE" not in cd_msgs[0]
        drv.quit()
    finally:
        srv.close()


def test_cd_before_first_message_uses_new_folder_context_without_extra_note(tmp_path):
    first = (tmp_path / "first").resolve()
    second = (tmp_path / "second").resolve()
    first.mkdir()
    second.mkdir()
    (second / "AGENTS.md").write_text("FRESH_SECOND_RULE\n", encoding="utf-8")
    session.set_trust(first, True)
    session.set_trust(second, True)

    srv = FakeResponses([[say("hello")]])
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(first, interactive=True)
        drv = Driver(d, first, width=300)
        drv.send(f"/cd {second}\r")
        said(drv, f"Working directory: {ui.short_path(second)}")
        assert drv.app.fresh is True
        drv.turn("first question")
        inputs_sent = srv.requests[0]["input"]
        assert len(inputs_sent) == 1
        body = inputs_sent[0]["content"][0]["text"]
        assert f"cwd: {second}" in body
        assert "FRESH_SECOND_RULE" in body
        drv.quit()
    finally:
        srv.close()


def test_cd_keeps_snapshots_isolated_per_directory(tmp_path):
    first = (tmp_path / "first").resolve()
    second = (tmp_path / "second").resolve()
    first.mkdir()
    second.mkdir()
    (first / "a.txt").write_text("a1\n", encoding="utf-8")
    (second / "b.txt").write_text("b1\n", encoding="utf-8")
    session.set_trust(first, True)
    session.set_trust(second, True)

    srv = FakeResponses([
        [call("bash", 1, command="echo a2 > a.txt")],
        [say("edited a")],
        [call("bash", 2, command="echo b2 > b.txt")],
        [say("edited b")],
    ])
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(first, interactive=True)
        drv = Driver(d, first, width=300)
        drv.turn("edit a")
        assert (first / "a.txt").read_text(encoding="utf-8").strip() == "a2"

        drv.send(f"/cd {second}\r")
        said(drv, f"Working directory: {ui.short_path(second)} · model notified")
        assert drv.app.snaps.entries() == []

        drv.turn("edit b")
        assert (second / "b.txt").read_text(encoding="utf-8").strip() == "b2"
        assert len(drv.app.snaps.entries()) == 1

        # Undo in second restores b.txt without touching first/a.txt
        drv.send("/undo\r")
        asked(drv, "Undo these changes?")
        drv.send("\x1b[B\r")
        back(drv)
        said(drv, "Undone: 1 file restored.")
        assert (second / "b.txt").read_text(encoding="utf-8").strip() == "b1"
        assert (first / "a.txt").read_text(encoding="utf-8").strip() == "a2"

        # Switching back to first still has first's checkpoint
        drv.send("/cd -\r")
        said(drv, f"Working directory: {ui.short_path(first)} · model notified")
        assert len(drv.app.snaps.entries()) == 1
        drv.quit()
    finally:
        srv.close()


def test_status_shows_directory_and_cli_resume_follows_updated_cwd(tmp_path, monkeypatch):
    first = (tmp_path / "first").resolve()
    second = (tmp_path / "second").resolve()
    first.mkdir()
    second.mkdir()
    session.set_trust(first, True)
    session.set_trust(second, True)
    d = session.create(first, interactive=True)
    session.set_cwd(d, second)

    from freehand import cli
    seen: list[Path] = []

    class StubInteractive:
        def __init__(self, session_dir, cwd, **_kw):
            seen.append(cwd)
            self.agent = type("A", (), {"cfg": {}})()

        def run(self):
            return 0

    from types import SimpleNamespace
    with monkeypatch.context() as mp:
        mp.setattr(cli.sys.stdin, "isatty", lambda: True)
        mp.setattr(ui, "Interactive", StubInteractive)
        args = SimpleNamespace(resume=d.name, cont=False, fork=False, first=None)
        assert cli.run_interactive(first, args, {}) == 0
    assert seen == [second]

    import io
    from prompt_toolkit.output import DummyOutput
    from rich.console import Console
    buf = io.StringIO()
    app = ui.Interactive(d, second, pt_output=DummyOutput(), console=Console(file=buf, width=300))
    app.status()
    assert f"Directory      {ui.short_path(second)}" in buf.getvalue()
