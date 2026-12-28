from datetime import date
from decimal import Decimal as D, ROUND_HALF_UP
from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

import settings as cfg
from analytics import change, simulate, MOVES
from providers import advice

DOTS = {"red": "🔴", "yellow": "🟡", "green": "🟢", "white": "⚪"}
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
SECTIONS = {"loss": "💰 Где теряем деньги", "gain": "📈 Где можно заработать",
            "why": "📉 Почему изменилась прибыль", "buy": "📦 Что заказать",
            "calc": "🧮 Калькулятор решений", "all": "📋 Все товары"}
HOME = "📂 Загрузить отчёт", "▶️ Демонстрация", "📄 Скачать пример таблицы"


def keyboard(rows, prefix=""):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=text, callback_data=prefix + route) for text, route in row]
        for row in rows])


def menu():
    return keyboard([[(text, route)] for text, route in zip(HOME, ("upload", "demo", "sample"))])


def num(x, n=2, signed=False):
    if x is None:
        return "—"
    value = D(x).quantize(D(1).scaleb(-n), rounding=ROUND_HALF_UP)
    if value == 0:
        return "0"
    out = f"{value:,.{n}f}".replace(",", " ").replace(".", ",").replace("-", "−")
    if n:
        out = out.rstrip("0").rstrip(",")
    return ("+" if signed and value > 0 else "") + out


def rub(x, signed=False):
    if x is None:
        return "—"
    value = num(x, 2, signed)
    if "," in value and len(value.partition(",")[2]) == 1:
        value += "0"
    return value + " ₽"


def pct(x, signed=False):
    return num(x, 1, signed) + "%" if x is not None else "—"


def title(p):
    return DOTS[p["status"]] + " <b>" + escape(p["name"]) + "</b>"


def signals(p):
    s = p["signals"]
    lines = []
    if "out" in s:
        lines.append("Товар закончился при наличии спроса.")
    if "short" in s:
        lines.append(f'Запас на {num(p["days"])} дн., поставка через {p["lead"]} дн.')
    elif "low" in s:
        lines.append(f'Запас на {num(p["days"])} дн., меньше {cfg.MIN_DAYS} дн.')
    if "loss" in s:
        lines.append(f'Убыток за день {rub(p["loss"])}.')
    if "waste" in s:
        lines.append(f'На рекламу ушло {rub(p["ads"])} при нулевой выручке.')
    if "drop" in s:
        lines.append(f'Заказов меньше на {pct(-p["trend"])}.')
    if "erode" in s:
        lines.append(f'Маржинальность снизилась на {num(-p["pp"])} п. п.')
    if "high" in s:
        lines.append(f'ДРР {pct(p["drr"])} выше {cfg.HIGH_DRR}%.')
    if p["growing"]:
        lines.append(f'Рост заказов {pct(p["trend"], True)}, маржинальность {pct(p["margin"])}.')
    if p["green"]:
        lines.append(f'ДРР не выше {cfg.GOOD_DRR}%, запаса достаточно.')
    if not s and not p["green"]:
        lines.append("Существенных рисков по заданным порогам нет.")
    return lines


def limit(p):
    if p["cap"] < 0:
        return f'Без рекламы убыток {rub(-p["cap"])}. Безубыточного бюджета нет.'
    return f'Лимит рекламы {rub(p["cap"])} при тех же продажах.'


def summary(r):
    d = date.fromisoformat(r["date"])
    a, b = r["today"], r["previous"]
    lines = [f"<b>📊 MarketPulse | {d.day} {MONTHS[d.month-1]}</b>", ""]
    for key, label, fmt in (("rev", "Выручка", rub), ("profit", "Марж. прибыль", rub),
                            ("ads", "Реклама", rub), ("drr", "ДРР", pct), ("q", "Заказы, шт.", num)):
        value, diff = a[key], ""
        if b and value is not None and b[key] is not None:
            base = b[key]
            if key == "drr":
                diff = num(value - base, 1, True) + " п. п."
            elif base > 0:
                diff = pct(change(value, base), True)
            else:
                diff = num(value - base, 0, True) + " шт." if key == "q" else rub(value - base, True)
        lines.append(f"{label}  <b>{fmt(value)}</b>" + (f" ({diff})" if diff else ""))
    if b:
        delta = a["profit"] - b["profit"]
        if delta:
            fn = min if delta < 0 else max
            name, effect = fn(r["effects"].items(), key=lambda pair: pair[1])
            comment = "Выручка выросла, прибыль снизилась. " if delta < 0 and a["rev"] > b["rev"] else ""
            lines.extend(["", f"{comment}Главный фактор — {name.lower()} ({rub(effect, True)})."])
        else:
            lines.append("Прибыль за день не изменилась.")
    else:
        lines.append("<i>В файле один день, динамика недоступна.</i>")
    for flag, heading, count in (("red", "Критично", 2), ("yellow", "Требуют проверки", 1),
                                 ("green", "Возможности роста", 1)):
        group = [p for p in r["items"] if p["status"] == flag]
        if not group:
            continue
        lines.extend(["", f"{DOTS[flag]} <b>{heading} ({len(group)})</b>"])
        if flag == "red" and len(group) > 1:
            worst = max(group, key=lambda x: x["loss"])
            if worst["loss"] and worst != group[0]:
                group[1] = worst
        for p in group[:count]:
            reason = signals(p)[0]
            if p["risk"]:
                reason += f' Под риском ≈ {rub(p["risk"])} прибыли до поставки.'
            lines.append(f'<b>{escape(p["name"])}</b> — {reason}')
            if flag != "yellow":
                lines.append("→ " + advice(p))
    if all(p["status"] == "white" for p in r["items"]):
        lines.extend(["", "⚪ Существенных отклонений нет."])
    mode = "Анализ по правилам" if r["mode"] == "demo" else f'Рекомендации · {r["mode"]}'
    if r.get("fallback") in ("HTTP 401", "HTTP 403"):
        mode = "Сервис AI отклонил доступ. Рекомендации составлены по правилам."
    elif "fallback" in r:
        mode = "Ответ AI недоступен или не прошёл проверку. Анализ по правилам."
    elif r["mode"] != "demo" and len(r["items"]) > cfg.AI_LIMIT:
        mode += f" для первых {cfg.AI_LIMIT} позиций, остальные по правилам"
    lines.extend(["", f"<i>{mode}</i>"])
    return "\n".join(lines)


def factor_view(r):
    old, now = r["previous"], r["today"]
    if not old:
        return "Для сравнения прибыли нужны данные минимум за два дня."
    lines = ["<b>📉 Изменение маржинальной прибыли</b>",
             f'{rub(old["profit"])} → {rub(now["profit"])}', ""]
    lines += [f"{k}   <b>{rub(v, True)}</b>" for k, v in r["effects"].items()]
    lines += ["", f'<b>Итого {rub(sum(r["effects"].values()), True)}</b>',
              f'Маржинальность  {pct(old["margin"])} → {pct(now["margin"])}',
              f'Прибыль на единицу  {rub(old["unit"])} → {rub(now["unit"])}',
              f'Предельная ДРР  {pct(old["limit"])} → {pct(now["limit"])}', "",
              "Для каждого артикула меняем по одному показателю в указанном порядке. "
              "Цена уже учитывает комиссию по прежней ставке. Если вчера не было продаж, "
              "изменение объёма оцениваем по сегодняшней цене."]
    return "\n".join(lines)


def card(p):
    trend = pct(p["trend"], True) if p["trend"] is not None else "нет базы"
    lines = [title(p), f'<code>{escape(p["sku"])}</code>   {p["day"]}', "",
             f'Заказы  {p["q"]} шт. ({trend} к среднему за прошлые дни)',
             f'Выручка  {rub(p["rev"])}   /   Цена  {rub(p["price"])}',
             f'<b>Прибыль  {rub(p["profit"])}</b>   /   {rub(p["unit"])} за шт.',
             f'Маржинальность  {pct(p["margin"])}',
             f'Реклама  {rub(p["ads"])}   /   ДРР  {pct(p["drr"])}',
             f'Предельная ДРР  {pct(p["limit"])}', limit(p), "",
             f'Остаток  {p["stock"]} шт. на {num(p["days"])} дн.',
             f'Продажи  {num(p["avg"])} шт./день   /   Поставка  {p["lead"]} дн.']
    if p["buy"]:
        lines.append(f'Заказать {p["buy"]} шт. на {rub(p["budget"])}, из них срочно {p["urgent"]} шт.')
    if p["gap"]:
        lines += ["", "<b>Сценарий до поставки при среднем спросе</b>",
                  f'Дефицит ≈ {num(p["gap"])} шт. Возможная упущенная выручка {rub(p["missed"])}.',
                  f'Прибыль под риском ≈ {rub(p["risk"])}.']
    return "\n".join(lines + ["", "<b>Сигналы</b>", *signals(p), "", "→ " + advice(p)])


def math_view(p):
    q, v, n = p["q"], num(p["rev"]), p["count"]
    lines = [title(p), "", "<b>Расчёты за отчётный день</b>",
             f'Себестоимость  {q} × {num(p["cost"])} = {rub(p["costs"])}',
             f'Комиссия  {v} × {num(p["rate"], 6)}% = {rub(p["fees"])}',
             f'Логистика  {q} × {num(p["ship"])} = {rub(p["transport"])}',
             f'До рекламы  {v} − {num(p["costs"])} − {num(p["fees"])} − {num(p["transport"])} = {rub(p["cap"])}',
             f'Прибыль  {num(p["cap"])} − {num(p["ads"])} = <b>{rub(p["profit"])}</b>']
    if q:
        lines.append(f'На единицу  {num(p["profit"])} / {q} = {rub(p["unit"])}')
    if p["rev"]:
        for label, key, field in (("ДРР", "ads", "drr"), ("Предельная ДРР", "cap", "limit"),
                                  ("Маржинальность", "profit", "margin")):
            lines.append(f'{label}  {num(p[key])} / {v} × 100 = {pct(p[field])}')
    else:
        lines.append("При нулевой выручке ДРР и маржинальность не определены.")
    if p["pp"] is not None:
        lines.append(f'К прошлым дням  {pct(p["margin"])} − ({pct(p["base_margin"])}) ≈ {num(p["pp"], 2, True)} п. п.')
    if n > 1:
        lines.append(f'Среднее до отчёта  {p["prev_q"]} / {n-1} ≈ {num(p["baseline"])} шт.')
        if p["baseline"]:
            lines.append(f'Заказы  ({q} / {num(p["baseline"], 4)} − 1) × 100 ≈ {pct(p["trend"], True)}')
    lines += ["", "<b>Покрытие и закупка</b>",
              f'Среднее за весь период  {p["volume"]} / {n} ≈ {num(p["avg"])} шт./день']
    if p["avg"]:
        speed = num(p["avg"], 4)
        lines += [f'Запас  {p["stock"]} / {speed} ≈ {num(p["days"])} дн.',
                  f'Потребность  {speed} × ({p["lead"]} + {cfg.TARGET}) − {p["stock"]}. '
                  f'Округляем вверх, минимум 0 → {p["buy"]} шт.',
                  f'Бюджет  {p["buy"]} × {num(p["cost"])} = {rub(p["budget"])}']
        if p["gap"]:
            lines += [f'До поставки не хватает  {speed} × {p["lead"]} − {p["stock"]} ≈ {num(p["gap"])} шт.',
                      f'Выручка под риском  {num(p["gap"])} × {num(p["ref_price"])} ≈ {rub(p["missed"])}',
                      f'Прибыль под риском  {num(p["gap"])} × {num(max(0,p["ref_unit"]))} ≈ {rub(p["risk"])}',
                      "Берём цену и положительную прибыль на единицу за день, при отсутствии продаж — за период."]
    else:
        lines.append("Без продаж срок покрытия неизвестен.")
    return "\n".join(lines + ["", "<i>Промежуточные значения на экране округлены.</i>"])


def calculator(p, move):
    lines = [title(p), f'Текущая прибыль  <b>{rub(p["profit"])}</b>']
    if not move:
        return "\n".join(lines + ["", "Выберите изменение. Каждый сценарий считается от отчётного дня."])
    s = simulate(p, move)
    lines.extend(["", f"<b>{MOVES[move]}</b>",
                  f'Цена  {rub(s["price"])}   /   Реклама  {rub(s["ads"])}'])
    if s["price"] is None:
        lines.append("За период продаж не было. Без цены можно оценить только изменение расходов.")
    elif not p["q"]:
        lines.append("Цена взята за период. При нулевой базе процентный рост не создаёт заказов.")
    for shift, q, profit, diff in s["cases"]:
        lines += ["", f'Спрос {num(shift, 0, True)}%   /   {num(q)} шт.',
                  f'Прибыль <b>{rub(profit)}</b>   ({rub(diff, True)})']
    point = "Безубыточность неизвестна без цены."
    if s["price"] is not None:
        point = (f'Безубыточность от {s["be"]} шт.' if s["be"] is not None
                 else "При положительных продажах безубыточность недостижима.")
    lines += ["", point,
              "<i>Сценарий на день. Объём ожидаемый, без ограничения остатком. Прочие условия неизменны.</i>"]
    return "\n".join(lines)


def listing(r, kind, page):
    items = list(enumerate(r["items"]))
    lines = [f"<b>{SECTIONS[kind]}</b>"]
    rows = []
    if kind == "loss":
        items = [(i, p) for i, p in items if p["status"] in ("red", "yellow")]
        lines += [f'Фактические убытки за день  <b>{rub(sum(p["loss"] for _,p in items))}</b>',
                  f'Прибыль под риском до поставок ≈ {rub(sum(p["risk"] for _,p in items))}',
                  "Риск — оценка при среднем спросе, в убытки не входит."]
    elif kind == "gain":
        items = [(i, p) for i, p in items if p["green"] or p["risk"]]
        items.sort(key=lambda t: -max(t[1]["risk"], t[1]["cap"] / 10 if t[1]["green"] else 0))
        lines.append("Сценарии при неизменных затратах на единицу. Эффект не гарантирован.")
    elif kind == "buy":
        items = [(i, p) for i, p in items if p["buy"]]
        items.sort(key=lambda t: (not t[1]["urgent"], t[1]["days"] - t[1]["lead"], -t[1]["risk"]))
        lines += [f'Всего {sum(p["buy"] for _,p in items)} шт. на <b>{rub(sum(p["budget"] for _,p in items))}</b>',
                  f'Цель — запас на {cfg.TARGET} дней после поставки. Срочная часть входит в итог. '
                  "Убыточные товары согласуйте отдельно."]
        if items:
            rows.append([("Скачать заявку XLSX", "excel")])
    else:
        lines.append("Выберите товар для расчёта." if kind == "calc" else
                     "По срочности и финансовому эффекту. Выберите товар для разбора.")
    if not items:
        lines.append("Подходящих позиций нет.")
    pages = max(1, (len(items) + cfg.PAGE - 1) // cfg.PAGE)
    if not 0 <= page < pages:
        raise ValueError
    for i, p in items[page * cfg.PAGE:(page + 1) * cfg.PAGE]:
        action = "model" if kind == "calc" else "card"
        rows.append([(f'{DOTS[p["status"]]} {p["name"][:38]} · {p["sku"][:12]}',
                      f"{action}.{i}.{kind}.{page}")])
        if kind == "calc":
            continue
        lines += ["", title(p)]
        if kind == "loss":
            if p["loss"]:
                lines += [f'Убыток {rub(p["loss"])} за день. {limit(p)}']
            else:
                lines += [signals(p)[0], limit(p)]
            if p["gap"]:
                lines.append(f'Риск до поставки ≈ {rub(p["missed"])} выручки и {rub(p["risk"])} прибыли.')
            lines.append("→ " + advice(p))
        elif kind == "gain":
            if p["risk"]:
                lines.append(f'При срочной поставке {p["urgent"]} шт. можно сохранить ≈ {rub(p["risk"])} '
                             f'прибыли до основного прихода без учёта доплаты за срочность.')
            else:
                diff = simulate(p, "s10")["cases"][0][-1]
                lines.append(f'При росте продаж на 10% без увеличения рекламы ≈ {rub(diff, True)} за день.')
            lines.append("→ " + advice(p))
        elif kind == "buy":
            lines.append(f'{p["buy"]} шт. на {rub(p["budget"])}. ' +
                         (f'Срочно {p["urgent"]} шт.' if p["urgent"] else "Плановая закупка."))
            lines.append(f'Запас на {num(p["days"])} дн., поставка за {p["lead"]} дн.')
            if p["loss"]:
                lines.append("Убыток — проверьте экономику до заказа.")
        else:
            lines.append(f'{p["q"]} шт.   /   Прибыль {rub(p["profit"])}   /   ДРР {pct(p["drr"])}')
    if pages > 1:
        lines.append(f"\nСтраница {page+1} из {pages}")
        rows.append([(label, f"{kind}.{target}") for label, target in
                     (("‹ Ранее", page-1), ("Далее ›", page+1)) if 0 <= target < pages])
    return "\n".join(lines), rows


def render(r, route="summary"):
    cmd, *args = route.split(".")
    rows = []
    if cmd == "summary":
        text = summary(r)
        rows = [[(label, name)] for name, label in SECTIONS.items()]
        rows.append([("📂 Новый отчёт", "new")])
    elif cmd == "new":
        text = "Пришлите новый CSV или XLSX как документ или запустите демонстрацию."
        rows = [[(label, action)] for label, action in zip(HOME, ("upload", "demo", "sample"))]
    elif cmd == "why":
        text = factor_view(r)
    elif cmd in SECTIONS:
        text, rows = listing(r, cmd, int(args[0]) if args else 0)
    elif cmd in ("card", "detail", "model"):
        index, origin, page, *move = args
        p = r["items"][int(index)]
        ref = f"{index}.{origin}.{page}"
        back = f"card.{ref}"
        if cmd == "card":
            text = card(p)
            rows = [[("Почему?", f"detail.{ref}"), ("🧮 Калькулятор", f"model.{ref}")]]
            back = f"{origin}.{page}"
        elif cmd == "detail":
            text = math_view(p)
        else:
            text = calculator(p, move[0] if move else None)
            buttons = [(label, f"model.{ref}.{code}") for code, label in MOVES.items()]
            rows = [buttons[k:k+2] for k in (0, 2, 4)]
            if origin == "calc":
                back = f"calc.{page}"
        rows.append([("‹ Назад", back)])
    else:
        raise ValueError
    if cmd != "summary":
        rows.append([("‹ К сводке", "summary")])
    return text, keyboard(rows, r["id"] + ":")
