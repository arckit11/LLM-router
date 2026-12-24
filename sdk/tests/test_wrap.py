"""Wrapped OpenAI and Anthropic clients, against a local fake API."""

import asyncio
import json

import pytest

import fake_llm
from llmobs import instrument, observe, wrap

openai = pytest.importorskip("openai")
anthropic = pytest.importorskip("anthropic")

ASK = [{"role": "user", "content": "hi"}]
OPENAI_COST = (600 * 0.15 + 400 * 0.075 + 200 * 0.60) / 1e6
ANTHROPIC_COST = (600 * 2 + 400 * 0.10 + 200 * 10) / 1e6


@pytest.fixture(scope="module")
def url():
    server, url = fake_llm.serve()
    yield url
    server.shutdown()


@pytest.fixture
def oai(url):
    return wrap(openai.OpenAI(api_key="test", base_url=url + "/v1", max_retries=0))


@pytest.fixture
def ant(url):
    return wrap(anthropic.Anthropic(api_key="test", base_url=url, max_retries=0))


def async_openai(url):
    return wrap(openai.AsyncOpenAI(api_key="test", base_url=url + "/v1", max_retries=0))


def async_anthropic(url):
    return wrap(anthropic.AsyncAnthropic(api_key="test", base_url=url, max_retries=0))


def check(event, cost, response="Hello there"):
    assert event.response == response
    assert (event.tokens_in, event.tokens_out, event.cached_tokens) == (1000, 200, 400)
    assert event.cost_usd == pytest.approx(cost)
    assert event.kind == "llm" and event.error is None


def test_openai_chat(events, oai):
    result = oai.chat.completions.create(
        model="gpt-4o-mini", messages=[{"role": "system", "content": "be brief"}, *ASK])

    assert result.choices[0].message.content == "Hello there"
    check(events[0], OPENAI_COST)
    assert json.loads(events[0].prompt)[0] == {"role": "system", "content": "be brief"}
    assert events[0].name == "openai.chat"


def test_openai_responses_keeps_instructions(events, oai):
    oai.responses.create(model="gpt-4o-mini", instructions="be brief", input="hi")

    check(events[0], OPENAI_COST)
    assert json.loads(events[0].prompt) == [
        {"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]


def test_openai_stream_is_recorded_after_it_ends(events, oai):
    stream = oai.chat.completions.create(
        model="gpt-4o-mini", messages=ASK, stream=True,
        stream_options={"include_usage": True})
    assert events == []

    assert len(list(stream)) == 3  # the usage chunk the caller asked for is kept
    check(events[0], OPENAI_COST)
    assert len(events) == 1


def test_usage_is_requested_from_openai_and_hidden_from_the_caller(events, oai, monkeypatch):
    monkeypatch.setattr(instrument, "_is_openai_api", lambda client: True)

    seen = [c.choices[0].delta.content for c in oai.chat.completions.create(
        model="gpt-4o-mini", messages=ASK, stream=True)]

    assert seen == ["Hello", " there"]
    check(events[0], OPENAI_COST)


def test_stream_abandoned_inside_with_is_still_recorded(events, oai):
    with oai.chat.completions.create(model="gpt-4o-mini", messages=ASK, stream=True) as stream:
        next(iter(stream))

    assert (events[0].response, len(events)) == ("Hello", 1)


def test_async_openai(events, url):
    async def main():
        client = async_openai(url)
        await client.chat.completions.create(model="gpt-4o-mini", messages=ASK)
        stream = await client.chat.completions.create(
            model="gpt-4o-mini", messages=ASK, stream=True,
            stream_options={"include_usage": True})
        return [chunk async for chunk in stream]

    assert len(asyncio.run(main())) == 3
    for event in events:
        check(event, OPENAI_COST)
    assert len(events) == 2


def test_anthropic(events, ant):
    ant.messages.create(model="claude-sonnet-5-6", max_tokens=10,
                        system="be brief", messages=ASK)

    check(events[0], ANTHROPIC_COST)  # text found after the thinking block
    assert json.loads(events[0].prompt)[0] == {"role": "system", "content": "be brief"}


def test_anthropic_raw_stream(events, ant):
    list(ant.messages.create(model="claude-sonnet-5-6", max_tokens=10,
                             messages=ASK, stream=True))

    check(events[0], ANTHROPIC_COST)


def test_anthropic_stream_helper(events, ant):
    with ant.messages.stream(model="claude-sonnet-5-6", max_tokens=10, messages=ASK) as s:
        assert "".join(s.text_stream) == "Hello there"

    check(events[0], ANTHROPIC_COST)
    assert len(events) == 1


def test_async_anthropic(events, url):
    async def main():
        client = async_anthropic(url)
        await client.messages.create(model="claude-sonnet-5-6", max_tokens=10, messages=ASK)
        async with client.messages.stream(
                model="claude-sonnet-5-6", max_tokens=10, messages=ASK) as stream:
            await stream.get_final_message()

    asyncio.run(main())

    assert len(events) == 2
    for event in events:
        check(event, ANTHROPIC_COST)


def test_raw_response_is_read(events, oai):
    raw = oai.chat.completions.with_raw_response.create(model="gpt-4o-mini", messages=ASK)

    assert raw.parse().choices[0].message.content == "Hello there"
    check(events[0], OPENAI_COST)


def test_api_error_is_recorded_and_raised(events, oai):
    with pytest.raises(openai.BadRequestError):
        oai.chat.completions.create(model="boom", messages=ASK)

    assert events[0].model == "boom" and events[0].error.startswith("BadRequestError")


def test_inside_observe_is_a_child_and_billed_once(events, oai):
    @observe()
    def answer(question):
        return oai.chat.completions.create(model="gpt-4o-mini", messages=ASK)

    answer("why")
    child, parent = events

    assert child.parent_span_id == parent.span_id and child.trace_id == parent.trace_id
    assert (parent.kind, parent.cost_usd) == ("span", 0)


def test_wrapping_twice_records_once(events, oai):
    wrap(oai).chat.completions.create(model="gpt-4o-mini", messages=ASK)

    assert len(events) == 1


def test_wrap_refuses_other_objects():
    with pytest.raises(TypeError):
        wrap(object())
