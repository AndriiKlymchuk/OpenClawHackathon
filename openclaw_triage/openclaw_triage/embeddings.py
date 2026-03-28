from __future__ import annotations

import json
import urllib.error
import urllib.request


OPENAI_URL = "https://api.openai.com/v1/embeddings"


def embed_texts(api_key: str, model: str, texts: list[str]) -> list[list[float]]:
    payload = {"model": model, "input": texts}
    request = urllib.request.Request(
        OPENAI_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=180) as response:
        body = json.loads(response.read().decode("utf-8"))
    data = body.get("data") or []
    if len(data) != len(texts):
        raise SystemExit(f"Expected {len(texts)} embeddings, got {len(data)}")
    return [entry["embedding"] for entry in data]


def embed_single_text(api_key: str, model: str, text: str) -> list[float]:
    try:
        return embed_texts(api_key, model, [text])[0]
    except urllib.error.HTTPError as exc:  # pragma: no cover - network dependent
        body = exc.read().decode("utf-8", errors="replace")[:400]
        raise SystemExit(f"OpenAI embeddings request failed: {exc.code} {body}") from exc

