"""Асинхронный клиент Gemini API для перевода (Google AI Studio, бесплатный уровень).

Один экземпляр = одна модель = одна «полоса» воркера. Клиент не знает ни про БД,
ни про config (config требует токен бота): всё приходит параметрами.

    client = GeminiClient(api_key, "gemini-3.1-flash-lite", request_delay=4.0)
    try:
        resp = await client.translate(system_prompt, source_text)
    except DailyQuotaExceeded:   # суточная квота этой модели исчерпана: полосу остановить
    except TransientError:       # 429 по минутной квоте / 5xx / сеть, повторы исчерпаны
    except PermanentError:       # ключ, запрос или модель неверны: повтор не поможет

Клиент сам делает повторы: 429 по минутной квоте - один повтор после паузы из ответа
(или 60 с); 500/503 - до двух повторов с паузами 30 и 60 с. Встроенные повторы SDK
(HttpOptions.retry_options) не включены, иначе запросы считались бы дважды.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

from google import genai
from google.genai import errors, types

log = logging.getLogger(__name__)

RETRY_WAITS_5XX = (30, 60)
DEFAULT_RATE_WAIT = 60.0
MAX_RETRY_AFTER = 120.0
MAX_ERROR_MESSAGE = 300


class GeminiError(Exception):
    """Базовое исключение клиента."""


class DailyQuotaExceeded(GeminiError):
    """Суточная квота модели исчерпана: эту полосу нужно остановить до сброса."""


class TransientError(GeminiError):
    """Временный сбой (429 по минутной квоте, 5xx, сеть), повторы исчерпаны.
    Не считается неудачей перевода"""


class PermanentError(GeminiError):
    """Запрос отвергнут (400, 401, 403, 404...): повтор не поможет, нужно чинить
    ключ, имя модели или параметры."""


@dataclass(frozen=True)
class GeminiResponse:
    text: str
    finish_reason: str | None
    prompt_tokens: int | None
    output_tokens: int | None
    thoughts_tokens: int | None
    elapsed: float

    @property
    def complete(self) -> bool:
        """Ответ закончился штатно (не обрезан по длине и не заблокирован)."""
        return self.finish_reason in (None, "STOP")


def parse_retry(exc: errors.APIError) -> tuple[float | None, bool]:
    """(через сколько секунд повторять или None, суточная ли это квота)."""
    text = f"{exc} {getattr(exc, 'details', '')}"
    compact = re.sub(r"[\s_]", "", text).lower()
    daily = "perday" in compact
    m = re.search(r"retry(?:Delay|\s+in)\D{0,8}(\d+(?:\.\d+)?)\s*s", text, re.I)
    return (float(m.group(1)) if m else None), daily


def _short(exc: errors.APIError) -> str:
    return f"{exc.code} {exc.status}: {str(exc.message)[:MAX_ERROR_MESSAGE]}"


class GeminiClient:
    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        request_delay: float = 4.0,
        max_tokens: int = 16384,
        timeout_seconds: float = 240,
        client: genai.Client | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.model = model
        self.request_delay = request_delay
        self.max_tokens = max_tokens
        self.requests_made = 0  # все обращения к API, включая повторы (идут в суточную квоту)
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._last_request = float("-inf")
        self._client = client or genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=int(timeout_seconds * 1000)),  # мс
        )

    async def _wait_for_slot(self) -> None:
        """Выдерживает паузу request_delay между началами запросов."""
        async with self._lock:
            wait = self._last_request + self.request_delay - time.monotonic()
            if wait > 0:
                await self._sleep(wait)
            self._last_request = time.monotonic()

    async def translate(self, system: str, user: str) -> GeminiResponse:
        config = types.GenerateContentConfig(
            temperature=0,
            max_output_tokens=self.max_tokens,
            system_instruction=system,
        )
        rate_retried = False
        server_retries = 0
        while True:
            await self._wait_for_slot()
            self.requests_made += 1
            t0 = time.monotonic()
            try:
                resp = await self._client.aio.models.generate_content(
                    model=self.model, contents=user, config=config
                )
            except errors.APIError as exc:
                if exc.code == 429:
                    retry_after, daily = parse_retry(exc)
                    if daily or (
                        retry_after is not None and retry_after > MAX_RETRY_AFTER
                    ):
                        raise DailyQuotaExceeded(_short(exc)) from exc
                    if rate_retried:
                        raise TransientError(f"429 again: {_short(exc)}") from exc
                    rate_retried = True
                    wait = retry_after + 1 if retry_after is not None else DEFAULT_RATE_WAIT
                    log.warning("%s: 429, waiting %.0fs and retrying once", self.model, wait)
                    await self._sleep(wait)
                    continue
                if exc.code is not None and exc.code >= 500:
                    if server_retries >= len(RETRY_WAITS_5XX):
                        raise TransientError(_short(exc)) from exc
                    wait = RETRY_WAITS_5XX[server_retries]
                    server_retries += 1
                    log.warning("%s: %s, waiting %ss and retrying", self.model, exc.code, wait)
                    await self._sleep(wait)
                    continue
                raise PermanentError(_short(exc)) from exc
            except Exception as exc:  # сеть, таймаут и т.п.
                raise TransientError(f"network: {exc!r}"[:MAX_ERROR_MESSAGE]) from exc

            return self._to_response(resp, round(time.monotonic() - t0, 1))

    @staticmethod
    def _to_response(resp, elapsed: float) -> GeminiResponse:
        cand = resp.candidates[0] if resp.candidates else None
        if cand is None:
            finish = "NO_CANDIDATES"
        else:
            fr = getattr(cand, "finish_reason", None)
            finish = getattr(fr, "name", str(fr)) if fr else None
        usage = resp.usage_metadata
        return GeminiResponse(
            text=resp.text or "",
            finish_reason=finish,
            prompt_tokens=getattr(usage, "prompt_token_count", None),
            output_tokens=getattr(usage, "candidates_token_count", None),
            thoughts_tokens=getattr(usage, "thoughts_token_count", None),
            elapsed=elapsed,
        )

    async def aclose(self) -> None:
        """Закрывает HTTP-соединения (вызывать при остановке воркера)."""
        try:
            await self._client.aio.aclose()
        except Exception:  # закрытие не должно ронять остановку
            log.debug("aclose failed", exc_info=True)