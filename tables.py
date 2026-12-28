import csv
import re
from datetime import date, datetime
from decimal import Decimal as D
from io import BytesIO, StringIO
from zipfile import ZipFile

import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import settings as cfg

COLUMNS = ["Дата", "Артикул", "Название товара", "Количество заказанных единиц",
           "Выручка", "Расходы на рекламу", "Остаток на складе", "Себестоимость единицы",
           "Комиссия маркетплейса в процентах", "Логистика на единицу", "Срок поставки в днях"]
KEYS = "day sku name q rev ads stock cost rate ship lead".split()


class InvalidReport(ValueError):
    pass


def csv_rows(data):
    for encoding in ("utf-8-sig", "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "cp1251"):
        try:
            text = data.decode(encoding).lstrip()
            break
        except UnicodeError:
            continue
    else:
        raise InvalidReport("Сохраните CSV в кодировке UTF-8.")
    header = text.partition("\n")[0]
    sep = max((";", ",", "\t"), key=header.count)
    yield from csv.reader(StringIO(text), delimiter=sep, strict=True)


def excel_rows(data):
    with ZipFile(BytesIO(data)) as archive:
        if sum(f.file_size for f in archive.infolist()) > 52 * 1024**2:
            raise InvalidReport("Книга слишком велика после распаковки. Оставьте только таблицу.")
    book = load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
    try:
        sheet = book.worksheets[0]
        if (sheet.max_column or 0) > 256 or (sheet.max_row or 0) > cfg.MAX_ROWS + 1:
            raise InvalidReport("Уберите лишние строки и столбцы на первом листе.")
        for row in sheet.iter_rows():
            values = []
            for cell in row:
                v = cell.value
                if isinstance(v, (int, float)) and '%' in cell.number_format and '"%"' not in cell.number_format:
                    v = D(str(v)) * 100
                values.append(v)
            yield values
    finally:
        book.close()


def number(value, key):
    raw = re.sub(r"\s+", "", str(value)).replace(",", ".")
    if key == "rate":
        raw = raw.removesuffix("%")
    elif key in ("rev", "ads", "cost", "ship"):
        raw = raw.removesuffix("₽")
    if not re.fullmatch(r"\d{1,12}(\.\d{1,16})?", raw):
        raise ValueError
    n = D(raw)
    if key in ("q", "stock", "lead"):
        if n != int(n) or n > (3650 if key == "lead" else 10**8):
            raise ValueError
        return int(n)
    if key == "rate" and n > 100:
        raise ValueError
    precision = 6 if key == "rate" else 2
    if abs(n - round(n, precision)) > D("0.00000001"):
        raise ValueError
    return round(n, precision)


def convert(v, key):
    if v is None or not str(v).strip() or isinstance(v, bool):
        raise ValueError
    if key == "day":
        if isinstance(v, date):
            return v.strftime("%Y-%m-%d")
        for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(str(v).strip(), fmt).date().isoformat()
            except ValueError:
                pass
        raise ValueError
    if key in ("sku", "name"):
        text = " ".join(str(v).split())
        if len(text) > (64 if key == "sku" else 120) or re.search(r"[\x00-\x1f]", text):
            raise ValueError
        return text
    return number(v, key)


def parse(data, extension):
    if extension not in ("csv", "xlsx"):
        raise InvalidReport("Поддерживаются только CSV и XLSX.")
    if not data or len(data) > cfg.MAX_BYTES:
        raise InvalidReport("Пришлите непустой файл до 8 МБ.")
    rows = (excel_rows if extension == "xlsx" else csv_rows)(data)
    records, positions, seen = [], [], set()
    try:
        for i, row in enumerate(rows, 1):
            if i > cfg.MAX_ROWS + 1:
                raise InvalidReport(f"Допустимо до {cfg.MAX_ROWS} строк с данными.")
            if not any(v is not None and str(v).strip() for v in row):
                continue
            if not positions:
                headers = [" ".join(str(v).casefold().split()).rstrip(".") for v in row]
                for title in COLUMNS:
                    if headers.count(title.casefold()) != 1:
                        raise InvalidReport(f"Нужен один столбец «{title}». Сверьте шапку с примером.")
                    positions.append(headers.index(title.casefold()))
                continue
            record = {}
            for title, key, pos in zip(COLUMNS, KEYS, positions):
                try:
                    record[key] = convert(row[pos], key)
                except (IndexError, ValueError, ArithmeticError):
                    raise InvalidReport(f"Строка {i}, «{title}». Проверьте формат и значение.") from None
            if record["rev"] and not record["q"]:
                raise InvalidReport(f"Строка {i}. Есть выручка при нуле заказанных единиц.")
            pair = record["day"], record["sku"]
            if pair in seen:
                raise InvalidReport(f"Строка {i}. Повтор артикула за один день.")
            seen.add(pair)
            records.append(record)
    except InvalidReport:
        raise
    except Exception:
        raise InvalidReport("Не удалось прочитать файл. Проверьте формат CSV или первый лист XLSX.") from None
    finally:
        rows.close()
    if not records:
        raise InvalidReport("После заголовков нет данных.")
    frame = pd.DataFrame(records, dtype=object).sort_values(["sku", "day"])
    days = sorted(frame.day.unique())
    if (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days + 1 != len(days):
        raise InvalidReport("В датах есть пропуски. Нужны последовательные дни.")
    if len(frame) != frame.sku.nunique() * len(days):
        raise InvalidReport("Для каждого артикула нужна строка на каждый день, включая дни без продаж.")
    return [part.to_dict("records") for _, part in frame.groupby("sku", sort=False)]


def purchase_excel(report):
    items = [p for p in report["items"] if p["buy"]]
    wb = Workbook()
    ws = wb.active
    ws.title = "Закупка"
    ws.sheet_view.showGridLines = False
    ws.freeze_panes = "D5"
    ws.merge_cells("A1:J1")
    ws["A1"] = f'MarketPulse   /   Заявка на закупку за {date.fromisoformat(report["date"]):%d.%m.%Y}'
    ws.merge_cells("A2:J2")
    ws["A2"] = (f"Цель — запас на {cfg.TARGET} дней после поставки. Срочную часть получите до исчерпания остатка. "
                "Убыточные позиции согласуйте отдельно.")
    ws.append([])
    ws.append(["Приоритет", "Артикул", "Наименование", "Остаток, шт.", "Продажи, шт./день",
               "Срок, дней", "Заказать, шт.", "Из них срочно, шт.", "Цена закупки, ₽", "Сумма, ₽"])
    for p in sorted(items, key=lambda x: (not x["urgent"], x["days"] - x["lead"], -x["risk"])):
        status = "Срочно" if p["urgent"] else "План"
        if p["profit"] < 0:
            status += " / убыток"
        ws.append([status, p["sku"], p["name"], p["stock"], round(p["avg"], 2), p["lead"],
                   p["buy"], p["urgent"], p["cost"], p["budget"]])
        for col in (2, 3):
            ws.cell(ws.max_row, col).data_type = "s"
    last = ws.max_row
    if items:
        ws.auto_filter.ref = f"A4:J{last}"
    ws.append(["Итого", None, None, None, None, None, sum(p["buy"] for p in items),
               sum(p["urgent"] for p in items), None, sum(p["budget"] for p in items)])
    for col, width in enumerate([24, 21, 39, 15, 17, 14, 16, 18, 19, 23], 1):
        ws.column_dimensions[get_column_letter(col)].width = width
    for i, row in enumerate(ws, 1):
        head = i in (1, 4)
        total = i == ws.max_row
        ws.row_dimensions[i].height = 8 if i == 3 else 36 if head else 64 if 4 < i < ws.max_row else 27
        for c in row:
            color = "163652" if head else "DBF2EB" if total else "F1F6FA" if i % 2 == 0 else "FFFFFF"
            if 4 < i < ws.max_row and c.column == 1 and c.value.startswith("Срочно"):
                color = "FFE1D8"
            c.fill = PatternFill("solid", fgColor=color)
            c.font = Font(name="Calibri", size=15 if i == 1 else 11, bold=head or total,
                          color="FFFFFF" if head else "153650")
            c.alignment = Alignment(vertical="center", wrap_text=True,
                                    horizontal="center" if i == 4 else "left" if c.column < 4 else "right")
            if i >= 5 and c.column in (9, 10):
                c.number_format = '#,##0.00 "₽"'
            if i >= 5 and c.column == 5:
                c.number_format = '0.00'
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
