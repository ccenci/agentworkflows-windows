"""Tests for stage state-machine helpers."""

from __future__ import annotations

from runner.stages import EventCriterionState, _expand_event_sources


def test_event_criterion_satisfied_when_all_sources_seen():
    s = EventCriterionState(type="STAGE_COMPLETE", sources_required=["a", "b"])
    assert not s.satisfied
    s.sources_seen.add("a")
    assert not s.satisfied
    s.sources_seen.add("b")
    assert s.satisfied


def test_event_criterion_count_based():
    s = EventCriterionState(type="REVIEW_DONE", sources_required=[], count_required=3)
    assert not s.satisfied
    s.count_seen = 3
    assert s.satisfied


def test_expand_event_sources_handles_string_and_list():
    assert _expand_event_sources({"type": "X", "source": "a"}) == ["a"]
    assert _expand_event_sources({"type": "X", "source": ["a", "b"]}) == ["a", "b"]
    assert _expand_event_sources({"type": "X"}) == []
