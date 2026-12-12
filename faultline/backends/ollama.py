import json
import re

import httpx


def installed_model(endpoint: str, transport: httpx.BaseTransport | None = None) -> str | None:
    url = endpoint.removesuffix("/v1/chat/completions") + "/api/tags"
    try:
        with httpx.Client(timeout=0.4, follow_redirects=False, trust_env=False, transport=transport) as client:
            with client.stream("GET", url) as response:
                response.raise_for_status()
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > 65536:
                        return None
        for model in json.loads(body).get("models", ()):
            name = model.get("model") or model.get("name")
            if (isinstance(name, str) and re.fullmatch(r"[\w./:-]{1,150}", name)
                    and not re.search(r"[:-]cloud(?:[:/]|$)", name, re.I)
                    and not (model.get("remote_host") or model.get("remote_model"))):
                return name
    except (httpx.HTTPError, AttributeError, ValueError, TypeError, RecursionError):
        pass
    return None
