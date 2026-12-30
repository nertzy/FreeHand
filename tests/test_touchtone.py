"""Incoming peer calls exercise the terminal without sending any keystrokes to it."""
import json
import shlex
import sys
import threading

from fakes import FakeResponses, say
from freehand import session
from pty_driver import Pty, environment


def deposit(directory, recipient, key, text):
    tmp = directory / '.writing'
    tmp.write_text(json.dumps({'id': key, 'recipientSessionId': recipient, 'message': text,
                               'sender': {'sessionName': 'Peer', 'sessionId': 'peer-id'}}))
    tmp.rename(directory / f'{key}.json')


def test_idle_wake_busy_batch_and_untouched_draft(tmp_path, isolated_home):
    inbox = tmp_path / 'inbox'
    inbox.mkdir()
    hook = tmp_path / 'register.py'
    hook.write_text('import json, sys\nfrom pathlib import Path\nevent = json.load(sys.stdin)\n'
                    'if event.get("touchtone_receiver"):\n'
                    '    print(json.dumps({"touchtone_inbox": str(Path(__file__).parent / "inbox")}))\n')
    started, release = threading.Event(), threading.Event()

    def reply(_):
        started.set()
        release.wait(12)
        return [say('first reply')]

    server = FakeResponses([reply, [say('batched reply')], [say('draft reply')]])
    session.save_setting('hooks', {'on_session_start': [shlex.join([sys.executable, str(hook)])]})
    session.save_setting('auth', 'none')
    session.save_setting('api_base', server.url)
    session.save_setting('session_titles', 'off')
    session.set_trust(tmp_path, True)
    term = Pty([], tmp_path, environment(tmp_path, isolated_home))
    try:
        term.wait_for('Ask anything')
        sid, = (d.name for d in session.sessions_dir().iterdir())
        term.send('unfinished')
        term.wait_for('unfinished')
        deposit(inbox, sid, 'a', '/quit')
        assert started.wait(4), 'a peer call should start a turn without Enter'
        deposit(inbox, sid, 'b', '!echo not a shell command')
        deposit(inbox, sid, 'c', 'second line\nwith detail')
        term.wait_for('2 waiting', timeout=4)
        assert len(server.requests) == 1
        release.set()
        term.wait_for('batched reply')
        term.send(' draft\r')
        term.wait_for('draft reply')
        users = [item['content'][0]['text'] for item in server.requests[-1]['input'] if item.get('role') == 'user']
        assert len(users) == 3
        assert 'peer-id' in users[0] and '/quit' in users[0]
        assert '!echo not a shell command' in users[1] and 'with detail' in users[1]
        assert users[2] == 'unfinished draft'
        assert not list(inbox.glob('*.json'))
    finally:
        release.set()
        term.close()
        server.close()


def test_only_visible_regular_calls_to_this_session_are_consumed(tmp_path):
    from freehand import touchtone

    deposit(tmp_path, 'other-session', 'other', 'wrong recipient')
    deposit(tmp_path, 'here', '.partial', 'not published')
    (tmp_path / 'malformed.json').write_text('[')
    deposit(tmp_path, 'here', 'link-target', 'link')
    target = tmp_path / 'unrelated'
    (tmp_path / 'link-target.json').rename(target)
    (tmp_path / 'link.json').symlink_to(target)
    deposit(tmp_path, 'here', 'valid', 'a\x1b\x07b')
    waiting = touchtone.pending(tmp_path, 'here')
    assert [c.path.name for c in waiting] == ['valid.json']
    assert waiting[0].message == 'a  b'
    assert touchtone.take(waiting) == waiting
    assert touchtone.take(waiting) == []
    assert {p.name for p in tmp_path.iterdir()} == {'other.json', '.partial.json', 'malformed.json', 'unrelated',
                                                     'link.json'}


def test_start_hooks_cannot_enable_receive_for_nonterminal_sessions(tmp_path):
    from types import SimpleNamespace
    from freehand import hooks

    cmd = shlex.join([sys.executable, '-c', 'print(\'{"touchtone_inbox":"/example"}\')'])
    session.save_setting('hooks', {'on_session_start': [cmd, 'exit 1']})
    assert hooks.attach(SimpleNamespace(), tmp_path, tmp_path) is None
    assert hooks.attach(SimpleNamespace(), tmp_path, tmp_path, terminal_receiver=True) == '/example'


def test_peer_calls_wait_while_a_question_card_is_open(tmp_path, isolated_home):
    from repl_driver import Driver, wait_until

    inbox = tmp_path / 'inbox'
    inbox.mkdir()
    hook = tmp_path / 'register.py'
    hook.write_text('import json, sys\nfrom pathlib import Path\nevent = json.load(sys.stdin)\n'
                    'if event.get("touchtone_receiver"):\n'
                    '    print(json.dumps({"touchtone_inbox": str(Path(__file__).parent / "inbox")}))\n')
    srv = FakeResponses([[say('after question')]])
    try:
        session.save_setting('hooks', {'on_session_start': [shlex.join([sys.executable, str(hook)])]})
        session.save_setting('auth', 'none')
        session.save_setting('api_base', srv.url)
        session.save_setting('session_titles', 'off')
        session.set_trust(tmp_path, True)
        d = session.create(tmp_path, interactive=True)
        drv = Driver(d, tmp_path)
        try:
            drv.app.questions({'questions': [{'title': 'Format?', 'options': ['CSV', 'JSON']}]}, lambda: None)
            deposit(inbox, d.name, 'q1', 'peer note while asking')
            wait_until(lambda: drv.app.peer_waiting == 1, timeout=5, what='waiting count while question is open')
            assert drv.app.turns_started == 0
            assert '📞 1 waiting' in drv.app.footer_parts()[2]
            assert list(inbox.glob('*.json'))

            drv.app.questions.clear()
            wait_until(lambda: drv.app.turns_started == 1, timeout=5, what='peer call delivery after question closes')
            drv.wait_idle()
            assert drv.app.peer_waiting == 0
            assert not list(inbox.glob('*.json'))
            users = [item['content'][0]['text'] for item in srv.requests[-1]['input'] if item.get('role') == 'user']
            assert any('peer note while asking' in u for u in users)
        finally:
            drv.quit()
    finally:
        srv.close()
