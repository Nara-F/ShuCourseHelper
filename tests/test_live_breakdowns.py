from unittest.mock import Mock

import pytest

from shucoursehelper.api import HelperAPI
from shucoursehelper.storage import CourseStorage


class _Clock:
    def __init__(self):
        self.now = 0.0
        self.waits = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


def _candidate(jxb_id, **fields):
    return {"jxb_id": jxb_id, "kch_id": "K1", "slots": [], **fields}


def test_live_breakdowns_keep_base_rows_and_space_request_starts(tmp_path, monkeypatch):
    api = HelperAPI(CourseStorage(tmp_path / "courses.sqlite"))
    api.bridge = Mock()
    clock = _Clock()
    monkeypatch.setattr("shucoursehelper.api.time", clock)
    calls = []

    def fetch(kch_id, jxb_id):
        calls.append((jxb_id, clock.now))
        assert kch_id == "K1"
        if jxb_id == "SLOW":
            clock.now += 0.9
        elif jxb_id == "FAILED":
            raise RuntimeError("HTTP 500")
        elif jxb_id == "LIMIT":
            raise RuntimeError("HTTP 429")
        return {"total_real": 18, "plan_count": 18}

    api.bridge.fetch_breakdown.side_effect = fetch
    candidates = [
        _candidate("SLOW", manual_preset=True),
        _candidate("FAILED", breakdown={"total_real": 10}, probability={"p_percent": 70}),
        _candidate("SLOW", capacity=9, slots=[{"day": 1}]),
        _candidate("NEXT"),
        _candidate("LIMIT"),
        _candidate("NOT_STARTED"),
        _candidate("MANUAL_A"),
    ]

    result = api.fetch_live_search_breakdowns(candidates, delay_ms=350)

    assert result["ok"] and result["partial"]
    assert "2 / 5" in result["warning"]
    assert [name for name, _ in calls] == ["SLOW", "FAILED", "NEXT", "LIMIT"]
    assert [start for _, start in calls] == pytest.approx([0, 0.9, 1.25, 1.6])
    assert clock.waits == pytest.approx([0.35, 0.35])
    enriched = result["candidates"]
    assert [item["jxb_id"] for item in enriched] == [item["jxb_id"] for item in candidates]
    assert enriched[0]["probability"]["p_percent"] == 100
    assert enriched[1] == candidates[1]
    assert enriched[2]["probability"]["p_percent"] == 50
    assert enriched[2]["slots"] == candidates[2]["slots"]
    assert enriched[4:] == candidates[4:]


@pytest.mark.parametrize("network_timeout", [False, True])
def test_live_breakdowns_stop_starting_requests_when_deadline_is_reached(tmp_path, monkeypatch, network_timeout):
    api = HelperAPI(CourseStorage(tmp_path / "courses.sqlite"))
    api.bridge = Mock()
    clock = _Clock()
    monkeypatch.setattr("shucoursehelper.api.time", clock)

    def fetch(_kch_id, _jxb_id):
        if network_timeout:
            raise RuntimeError("教务人数明细请求超时")
        clock.now += 13
        return {"total_real": 18}

    api.bridge.fetch_breakdown.side_effect = fetch
    candidates = [_candidate("FIRST"), _candidate("SECOND")]

    result = api.fetch_live_search_breakdowns(candidates)

    api.bridge.fetch_breakdown.assert_called_once_with("K1", "FIRST")
    assert result["partial"]
    assert result["candidates"][1] == candidates[1]
    assert ("响应超时" if network_timeout else "时间上限") in result["warning"]
