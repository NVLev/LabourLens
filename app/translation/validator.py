"""Проверка качества перевода fi -> en/ru.

    text_en, n1 = clean_output(raw_en)      # вырезать невидимые символы
    text_ru, n2 = clean_output(raw_ru)
    result = validate_translation(src, text_en, text_ru, sectors=False)
    if result.ok: ...сохранить (text_en, text_ru)...
    else:         ...result.error_text -> last_error, attempts += 1...

blocking - проблемы, из-за которых перевод нельзя сохранять;
info     - наблюдения для отчёта, на результат не влияют
           (лишние числа, неизвестные русские слова).

Номера страниц PDF (строки из одних цифр) модель выбрасывает, и проверка чисел
видит это как MISSING NUMBERS: их нужно вырезать из текста ДО отправки в модель.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

# --- пороги ------------------------------------------------------------------
MIN_LENGTH_RATIO = 0.65
MAX_LENGTH_RATIO = 1.7
MIN_CYRILLIC_SHARE = 0.7
MAX_FI_SHARE_EN = 0.005  # доля финских букв среди всех букв английского вывода
MAX_FI_CHARS_RU = 2  # в русском допускается не больше двух (имена, цитаты)
MAX_VERBATIM_LINES_SHARE = 0.2  # доля строк источника, совпавших дословно

# --- регулярные выражения  -------------------------
_INVISIBLE = re.compile("[\u200b\u200c\u200d\u2060\ufeff\u00ad]")
_DATE_FULL = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b")  # 31.1.2020 -> 31 2020
_DATE_SHORT = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.")  # 1.5. -> 1
_WORD_LOOP = re.compile(r"\b([^\W\d_]{2,})\b(?:\s+\1\b){3,}", re.I)
_PHRASE_LOOP = re.compile(r"(.{12,80}?)(?:\s*\1){2,}")
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")
_CYR = re.compile(r"[А-Яа-яЁё]")
_LETTER = re.compile(r"[^\W\d_]")
_FI_CHARS = re.compile(r"[äöåÄÖÅ]")
_RU_WORD = re.compile(r"[А-Яа-яЁё]{5,}")

# Названия законов: сколько раз каждый встречается в EN и в RU должно совпадать.
LAW_NAMES: dict[str, tuple[re.Pattern, re.Pattern]] = {
    "Employment Contracts Act": (
        re.compile(r"Employment Contracts Act|Contracts of Employment Act", re.I),
        re.compile(r"Закон\w*\s+о\s+трудов\w+\s+договор\w*", re.I),
    ),
    "Working Hours Act": (
        re.compile(r"Working Hours Act", re.I),
        re.compile(r"Закон\w*\s+о\s+рабочем\s+времени", re.I),
    ),
    "Annual Holidays Act": (
        re.compile(r"Annual Holidays Act", re.I),
        re.compile(r"Закон\w*\s+о\s+ежегодных\s+отпусках", re.I),
    ),
    "Occupational Safety and Health Act": (
        re.compile(r"Occupational Safety and Health Act", re.I),
        re.compile(r"Закон\w*\s+об\s+охране\s+труда", re.I),
    ),
}

_SRC_WORKDAY = re.compile(r"(\d+)\s+(?:arkipäiv\w*|työpäiv\w*)", re.I)
_SRC_CALDAY = re.compile(r"(\d+)\s+kalenteripäiv\w*", re.I)
_OUT_WORKDAY = {
    "en": r"{n}\s+(?:\w+\s+)?(?:working\s+days?|workdays?|weekdays?|business\s+days?)",
    "ru": r"{n}\s+(?:\w+\s+)?(?:рабоч\w+|будн\w+)\s+дн\w*",
}
_OUT_CALDAY = {
    "en": r"{n}\s+(?:\w+\s+)?calendar\s+days?",
    "ru": r"{n}\s+(?:\w+\s+)?календарн\w+\s+дн\w*",
}


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    blocking: tuple[str, ...] = ()
    info: tuple[str, ...] = ()

    @property
    def error_text(self) -> str:
        """Одна строка для translations.last_error."""
        return "; ".join(self.blocking)


# --- очистка -------------------------------------------------------------------
def clean_output(text: str) -> tuple[str, int]:
    """Вырезает невидимые символы (U+200B и др.), неразрывный пробел -> обычный.
    Возвращает (текст, сколько символов затронуто)."""
    n = len(_INVISIBLE.findall(text)) + text.count("\xa0")
    return _INVISIBLE.sub("", text).replace("\xa0", " "), n


# --- отдельные проверки: каждая возвращает список сообщений -------------------
def number_tokens(text: str) -> list[str]:
    """Все группы цифр. Даты dd.mm.yyyy и dd.mm. упрощаются (месяц словом в переводе)."""
    text = _DATE_FULL.sub(r"\1 \3", text)
    text = _DATE_SHORT.sub(r"\1 ", text)
    return re.findall(r"\d+", text)


def check_missing_numbers(src: str, out: str) -> list[str]:
    missing = sorted(set(number_tokens(src)) - set(number_tokens(out)), key=int)
    return [f"MISSING NUMBERS: {missing}"] if missing else []


def info_extra_numbers(src: str, out: str) -> list[str]:
    extra = sorted(set(number_tokens(out)) - set(number_tokens(src)), key=int)
    return [f"extra numbers (info): {extra}"] if extra else []


def _letter_share(line: str) -> float:
    stripped = line.strip()
    return len(_LETTER.findall(stripped)) / len(stripped) if stripped else 0.0


def check_untranslated(src: str, out: str, lang: str) -> list[str]:
    """Финский текст под видом перевода: финские буквы и строки, совпавшие с
    источником дословно (строки из цифр/таблиц игнорируются)."""
    issues = []
    letters = len(_LETTER.findall(out)) or 1
    fi = len(_FI_CHARS.findall(out))
    if lang == "en" and fi / letters > MAX_FI_SHARE_EN:
        issues.append(f"FINNISH LETTERS IN EN OUTPUT ({fi})")
    if lang == "ru" and fi > MAX_FI_CHARS_RU:
        issues.append(f"FINNISH LETTERS IN RU OUTPUT ({fi})")

    src_lines = {
        s.strip()
        for s in src.splitlines()
        if len(s.strip()) >= 20 and _letter_share(s) >= 0.6
    }
    if src_lines:
        out_lines = {s.strip() for s in out.splitlines()}
        share = len(src_lines & out_lines) / len(src_lines)
        if share > MAX_VERBATIM_LINES_SHARE:
            issues.append(
                f"UNTRANSLATED LINES: {share:.0%} of source lines appear verbatim"
            )
    return issues


def check_day_units(src: str, out: str, lang: str) -> list[str]:
    """«9 arkipäivää» должно остаться рабочими/будними днями, а не календарными."""
    if lang not in _OUT_WORKDAY:
        return []
    issues = []
    for rx, table, label in (
        (_SRC_WORKDAY, _OUT_WORKDAY, "working days/weekdays"),
        (_SRC_CALDAY, _OUT_CALDAY, "calendar days"),
    ):
        for n in sorted(set(rx.findall(src)), key=int):
            if not re.search(table[lang].format(n=re.escape(n)), out, re.I):
                issues.append(
                    f"DAY UNIT MISMATCH: source has {n} {label}, "
                    f"not found in {lang.upper()} output"
                )
    return issues


def check_loops(out: str) -> list[str]:
    """Зацикливание модели: повтор слова или фразы (строки таблиц не смотрим)."""
    no_tables = "\n".join(
        line for line in out.splitlines() if not line.lstrip().startswith("|")
    )
    if _WORD_LOOP.search(out):
        return ["REPEATED WORD LOOP"]
    if _PHRASE_LOOP.search(no_tables):
        return ["REPEATED PHRASE LOOP"]
    return []


def check_garbage(out: str) -> list[str]:
    """Иероглифы и теги рассуждений модели."""
    issues = []
    if _CJK.search(out):
        issues.append("CJK CHARACTERS IN OUTPUT")
    if "<think>" in out.lower():
        issues.append("THINK TAGS IN OUTPUT")
    return issues


def check_length(src: str, out: str) -> list[str]:
    ratio = len(out) / max(len(src), 1)
    if ratio < MIN_LENGTH_RATIO:
        return [f"OUTPUT MUCH SHORTER ({ratio:.2f}) - possible omission"]
    if ratio > MAX_LENGTH_RATIO:
        return [f"OUTPUT MUCH LONGER ({ratio:.2f})"]
    return []


def check_cyrillic_share(out: str) -> list[str]:
    letters = len(_LETTER.findall(out))
    share = len(_CYR.findall(out)) / letters if letters else 0
    return [f"LOW CYRILLIC SHARE ({share:.2f})"] if share < MIN_CYRILLIC_SHARE else []


def check_line_count(src: str, out: str) -> list[str]:
    """Для списка секторов: одна строка перевода на одну строку источника."""
    n_src = len([line for line in src.splitlines() if line.strip()])
    n_out = len([line for line in out.splitlines() if line.strip()])
    if n_src != n_out:
        return [f"LINE COUNT MISMATCH: source {n_src}, output {n_out}"]
    return []


def check_law_names(en: str, ru: str) -> list[str]:
    """Названия законов в EN и RU должны встречаться одинаковое число раз."""
    issues = []
    for law, (en_re, ru_re) in LAW_NAMES.items():
        n_en, n_ru = len(en_re.findall(en)), len(ru_re.findall(ru))
        if n_en != n_ru:
            issues.append(f"LAW NAME MISMATCH: {law} en={n_en} ru={n_ru}")
    return issues


@lru_cache(maxsize=1)
def _get_morph():
    """pymorphy3 необязателен: без него проверка русских слов отключена."""
    try:
        import pymorphy3

        return pymorphy3.MorphAnalyzer()
    except Exception:
        return None


def info_unknown_ru_words(out: str) -> list[str]:
    """Слова, которых нет в словаре pymorphy3 (выдумки вроде «самоноселения»).
    Только информация: имена и сокращения тоже могут попасть в список."""
    morph = _get_morph()
    if morph is None:
        return []
    unknown: Counter = Counter()
    for word in _RU_WORD.findall(out):
        low = word.lower()
        if not morph.word_is_known(low):
            unknown[low] += 1
    if not unknown:
        return []
    top = ", ".join(f"{w}({n})" for w, n in unknown.most_common(15))
    return [f"UNKNOWN RUSSIAN WORDS (info): {top}"]


# --- сборка --------------------------------------------------------------------
def validate_language(
    src: str, out: str | None, lang: str, *, sectors: bool = False
) -> tuple[list[str], list[str]]:
    """Все проверки одного языка. Возвращает (blocking, info)."""
    if not out or not out.strip():
        return ["EMPTY OR MISSING OUTPUT"], []

    blocking: list[str] = []
    blocking += check_missing_numbers(src, out)
    blocking += check_untranslated(src, out, lang)
    blocking += check_day_units(src, out, lang)
    blocking += check_loops(out)
    blocking += check_garbage(out)
    blocking += check_length(src, out)
    if lang == "ru":
        blocking += check_cyrillic_share(out)
    if sectors:
        blocking += check_line_count(src, out)

    info = info_extra_numbers(src, out)
    if lang == "ru":
        info += info_unknown_ru_words(out)
    return blocking, info


def validate_translation(
    src: str, en: str | None, ru: str | None, *, sectors: bool = False
) -> ValidationResult:
    """Проверяет пару переводов (en, ru) одного исходного текста.

    Тексты en/ru уже должны быть очищены через clean_output. Сообщения
    получают префикс языка: «[EN] ...», «[RU] ...»; межъязыковые - «[EN/RU] ...».
    """
    blocking: list[str] = []
    info: list[str] = []
    for lang, out in (("en", en), ("ru", ru)):
        b, i = validate_language(src, out, lang, sectors=sectors)
        blocking += [f"[{lang.upper()}] {m}" for m in b]
        info += [f"[{lang.upper()}] {m}" for m in i]

    if en and ru:
        blocking += [f"[EN/RU] {m}" for m in check_law_names(en, ru)]

    return ValidationResult(
        ok=not blocking, blocking=tuple(blocking), info=tuple(info)
    )