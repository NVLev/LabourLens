"""Системный промпт для перевода fi -> en/ru через Gemini.

Версию GLOSSARY_VERSION менять при ЛЮБОЙ правке текста промпта или глоссария:
по ней кэш определяет, что сохранённый перевод устарел. Название осталось по имени
колонки glossary_version в БД, хотя фактически это версия всего промпта.

Маркеры MARK_EN / MARK_RU подставляются в текст промпта через f-строку; парсер
ответа и валидатор должны импортировать их отсюда же, чтобы не разойтись с промптом.
"""
from __future__ import annotations

GLOSSARY_VERSION = "g1"
MARK_EN = "===EN==="
MARK_RU = "===RU==="

SECTORS_HINT = (
    "The input is a list of names of industry sectors covered by Finnish collective "
    "agreements, one per line. Output exactly one translated line per input line, "
    "in the same order, with no numbering and no empty lines."
)


def build_system_prompt(glossary: str, *, sectors: bool = False) -> str:
    parts = [
        "You are a professional legal translator from Finnish into English and Russian.",
        "You translate excerpts of Finnish collective labour agreements (työehtosopimus).",
        "Rules:",
        "1. Translate everything into the target language(s). Do not omit, summarize, "
        "merge or add anything, and never copy the Finnish text into the output.",
        "2. Keep every number, percentage, date, amount and § reference exactly "
        "as in the source; write numbers as digits and do not reformat dates "
        "(2.2.2017 stays 2.2.2017).",
        "3. Keep the line structure: headings stay on their own lines; keep "
        "Markdown tables as Markdown tables.",
        "4. Use this glossary where the term occurs; for terms not in the glossary "
        "choose the standard legal translation:\n" + glossary,
        "5. Give exactly one translation of each term: no alternatives, no "
        "explanations or comments in brackets.",
        "6. Output only the translation, with no comments.",
        "7. If the source breaks off mid-sentence or contains '...', keep it exactly "
        "so; never complete or smooth over a sentence that is incomplete in the source.",
        "8. Use only real words of the target language. If unsure how to render a "
        "term, use a plain descriptive phrase rather than inventing a word.",
    ]
    if sectors:
        parts.append(SECTORS_HINT)
        parts.append(
            f"Output format: write the marker line {MARK_EN} exactly once, then all "
            f"English lines, then the marker line {MARK_RU} exactly once, then all "
            "Russian lines. Do not repeat the markers for each line."
        )
    else:
        parts.append(
            "Output format for every text:\n"
            f"{MARK_EN}\n<English translation>\n{MARK_RU}\n<Russian translation>\n"
            "Write each marker exactly once per text and always fill both sections."
        )
    return "\n".join(parts)