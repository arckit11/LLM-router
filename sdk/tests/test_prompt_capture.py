"""Prompt capture by ``@observe``."""

import asyncio
import json

import pytest

from llmobs import observe


def test_single_positional_string_is_recorded_verbatim(events):
    @observe()
    def summarise(text):
        return "ok"

    summarise("a long document")

    assert events[0].prompt == "a long document"


def test_multiple_arguments_are_recorded_by_name(events):
    @observe()
    def answer(context, question="?"):
        return "ok"

    answer("some context", question="why")

    assert json.loads(events[0].prompt) == {"context": "some context", "question": "why"}


@pytest.mark.parametrize("positional", [True, False])
def test_messages_argument_wins(events, positional):
    messages = [{"role": "user", "content": "hi"}]

    @observe()
    def chat(messages, temperature=0):
        return "ok"

    if positional:
        chat(messages, 1)
    else:
        chat(messages=messages, temperature=1)

    assert json.loads(events[0].prompt) == messages


def test_prompt_is_captured_before_the_function_mutates_it(events):
    @observe()
    def chat(messages):
        messages.append({"role": "assistant", "content": "reply"})

    chat([{"role": "user", "content": "hi"}])

    assert "reply" not in events[0].prompt


def test_secrets_objects_and_self_are_not_recorded(events):
    class Client:
        def __repr__(self):
            return "Client(key=sk-leak)"

    class Bot:
        @observe()
        def ask(self, client, question, api_key, options):
            return "ok"

    Bot().ask(Client(), "why", "sk-leak", {"auth_token": "sk-leak", "max_tokens": 5})

    assert "sk-leak" not in events[0].prompt
    assert json.loads(events[0].prompt) == {
        "client": "<Client>",
        "question": "why",
        "api_key": "[redacted]",
        "options": {"auth_token": "[redacted]", "max_tokens": 5},
    }


def test_async_function(events):
    @observe()
    async def ask(question):
        return "ok"

    asyncio.run(ask("why"))

    assert events[0].prompt == "why"


def test_no_arguments_gives_empty_prompt(events):
    @observe()
    def ping():
        return "ok"

    ping()

    assert events[0].prompt == ""


def test_failed_call_still_records_the_prompt(events):
    @observe()
    def boom(question):
        raise RuntimeError("nope")

    with pytest.raises(RuntimeError):
        boom("why")

    assert events[0].prompt == "why"
    assert events[0].error == "RuntimeError: nope"
