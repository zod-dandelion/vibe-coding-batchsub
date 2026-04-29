"""OpenAI 兼容翻译客户端。"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Sequence

logger = logging.getLogger(__name__)

_ARRAY_FALLBACK_KEYS = ("translations", "lines", "items", "results", "data", "outputs")
_ITEM_TEXT_KEYS = (
    "translation",
    "translated",
    "text",
    "content",
    "line",
    "output",
    "result",
    "value",
    "message",
)
_ITEM_INDEX_KEYS = ("index", "idx", "id", "line_index", "line_no", "position")


def estimate_text_tokens(text: str) -> int:
    """粗略估算 token 数。"""

    return max(1, len((text or "").strip()) // 4)


@dataclass
class LLMClientConfig:
    """LLM 客户端配置。"""

    base_url: str
    model: str
    api_key: str
    api_key_env: str
    request_timeout_sec: int
    max_retries: int
    backoff_base_sec: float
    backoff_max_sec: float


class OpenAICompatibleClient:
    """基于 OpenAI 兼容接口的翻译客户端。"""

    def __init__(
        self,
        config: LLMClientConfig,
        *,
        transport: Any | None = None,
        sleep_func: Callable[[float], None] = time.sleep,
    ) -> None:
        self._config = config
        self._sleep = sleep_func
        self._transport = transport
        self._json_response_format_supported: bool | None = None

        if self._transport is None:
            try:
                from openai import OpenAI
            except ImportError as exc:
                raise RuntimeError("缺少依赖 openai，无法执行字幕翻译") from exc

            api_key = self._resolve_api_key(config.api_key, config.api_key_env)
            if not api_key:
                raise RuntimeError(
                    f"未配置翻译 API Key，请设置 subtitle_tools.translation.api_key "
                    f"或环境变量 {config.api_key_env}"
                )

            self._transport = OpenAI(
                api_key=api_key,
                base_url=config.base_url,
                timeout=config.request_timeout_sec,
            )

    @staticmethod
    def _resolve_api_key(api_key: str, api_key_env: str) -> str:
        # 优先显式配置，避免被旧环境变量误覆盖。
        explicit = (api_key or "").strip()
        if explicit:
            return explicit

        env_name = (api_key_env or "").strip()
        if env_name:
            return os.environ.get(env_name, "").strip()
        return ""

    def translate_lines(
        self,
        lines: Sequence[str],
        *,
        target_lang: str,
        stop_requested: Callable[[], bool] | None = None,
    ) -> list[str]:
        """翻译一批文本，返回等长翻译结果。"""

        source_lines = [str(line or "") for line in lines]
        if not source_lines:
            return []

        payload = self._build_messages(source_lines, target_lang)
        raw = self._call_with_retry(payload, stop_requested=stop_requested)
        return self._parse_array_items(raw, key="translations", expected_count=len(source_lines))

    def align_lines(
        self,
        lines: Sequence[str],
        *,
        stop_requested: Callable[[], bool] | None = None,
    ) -> list[str]:
        """对字幕文本进行断句/标点精修，不改变语言。"""

        source_lines = [str(line or "") for line in lines]
        if not source_lines:
            return []

        payload = self._build_align_messages(source_lines)
        raw = self._call_with_retry(payload, stop_requested=stop_requested)
        return self._parse_array_items(raw, key="lines", expected_count=len(source_lines))

    def _build_messages(self, lines: Sequence[str], target_lang: str) -> list[dict[str, str]]:
        prompt = {
            "target_lang": target_lang,
            "lines": list(lines),
            "output_format": {"translations": ["逐条对应翻译文本"]},
            "requirements": [
                "严格保持数组长度与输入一致",
                "禁止合并、拆分、重排任意条目",
                "空文本条目也必须返回空字符串",
                "仅翻译，不解释",
                "输出必须是 JSON 对象，不要 markdown 代码块",
            ],
        }
        return [
            {
                "role": "system",
                "content": "你是字幕翻译助手，只返回 JSON。",
            },
            {
                "role": "user",
                "content": json.dumps(prompt, ensure_ascii=False),
            },
        ]

    def _build_align_messages(self, lines: Sequence[str]) -> list[dict[str, str]]:
        prompt = {
            "task": "subtitle_alignment_refine",
            "lines": list(lines),
            "output_format": {"lines": ["逐条对应优化后的文本"]},
            "requirements": [
                "严格保持数组长度与输入一致",
                "禁止合并、拆分、重排任意条目",
                "不要翻译，不要改变语言",
                "仅优化断句、标点、空白与可读性",
                "输出必须是 JSON 对象，不要 markdown 代码块",
            ],
        }
        return [
            {
                "role": "system",
                "content": "你是字幕断句优化助手，只返回 JSON。",
            },
            {
                "role": "user",
                "content": json.dumps(prompt, ensure_ascii=False),
            },
        ]

    def _call_with_retry(
        self,
        messages: list[dict[str, str]],
        *,
        stop_requested: Callable[[], bool] | None = None,
    ) -> str:
        retries = max(1, int(self._config.max_retries))
        attempt = 0
        while attempt < retries:
            attempt += 1
            if stop_requested and stop_requested():
                raise RuntimeError("翻译已取消")

            try:
                response = self._create_chat_completion(messages)
                return self._extract_response_text(response)
            except Exception as exc:
                if attempt >= retries:
                    raise
                wait_seconds = self._compute_wait_seconds(exc, attempt)
                logger.warning(
                    "翻译请求失败，将在 %.1fs 后重试（%d/%d）：%s",
                    wait_seconds,
                    attempt,
                    retries,
                    exc,
                )
                self._sleep(wait_seconds)

        raise RuntimeError("翻译请求失败")

    def _create_chat_completion(self, messages: list[dict[str, str]]) -> Any:
        kwargs = {
            "model": self._config.model,
            "messages": messages,
            "temperature": 0,
            "timeout": self._config.request_timeout_sec,
        }

        if self._json_response_format_supported is not False:
            try:
                response = self._transport.chat.completions.create(
                    **kwargs,
                    response_format={"type": "json_object"},
                )
                self._json_response_format_supported = True
                return response
            except Exception as exc:
                if self._is_response_format_unsupported(exc):
                    self._json_response_format_supported = False
                    logger.warning("当前服务不支持 response_format=json_object，已回退普通模式。")
                else:
                    raise

        return self._transport.chat.completions.create(**kwargs)

    @staticmethod
    def _is_response_format_unsupported(exc: Exception) -> bool:
        message = str(exc).lower()
        if "response_format" not in message:
            return False

        markers = (
            "unsupported",
            "not supported",
            "invalid",
            "unknown",
            "not allowed",
            "extra inputs",
            "unexpected",
        )
        if any(marker in message for marker in markers):
            return True

        status_code = getattr(exc, "status_code", None)
        if status_code is None:
            response = getattr(exc, "response", None)
            status_code = getattr(response, "status_code", None)
        return status_code in {400, 404, 422}

    def _compute_wait_seconds(self, exc: Exception, attempt: int) -> float:
        retry_after = self._extract_retry_after(exc)
        if retry_after is not None:
            return min(self._config.backoff_max_sec, max(0.0, retry_after))

        base = max(0.1, float(self._config.backoff_base_sec))
        backoff = min(float(self._config.backoff_max_sec), base * (2 ** max(0, attempt - 1)))
        return max(0.1, backoff)

    @staticmethod
    def _extract_retry_after(exc: Exception) -> float | None:
        response = getattr(exc, "response", None)
        headers = getattr(response, "headers", None)
        if not headers:
            return None
        raw = headers.get("Retry-After") if hasattr(headers, "get") else None
        if raw is None:
            return None
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _extract_response_text(response: Any) -> str:
        choices = getattr(response, "choices", None)
        if not choices:
            return ""
        message = getattr(choices[0], "message", None)
        if message is None:
            return ""
        content = getattr(message, "content", "")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            chunks: list[str] = []
            for item in content:
                text = getattr(item, "text", None)
                if text:
                    chunks.append(str(text))
            return "\n".join(chunks)
        return str(content or "")

    @classmethod
    def _parse_array_items(cls, raw: str, key: str, expected_count: int) -> list[str]:
        payload = cls._parse_json_payload(raw)
        items = cls._extract_items_from_payload(payload, key)
        normalized = cls._normalize_items(items, key=key)
        recovered = cls._recover_count_mismatch(normalized, expected_count)
        if recovered is not None:
            normalized = recovered

        if len(normalized) != expected_count:
            preview = normalized[:3]
            raise RuntimeError(
                f"翻译结果条目数与输入不一致（期望 {expected_count}，实际 {len(normalized)}，样例 {preview}）"
            )
        return normalized

    @classmethod
    def _parse_json_payload(cls, raw: str) -> Any:
        text = (raw or "").strip()
        if not text:
            raise RuntimeError("翻译接口返回空内容")

        for candidate in cls._json_candidates(text):
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                continue
        raise RuntimeError("翻译结果不是合法 JSON")

    @classmethod
    def _json_candidates(cls, text: str) -> list[str]:
        candidates: list[str] = [text]

        for match in re.finditer(r"```(?:json)?\s*(.*?)```", text, flags=re.IGNORECASE | re.DOTALL):
            block = (match.group(1) or "").strip()
            if block:
                candidates.append(block)

        balanced = cls._extract_first_balanced_json(text)
        if balanced:
            candidates.append(balanced)

        # 去重并保持顺序
        deduped: list[str] = []
        seen: set[str] = set()
        for item in candidates:
            normalized = item.strip()
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            deduped.append(normalized)
        return deduped

    @staticmethod
    def _extract_first_balanced_json(text: str) -> str | None:
        start_candidates = [idx for idx in (text.find("{"), text.find("[")) if idx >= 0]
        if not start_candidates:
            return None
        start = min(start_candidates)

        stack: list[str] = []
        in_string = False
        escaped = False
        for idx in range(start, len(text)):
            ch = text[idx]
            if in_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
                continue

            if ch == '"':
                in_string = True
                continue
            if ch in "{[":
                stack.append(ch)
                continue
            if ch in "}]":
                if not stack:
                    return None
                left = stack.pop()
                if (left == "{" and ch != "}") or (left == "[" and ch != "]"):
                    return None
                if not stack:
                    return text[start : idx + 1]
        return None

    @classmethod
    def _extract_items_from_payload(cls, payload: Any, key: str) -> Any:
        if isinstance(payload, list):
            return payload
        if not isinstance(payload, dict):
            raise RuntimeError("翻译结果 JSON 结构非法")

        if key in payload:
            return payload[key]
        for alt in _ARRAY_FALLBACK_KEYS:
            if alt in payload:
                return payload[alt]
        if len(payload) == 1:
            return next(iter(payload.values()))
        return payload

    @classmethod
    def _normalize_items(cls, raw_items: Any, *, key: str) -> list[str]:
        if isinstance(raw_items, str):
            return [raw_items]

        if isinstance(raw_items, dict):
            # 兼容 {"0":"...", "1":"..."} 这样的映射返回。
            numeric_pairs: list[tuple[int, str]] = []
            plain_values: list[str] = []
            for map_key, value in raw_items.items():
                map_index = cls._parse_int(map_key)
                text = cls._coerce_item_text(value)
                if map_index is None:
                    plain_values.append(text)
                else:
                    numeric_pairs.append((map_index, text))

            if numeric_pairs and not plain_values:
                return [text for _, text in sorted(numeric_pairs, key=lambda pair: pair[0])]
            if plain_values:
                return plain_values

            direct_text = cls._extract_text_from_item_object(raw_items)
            if direct_text is not None:
                return [direct_text]
            raise RuntimeError(f"翻译结果缺少 {key} 数组")

        if not isinstance(raw_items, list):
            raise RuntimeError(f"翻译结果缺少 {key} 数组")

        if not raw_items:
            return []

        indexed_rows: list[tuple[int, str]] = []
        plain_rows: list[str] = []
        for item in raw_items:
            text = cls._coerce_item_text(item)
            if isinstance(item, dict):
                idx = cls._extract_item_index(item)
                if idx is not None:
                    indexed_rows.append((idx, text))
                    continue
            plain_rows.append(text)

        if indexed_rows and not plain_rows:
            return [text for _, text in sorted(indexed_rows, key=lambda pair: pair[0])]
        if indexed_rows:
            indexed_rows.sort(key=lambda pair: pair[0])
            return [text for _, text in indexed_rows] + plain_rows
        return plain_rows

    @classmethod
    def _coerce_item_text(cls, item: Any) -> str:
        if item is None:
            return ""
        if isinstance(item, str):
            return item
        if isinstance(item, dict):
            text = cls._extract_text_from_item_object(item)
            if text is not None:
                return text
            return json.dumps(item, ensure_ascii=False)
        return str(item)

    @classmethod
    def _extract_text_from_item_object(cls, data: dict[str, Any]) -> str | None:
        for key in _ITEM_TEXT_KEYS:
            if key not in data:
                continue
            value = data[key]
            if isinstance(value, str):
                return value
            if isinstance(value, list):
                parts: list[str] = []
                for chunk in value:
                    if isinstance(chunk, dict):
                        text = chunk.get("text")
                        if text is not None:
                            parts.append(str(text))
                    elif chunk is not None:
                        parts.append(str(chunk))
                if parts:
                    return "\n".join(parts)
            if value is not None:
                return str(value)
        return None

    @classmethod
    def _extract_item_index(cls, data: dict[str, Any]) -> int | None:
        for key in _ITEM_INDEX_KEYS:
            if key in data:
                idx = cls._parse_int(data[key])
                if idx is not None:
                    return idx
        return None

    @staticmethod
    def _parse_int(raw: Any) -> int | None:
        try:
            return int(str(raw).strip())
        except (TypeError, ValueError):
            return None

    @classmethod
    def _recover_count_mismatch(cls, items: list[str], expected_count: int) -> list[str] | None:
        if len(items) == expected_count:
            return items

        if expected_count == 1:
            if not items:
                return [""]
            merged = "\n".join(item for item in items if item is not None).strip()
            return [merged]

        if len(items) == 1:
            split = cls._split_multiline_items(items[0], expected_count)
            if split is not None:
                return split
        return None

    @staticmethod
    def _split_multiline_items(text: str, expected_count: int) -> list[str] | None:
        source = (text or "").strip()
        if not source:
            return None

        lines = [line.strip() for line in source.splitlines() if line.strip()]
        if len(lines) == expected_count:
            return lines

        numbered: list[str] = []
        for line in lines:
            match = re.match(r"^\s*(?:[-*•]\s+|\d+\s*[\)\.\:\-、]\s*)(.+?)\s*$", line)
            if match:
                numbered.append(match.group(1))
        if len(numbered) == expected_count:
            return numbered
        return None
