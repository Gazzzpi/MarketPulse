"""Автономные проверки на синтетических данных. Запуск: python -m unittest -v."""
import json
import random
import unittest
from decimal import Decimal as D
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from openpyxl import load_workbook

import bot
import settings as cfg
from analytics import analyze, day, factors, flags, simulate
from providers import PROMPT, allowed, recommend
from tables import InvalidReport, parse, purchase_excel
from views import render

CSV = (cfg.ROOT / "example.csv").read_bytes()
XLSX = (cfg.ROOT / "example.xlsx").read_bytes()


def example():
    return analyze(parse(CSV, "csv"))


def fixture(name):
    return json.loads((cfg.ROOT / "prompts" / name).read_text(encoding="utf-8"))


class FinanceTests(unittest.TestCase):
    def setUp(self):
        self.report = example()
        self.by_sku = {p["sku"]: p for p in self.report["items"]}

    def test_formats_and_invalid_input(self):
        self.assertEqual(parse(CSV, "csv"), parse(XLSX, "xlsx"))
        duplicate = CSV + CSV.splitlines()[-1]
        for data in (b"", duplicate, CSV.replace(b"19920", b"-1"), CSV.replace(b"19920", b"NaN")):
            with self.assertRaises(InvalidReport):
                parse(data, "csv")

    def test_profit_bridge(self):
        r = self.report
        self.assertEqual(r["today"]["rev"], 283770)
        self.assertEqual(r["today"]["profit"], D("66404.20"))
        self.assertEqual(r["previous"]["profit"], D("72744.70"))
        expected = "7699.20 -2624.00 -1430.00 -115.70 -90.00 -9780.00"
        self.assertEqual(list(r["effects"].values()), list(map(D, expected.split())))
        self.assertEqual(sum(r["effects"].values()), D("-6340.50"))
        self.assertEqual(sum(p["loss"] for p in r["items"]), 7134)

    def test_chain_substitution_on_random_pairs(self):
        rng = random.Random(123)

        def sample():
            q = rng.randrange(21)
            return day(dict(q=q, rev=D(rng.randrange(10000000)) / 100 if q else D(0),
                            rate=D(rng.randrange(10001)) / 100, cost=D(rng.randrange(800)),
                            ship=D(rng.randrange(150)), ads=D(rng.randrange(500))))

        for _ in range(2500):
            old, new = sample(), sample()
            self.assertEqual(sum(factors(old, new)), new["profit"] - old["profit"])

    def test_growth_requires_stock(self):
        lamp = self.by_sku["DM-001"]
        self.assertTrue(lamp["growing"])
        self.assertEqual(allowed(lamp), ["rush", "transfer"])
        self.assertEqual(lamp["risk"], D("40121.70"))
        self.assertEqual((lamp["buy"], lamp["urgent"]), (210, 51))
        self.assertTrue(self.by_sku["DM-004"]["green"])

    def test_thresholds(self):
        base = dict(self.by_sku["DM-004"], days=7, lead=7, trend=-30, pp=-5, drr=15, margin=15)
        self.assertEqual(flags(base)["status"], "white")
        self.assertTrue(flags(dict(base, drr=10, trend=30))["green"])
        self.assertEqual(flags(dict(base, days=D("6.99")))["status"], "red")

    def test_zero_sales_and_no_baseline(self):
        row = dict(parse(CSV, "csv")[0][0], rev=D(0), q=0, ads=D(500), stock=0)
        data = analyze([[row]])
        p = data["items"][0]
        self.assertIsNone(data["previous"])
        self.assertIsNone(p["drr"])
        self.assertIsNone(p["days"])
        self.assertIn("waste", p["signals"])
        self.assertIsNone(simulate(p, "p10")["be"])
        self.assertEqual(simulate(p, "a20")["cases"][0][-1], 100)

    def test_ad_scenarios(self):
        mug = self.by_sku["DM-002"]
        self.assertEqual(mug["cap"], D("5243.20"))
        self.assertEqual(simulate(mug, "a20")["cases"][0][2], D("-2596.80"))
        self.assertEqual(simulate(mug, "p10")["be"], 42)
        self.assertLess(self.by_sku["DM-006"]["cap"], 0)
        vase = self.by_sku["DM-005"]
        self.assertGreater(vase["drr"], 15)
        self.assertGreater(vase["margin"], 30)

    def test_purchase_workbook(self):
        book = load_workbook(BytesIO(purchase_excel(self.report)))
        sheet = book.active
        self.assertEqual(sheet.max_row - 5, 10)
        self.assertEqual(sheet.cell(sheet.max_row, 10).value, 846220)
        self.assertEqual(sheet.cell(sheet.max_row, 8).value, 131)
        self.assertFalse(any(c.data_type in ("e", "f") for row in sheet for c in row))
        book.close()


class RecommendationTests(unittest.IsolatedAsyncioTestCase):
    async def test_protocols_and_rejected_answers(self):
        expected = fixture("example-output.json")
        good = json.dumps(expected)
        bad = dict(expected, i1="grow")
        self.assertNotIn("grow", fixture("example-input.json")["items"]["i1"]["allowed"])
        cases = {
            "valid": good,
            "missing": "{}",
            "foreign": json.dumps(dict(expected, i999="keep")),
            "forbidden": json.dumps(bad),
            "invented": json.dumps(dict(expected, i1="Выручка 999 ₽")),
            "duplicate": '{"i1":"rush",' + good[1:],
            "truncated": good[:-1],
            "timeout": None,
            "unavailable": None,
        }
        for kind in ("liteai", "openai", "custom", "anthropic"):
            config = {"AI_PROVIDER": kind, f"{kind.upper()}_MODEL": "mock-model",
                      f"{kind.upper()}_API_KEY": "mock", f"{kind.upper()}_BASE_URL": "https://example.invalid/v1"}
            for scenario, raw in cases.items():
                with self.subTest(provider=kind, scenario=scenario):
                    calls = []

                    def respond(request):
                        calls.append(request)
                        if scenario == "timeout":
                            raise httpx.ReadTimeout("mock")
                        if scenario == "unavailable":
                            return httpx.Response(503)
                        if kind == "anthropic":
                            return httpx.Response(200, json={"content": [{"type": "text", "text": raw}]})
                        return httpx.Response(200, json={"choices": [{"message": {"content": raw}}]})

                    report = example()
                    await recommend(report, env=config, transport=httpx.MockTransport(respond))
                    self.assertEqual(len(calls), 1)
                    req = calls[0]
                    body = json.loads(req.content)
                    self.assertEqual(json.loads(body["messages"][-1]["content"]), fixture("example-input.json"))
                    if kind == "anthropic":
                        self.assertEqual(req.url.path, "/v1/messages")
                        self.assertEqual(req.headers["x-api-key"], "mock")
                        self.assertEqual(body["system"], PROMPT)
                    else:
                        self.assertEqual(req.url.path, "/v1/chat/completions")
                        self.assertEqual(req.headers["Authorization"], "Bearer mock")
                        self.assertEqual(body["messages"][0]["content"], PROMPT)
                    self.assertEqual(report["mode"], kind if scenario == "valid" else "demo")
                    for i, p in enumerate(report["items"], 1):
                        action = expected[f"i{i}"] if scenario == "valid" else allowed(p)[0]
                        self.assertEqual(p["action"], action)

    async def test_saved_reports_and_navigation(self):
        r = example()
        await recommend(r, env={"AI_PROVIDER": "demo"})
        r["id"] = "mockreport"
        with TemporaryDirectory() as tmp, patch.object(cfg, "DATA", Path(tmp)):
            bot.save(11, r)
            self.assertIsNone(bot.load(22))
            cached = bot.load(11)
            self.assertEqual(cached, r)
        pending, visited = {"summary"}, set()
        while pending:
            route = pending.pop()
            visited.add(route)
            text, markup = render(cached, route)
            self.assertLessEqual(len(text), 4096)
            for row in markup.inline_keyboard:
                for button in row:
                    self.assertLessEqual(len(button.callback_data.encode()), 64)
                    target = button.callback_data.split(":", 1)[1]
                    if target not in visited and target not in {"excel", "sample", "upload", "demo"}:
                        pending.add(target)
        self.assertTrue({"all", "loss", "gain", "buy", "calc", "why"} <= visited)


if __name__ == "__main__":
    unittest.main()
