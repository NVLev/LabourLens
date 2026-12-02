from collections.abc import Collection
from typing import Any

from sqlalchemy import select, func, Row, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.database.models import Translation, TesClause, Union, Agreement

MAX_ERROR_LENGTH = 2000  # ограничение длины last_error в translations


class TranslationsRepository:
    """
    Репозиторий для работы с переводом (Translation)
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_next_clause_for_translation(
        self,
        lane: int,
        n_lanes: int,
        max_attempts: int,
        union_key: str | None = None,
        exclude_ids: Collection[int] = (),
    ) -> Row | None:
        """Следующая клауза TES для перевода в заданной полосе.

        Полоса (lane) — доля работы одного воркера (одной модели). Клауза
        принадлежит полосе (id + attempts) % n_lanes, где attempts — число
        неудачных попыток перевода её текста (строка в translations, 0 если
        строки нет). Так две полосы не берут одну клаузу, а клауза, не
        прошедшая проверку, при следующей попытке переходит к другой полосе
        (то есть к другой модели).

        Берутся клаузы текущих договоров с темой, ещё не переведённые новым
        конвейером (translation_model IS NULL). Тексты, у которых attempts
        достиг max_attempts, а перевода нет, пропускаются: они ждут ручного
        разбора.

        Args:
            lane: номер полосы воркера (от 0 до n_lanes - 1).
            n_lanes: число полос (число моделей в настройках).
            max_attempts: сколько неудач допускается на один текст.
            union_key: ограничить выборку одним профсоюзом (необязательно).
            exclude_ids: id клауз, которые нужно пропустить (например, те, по
                которым в этом запуске уже была неудача без записи в базу).

        Returns:
            Row (id, text_fi, text_hash, key) клаузы с наименьшим id или None,
            если работы для этой полосы нет. Метод только читает: клауза, по
            которой не записан ни результат, ни неудача, будет возвращена снова,
            поэтому сервис добавляет такие id в exclude_ids.
        """
        stmt = (
            select(TesClause.id, TesClause.text_fi, TesClause.text_hash, Union.key)
            .select_from(TesClause)
            .join(Agreement, TesClause.agreement_id == Agreement.id)
            .join(Union, Agreement.union_id == Union.id)
            .outerjoin(Translation, TesClause.text_hash == Translation.text_hash)
            .where(
                Agreement.is_current,
                TesClause.topic_id.is_not(None),
                TesClause.translation_model.is_(None),
                (func.coalesce(Translation.attempts, 0) < max_attempts)
                | (Translation.text_en.is_not(None)),
                (TesClause.id + func.coalesce(Translation.attempts, 0)) % n_lanes
                == lane,
            )
            .order_by(TesClause.id)
            .limit(1)
        )
        if union_key:
            stmt = stmt.where(Union.key == union_key)
        if exclude_ids:
            stmt = stmt.where(TesClause.id.not_in(exclude_ids))
        result = await self.session.execute(stmt)
        return result.first()

    async def get_translation(self, text_hash: str) -> Translation | None:
        """Запись кэша перевода по хешу текста (md5 от text_fi) или None."""
        result = await self.session.execute(
            select(Translation).where(Translation.text_hash == text_hash)
        )
        return result.scalar_one_or_none()

    async def save_translation_success(
        self,
        text_hash: str,
        text_en: str,
        text_ru: str,
        model: str,
        glossary_version: str | None,
    ) -> None:
        """Сохраняет успешный перевод текста в кэш (upsert по text_hash).

        Сбрасывает счётчик ошибок и last_error. Commit не делает.
        """
        stmt = pg_insert(Translation).values(
            text_hash=text_hash,
            text_en=text_en,
            text_ru=text_ru,
            model=model,
            glossary_version=glossary_version,
            attempts=0,
            last_error=None,
        )
        stmt = stmt.on_conflict_do_update(
            constraint="uq_translations_text_hash",
            set_={
                "text_en": text_en,
                "text_ru": text_ru,
                "model": model,
                "glossary_version": glossary_version,
                "attempts": 0,
                "last_error": None,
                "updated_at": func.now(),  # Явное обновление даты изменения
            },
        )
        await self.session.execute(stmt)

    async def save_translation_failure(
        self, text_hash: str, model: str, error: str
    ) -> None:
        """Фиксирует неудачную попытку перевода текста.

        Создаёт запись с attempts=1 или увеличивает attempts при конфликте.
        Сохранённые ранее тексты перевода и модель, которая их выполнила, не
        затрагивает. Длина сообщения об ошибке ограничена. Commit не делает.
        """
        error = error[:MAX_ERROR_LENGTH]

        stmt = pg_insert(Translation).values(
            text_hash=text_hash,
            model=model,
            attempts=1,
            last_error=error,
        )

        stmt = stmt.on_conflict_do_update(
            constraint="uq_translations_text_hash",
            set_={
                "attempts": Translation.attempts + 1,
                "last_error": error,
                "updated_at": func.now(),
            },
        )
        await self.session.execute(stmt)

    async def apply_translation_to_clauses(
        self, text_hash: str, text_en: str, text_ru: str, model: str
    ) -> int:
        """Записывает перевод во все клаузы TES с данным хешем текста.

        Перезаписывает text_en/text_ru (в том числе старые переводы NLLB),
        ставит даты перевода и translation_model. Затрагивает дубликаты клауз
        в других договорах. Commit не делает.

        Returns:
            Число обновлённых клауз.
        """
        stmt = (
            update(TesClause)
            .where(TesClause.text_hash == text_hash)
            .values(
                text_en=text_en,
                text_ru=text_ru,
                translated_at=func.now(),
                translated_ru_at=func.now(),
                translation_model=model,
            )
            .execution_options(synchronize_session=False)
        )
        result = await self.session.execute(stmt)
        return result.rowcount

    async def get_progress(self) -> list[dict[str, Any]]:
        """Возвращает статистику прогресса переводов в разрезе моделей."""
        stmt = (
            select(TesClause.translation_model, func.count().label("count"))
            .select_from(TesClause)
            .join(Agreement, TesClause.agreement_id == Agreement.id)
            .where(Agreement.is_current, TesClause.topic_id.is_not(None))
            .group_by(TesClause.translation_model)
        )
        result = await self.session.execute(stmt)
        return [
            {"model": row.translation_model or "ждёт", "count": row.count}
            for row in result.all()
        ]

    async def list_exhausted(
        self, max_attempts: int, limit: int
    ) -> list[dict[str, Any]]:
        """Тексты, перевод которых не удался max_attempts раз (для ручного разбора).

        Для каждого текста возвращает хеш, число попыток, последнюю ошибку,
        модель, время последней попытки и id одной из клауз с этим текстом.
        Сначала самые свежие.
        """
        clause_subquery = (
            select(TesClause.text_hash, func.min(TesClause.id).label("clause_id"))
            .group_by(TesClause.text_hash)
            .subquery()
        )
        stmt = (
            select(
                Translation.text_hash,
                Translation.attempts,
                Translation.last_error,
                Translation.model,
                Translation.updated_at,
                clause_subquery.c.clause_id,
            )
            .select_from(Translation)
            .join(clause_subquery, Translation.text_hash == clause_subquery.c.text_hash)
            .where(
                Translation.text_en.is_(None),
                Translation.attempts >= max_attempts,
            )
            .order_by(Translation.updated_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return [row._asdict() for row in result.all()]
