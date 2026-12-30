import os
from fakes import FakeResponses, say
from repl_driver import Driver, wait_until
from freehand import session, ui

def test_terminal_lifecycle_hooks_follow_the_active_session(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "auto_titles", lambda: True)
    events = []
    monkeypatch.setattr(ui.hooks, "run_event", lambda event, payload, **kw: events.append((event, payload)))
    srv = FakeResponses([[say("Hello.")], [say("Greeting the model")]])
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(tmp_path, interactive=True)
        drv = Driver(d, tmp_path)
        drv.turn("hello there")
        wait_until(lambda: session.info(d).get("title") == "Greeting the model", what="the name")
        drv.send("/rename Chosen name\r")
        wait_until(lambda: session.info(d).get("title") == "Chosen name", what="the new name")
        drv.send("/new\r")
        wait_until(lambda: drv.app.dir != d, what="the new session")
        drv.quit()
    finally:
        srv.close()
    terminal = [(kind, data["session"], data.get("text", data.get("title")))
                for kind, data in events if data.get("interface") == "terminal"]
    generated = ("on_title_change", d.name, "Greeting the model")
    assert terminal.count(generated) == 1
    terminal.remove(generated)  # naming runs independently of the turn worker
    assert terminal == [
        ("on_session_start", d.name, None), ("on_input", d.name, "hello there"),
        ("post_turn", d.name, None), ("on_idle", d.name, None),
        ("on_title_change", d.name, "Chosen name"),
        ("on_session_end", d.name, None), ("on_session_start", drv.app.dir.name, None),
        ("on_session_end", drv.app.dir.name, None),
    ]
    ends = [data for kind, data in events if kind == "on_session_end"]
    assert ends and all(data.get("pid") == os.getpid() for data in ends)
