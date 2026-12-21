"""Asking a model, recording what was asked, and replaying it without a credential.

An offline build step that calls a model (the OpsMem seed memory, ``scripts/build_opsmem_seed.py``)
records every exchange, so the build can be repeated and tested without a credential or a network
route.

An ``Ask`` is one callable: a model call in, an answer out. Three of them exist. The live one sends
the call; the recording one wraps it and writes the exchange down; the replaying one reads the
exchange back and never touches the network.

Every request is keyed by the hash of its own content, so editing a prompt invalidates its recording
loudly instead of replaying a stale answer to a question nobody asks any more.
"""

import hashlib
import json
import logging
import urllib.error
from collections.abc import Callable
from pathlib import Path

from harness.providers import ModelAnswer, ModelCall, ProviderSettings, answer_from, request_for
from harness.proxy import post_json

logger = logging.getLogger("marathon.scripts.transcript")


class ModelCallFailed(Exception):
    """The model was unreachable, or answered something that is not JSON."""


class TranscriptError(Exception):
    """A recorded exchange was asked for and is not there, or cannot be read.

    This never falls back to the network. A replay that quietly went live would depend on a
    credential, and would let an edited prompt pass by asking the model again.
    """


Ask = Callable[[ModelCall], ModelAnswer]
"""One model exchange. Callers are written against this and never against a provider."""


def request_key(settings: ProviderSettings, call: ModelCall, prompt_version: str) -> str:
    """A content address for one exchange.

    The prompt version is part of the key even though the prompt text already is, because a version
    bump must invalidate every recording it touched whether or not the wording moved. It is stored
    under the field name ``rubric``, which the first recordings used; renaming the field would change
    every key and orphan every recording already made.
    """
    body, _ = request_for(settings, call)
    material = json.dumps(
        {"model": settings.qualified_model, "rubric": prompt_version, "body": body},
        sort_keys=True,
    )
    return hashlib.sha256(material.encode()).hexdigest()[:32]


def live_ask(settings: ProviderSettings) -> Ask:
    """Reach the pinned model. The only Ask that opens a socket."""

    def ask(call: ModelCall) -> ModelAnswer:
        try:
            payload = post_json(settings, call)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ModelCallFailed(f"the model could not be reached: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise ModelCallFailed(f"the model answered something that is not JSON: {exc}") from exc
        return answer_from(settings.provider.wire, payload)

    return ask


def recording_ask(inner: Ask, settings: ProviderSettings, prompt_version: str, directory: Path) -> Ask:
    """Wrap an Ask so every exchange is written down, request included.

    The request is stored beside the answer so a reader can see what the model was actually asked,
    rather than trusting that it was asked the right thing.
    """
    directory.mkdir(parents=True, exist_ok=True)

    def ask(call: ModelCall) -> ModelAnswer:
        answer = inner(call)
        body, _ = request_for(settings, call)
        key = request_key(settings, call, prompt_version)
        payload = {
            "model": settings.qualified_model,
            "rubric": prompt_version,
            "request": body,
            "response": {
                "text": answer.text,
                "tokens_in": answer.tokens_in,
                "tokens_out": answer.tokens_out,
                "stop_reason": answer.stop_reason,
            },
        }
        (directory / f"{key}.json").write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        logger.info("recorded exchange %s", key)
        return answer

    return ask


def replaying_ask(settings: ProviderSettings, prompt_version: str, directory: Path) -> Ask:
    """Answer from recorded exchanges alone.

    A key with no recording raises rather than falling through to the network. That is what lets a
    replay run on a host with no credential and no route out, and what makes an edited prompt fail
    loudly instead of silently reusing an answer to the old one.
    """

    def ask(call: ModelCall) -> ModelAnswer:
        key = request_key(settings, call, prompt_version)
        path = directory / f"{key}.json"
        if not path.is_file():
            raise TranscriptError(
                f"no recorded exchange {key} in {directory}; "
                "the prompt or its version changed, so re-record rather than replaying a stale answer"
            )
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            response = payload["response"]
            return ModelAnswer(
                text=response["text"],
                tokens_in=int(response["tokens_in"]),
                tokens_out=int(response["tokens_out"]),
                stop_reason=response.get("stop_reason"),
            )
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise TranscriptError(f"recorded exchange {path} is unreadable: {exc}") from exc

    return ask
