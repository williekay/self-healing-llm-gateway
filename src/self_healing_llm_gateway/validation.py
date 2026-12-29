"""Chat-completion request validation.

Runs before any provider is touched, so a malformed request never burns a
provider attempt or trips a circuit breaker. Unknown fields are reported
as warnings rather than rejected, matching how OpenAI-compatible clients
send extra metadata.
"""
from __future__ import annotations
from .errors import ValidationError

ROLES = {"system", "user", "assistant", "tool"}
KNOWN_FIELDS = {"model", "messages", "temperature", "max_tokens", "top_p",
                "stream", "stop", "presence_penalty", "frequency_penalty", "user"}
MAX_MESSAGES = 50
MAX_CONTENT_CHARS = 20000

def validate_chat_request(body) -> list[str]:
    """Return warnings; raise ValidationError on anything unusable."""
    if not isinstance(body, dict):
        raise ValidationError("request body must be a JSON object")
    warnings = [f"unknown field: {k}" for k in sorted(set(body) - KNOWN_FIELDS)]
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise ValidationError("'messages' must be a non-empty list")
    if len(messages) > MAX_MESSAGES:
        raise ValidationError(f"at most {MAX_MESSAGES} messages per request")
    for i, message in enumerate(messages):
        if not isinstance(message, dict):
            raise ValidationError(f"messages[{i}] must be an object")
        if message.get("role") not in ROLES:
            raise ValidationError(f"messages[{i}].role must be one of {sorted(ROLES)}")
        content = message.get("content")
        if isinstance(content, str):
            if not content.strip():
                raise ValidationError(f"messages[{i}].content must not be empty")
            if len(content) > MAX_CONTENT_CHARS:
                raise ValidationError(f"messages[{i}].content exceeds {MAX_CONTENT_CHARS} characters")
        elif isinstance(content, list):
            if not content or any(not isinstance(p, dict) or p.get("type") != "text"
                                  or not isinstance(p.get("text"), str) for p in content):
                raise ValidationError(f"messages[{i}].content parts must be text parts")
        else:
            raise ValidationError(f"messages[{i}].content must be a string or text parts")
    model = body.get("model", "auto")
    if not isinstance(model, str) or not model.strip() or len(model) > 128:
        raise ValidationError("'model' must be a short non-empty string")
    temperature = body.get("temperature")
    if temperature is not None and (not isinstance(temperature, (int, float))
                                    or isinstance(temperature, bool)
                                    or not (0 <= temperature <= 2)):
        raise ValidationError("'temperature' must be a number between 0 and 2")
    max_tokens = body.get("max_tokens")
    if max_tokens is not None and (not isinstance(max_tokens, int)
                                   or isinstance(max_tokens, bool)
                                   or not (1 <= max_tokens <= 8192)):
        raise ValidationError("'max_tokens' must be an integer between 1 and 8192")
    top_p = body.get("top_p")
    if top_p is not None and (not isinstance(top_p, (int, float)) or not (0 < top_p <= 1)):
        raise ValidationError("'top_p' must be a number in (0, 1]")
    if body.get("stream"):
        raise ValidationError("streaming is not supported by this gateway", code="streaming_unsupported")
    return warnings
