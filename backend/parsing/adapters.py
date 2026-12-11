"""解析格式版本 1。坐标单位为 PDF 点，原点均为左上角。"""

import itertools
import re

UNIT = re.compile(r"单位\s*[：:]\s*[^，。；;\n]+")
HEADING = re.compile(r"^([一二三四五六七八九十]+、|第[一二三四五六七八九十]+[章节])")


def order_blocks(pages):
    """按页内坐标编号表格，保留上方单独列出的单位。"""
    for page in pages:
        blocks = page["blocks"]
        blocks.sort(key=lambda b: (round(b["bbox"][1], 1), b["bbox"][0]))
        table_no = 0
        for index, block in enumerate(blocks):
            if block["type"] != "table":
                continue
            table_no += 1
            block["table"] = table_no
            block["unit"] = ""
            for earlier in reversed(blocks[:index]):
                if earlier["type"] == "table" or block["bbox"][1] - earlier["bbox"][3] > 48:
                    break
                match = UNIT.search(earlier.get("text", ""))
                if match:
                    block["unit"] = match.group().strip()
                    break
    return {"schema_version": 1, "pages": pages}


# 日期或报告期可以是列标题；金额、比率、股数仍按数据格处理。
PERIOD = r"[12]\d{3}年(?:度|(?:\d{1,2}[-－至])?\d{1,2}月(?:\d{1,2}日)?)?"
REPORT_PERIOD = re.compile(rf"{PERIOD}(?:[/／]{PERIOD})*")


def plumber_headers(rows):
    """识别文字或报告期表头，以及拆开上层合并单元格的子表头。"""
    headers = []
    previous = None
    for row in rows:
        values = ["".join(cell.split()) for cell in row if cell]
        if not values or any(
            re.search(r"\d", cell) and not REPORT_PERIOD.fullmatch(cell) for cell in values
        ):
            break
        if previous is not None and not any(
            upper is None and lower for upper, lower in zip(previous, row)
        ):
            break
        headers.extend(row)
        previous = row
    return headers


def _plumber_page(page):
    blocks = []
    tables = page.find_tables()
    for table in tables:
        rows = table.extract()
        blocks.append(
            {
                "type": "table",
                "page": page.page_number,
                "bbox": list(table.bbox),
                "rows": rows,
                "headers": plumber_headers(rows),
                "column_edges": sorted({cell[0] for cell in table.cells} | {table.bbox[2]}),
            }
        )

    def outside_tables(obj):
        if obj["object_type"] != "char":
            return True
        x = (obj["x0"] + obj["x1"]) / 2
        y = (obj["top"] + obj["bottom"]) / 2
        return not any(l <= x < r and t <= y < b for l, t, r, b in (tbl.bbox for tbl in tables))

    for line in page.filter(outside_tables).extract_text_lines(return_chars=False):
        value = line["text"]
        blocks.append(
            {
                "type": "title" if HEADING.match(value.strip()) else "paragraph",
                "page": page.page_number,
                "text": value,
                "bbox": [line[key] for key in ("x0", "top", "x1", "bottom")],
            }
        )
    return {
        "page": page.page_number,
        "width": float(page.width),
        "height": float(page.height),
        "blocks": blocks,
    }


def pdfplumber_document(stream):
    import pdfplumber

    with pdfplumber.open(stream) as pdf:
        pages = []
        for page in pdf.pages:
            pages.append(_plumber_page(page))
            page.close()
    result = order_blocks(pages)
    for first, second in itertools.pairwise(pages):
        last = next((b for b in reversed(first["blocks"]) if b["type"] == "table"), None)
        first_table = next((b for b in second["blocks"] if b["type"] == "table"), None)
        if not last or not first_table or not last["headers"]:
            continue
        # 新表自带不同表头，即使上下页的列线恰好对齐也不能继承旧表头。
        if first_table["headers"] and first_table["headers"] != last["headers"]:
            continue
        # 仅在上下两片靠近页边、列线重合、之间没有正文时延续表头。
        previous = [b for b in first["blocks"] if b["bbox"][1] >= last["bbox"][3]]
        preceding = [b for b in second["blocks"] if b["bbox"][3] <= first_table["bbox"][1]]
        if any(not re.fullmatch(r"[\s\d—－/-]*", b.get("text", "")) for b in previous + preceding):
            continue
        left, right = last["column_edges"], first_table["column_edges"]
        if (
            last["bbox"][3] >= first["height"] * 0.77
            and first_table["bbox"][1] <= second["height"] * 0.23
            and len(left) == len(right)
            and all(abs(a - b) <= 2 for a, b in zip(left, right))
        ):
            first_table["continued_from"] = {"page": first["page"], "table": last["table"]}
            first_table["headers"] = last["headers"]
            first_table["unit"] = first_table["unit"] or last["unit"]
    return result


def docling_document(document):
    pages = {
        num: {
            "page": num,
            "width": float(p.size.width),
            "height": float(p.size.height),
            "blocks": [],
        }
        for num, p in sorted(document.pages.items())
    }
    for item, _level in document.iterate_items():
        if not getattr(item, "prov", None):
            continue
        # 多页合并表缺少逐格页号时绝不在续页复制整张表。
        prov = item.prov[0]
        page = pages[prov.page_no]
        box = prov.bbox.to_top_left_origin(page["height"])
        block = {"page": prov.page_no, "bbox": [box.l, box.t, box.r, box.b]}
        if item.label.value == "table":
            data = item.data
            rows = [[None] * data.num_cols for _ in range(data.num_rows)]
            headers = set()
            for cell in data.table_cells:
                r, c = cell.start_row_offset_idx, cell.start_col_offset_idx
                rows[r][c] = cell.text
                if cell.column_header:
                    headers.add(r)
            block.update(
                type="table",
                rows=rows,
                headers=[cell for r in sorted(headers) for cell in rows[r]],
                source_pages=sorted({p.page_no for p in item.prov}),
            )
        elif hasattr(item, "text"):
            block.update(
                type="title" if item.label.value in ("title", "section_header") else "paragraph",
                text=item.text,
            )
        else:
            continue
        page["blocks"].append(block)
    return order_blocks(list(pages.values()))
