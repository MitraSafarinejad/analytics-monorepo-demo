import time
from typing import Any
from google import genai
from google.genai import types

from app.config import settings


class GeminiConfigError(RuntimeError):
    """Raised when Gemini API credentials are missing or invalid."""


class GeminiService:
    def __init__(self, api_key: str | None = None, model: str | None = None):
        self.api_key = (api_key if api_key is not None else settings.gemini_api_key).strip()
        self.model = (model if model is not None else settings.gemini_model).strip()
        self._client: genai.Client | None = None

    def _get_client(self) -> genai.Client:
        if not self.api_key or self.api_key == "your_gemini_api_key_here":
            raise GeminiConfigError(
                "GEMINI_API_KEY is not configured. Set a valid key in your .env file."
            )
        if self._client is None:
            self._client = genai.Client(api_key=self.api_key)
        return self._client

    def generate(
        self,
        contents: list[Any],
        system_instruction: str,
        tools: list[types.Tool] | None = None,
        temperature: float = 0.15,
        disable_tool_calls: bool = False,
    ) -> Any:
        client = self._get_client()
        config_kwargs: dict[str, Any] = {
            "system_instruction": system_instruction,
            "temperature": temperature,
        }
        if tools:
            config_kwargs["tools"] = tools
            if disable_tool_calls:
                config_kwargs["tool_config"] = types.ToolConfig(
                    function_calling_config=types.FunctionCallingConfig(mode="NONE")
                )

        config = types.GenerateContentConfig(**config_kwargs)
        t0 = time.perf_counter()
        print(f"[Gemini] Calling {self.model} (turns={len(contents)})...", flush=True)
        resp = client.models.generate_content(
            model=self.model,
            contents=contents,
            config=config,
        )
        elapsed = round(time.perf_counter() - t0, 2)
        calls = [fc.name for fc in (getattr(resp, "function_calls", None) or [])]
        print(f"[Gemini] Done in {elapsed}s | tool_calls={calls}", flush=True)
        return resp

    @staticmethod
    def extract_usage(response: Any) -> dict[str, int] | None:
        meta = getattr(response, "usage_metadata", None)
        if meta is None:
            return None

        prompt_tokens = getattr(meta, "prompt_token_count", None)
        candidates_tokens = getattr(meta, "candidates_token_count", None)
        total_tokens = getattr(meta, "total_token_count", None)

        if prompt_tokens is None and candidates_tokens is None and total_tokens is None:
            return None

        return {
            "prompt_tokens": int(prompt_tokens) if prompt_tokens is not None else 0,
            "candidates_tokens": int(candidates_tokens) if candidates_tokens is not None else 0,
            "total_tokens": int(total_tokens) if total_tokens is not None else 0,
        }