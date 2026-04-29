"""字幕翻译流程编排。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable, Iterable, Sequence

from .llm_client import estimate_text_tokens
from .subtitle_models import SubtitleEntry

logger = logging.getLogger(__name__)


@dataclass
class TranslationResult:
    """字幕翻译输出。"""

    entries: list[SubtitleEntry]
    total_batches: int
    failed_batches: int
    failed_errors: list[str] = field(default_factory=list)


def batch_entries_by_token_limit(
    entries: Sequence[SubtitleEntry],
    token_limit: int,
) -> list[list[SubtitleEntry]]:
    """按 token 预算分批。"""

    limit = max(1, int(token_limit))
    batches: list[list[SubtitleEntry]] = []
    current: list[SubtitleEntry] = []
    current_tokens = 0

    for entry in entries:
        item_tokens = estimate_text_tokens(entry.text)
        if current and current_tokens + item_tokens > limit:
            batches.append(current)
            current = []
            current_tokens = 0

        current.append(entry)
        current_tokens += item_tokens

    if current:
        batches.append(current)

    return batches


def translate_entries(
    entries: Sequence[SubtitleEntry],
    *,
    target_lang: str,
    bilingual_mode: str,
    batch_token_limit: int,
    client,
    stop_requested: Callable[[], bool] | None = None,
) -> TranslationResult:
    """翻译字幕并按模式生成输出。"""

    translated_entries = [clone_entry(item) for item in entries]
    batches = batch_entries_by_token_limit(translated_entries, batch_token_limit)

    failed_batches = 0
    failed_errors: list[str] = []

    for batch_index, batch in enumerate(batches, start=1):
        if stop_requested and stop_requested():
            break

        source_texts = [item.text for item in batch]
        translated_texts, batch_errors = _translate_batch_with_fallback(
            source_texts,
            client=client,
            target_lang=target_lang,
            stop_requested=stop_requested,
            batch_tag=f"batch {batch_index}/{len(batches)}",
        )
        if batch_errors:
            failed_batches += 1
            failed_errors.extend(batch_errors)

        for entry, translated_text in zip(batch, translated_texts):
            entry.translation = translated_text
            entry.language = target_lang
            if bilingual_mode == "replace":
                entry.text = translated_text
            elif bilingual_mode == "inline":
                if translated_text and translated_text != entry.text:
                    entry.text = f"{entry.text}\n{translated_text}"
            elif bilingual_mode == "split":
                entry.text = translated_text
            else:
                raise ValueError(f"不支持的 bilingual_mode: {bilingual_mode}")

    return TranslationResult(
        entries=translated_entries,
        total_batches=len(batches),
        failed_batches=failed_batches,
        failed_errors=failed_errors,
    )


def _translate_batch_with_fallback(
    source_texts: Sequence[str],
    *,
    client,
    target_lang: str,
    stop_requested: Callable[[], bool] | None,
    batch_tag: str,
) -> tuple[list[str], list[str]]:
    """翻译单批文本；若失败则自动拆分重试，最小粒度为单条。"""

    if not source_texts:
        return [], []
    if stop_requested and stop_requested():
        raise RuntimeError("翻译已取消")

    try:
        translated_texts = client.translate_lines(
            source_texts,
            target_lang=target_lang,
            stop_requested=stop_requested,
        )
        if len(translated_texts) != len(source_texts):
            raise RuntimeError("翻译结果条目数与输入不一致")
        return translated_texts, []
    except Exception as exc:
        if len(source_texts) == 1:
            reason = f"{batch_tag} {type(exc).__name__}: {exc}"
            logger.warning("翻译批次失败，已降级保留原文：%s", reason)
            return [source_texts[0]], [reason]

        logger.warning("翻译批次异常，拆分重试：%s (%s: %s)", batch_tag, type(exc).__name__, exc)
        mid = max(1, len(source_texts) // 2)
        left_texts, left_errors = _translate_batch_with_fallback(
            source_texts[:mid],
            client=client,
            target_lang=target_lang,
            stop_requested=stop_requested,
            batch_tag=f"{batch_tag}.L",
        )
        right_texts, right_errors = _translate_batch_with_fallback(
            source_texts[mid:],
            client=client,
            target_lang=target_lang,
            stop_requested=stop_requested,
            batch_tag=f"{batch_tag}.R",
        )
        return left_texts + right_texts, left_errors + right_errors


def clone_entry(entry: SubtitleEntry) -> SubtitleEntry:
    """复制字幕条目。"""

    return SubtitleEntry(
        start_ms=entry.start_ms,
        end_ms=entry.end_ms,
        text=entry.text,
        language=entry.language,
        speaker=entry.speaker,
        style=dict(entry.style),
        translation=entry.translation,
        source=entry.source,
        extra=dict(entry.extra),
    )


def summarize_translation_failures(results: Iterable[TranslationResult]) -> tuple[int, int]:
    """汇总翻译批次数与失败批次数。"""

    total_batches = 0
    failed_batches = 0
    for item in results:
        total_batches += item.total_batches
        failed_batches += item.failed_batches
    return total_batches, failed_batches
