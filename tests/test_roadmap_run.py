import json

import pytest

from agents.orchestration import handoff
from agents.orchestration import roadmap_run


SESSION = "00000000-0000-4000-8000-000000000001"
OTHER = "00000000-0000-4000-8000-000000000002"
RULE = "─" * 40
EMPTY = ["⏺ done", RULE, "❯", RULE, "  -- INSERT -- ⏵⏵ auto mode on"]
DRAFT = ["⏺ done", RULE, "❯ half a sentence", RULE, "  -- INSERT --"]
SOCKET = "/sock/herdr.sock"


def process(pid, started="Wed Dec 30 11:03:06 2026"):
    return {"pid": pid, "started_at": started}


class Fake(roadmap_run.World):
    """A herdr with panes, a process list, a transcript, a server log and a Discord that only remembers."""

    def __init__(self, tmp_path):
        super().__init__()
        self.time = 1_000_000.0
        self.now = lambda: self.time
        self.socket, self.socket_made = SOCKET, 999_000.0
        self.panes: dict[str, dict] = {}  # pane -> agent record, with "process" and "screen"
        self.alive: dict[int, str] = {}  # pid -> alive | dead | unknown
        self.above: list[int] = []
        self.transcript = ""
        self.connected: float | None | OSError = None
        self.typed: list[tuple[str, str]] = []
        self.tabs: list[tuple] = []
        self.told: list[str] = []
        self.send_error = None
        self.before_send = None
        self.running = True

    def pane(self, pane_id, session=SESSION, pid=100, status="idle", screen=EMPTY, agent="claude", **more):
        self.panes[pane_id] = {
            "pane_id": pane_id, "agent": agent, "agent_status": status, "terminal_id": f"term_{pane_id}",
            "tab_id": "w1:t1", "workspace_id": "w1", "cwd": str(self.cwd),
            "agent_session": {"value": session} if session else None, "process": process(pid), "screen": screen, **more,
        }
        self.alive[pid] = "alive"

    def server(self):
        return {"socket": self.socket, "socket_made": self.socket_made} if self.running else None

    def agents(self):
        return [{k: v for k, v in pane.items() if k not in ("process", "screen")} for pane in self.panes.values()]

    def process_of(self, pane_id):
        return self.panes[pane_id]["process"]

    def process_status(self, owner):
        return self.alive.get(owner["pid"], "dead")

    def ancestors(self):
        return self.above

    def tab_label(self, tab_id):
        return "0.run"

    def screen(self, pane_id):
        return self.panes[pane_id]["screen"]

    def send(self, pane_id, text):
        if self.before_send:
            self.before_send()
        self.typed.append((pane_id, text))
        if self.send_error is None:
            self.transcript += text
        return self.send_error

    def client_connected(self, server):
        if isinstance(self.connected, OSError):
            raise self.connected
        return self.connected

    def transcript_size(self, session):
        return len(self.transcript)

    def transcript_has(self, session, token, since=0):
        return token in self.transcript[max(0, since - len(token)):]

    def new_tab(self, label, cwd, workspace, command):
        self.tabs.append((label, cwd, workspace, command))
        return "w1:p9"

    def notify(self, message):
        self.told.append(message)


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv(roadmap_run.STATE_ENV, str(tmp_path / "state"))
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    monkeypatch.setattr(roadmap_run, "boot_time", lambda: 990_000.0)
    roadmap = tmp_path / "plans" / "run" / "roadmap.md"
    roadmap.parent.mkdir(parents=True)
    roadmap.write_text("# Roadmap\n")
    world = Fake(tmp_path)
    world.cwd = tmp_path
    world.pane("w1:p1", pid=100)
    world.above = [555, 100, 50]
    return world, roadmap


def restart(world, pid=200, session=SESSION, pane="w1:p1", **more):
    """herdr was stopped and started: the old process is gone, and the session runs in a new one."""
    for old in list(world.alive):
        world.alive[old] = "dead"
    world.socket_made += 5000
    world.time = world.socket_made + 600
    world.panes.clear()
    if pane:
        world.pane(pane, session=session, pid=pid, **more)
        world.above = [555, pid, 50]


def woken(world):
    return roadmap_run.wake(world=world)["runs"][0]


# ---- claim, check, release


def test_a_run_is_claimed_once_and_the_holder_may_claim_again(run):
    world, roadmap = run
    first = roadmap_run.claim(roadmap, world=world)
    assert first["done"] == "claimed" and first["holder"]["process"] == process(100)
    assert roadmap_run.claim(roadmap, world=world)["done"] == "already yours"
    assert roadmap_run.check(roadmap, world=world)["holder"] == "you"
    record = json.loads(roadmap_run.record_path(roadmap).read_text())
    assert record["holder"]["tab_label"] == "0.run" and record["server"]["socket"] == SOCKET and record["earlier"] == []


def test_another_session_is_refused_and_told_the_holders_tab(run, monkeypatch):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    world.pane("w1:p2", session=OTHER, pid=300)
    world.above = [300]
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p2")
    with pytest.raises(handoff.HandoffError, match=r"held by tab 0\.run \(pane w1:p1.*whose process is alive.*claim --take-over"):
        roadmap_run.claim(roadmap, world=world)
    assert roadmap_run.check(roadmap, world=world)["holder"] == "another process"
    with pytest.raises(handoff.HandoffError, match="only the holder releases"):
        roadmap_run.release(roadmap, world=world)
    assert json.loads(roadmap_run.record_path(roadmap).read_text())["holder"]["pane_id"] == "w1:p1"


def test_a_second_process_of_the_same_session_is_refused_while_the_first_lives(run, monkeypatch):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    world.pane("w1:p2", session=SESSION, pid=300)  # the same conversation, resumed by hand in another pane
    world.above = [300]
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p2")
    assert roadmap_run.check(roadmap, world=world)["holder"] == "another process"
    for take_over in (False, True):
        with pytest.raises(handoff.HandoffError, match="another process of this same session holds the run.*alive"):
            roadmap_run.claim(roadmap, take_over=take_over, world=world)


def test_after_a_restart_the_resumed_session_takes_its_run_up_and_a_second_resume_is_refused(run, monkeypatch):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200)
    assert roadmap_run.check(roadmap, world=world)["holder"] == "you, resumed"
    assert roadmap_run.claim(roadmap, world=world)["done"] == "taken up again after a resume"
    record = json.loads(roadmap_run.record_path(roadmap).read_text())
    assert record["holder"]["process"] == process(200) and record["earlier"][0]["process"] == process(100)
    world.pane("w1:p2", session=SESSION, pid=300)
    world.above = [300]
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p2")
    with pytest.raises(handoff.HandoffError, match="another process of this same session"):
        roadmap_run.claim(roadmap, world=world)


def test_a_holder_whose_state_is_unknown_is_never_taken_for_dead(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200)
    world.alive[100] = "unknown"
    assert roadmap_run.check(roadmap, world=world)["holder"] == "another process"
    with pytest.raises(handoff.HandoffError, match="unknown"):
        roadmap_run.claim(roadmap, world=world)
    assert woken(world)["action"] == "nothing: the holder's state is unknown"
    assert world.typed == []


def take_over_from(world, monkeypatch, pane="w1:p2"):
    world.pane(pane, session=OTHER, pid=300)
    world.above = [300]
    monkeypatch.setenv("HERDR_PANE_ID", pane)


def test_a_take_over_needs_a_dead_holder_whose_session_is_in_no_pane(run, monkeypatch):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    take_over_from(world, monkeypatch)
    with pytest.raises(handoff.HandoffError, match="the holder's process is alive, not dead"):
        roadmap_run.claim(roadmap, take_over=True, world=world)
    restart(world, pid=200)  # the holder's session is back in its pane, in a new process
    take_over_from(world, monkeypatch)
    with pytest.raises(handoff.HandoffError, match="the holder's session is in a pane again: it was resumed"):
        roadmap_run.claim(roadmap, take_over=True, world=world)


def test_a_take_over_waits_until_herdr_can_no_longer_resume_the_holder(run, monkeypatch):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pane=None)
    world.time = world.socket_made + 100
    take_over_from(world, monkeypatch)
    with pytest.raises(handoff.HandoffError, match="may still resume the holder's session: try again in 200 seconds"):
        roadmap_run.claim(roadmap, take_over=True, world=world)
    world.time = world.socket_made + 301
    assert roadmap_run.claim(roadmap, take_over=True, world=world)["done"] == "taken over"
    record = json.loads(roadmap_run.record_path(roadmap).read_text())
    assert record["holder"]["session"] == OTHER and record["earlier"][0]["session"] == SESSION


def test_a_fresh_session_in_the_holders_own_pane_takes_over_at_once(run, monkeypatch):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pane=None)
    world.time = world.socket_made + 10
    take_over_from(world, monkeypatch, pane="w1:p1")
    assert roadmap_run.claim(roadmap, take_over=True, world=world)["done"] == "taken over"


def test_only_the_session_itself_claims(run, monkeypatch):
    world, roadmap = run
    world.above = [555, 50]  # a shell in another place, not below the agent
    with pytest.raises(handoff.HandoffError, match="does not run below the agent"):
        roadmap_run.claim(roadmap, world=world)
    monkeypatch.delenv("HERDR_PANE_ID")
    with pytest.raises(handoff.HandoffError, match="HERDR_PANE_ID is not set"):
        roadmap_run.check(roadmap, world=world)
    assert not roadmap_run.record_path(roadmap).exists()


def test_release_removes_the_record(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    assert roadmap_run.release(roadmap, world=world)["done"] == "released"
    assert roadmap_run.check(roadmap, world=world)["holder"] == "nobody"
    assert roadmap_run.wake(world=world) == {"runs": []}


# ---- wake


def test_nothing_is_typed_while_the_holder_lives(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    assert woken(world)["action"] == "nothing: the holder is alive"
    assert world.typed == [] and world.told == []


def test_a_resumed_idle_holder_gets_the_line_once(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200)
    first = woken(world)
    assert first["action"] == "woken" and first["pane"] == "w1:p1"
    pane, line = world.typed[0]
    assert pane == "w1:p1" and line.startswith("[roadmap_run wake ") and "typed by a program" in line
    assert str(roadmap) in line and "roadmap_run.sh claim" in line and len(line) <= roadmap_run.LINE_LIMIT and "\n" not in line
    for _ in range(5):
        assert woken(world)["action"] == "nothing: woken already"
    assert len(world.typed) == 1
    # The session takes the run up; from then on the holder is alive and nothing is typed.
    roadmap_run.claim(roadmap, world=world)
    assert woken(world)["action"] == "nothing: the holder is alive"
    assert len(world.typed) == 1 and world.told == []


def test_a_session_at_work_blocked_or_with_a_draft_gets_nothing_typed(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200, status="working")
    assert woken(world)["action"] == "nothing: the session works"
    world.panes["w1:p1"]["agent_status"] = "blocked"
    blocked = woken(world)
    assert blocked["action"] == "told the user" and "stands at a dialog" in blocked["message"]
    assert woken(world)["action"] == "nothing: the user was told"
    world.panes["w1:p1"].update(agent_status="idle", screen=DRAFT)
    assert woken(world)["action"] == "nothing: a draft in the input line"
    world.time += roadmap_run.DRAFT_SECONDS + 1
    assert "input line is not empty" in woken(world)["message"]
    assert world.typed == [] and len(world.told) == 2
    world.panes["w1:p1"]["screen"] = EMPTY  # the user sent the draft
    assert woken(world)["action"] == "woken" and len(world.typed) == 1


def test_a_codex_orchestrator_holds_a_run_and_is_never_typed_into(run):
    """Its input line and its transcript cannot be read here: the user is told once, and starts the turn."""
    world, roadmap = run
    world.panes["w1:p1"]["agent"] = "codex"
    assert roadmap_run.claim(roadmap, world=world)["done"] == "claimed"
    restart(world, pid=200, agent="codex", status="working")
    assert woken(world)["action"] == "nothing: the session works"
    world.panes["w1:p1"]["agent_status"] = "blocked"
    said = woken(world)
    assert said["action"] == "told the user" and "stands at a dialog" in said["message"] and "then type any line there" in said["message"]
    assert woken(world)["action"] == "nothing: the user was told"
    world.panes["w1:p1"]["agent_status"] = "idle"  # the dialog is answered; the input line looks empty
    said = woken(world)
    assert said["action"] == "told the user" and "runs on codex" in said["message"] and "type any line into tab" in said["message"]
    assert woken(world)["action"] == "nothing: the user was told" and world.typed == [] and len(world.told) == 2
    assert roadmap_run.claim(roadmap, world=world)["done"] == "taken up again after a resume"  # as step 1 says
    assert woken(world)["action"] == "nothing: the holder is alive"


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_a_notice_names_the_tab_where_the_session_is_now(run, monkeypatch, agent):
    """Resumed by hand somewhere else: the tab of the claim may hold another session by now."""
    world, roadmap = run
    world.panes["w1:p1"]["agent"] = agent
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200, agent=agent, pane="w2:p7", tab_id="w2:t5", status="blocked")
    world.pane("w1:p1", session=OTHER, pid=300)
    monkeypatch.setattr(world, "tab_label", lambda tab_id: {"w2:t5": "somewhere else"}.get(tab_id, "0.run"))
    said = woken(world)["message"]
    assert "tab somewhere else (pane w2:p7)" in said and "0.run" not in said


def test_the_notice_about_two_copies_names_both_places_and_no_other(run, monkeypatch):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200, pane="w2:p7", tab_id="w2:t5")
    world.pane("w3:p1", pid=201, tab_id="w3:t1")
    world.pane("w1:p1", session=OTHER, pid=300)
    monkeypatch.setattr(world, "tab_label", lambda tab_id: {"w2:t5": "one", "w3:t1": "two"}.get(tab_id, "0.run"))
    said = woken(world)["message"]
    assert "tab one (pane w2:p7) and two (pane w3:p1)" in said and "the one that you keep" in said and "0.run" not in said
    assert world.typed == []


def test_a_screen_without_a_recognised_input_line_is_not_typed_into(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200, screen=["a dialog", "with a field"])
    assert woken(world)["action"] == "nothing: a draft in the input line"
    assert world.typed == []


def test_a_call_that_died_between_the_note_and_the_typing_types_once(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200)

    def die():
        raise KeyboardInterrupt

    world.before_send = die
    with pytest.raises(KeyboardInterrupt):
        roadmap_run.wake(world=world)
    record = json.loads(roadmap_run.record_path(roadmap).read_text())
    assert record["wake"]["state"] == "sending" and world.typed == []
    world.before_send = None
    assert woken(world)["action"] == "woken"  # the transcript has no token: typed now, with the same token
    assert len(world.typed) == 1 and record["wake"]["token"] in world.typed[0][1]
    assert woken(world)["action"] == "nothing: woken already"


def test_a_timeout_of_herdr_after_the_typing_is_settled_from_the_transcript(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200)
    world.send_error = "agent_prompt_stalled"
    first = woken(world)
    assert first["action"] == "typed, not confirmed" and first["send_error"] == "agent_prompt_stalled"
    world.transcript += world.typed[0][1]  # the line did arrive
    world.send_error = None
    settled = woken(world)
    assert settled["action"] == "woken" and settled["settled_from"] == "the transcript"
    assert len(world.typed) == 1
    assert woken(world)["action"] == "nothing: woken already"


def test_a_line_that_did_not_arrive_is_typed_again(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200)
    world.send_error = "agent_prompt_stalled"
    woken(world)
    world.send_error = None
    assert woken(world)["action"] == "woken"
    assert len(world.typed) == 2 and world.typed[0][1] == world.typed[1][1]


def test_a_pane_that_changed_before_the_typing_is_left_alone(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200)
    looks = iter([EMPTY, DRAFT])  # the first look is empty, the look right before the typing is not
    world.screen = lambda pane_id: next(looks)
    assert woken(world)["action"] == "nothing: the pane changed"
    assert world.typed == []


def test_another_session_in_the_pane_at_the_second_look_is_not_typed_into(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200)
    answers = iter([world.agents(), [{**world.agents()[0], "agent_session": {"value": OTHER}}]])
    world.agents = lambda: next(answers)
    assert woken(world)["action"] == "nothing: the pane changed"
    assert world.typed == []


def test_a_session_in_two_panes_gets_nothing_typed(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200)
    world.pane("w1:p2", session=SESSION, pid=201)
    two = woken(world)
    assert two["action"] == "told the user" and "tab 0.run (pane w1:p1) and 0.run (pane w1:p2)" in two["message"]
    assert world.typed == []


def test_a_woken_session_that_does_not_claim_is_reported_once_and_not_typed_to_again(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200)
    woken(world)
    world.time += roadmap_run.UNCLAIMED_SECONDS + 1
    assert "has not taken the run up" in woken(world)["message"]
    assert woken(world)["action"] == "nothing: the user was told"
    assert len(world.typed) == 1 and len(world.told) == 1


# ---- the holder's session is in no pane


def test_a_session_that_did_not_come_back_is_resumed_once_in_a_new_tab(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pane=None)
    world.pane("w1:p1", session=None, pid=400, agent=None)  # its pane came back as a shell
    assert woken(world)["action"] == "nothing: no client yet"
    world.connected = world.time - 10
    assert woken(world)["action"] == "nothing: no client yet"
    world.connected = world.time - 61
    resumed = woken(world)
    assert resumed["action"] == "resumed in a new tab" and resumed["command"] == f"claude --resume {SESSION}"
    assert world.tabs == [("0.run", str(world.cwd), "w1", f"claude --resume {SESSION}")]
    assert world.typed == []  # nothing is typed into the shell that is there
    assert woken(world)["action"] == "nothing: resumed, not there yet"
    world.pane("w1:p9", session=SESSION, pid=500)
    assert woken(world)["action"] == "woken" and world.typed[0][0] == "w1:p9"
    assert len(world.tabs) == 1 and world.told == []


def test_a_resume_that_brings_no_session_is_reported_once(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pane=None)
    world.connected = world.time - 100
    woken(world)
    world.time += roadmap_run.RESUME_SECONDS + 1
    failed = woken(world)
    assert failed["action"] == "told the user" and f"claude --resume {SESSION}" in failed["message"]
    assert woken(world)["action"] == "nothing: the user was told"
    assert len(world.tabs) == 1 and len(world.told) == 1


def test_a_session_that_the_user_ended_under_the_same_server_is_not_started_again(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    world.alive[100] = "dead"
    world.panes.clear()
    world.connected = world.time - 1000
    assert woken(world)["action"] == "nothing: ended under the same server"
    assert world.tabs == [] and world.typed == [] and world.told == []


def test_a_log_that_cannot_be_read_starts_nothing(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pane=None)
    world.connected = OSError("no such file")
    unread = woken(world)
    assert unread["action"] == "told the user" and "herdr's log cannot be read" in unread["message"]
    assert world.tabs == []


def test_records_of_another_server_are_left_alone(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200)
    world.socket = "/sock/sessions/rehearsal/herdr.sock"
    assert woken(world)["action"] == "nothing: another server"
    world.running = False
    assert woken(world)["action"] == "nothing: another server"
    assert world.typed == []


def test_a_dry_run_and_no_notify_change_nothing(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200, status="blocked")
    before = roadmap_run.record_path(roadmap).read_text()
    assert roadmap_run.wake(notify=False, world=world)["runs"][0]["action"] == "would tell the user"
    world.panes["w1:p1"]["agent_status"] = "idle"
    dry = roadmap_run.wake(dry_run=True, world=world)["runs"][0]
    assert dry["action"] == "woken" and dry["dry_run"] and dry["line"].startswith("[roadmap_run wake ")
    assert world.typed == [] and world.told == [] and roadmap_run.record_path(roadmap).read_text() == before


def test_a_record_that_is_not_this_commands_stops_only_its_own_run(run, tmp_path):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200)
    (roadmap_run.state_dir() / "aaa-broken.json").write_text("{")
    runs = roadmap_run.wake(world=world)["runs"]
    assert runs[0]["action"] == "failed" and runs[1]["action"] == "woken"


def test_the_servers_log_says_when_a_client_connected(tmp_path):
    socket = tmp_path / "herdr.sock"
    socket.write_text("")
    made = socket.stat().st_mtime
    import datetime

    def line(seconds, text):
        at = datetime.datetime.fromtimestamp(made + seconds, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")
        return f"{at}Z  INFO herdr::server::headless: {text}\n"

    log = tmp_path / "herdr-server.log"
    log.write_text(line(-500, "client connected client_id=1") + line(0, "herdr server started"))
    server = {"socket": str(socket), "socket_made": made}
    assert roadmap_run.World().client_connected(server) is None  # the only client was the server's before
    log.write_text(log.read_text() + line(3, "client connected client_id=2 cols=117"))
    assert roadmap_run.World().client_connected(server) == pytest.approx(made + 3, abs=1)
    log.unlink()
    with pytest.raises(OSError):
        roadmap_run.World().client_connected(server)


def test_a_token_is_found_however_much_the_session_wrote_after_it(tmp_path, monkeypatch):
    transcript = tmp_path / "session.jsonl"
    monkeypatch.setattr(roadmap_run.context_size, "transcript_of", lambda session: transcript)
    transcript.write_text("earlier lines\n" * 1000)
    world = roadmap_run.World()
    size = world.transcript_size(SESSION)
    with transcript.open("a") as lines:
        lines.write("[roadmap_run wake abcd1234, typed by a program]\n")
        lines.write(("x" * 1023 + "\n") * 5000)  # five megabytes of tool output after it
    assert world.transcript_has(SESSION, "abcd1234", size)
    assert not world.transcript_has(SESSION, "ffff0000", size)
    assert not world.transcript_has(SESSION, "abcd1234", transcript.stat().st_size)  # only what came after the note counts


def test_a_line_that_arrived_before_a_long_turn_is_not_typed_again(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200)
    world.transcript = "old " * 10
    world.send_error = "agent_prompt_stalled"
    woken(world)
    world.transcript += world.typed[0][1] + "tool output " * 500_000
    world.send_error = None
    assert woken(world)["settled_from"] == "the transcript" and len(world.typed) == 1


def test_a_second_copy_of_the_session_that_appears_before_the_typing_stops_it(run):
    world, roadmap = run
    roadmap_run.claim(roadmap, world=world)
    restart(world, pid=200)
    first = world.agents()
    answers = iter([first, [*first, {**first[0], "pane_id": "w1:p2"}]])
    world.agents = lambda: next(answers)
    assert woken(world)["action"] == "nothing: the pane changed"
    assert world.typed == []


def test_a_client_of_the_server_before_does_not_count(tmp_path):
    import datetime

    socket = tmp_path / "herdr.sock"
    socket.write_text("")
    made = socket.stat().st_mtime
    at = datetime.datetime.fromtimestamp(made - 1, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")
    (tmp_path / "herdr-server.log").write_text(f"{at}Z  INFO herdr::server::headless: client connected client_id=7\n")
    assert roadmap_run.World().client_connected({"socket": str(socket), "socket_made": made}) is None


def test_claim_says_whether_herdrs_server_is_the_same_as_at_the_last_claim(run, monkeypatch):
    world, roadmap = run
    assert "herdr_server" not in roadmap_run.claim(roadmap, world=world)
    assert roadmap_run.claim(roadmap, world=world)["herdr_server"].startswith("the same: ")
    restart(world, pid=200)
    again = roadmap_run.claim(roadmap, world=world)
    assert again["done"] == "taken up again after a resume" and again["herdr_server"].startswith("another one: herdr's server started again at ")
    # The orchestrator alone ended, under the same server: a fresh session in its pane takes over, and the workers did not restart.
    world.alive[200] = "dead"
    world.panes.clear()
    take_over_from(world, monkeypatch, pane="w1:p1")
    taken = roadmap_run.claim(roadmap, take_over=True, world=world)
    assert taken["done"] == "taken over" and taken["herdr_server"].startswith("the same: ")


def test_two_spellings_of_one_roadmap_are_one_run(run, tmp_path):
    world, roadmap = run
    other = roadmap.parent / roadmap.name.upper()
    if not other.exists():
        pytest.skip("this file system tells the two spellings apart")
    assert roadmap_run.resolved(str(other)) == roadmap_run.resolved(str(roadmap)) == roadmap
    assert roadmap_run.record_path(roadmap_run.resolved(str(other))) == roadmap_run.record_path(roadmap)


def test_the_command_line_prints_refusals_on_standard_error(run, capsys, monkeypatch):
    world, roadmap = run
    monkeypatch.setattr(roadmap_run, "World", lambda binary: world)
    assert roadmap_run.main(["claim", str(roadmap), "--text"]) == 0
    assert "claimed: " in capsys.readouterr().out
    assert roadmap_run.main(["check", str(roadmap)]) == 0
    assert json.loads(capsys.readouterr().out)["holder"] == "you"
    assert roadmap_run.main(["check", str(roadmap.parent / "missing.md")]) == 2
    assert "no roadmap file" in capsys.readouterr().err
    assert roadmap_run.main(["wake", "--dry-run", "--text"]) == 0
    assert "nothing: the holder is alive" in capsys.readouterr().out
