"""The JSON Lines protocol, driven through a real subprocess like the WPF shell does."""
import json
import os
import subprocess
import sys
import threading

import pytest

from fixtures import TextItem, make_text_pdf

ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Client:
    def __init__(self, tmp):
        env = dict(os.environ, LOCALAPPDATA=str(tmp), PYTHONPATH=ENGINE_DIR)
        self.p = subprocess.Popen(
            [sys.executable, "-m", "pdftailor_engine"], cwd=ENGINE_DIR, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
        )
        self.ready = json.loads(self.p.stdout.readline())
        self.events = []

    def send(self, i, cmd, **args):
        self.p.stdin.write(json.dumps({"id": i, "cmd": cmd, "args": args}, ensure_ascii=False) + "\n")
        self.p.stdin.flush()

    def recv(self, i):
        while True:
            m = json.loads(self.p.stdout.readline())
            if "event" in m:
                self.events.append(m)
                continue
            if m.get("id") == i:
                return m

    def call(self, i, cmd, **args):
        self.send(i, cmd, **args)
        return self.recv(i)

    def close(self):
        try:
            self.call(999, "shutdown")
            self.p.wait(10)
        finally:
            if self.p.poll() is None:
                self.p.kill()


@pytest.fixture
def client(tmp_path):
    c = Client(tmp_path)
    yield c
    c.close()


def test_ready_and_errors(client):
    assert client.ready["event"] == "ready" and "version" in client.ready
    assert client.call(1, "ping")["result"] == {"pong": True}
    r = client.call(2, "nope")
    assert r["ok"] is False and r["error"]["code"] == "bad-request"
    r = client.call(3, "open", path="/definitely/missing.pdf")
    assert r["ok"] is False and r["error"]["code"] == "user"
    r = client.call(4, "analyze", page=1)
    assert r["error"]["code"] == "user"  # nothing open yet
    client.p.stdin.write("this is not json\n")
    client.p.stdin.flush()
    assert client.call(5, "ping")["ok"]  # still serving


def test_open_analyze_preview_export(client, tmp_path):
    src = make_text_pdf(str(tmp_path / "a.pdf"), [TextItem(72, 100, "Invoice total 1200", size=14)])
    o = client.call(1, "open", path=src)
    assert o["ok"] and o["result"]["pageCount"] == 1 and o["result"]["pages"][0]["textLayer"] == "visible"
    a = client.call(2, "analyze", page=1)
    assert a["ok"] and a["result"]["mode"] == "text"
    assert any(e["event"] == "progress" and e["id"] == 2 for e in client.events)
    b = a["result"]["blocks"][0]
    edit = dict(b, originalText=b["text"], originalBounds=b["bounds"], text="Invoice total 3400")
    pv = client.call(3, "preview", edits=[edit])
    assert pv["ok"] and os.path.isfile(pv["result"]["images"][0]["path"])
    out = str(tmp_path / "out.pdf")
    ex = client.call(4, "export", edits=[edit], out=out)
    assert ex["ok"] and ex["result"]["verify"]["ok"] and os.path.isfile(out)
    r = client.call(5, "export", edits=[edit], out=src)
    assert r["error"]["code"] == "user"  # never overwrite the original
    f = client.call(6, "fonts")
    assert f["ok"] and len(f["result"]["families"]) > 3


def test_ocr_image_without_an_open_pdf(client, tmp_path):
    r = client.call(1, "ocrImage", path=str(tmp_path / "none.png"))
    assert r["ok"] is False and r["error"]["code"] == "user"
    from PIL import Image

    pic = tmp_path / "blank.png"
    Image.new("RGB", (200, 80), "white").save(pic)
    r = client.call(2, "ocrImage", path=str(pic))
    if not r["ok"]:  # no OCR engine on this machine
        assert r["error"]["code"] == "user"
        return
    res = r["result"]
    assert res["frames"] == 1 and res["width"] == 200 and res["text"] == "" and res["lines"] == []


def test_mask_command_writes_a_masked_copy(client, tmp_path):
    from docx import Document

    src = tmp_path / "a.docx"
    d = Document()
    d.add_paragraph("立約人：王小明，手機 0912-345-678")
    d.save(src)
    out = tmp_path / "20261123_a.docx"
    r = client.call(1, "mask", path=str(src), out=str(out), types=["name", "mobile"], terms=[])
    assert r["ok"], r
    res = r["result"]
    assert res["count"] == 2 and res["counts"] == {"name": 1, "mobile": 1}
    assert "original" not in res["found"][0]
    assert Document(out).paragraphs[0].text == "立約人：＊＊＊，手機 ************"
    assert Document(src).paragraphs[0].text.startswith("立約人：王小明")  # the original is untouched
    r = client.call(2, "mask", path=str(src), out=str(src))
    assert r["ok"] is False and r["error"]["code"] == "user"


def test_mask_review_commands(client, tmp_path):
    from docx import Document

    src = tmp_path / "a.docx"
    d = Document()
    d.add_paragraph("立約人：王小明。會後王小明另行簽名。")
    d.save(src)
    r = client.call(1, "maskScan", path=str(src))
    assert r["ok"], r
    assert [c["name"] for c in r["result"]["names"]] == ["王小明"]
    r = client.call(2, "maskCount", paths=[str(src)], names=["王小明"])
    assert r["result"]["names"]["王小明"]["count"] == 2
    out = tmp_path / "b.docx"
    r = client.call(3, "mask", path=str(src), out=str(out), names=[{"name": "王小明", "source": "使用者確認"}])
    assert r["ok"] and r["result"]["counts"] == {"name": 2}
    assert "王小明" not in Document(out).paragraphs[0].text
    assert client.call(4, "maskForget")["ok"]


def test_table_commands_without_an_open_pdf(client, tmp_path):
    r = client.call(1, "tableScan", source={"kind": "image", "path": str(tmp_path / "none.png")})
    assert r["ok"] is False and r["error"]["code"] == "user"
    r = client.call(2, "tableScan")
    assert r["ok"] is False and r["error"]["code"] == "bad-request"
    table = {"id": "t1", "rows": 2, "cols": 2, "headerRows": 1, "rowRoles": ["header", "data"], "cells": [
        {"r": 0, "c": 0, "raw": "姓名"}, {"r": 0, "c": 1, "raw": "金額"},
        {"r": 1, "c": 0, "raw": "王小明"}, {"r": 1, "c": 1, "raw": "(1,234)", "conf": 55}]}
    r = client.call(3, "tableNormalize", table=table, rocDate="keep")
    cell = r["result"]["table"]["cells"][3]
    assert (cell["value"], cell["kind"], cell["flags"]) == (-1234, "number", ["low"])
    r = client.call(4, "tableExport", tables=[table], format="tsv")
    assert r["result"]["tsv"] == "姓名\t金額\r\n王小明\t-1234\r\n" and "<table" in r["result"]["html"]
    out = tmp_path / "20261201_截圖.csv"
    r = client.call(5, "tableExport", tables=[table], format="csv", out=str(out))
    assert r["ok"] and out.read_bytes().startswith(b"\xef\xbb\xbf")
    book = tmp_path / "20261201_截圖.xlsx"
    r = client.call(6, "tableExport", tables=[table], format="xlsx", out=str(book))
    assert r["ok"] and book.read_bytes().startswith(b"PK")
    r = client.call(8, "tableExport", tables=[table], format="xlsx", out=str(book), mode="nonsense")
    assert r["ok"] is False and r["error"]["code"] == "user"
    from PIL import Image

    pic = tmp_path / "blank.png"
    Image.new("RGB", (300, 120), "white").save(pic)
    r = client.call(7, "tableScan", source={"kind": "image", "path": str(pic)})
    if r["ok"]:
        assert r["result"]["tables"] == []
    else:  # no OCR engine on this machine
        assert r["error"]["code"] == "user"


def test_table_edit_command(client):
    table = {"id": "t1", "rows": 2, "cols": 2, "headerRows": 1, "rowRoles": ["header", "data"], "cells": [
        {"r": 0, "c": 0, "raw": "姓名 王小明", "lines": ["姓名", "王小明"]},
        {"r": 0, "c": 1, "raw": "金額 1,200", "lines": ["金額", "1,200"]},
        {"r": 1, "c": 0, "raw": "陳美玲"}, {"r": 1, "c": 1, "raw": "80"}]}
    r = client.call(1, "tableEdit", table=table, op="splitRow", r=0)
    got = r["result"]["table"]
    assert got["rows"] == 3 and got["rowRoles"] == ["header", "data", "data"]
    assert [c["text"] for c in got["cells"]] == ["姓名", "金額", "王小明", "1200", "陳美玲", "80"]
    r = client.call(2, "tableEdit", table=got, op="deleteRow", r=7)
    assert r["ok"] is False and r["error"]["code"] == "user"
    r = client.call(3, "tableEdit", table=got, op="deleteRow")
    assert r["ok"] is False and r["error"]["code"] == "bad-request"



def test_table_verify_and_chart_commands(client, tmp_path):
    rows = [["客戶", "金額"], ["甲", "100"], ["乙", "200"], ["合計", "301"]]
    table = {"id": "t1", "rows": 4, "cols": 2, "headerRows": 1, "rowRoles": ["header", "data", "data", "total"],
             "cells": [{"r": r, "c": c, "raw": v} for r, row in enumerate(rows) for c, v in enumerate(row)]}
    r = client.call(1, "tableVerify", table=table)["result"]
    assert r["summary"] == "驗算 ✗ 1 欄不符" and r["checks"][0]["message"].endswith("（差 1）")
    r = client.call(2, "tableChartOptions", table=table)["result"]
    assert r["enabled"] and r["defaults"] == {"type": "bar", "labelCol": 0, "valueCols": [1]}
    r = client.call(3, "tableChartOptions", table=table, labelCol=0, valueCols=[])["result"]
    assert not r["enabled"] and r["reason"] == "請至少選一個數值欄"
    out = tmp_path / "chart.xlsx"
    r = client.call(4, "tableExport", tables=[table], format="xlsx", out=str(out),
                    chart={"table": 0, "type": "pie", "labelCol": 0, "valueCols": [1]})
    assert r["ok"] and out.read_bytes().startswith(b"PK")
    r = client.call(5, "tableVerify")
    assert r["ok"] is False and r["error"]["code"] == "bad-request"


def test_table_merge_and_batch_commands(client, tmp_path):
    def page(name, who):
        cells = [{"r": r, "c": c, "raw": v} for r, row in enumerate([["姓名", "金額"], [who, "100"]])
                 for c, v in enumerate(row)]
        return {"rows": 2, "cols": 2, "headerRows": 1, "rowRoles": ["header", "data"], "cells": cells,
                "source": {"kind": "image", "path": str(tmp_path / name)}}

    r = client.call(1, "tableMerge", tables=[page("a.png", "甲"), page("b.png", "乙")])
    assert r["ok"] and r["result"]["conflicts"] == []
    table = r["result"]["table"]
    assert table["rows"] == 3 and table["rowPages"] == [0, 0, 1]
    assert [p["label"] for p in table["pages"]] == ["a.png", "b.png"]
    r = client.call(2, "tableExport", tables=[table], format="xlsx", out=str(tmp_path / "m.xlsx"),
                    sourceColumn=True)
    assert r["ok"] and (tmp_path / "m.xlsx").exists()
    r = client.call(3, "tableMerge", tables=[])
    assert r["ok"] is False and r["error"]["code"] == "user"
    empty = tmp_path / "empty"
    empty.mkdir()
    r = client.call(4, "tableBatch", folder=str(empty), out=str(tmp_path / "b.xlsx"))
    assert r["ok"] is False and r["error"]["code"] == "user"
    r = client.call(5, "tableBatch", paths=[str(tmp_path / "gone.png")], out=str(tmp_path / "b.xlsx"))
    assert r["ok"] and r["result"]["errors"] == 1 and (tmp_path / "b.xlsx").exists()
