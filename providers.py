import asyncio
import json
from decimal import Decimal
from typing import Protocol

import httpx

import settings as cfg

PROMPT = (cfg.ROOT / "analyst.txt").read_text(encoding="utf-8")
ACTIONS = {
    "rush": "Согласуйте ускоренную поставку. Отложите усиление рекламы до пополнения.",
    "transfer": "Проверьте возможность перемещения с другого склада. Пока не увеличивайте рекламу.",
    "pause": "Приостановите рекламу без выручки и проверьте доступность товара.",
    "audit": "Остановите расход и проверьте привязку кампаний к карточке.",
    "price": "Проверьте цену и скидки. Одного отключения рекламы для прибыли недостаточно.",
    "cost": "Пересмотрите закупочную цену и логистику. До выхода в плюс не наращивайте рекламу.",
    "cap": "Снизьте рекламный бюджет до предела безубыточности и проверьте объём заказов.",
    "bids": "Сократите ставки в кампаниях с низкой отдачей. Удерживайте расход в пределах лимита.",
    "funnel": "Сравните показы и конверсию карточки с предыдущими днями.",
    "offers": "Проверьте цену, скидки и доступность доставки по регионам.",
    "margin": "Сверьте цену после скидок, закупочную стоимость и тарифы с предыдущими днями.",
    "fees": "Проверьте, как изменились расходы на единицу и доля рекламы в выручке.",
    "plan": "Согласуйте дату пополнения до исчерпания остатка.",
    "supply": "Уточните срок ближайшей поставки и подтвердите доступный объём.",
    "drr": "Сравните ДРР с пределом безубыточности до изменения ставок.",
    "test": "Проверьте на малой части трафика, сохранится ли прибыль при снижении ставок.",
    "grow": "Расширьте охват на небольшой группе запросов и отслеживайте прибыль на единицу.",
    "promote": "Протестируйте дополнительное размещение. Сравните прибыль до и после теста.",
    "keep": "Сохраните текущие условия и проверьте динамику завтра.",
    "idle": "Проверьте наличие и видимость карточки. Продаж для оценки спроса недостаточно.",
}


def allowed(p):
    s = p["signals"]
    if "out" in s or "short" in s:
        return ["rush", "transfer"]
    if "loss" in s:
        if not p["rev"] and not p["q"]:
            return ["pause", "audit"]
        return ["cost", "price"] if p["cap"] <= 0 else ["cap", "bids"]
    if "low" in s:
        return ["plan", "supply"]
    choices = []
    if "drop" in s:
        choices.extend(["funnel", "offers"])
    if "erode" in s:
        choices.extend(["margin", "fees"])
    if "high" in s:
        choices.extend(["drr", "test"])
    if p["green"]:
        choices.extend(["grow", "promote"])
    return choices or (["keep"] if p["avg"] else ["idle"])


def advice(p):
    text = ACTIONS[p["action"]]
    if p["action"] in ("rush", "transfer") and p["loss"]:
        text = ("Согласуйте пополнение только после проверки убыточной позиции. "
                + ("Приостановите рекламу без выручки." if not p["rev"] and p["ads"]
                   else "Проверьте цену и затраты до закупки."))
    return text


def decode_chat(response):
    if "event-stream" not in response.headers.get("content-type", "") and not response.text.lstrip().startswith("data:"):
        choice = response.json()["choices"][0]
        if choice.get("finish_reason") not in (None, "stop"):
            raise ValueError
        return choice["message"]["content"]
    parts, complete = [], False
    for line in response.text.splitlines():
        if not line.startswith("data:"):
            continue
        chunk = line[5:].strip()
        if chunk == "[DONE]":
            complete = True
            break
        if not chunk:
            continue
        event = json.loads(chunk)
        if "error" in event:
            raise ValueError
        for choice in event.get("choices", []):
            if choice.get("finish_reason") not in (None, "stop"):
                raise ValueError
            parts.append(choice.get("delta", {}).get("content") or "")
            complete |= choice.get("finish_reason") == "stop"
    if not complete:
        raise ValueError
    return "".join(parts)


class Provider(Protocol):
    async def recommend(self, client: httpx.AsyncClient, payload: str) -> str: ...


class Chat:
    def __init__(self, kind, base, key, model):
        self.kind, self.base, self.key, self.model = kind, base.rstrip("/"), key, model

    async def recommend(self, client, payload):
        url = self.base if self.base.endswith("/chat/completions") else self.base + "/chat/completions"
        body = {"model": self.model, "messages": [
            {"role": "system", "content": PROMPT}, {"role": "user", "content": payload}]}
        if self.kind == "liteai":
            body["max_tokens"] = 3000
        elif self.kind == "openai":
            body.update(response_format={"type": "json_object"})
        headers = {"Authorization": "Bearer " + self.key} if self.key else {}
        response = await client.post(url, headers=headers, json=body)
        response.raise_for_status()
        return decode_chat(response)


class Claude:
    def __init__(self, key, model):
        self.key, self.model = key, model

    async def recommend(self, client, payload):
        response = await client.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": self.key, "anthropic-version": "2023-06-01"},
            json={"model": self.model, "max_tokens": 3000, "system": PROMPT,
                  "messages": [{"role": "user", "content": payload}]})
        response.raise_for_status()
        data = response.json()
        if data.get("stop_reason") not in (None, "end_turn", "stop_sequence"):
            raise ValueError
        return "".join(b["text"] for b in data["content"] if b["type"] == "text")


def provider(kind, env) -> Provider:
    if kind not in {"liteai", "custom", "openai", "anthropic"}:
        raise ValueError
    key, base, model = [(env.get(kind.upper() + "_" + suffix) or "").strip()
                        for suffix in ("API_KEY", "BASE_URL", "MODEL")]
    if not model or (not key and kind != "custom"):
        raise ValueError
    if kind == "anthropic":
        return Claude(key, model)
    if kind == "openai":
        base = "https://api.openai.com/v1"
    if not base:
        raise ValueError
    return Chat(kind, base, key, model)


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


async def recommend(report, env=None, transport=None):
    env = cfg.ENV if env is None else env
    kind = (env.get("AI_PROVIDER") or "liteai").strip().lower()
    items = report["items"]
    for p in items:
        p["action"] = allowed(p)[0]
    report["mode"] = "demo"
    if kind == "demo":
        return
    selected = {f"i{i}": p for i, p in enumerate(items[:cfg.AI_LIMIT], 1)}
    keys = "q rev ads drr limit cap profit unit margin trend pp days stock lead risk missed buy signals growing".split()
    content = {"today": report["today"], "previous": report["previous"], "factors": report["effects"],
               "actions": ACTIONS, "items": {k: {**{a: p[a] for a in keys}, "allowed": allowed(p)}
                                           for k, p in selected.items()}}
    payload = json.dumps(content, ensure_ascii=False, default=lambda n: float(round(n, 4))
                         if isinstance(n, Decimal) else str(n), separators=(",", ":"))
    try:
        api = provider(kind, env)
        async with asyncio.timeout(cfg.TIMEOUT), httpx.AsyncClient(timeout=cfg.TIMEOUT, transport=transport) as client:
            raw = await api.recommend(client, payload)
        result = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip(),
                            object_pairs_hook=unique)
        if not isinstance(result, dict) or result.keys() != selected.keys():
            raise ValueError
        if any(result[k] not in allowed(p) for k, p in selected.items()):
            raise ValueError
    except httpx.HTTPStatusError as err:
        report["fallback"] = f"HTTP {err.response.status_code}"
    except (httpx.RequestError, TimeoutError) as err:
        report["fallback"] = type(err).__name__
    except Exception:
        report["fallback"] = "invalid"
    else:
        for k, p in selected.items():
            p["action"] = result[k]
        report["mode"] = kind
        report.pop("fallback", None)
