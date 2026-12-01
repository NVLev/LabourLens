from sqlalchemy import select, func, Row
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.database.models import Translation, TesClause, Union, Agreement


class TranslationsRepository:
    """
    Репозиторий для работы с переводом (Translation)
    """

    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_next_clause_for_translation(
        self, lane, n_lanes, max_attempts, union_key=None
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

        Returns:
            Row (id, text_fi, text_hash, key) клаузы с наименьшим id или None,
            если работы для этой полосы нет. Метод только читает: клауза, по
            которой не записан ни результат, ни неудача, будет возвращена снова.
        """
        stmt = (
            select(TesClause.id, TesClause.text_fi, TesClause.text_hash, Union.key)
            .select_from(TesClause)
            .join(Agreement, TesClause.agreement_id == Agreement.id)
            .join(Union, Agreement.union_id == Union.id)
            .outerjoin(Translation, TesClause.text_hash == Translation.text_hash)
            .where(
                Agreement.is_current,
                TesClause.topic_id.is_not(None),  # c.topic_id IS NOT NULL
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
        result = await self.session.execute(stmt)
        return result.first()

    async def get_translation(self, text_hash):
        """Запись кэша перевода по хешу текста (md5 от text_fi) или None."""
        result = await self.session.execute(
            select(Translation).where(Translation.text_hash == text_hash)
        )
        return result.scalar_one_or_none()

    async def save_translation_success(
        self, text_hash, text_en, text_ru, model, glossary_version
    ):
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

    async def save_translation_failure(self, text_hash, model, error):
        """Фиксирует ошибку перевода: создает запись или инкрементирует attempts при конфликте."""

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
                "model": model,
                "updated_at": func.now(),
            },
        )
        await self.session.execute(stmt)
