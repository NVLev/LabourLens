"""Подготовка исходного текста клаузы к переводу.

    cleaned, chunks = prepare_source(clause.text_fi)
    # каждый chunk.text переводится отдельным запросом и проверяется валидатором
    # против chunk.text; потом: text = join_chunks(chunks, translated_parts)

Хеш для кэша (translations.text_hash) считается от ИСХОДНОГО text_fi, а не от
очищенного текста: очистка - деталь конвейера и не должна менять ключ кэша.
"""
from __future__ import annotations

import re
from typing import NamedTuple

from app.translation.validator import clean_output


MAX_CHUNK_CHARS = 12000

# Номер страницы PDF: строка из 1-3 цифр.
_PAGE_NUMBER_LINE = re.compile(r"^\s*\d{1,3}\s*$")

# Уровни разрезания, от крупного к мелкому: (регулярка разделителя, чем склеивать).
_LEVELS: tuple[tuple[str, str], ...] = (
    (r"\n\n", "\n\n"),  # абзацы
    (r"\n", "\n"),  # строки (в том числе строки таблицы)
    (r"(?<=[.;:!?])\s+", " "),  # предложения
    (r"\s+", " "),  # слова - крайний случай
)


class Chunk(NamedTuple):
    text: str
    sep: str = ""


def strip_page_numbers(text: str) -> str:
    """Убирает строки из одних цифр (номера страниц PDF).

    Если после удаления ничего не остаётся, текст возвращается как есть:
    клауза, состоящая из одного числа, - это данные, а не номер страницы.
    """
    kept = [line for line in text.split("\n") if not _PAGE_NUMBER_LINE.match(line)]
    if not any(line.strip() for line in kept):
        return text
    return "\n".join(kept)


def clean_source(text: str) -> str:
    """Чистка перед отправкой: невидимые символы, переводы строк, номера страниц."""
    text, _ = clean_output(text)  # U+200B, мягкий перенос, nbsp -> пробел
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = strip_page_numbers(text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip("\n")


def _split(text: str, max_chars: int, level: int) -> list[Chunk]:
    if level >= len(_LEVELS):
        return [Chunk(text)]
    pattern, joiner = _LEVELS[level]
    pieces = [p for p in re.split(pattern, text) if p.strip()]

    chunks: list[Chunk] = []
    cur = ""
    cur_sep = ""
    for piece in pieces:
        if len(piece) > max_chars:
            if cur:
                chunks.append(Chunk(cur, cur_sep))
                cur = ""
            sub = _split(piece, max_chars, level + 1)
            sub[0] = Chunk(sub[0].text, joiner if chunks else "")
            chunks.extend(sub)
            cur_sep = joiner
        elif cur and len(cur) + len(joiner) + len(piece) <= max_chars:
            cur += joiner + piece
        else:
            if cur:
                chunks.append(Chunk(cur, cur_sep))
                cur_sep = joiner
            cur = piece
    if cur:
        chunks.append(Chunk(cur, cur_sep))
    return chunks


def split_clause(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[Chunk]:
    """Режет длинный текст на куски не длиннее max_chars.

    Режет по самой крупной границе, которая помогает: абзац, строка (таблицу
    режет между строками), предложение, слово. Куски не перекрываются.
    """
    if len(text) <= max_chars:
        return [Chunk(text)]
    return _split(text, max_chars, 0)


def join_chunks(chunks: list[Chunk], parts: list[str]) -> str:
    """Склеивает переводы кусков с теми же разделителями, что были в источнике."""
    if len(chunks) != len(parts):
        raise ValueError(f"{len(chunks)} chunks but {len(parts)} translated parts")
    return "".join(c.sep + p for c, p in zip(chunks, parts))


def prepare_source(
    text_fi: str, max_chars: int = MAX_CHUNK_CHARS
) -> tuple[str, list[Chunk]]:
    """Очистка и разрезание: (очищенный текст, куски для отдельных запросов)."""
    cleaned = clean_source(text_fi)
    return cleaned, split_clause(cleaned, max_chars)