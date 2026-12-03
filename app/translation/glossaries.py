

GLOSSARIES: dict[str, list[str]] = {
    "core": [
        "ylityö = overtime / сверхурочная работа",
        "lisätyö = additional work / дополнительная работа",
        "työehtosopimus = collective agreement / коллективный договор",
        "työsopimuslaki = Employment Contracts Act / Закон о трудовых договорах",
        "työaikalaki = Working Hours Act / Закон о рабочем времени",
        "vuosilomalaki = Annual Holidays Act / Закон о ежегодных отпусках",
        "työturvallisuuslaki = Occupational Safety and Health Act / Закон об охране труда",
        "vuosiloma = annual leave / ежегодный отпуск",
        "keskituntiansio = average hourly earnings / средний часовой заработок",
        "urakkatyö = piecework / сдельная работа",
        "tasoittumisjakso = averaging period / период усреднения рабочего времени",
        "tarkastelujakso = review period / учётный период",
        "pöytäkirjamerkintä = protocol note / протокольная запись",
        "viikkolepopäivä = weekly rest day / день еженедельного отдыха",
        "lomautus = furlough (temporary lay-off) / временное отстранение от работы",
        "sairausajan palkka = sick pay / больничный",
        "omailmoitus = self-notification of sick leave / самодекларация болезни",
        "työterveyshuolto = occupational health care / медицина труда",
        "työterveyshuoltolaki = Occupational Health Care Act / Закон об охране здоровья на производстве",
        "arkipäivä = working day (weekday) / будний день",
        "kalenteripäivä = calendar day / календарный день",
        'korvaus (pay, compensation) = compensation / компенсация, выплата; '
        'never "ущерб" (that is vahinko, damage)',
        'pykälä = section / параграф: in running text write "section N" / "параграф N", '
        'but a heading of the form "N §" keeps "N §" exactly as in the source',
        "luku = chapter / глава",
        '"N mom." (momentti) = subsection / абзац: write "N subsection" in English and '
        '"N абз." in Russian, keeping the number first as in the source.',
        "The Finnish acts (työsopimuslaki, työaikalaki, vuosilomalaki, työturvallisuuslaki) "
        "are different laws: never replace one by another.",
        "viranhaltija = office holder / должностное лицо",
        "tasopalkka = flat-rate salary / фиксированная заработная плата; "
        "use the same Russian term every time",
        "palkkaryhmä = salary group / группа оплаты труда",
        "harjoittelija = trainee / стажёр",
        "kesätyöntekijä = summer employee / летний работник",
        "luontoisetu = fringe benefit / натуральная льгота",
        "hyvinvointialue = wellbeing services county / округ социального обеспечения и здравоохранения",
        "hyvinvointiala (as a sector name) = wellbeing services sector / социально-медицинский сектор и велнес",
    ],
    "kt": [

    ],
}


UNION_GLOSSARIES: dict[str, list[str]] = {
    "kt": ["kt"],
}


def get_glossary(union_key: str | None) -> str:
    """Текст глоссария для промпта: набор core плюс наборы профсоюза (если есть)."""
    names = ["core", *UNION_GLOSSARIES.get(union_key or "", [])]
    entries: list[str] = []
    for name in names:
        entries.extend(GLOSSARIES[name])
    return "\n".join(entries)