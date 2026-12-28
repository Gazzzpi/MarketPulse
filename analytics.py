from decimal import Decimal as D, ROUND_HALF_UP
from math import ceil

import settings as cfg

FACTORS = ("Объём продаж", "Цена", "Себестоимость", "Комиссия", "Логистика", "Реклама")
MOVES = {"p5": "Цена +5%", "p10": "Цена +10%", "a10": "Реклама −10%",
         "a20": "Реклама −20%", "s10": "Продажи +10%", "s20": "Продажи +20%"}


def cash(value):
    return D(value).quantize(D("0.01"), rounding=ROUND_HALF_UP)


def ratio(num, den):
    return D(num) / den if den else None


def change(value, base):
    return ratio((value - base) * 100, abs(base)) if base else None


def metrics(q, rev, ads, costs, fees, transport):
    cap = rev - costs - fees - transport
    profit = cap - ads
    return dict(q=q, rev=rev, ads=ads, costs=costs, fees=fees, transport=transport,
                cap=cap, profit=profit, price=ratio(rev, q), unit=ratio(profit, q),
                drr=ratio(ads * 100, rev), limit=ratio(cap * 100, rev),
                margin=ratio(profit * 100, rev))


def day(row):
    q = row["q"]
    return {**row, **metrics(q, row["rev"], row["ads"], q * row["cost"],
                             cash(row["rev"] * row["rate"] / 100), q * row["ship"])}


def total(rows):
    return metrics(*(sum(r[k] for r in rows) for k in ("q", "rev", "ads", "costs", "fees", "transport")))


def factors(old, new):
    # При нулевой базе берём наблюдаемую цену нового дня.
    # Зафиксированные выручки по краям цепочки исключают ошибки деления.
    q = new["q"]
    rev = cash(old["price"] * q) if old["q"] else new["rev"]
    value = dict(q=q, rev=rev, cost=old["cost"], rate=old["rate"], ship=old["ship"], ads=old["ads"])
    chain = [old["profit"], day(value)["profit"]]
    for key in ("rev", "cost", "rate", "ship", "ads"):
        value[key] = new[key]
        chain.append(day(value)["profit"])
    return [b - a for a, b in zip(chain, chain[1:])]


def flags(p):
    red, yellow = [], []
    days, lead = p["days"], p["lead"]
    if p["profit"] < 0:
        red.append("loss")
    if days is not None and not p["stock"]:
        red.append("out")
    if days is not None and days < lead:
        red.append("short")
    if not p["rev"] and p["ads"] >= cfg.NO_REVENUE_ADS:
        red.append("waste")
    if p["drr"] is not None and p["drr"] > cfg.HIGH_DRR:
        yellow.append("high")
    if p["trend"] is not None and p["trend"] < -cfg.DROP:
        yellow.append("drop")
    if days is not None and days < cfg.MIN_DAYS:
        yellow.append("low")
    if p["pp"] is not None and p["pp"] < -cfg.MARGIN_DROP:
        yellow.append("erode")
    growing = p["trend"] is not None and p["trend"] >= cfg.GROWTH
    green = (growing and not red and days >= max(lead, cfg.MIN_DAYS)
             and p["rev"] and p["drr"] <= cfg.GOOD_DRR and p["margin"] >= cfg.GOOD_MARGIN)
    status = "red" if red else "yellow" if yellow else "green" if green else "white"
    return dict(status=status, signals=red + yellow, growing=growing, green=bool(green))


def product(rows):
    p = rows[-1].copy()
    prev, all_days = total(rows[:-1]), total(rows)
    n, qty = len(rows), all_days["q"]
    historical = ratio(prev["q"], n - 1)
    avg = D(qty) / n
    days = ratio(p["stock"] * n, qty)
    # Считаем в целых штуках и днях, округляем вверх только конечный заказ.
    missing = max(0, qty * p["lead"] - p["stock"] * n)
    urgent = (missing + n - 1) // n
    buy = max(0, (qty * (p["lead"] + cfg.TARGET) + n - 1) // n - p["stock"])
    gap = D(missing) / n
    reference = p if p["q"] else all_days
    pp = None if p["margin"] is None or prev["margin"] is None else p["margin"] - prev["margin"]
    p.update(avg=avg, days=days, count=n, volume=qty, baseline=historical, prev_q=prev["q"],
             trend=change(p["q"] * (n - 1), prev["q"]), pp=pp, base_margin=prev["margin"],
             buy=buy, urgent=urgent, budget=buy * p["cost"], gap=gap,
             ref_price=reference["price"], ref_unit=reference["unit"],
             risk=cash(gap * max(0, reference["unit"] or 0)),
             missed=cash(gap * (reference["price"] or 0)), loss=max(0, -p["profit"]))
    p.update(flags(p))
    return p


def priority(p):
    severity = ["red", "yellow", "green", "white"].index(p["status"])
    impact = max(p["loss"], p["risk"], abs(min(0, p["profit_delta"])))
    if p["status"] == "green":
        impact = p["cap"]
    return severity, -impact, -p["missed"], p["sku"]


def analyze(groups):
    items, old_rows = [], []
    effects = dict.fromkeys(FACTORS, D(0))
    for group in groups:
        rows = [day(r) for r in group]
        p = product(rows)
        p["profit_delta"] = D(0)
        if len(rows) > 1:
            old_rows.append(rows[-2])
            p["profit_delta"] = p["profit"] - rows[-2]["profit"]
            for name, effect in zip(FACTORS, factors(rows[-2], p)):
                effects[name] += effect
        items.append(p)
    items.sort(key=priority)
    today = total(items)
    previous = total(old_rows) if old_rows else None
    if previous and sum(effects.values()) != today["profit"] - previous["profit"]:
        raise ArithmeticError("Несовпадение суммы факторов")
    return dict(date=items[0]["day"], today=today, previous=previous, items=items, effects=effects)


def simulate(p, move):
    if move not in MOVES:
        raise ValueError
    kind, pct = move[0], int(move[1:])
    price = p["ref_price"]
    ads = p["ads"]
    if kind == "p" and price is not None:
        price *= 1 + D(pct) / 100
    if kind == "a":
        ads = cash(ads * (100 - pct) / 100)
    breakeven = None
    if price is not None:
        # Умножаем на объём базы до деления, чтобы не завысить целую точку
        # безубыточности на штуку при периодической десятичной цене.
        base_q = p["q"] or p["volume"]
        base_rev = p["rev"] if p["q"] else cash(price * base_q)
        if kind == "p":
            base_rev *= 1 + D(pct) / 100
        contribution = base_rev * (1 - p["rate"] / 100) - (p["cost"] + p["ship"]) * base_q
        if contribution > 0:
            breakeven = ceil(ads * base_q / contribution)
        elif contribution == 0 and not ads:
            breakeven = 0
    cases = []
    for shift in ([pct] if kind == "s" else [-v for v in cfg.DEMAND_DROPS]):
        # Математическое ожидание, без округления малых объёмов до целых штук.
        q = D(p["q"]) * (100 + shift) / 100
        profit = day({**p, "q": q, "rev": cash(q * (price or 0)), "ads": ads})["profit"]
        cases.append((shift, q, profit, profit - p["profit"]))
    return dict(price=price, ads=ads, be=breakeven, cases=cases)
