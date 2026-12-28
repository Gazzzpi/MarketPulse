import asyncio
import json
import logging
import secrets
from decimal import Decimal
from html import escape
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatType, ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramUnauthorizedError
from aiogram.filters import CommandStart
from aiogram.methods import GetUpdates
from aiogram.types import BufferedInputFile, CallbackQuery, FSInputFile, Message

import settings as cfg
from analytics import analyze
from providers import recommend
from tables import InvalidReport, parse, purchase_excel
from views import menu, render, keyboard

router = Router()
router.message.filter(F.chat.type == ChatType.PRIVATE)
router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)
busy = set()
WELCOME = ("<b>MarketPulse</b>\n\nЗаказы, прибыль, реклама и запасы за последний день отчёта. "
           "Пришлите таблицу или посмотрите анализ учебного магазина.")
UPLOAD = ("<b>Загрузка отчёта</b>\n\nОтправьте CSV или XLSX до 8 МБ как документ. "
          "Заголовки — как в примере, данные — на первом листе. "
          "Одна строка на каждый артикул за каждый день, без пропусков. "
          "Комиссию 15% укажите как 15 или 15%.\n\n"
          "Для динамики нужны хотя бы два дня. Заказанные единицы считаются проданными.")


def save(uid, report):
    cfg.DATA.mkdir(exist_ok=True)
    file = cfg.DATA / f"{uid}.json"
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, default=lambda d: {"decimal": str(d)}),
                   encoding="utf-8")
    tmp.replace(file)


def load(uid):
    try:
        return json.loads((cfg.DATA / f"{uid}.json").read_text(encoding="utf-8"),
                          object_hook=lambda d: Decimal(d["decimal"]) if set(d) == {"decimal"} else d)
    except (OSError, ValueError, ArithmeticError):
        return None


async def edit(message, text, markup):
    try:
        await message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in exc.message:
            await message.answer(text, reply_markup=markup)


async def process(message, uid, demo=False):
    if uid in busy:
        await message.answer("Предыдущий отчёт ещё обрабатывается.")
        return
    busy.add(uid)
    try:
        status = await message.answer("Проверяю таблицу и рассчитываю показатели…")
        try:
            if demo:
                raw, ext = (cfg.ROOT / "example.csv").read_bytes(), "csv"
            else:
                doc = message.document
                ext = Path(doc.file_name or "").suffix.lower().lstrip(".")
                if ext not in ("csv", "xlsx"):
                    raise InvalidReport("Отправьте документ CSV или XLSX.")
                if (doc.file_size or 0) > cfg.MAX_BYTES:
                    raise InvalidReport("Размер файла превышает 8 МБ.")
                raw = (await message.bot.download(doc)).getvalue()
            report = await asyncio.to_thread(lambda: analyze(parse(raw, ext)))
            await recommend(report)
            report["id"] = secrets.token_hex(5)
            text, markup = render(report)
            await asyncio.to_thread(save, uid, report)
        except InvalidReport as err:
            text, markup = "Не удалось принять отчёт.\n" + escape(str(err)), menu()
        except Exception:
            text, markup = "Не удалось обработать или сохранить отчёт. Проверьте файл и повторите загрузку.", menu()
        await edit(status, text, markup)
    finally:
        busy.discard(uid)


@router.message(CommandStart())
async def start(message: Message):
    await message.answer(WELCOME, reply_markup=menu())


@router.message(F.document)
async def upload(message: Message):
    await process(message, message.from_user.id)


@router.callback_query(F.data)
async def navigate(callback: CallbackQuery):
    msg, uid = callback.message, callback.from_user.id
    if not isinstance(msg, Message) or msg.chat.id != uid:
        await callback.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    version, _, route = callback.data.rpartition(":")
    if route in ("demo", "sample", "upload", "home"):
        await callback.answer()
        if route == "demo":
            await process(msg, uid, demo=True)
        elif route == "sample":
            for ext in ("csv", "xlsx"):
                await msg.answer_document(FSInputFile(cfg.ROOT / f"example.{ext}"))
        elif route == "upload":
            back = version + ":new" if version else "home"
            await edit(msg, UPLOAD, keyboard([[("📄 Скачать пример таблицы", "sample")], [("‹ Назад", back)]]))
        else:
            await edit(msg, WELCOME, menu())
        return
    report = await asyncio.to_thread(load, uid)
    if not report or report.get("id") != version:
        await callback.answer("Отчёт устарел. Откройте последнюю сводку или /start.", show_alert=True)
        return
    await callback.answer()
    try:
        if route == "excel":
            data = await asyncio.to_thread(purchase_excel, report)
            await msg.answer_document(BufferedInputFile(data, filename=f'Закупка_{report["date"]}.xlsx'))
        else:
            await edit(msg, *render(report, route))
    except (IndexError, ValueError, KeyError):
        await edit(msg, *render(report))


@router.message()
async def hint(message: Message):
    await message.answer(UPLOAD, reply_markup=menu())


async def main():
    logging.disable(logging.CRITICAL)
    token = (cfg.ENV.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        print("Укажите TELEGRAM_BOT_TOKEN в .env и снова запустите start.bat.")
        return 1
    try:
        bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        dp = Dispatcher()
        dp.include_router(router)
        polling_ready = False

        @bot.session.middleware()
        async def check_polling(make_request, bot, method):
            nonlocal polling_ready
            result = await make_request(bot, method)
            if isinstance(method, GetUpdates) and not polling_ready:
                polling_ready = True
                print("Telegram подтвердил получение обновлений (getUpdates).", flush=True)
            return result

        async with bot:
            me = await bot.get_me()
            print(f"MarketPulse подключён. Отправьте /start боту @{me.username}.", flush=True)
            await dp.start_polling(bot, close_bot_session=False, allowed_updates=dp.resolve_used_update_types())
    except (ValueError, TelegramUnauthorizedError):
        print("Telegram не принял токен. Проверьте TELEGRAM_BOT_TOKEN в .env.")
        return 1
    except Exception:
        print("Не удалось запустить MarketPulse. Проверьте токен и доступ к Telegram.")
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        pass
