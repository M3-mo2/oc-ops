from pathlib import Path

from ocops.events import STEP_FINISH, STEP_START, TEXT, parse_line

FIX = Path(__file__).parent / "fixtures" / "ndjson_probe_1_19_6.jsonl"


def test_parse_fixture():
    kinds = [parse_line(l).kind for l in FIX.read_text().splitlines() if l.strip()]
    assert kinds == [STEP_START, TEXT, STEP_FINISH]


def test_session_id_and_text():
    evs = [parse_line(l) for l in FIX.read_text().splitlines() if l.strip()]
    assert evs[0].session_id == "ses_d73decc31ffer3BthTWnG1ndL6"
    assert evs[1].text == "OK"
    assert evs[2].cost == 0.0 and evs[2].tokens["total"] == 7369


def test_garbage_never_raises():
    assert parse_line("not json") is not None
    assert parse_line("") is None
