"""Which calls share a trace, who is whose child, and what gets billed."""

import asyncio
from types import SimpleNamespace as NS

import pytest

from llmobs import ObsClient, observe, score, trace
from llmobs.decorator import DEFAULT_TAGS


def reply(model="gpt-4o", tokens_in=1000, tokens_out=100):
    return NS(model=model, usage=NS(prompt_tokens=tokens_in, completion_tokens=tokens_out),
              choices=[NS(message=NS(content="ok"))])


@observe()
def model_call(**kwargs):
    return reply(**kwargs)


def test_unrelated_calls_get_their_own_traces(events):
    model_call()
    model_call()

    assert events[0].trace_id != events[1].trace_id


def test_nested_calls_form_one_tree(events):
    @observe()
    def pipeline():
        model_call()
        model_call(model="gpt-4o-mini")
        return "done"

    pipeline()
    first, second, root = events

    assert {first.trace_id, second.trace_id} == {root.trace_id}
    assert first.parent_span_id == second.parent_span_id == root.span_id
    assert root.parent_span_id is None
    assert (root.kind, root.cost_usd, root.tokens_in) == ("span", 0, 0)
    assert first.kind == "llm" and first.cost_usd > 0


@pytest.mark.parametrize("depth", [1, 3])
def test_returning_a_childs_response_does_not_bill_it_twice(events, depth):
    call = model_call
    for _ in range(depth):
        def outer(inner=call):
            return inner()
        call = observe()(outer)

    call()

    assert [e.kind for e in events] == ["llm"] + ["span"] * depth
    assert sum(e.tokens_in for e in events) == 1000


def test_parent_that_also_calls_a_model_itself_is_still_billed(events):
    @observe()
    def pipeline():
        model_call(model="gpt-4o-mini", tokens_in=5)
        return reply()

    pipeline()

    assert [e.kind for e in events] == ["llm", "llm"]


def test_trace_block_groups_siblings_and_session_reaches_children(events):
    @observe(session_id="s1")
    def pipeline():
        model_call()

    with trace() as t:
        pipeline()
        model_call()

    child, parent, sibling = events
    assert {child.trace_id, parent.trace_id, sibling.trace_id} == {t.trace_id}
    assert child.session_id == "s1" and sibling.session_id is None
    assert sibling.parent_span_id is None


def test_concurrent_async_calls_stay_in_their_own_branch(events):
    @observe()
    async def leaf():
        await asyncio.sleep(0.01)
        return reply()

    @observe()
    async def branch():
        await asyncio.gather(leaf(), leaf())

    async def main():
        await asyncio.gather(branch(), branch())

    asyncio.run(main())

    parents = {e.span_id: e for e in events if e.name == "branch"}
    for event in events:
        if event.name == "leaf":
            assert parents[event.parent_span_id].trace_id == event.trace_id


def test_generator_is_recorded_when_consumed(events):
    @observe()
    def stream(question):
        yield "Hel"
        model_call()
        yield "lo"

    iterator = stream("why")
    assert events == []
    assert list(iterator) == ["Hel", "lo"]

    child, parent = events
    assert (parent.prompt, parent.response) == ("why", "Hello")
    assert child.parent_span_id == parent.span_id


def test_async_generator(events):
    @observe()
    async def stream():
        yield "a"
        yield "b"

    async def main():
        return [item async for item in stream()]

    assert asyncio.run(main()) == ["a", "b"]
    assert events[0].response == "ab"


def test_default_tags_are_applied(events):
    ObsClient(default_tags={"env": "prod"})
    try:
        model_call()
    finally:
        DEFAULT_TAGS.clear()

    assert events[0].tags == {"env": "prod"}


def test_score_attaches_to_the_current_trace(events):
    with trace() as t:
        assert score("helpful", True, comment="yes")

    assert (events[0].trace_id, events[0].value, events[0].type) == (t.trace_id, 1.0, "score")


def test_score_without_a_trace_or_a_number_is_refused(events):
    assert not score("helpful", 1)
    assert not score("helpful", float("nan"), trace_id="abc")
    assert events == []
