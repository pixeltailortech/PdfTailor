"""Image to text: layout of OCR lines, picture preparation, and whole pictures read by the engine."""

import glob
import os

import numpy as np
import pytest

from pdftailor_engine import imagetext
from pdftailor_engine.imagetext import join_text, layout, load_frames, prepare
from pdftailor_engine.ocr.base import OcrLine
from pdftailor_engine.ocr.tesseract import find_tesseract


def L(text, x, y, w, h=20, conf=95.0):
    return OcrLine(text, x, y, w, h, conf)


# --------------------------------------------------------------------------- joining
def test_join_text_follows_the_script():
    assert join_text("九份位於新北市", "瑞芳區") == "九份位於新北市瑞芳區"
    assert join_text("Text Grab is a", "small tool") == "Text Grab is a small tool"
    assert join_text("conver-", "sion") == "conversion"
    assert join_text("PP-OCR 使用", "ONNX") == "PP-OCR 使用ONNX"
    assert join_text("Hello", ", world") == "Hello, world"


# --------------------------------------------------------------------------- layout
def test_wrapped_lines_join_into_one_paragraph():
    lines = [
        L("九份位於新北市瑞芳區基隆山山腰，早年因金礦開採", 0, 0, 500),
        L("而興盛，聚落建築順應山勢呈階梯狀分布。", 0, 32, 380),
        L("隨著觀光產業轉型，每日湧入大量自由行與團客，若", 40, 64, 460),  # indented first line
        L("缺乏妥善之時間規劃，極易發生人流壅塞。", 0, 96, 360),
    ]
    plain, merged = layout(lines)
    assert plain.split("\n") == [l.text for l in lines]
    assert merged.split("\n") == [
        "九份位於新北市瑞芳區基隆山山腰，早年因金礦開採而興盛，聚落建築順應山勢呈階梯狀分布。",
        "隨著觀光產業轉型，每日湧入大量自由行與團客，若缺乏妥善之時間規劃，極易發生人流壅塞。",
    ]


def test_gap_between_blocks_is_a_blank_line_and_headings_stand_alone():
    lines = [
        L("1.1 研究背景", 0, 0, 200, h=30),
        L("九份位於新北市瑞芳區基隆山山腰，早年因金礦開", 0, 60, 500),
        L("採而興盛。", 0, 92, 100),
        L("第二段落從這裡開始，與上一段之間空了一大段距", 0, 170, 500),
        L("離。", 0, 202, 40),
    ]
    plain, merged = layout(lines)
    assert plain == "1.1 研究背景\n\n九份位於新北市瑞芳區基隆山山腰，早年因金礦開\n採而興盛。\n\n第二段落從這裡開始，與上一段之間空了一大段距\n離。"
    assert merged == "1.1 研究背景\n\n九份位於新北市瑞芳區基隆山山腰，早年因金礦開採而興盛。\n\n第二段落從這裡開始，與上一段之間空了一大段距離。"


def test_list_items_stay_apart_and_their_wrapped_lines_join():
    lines = [
        L("• 交通票券與支付工具：備妥儲值充足之悠遊卡或一", 0, 0, 500),
        L("卡通，以便搭乘台鐵區間車。", 24, 32, 300),
        L("• 山城步行裝備配置：九份核心景區以石階坡道為主", 0, 64, 500),
        L("，建議穿著防滑鞋。", 24, 96, 200),
    ]
    _, merged = layout(lines)
    assert merged.split("\n") == [
        "• 交通票券與支付工具：備妥儲值充足之悠遊卡或一卡通，以便搭乘台鐵區間車。",
        "• 山城步行裝備配置：九份核心景區以石階坡道為主，建議穿著防滑鞋。",
    ]


def test_any_bullet_shape_starts_an_item():
    lines = [L("‧ 第一項很長很長很長很長很長很長很長很長很長很長", 0, 0, 500), L("‧ 第二項", 0, 32, 90),
             L("（一）第三項很長很長很長很長很長很長很長很長很長", 0, 64, 500), L("1. 第四項", 0, 96, 90)]
    _, merged = layout(lines)
    assert merged.count("\n") == 3


def test_columns_on_one_row_are_separated_by_a_tab_and_not_merged():
    lines = [
        L("時段", 0, 0, 40), L("地點", 200, 1, 40), L("停留", 400, 0, 40),
        L("08:30", 0, 32, 50), L("台北車站", 200, 33, 80), L("70 分鐘", 400, 32, 70),
    ]
    plain, merged = layout(lines)
    assert plain == "時段\t地點\t停留\n08:30\t台北車站\t70 分鐘"
    assert merged == plain


def test_rows_are_read_top_to_bottom_whatever_order_the_engine_gives():
    lines = [L("第二行", 0, 32, 60), L("第一行", 0, 0, 60), L("右邊", 300, 2, 40)]
    plain, _ = layout(lines)
    assert plain == "第一行\t右邊\n第二行"


def test_nothing_read_gives_empty_text():
    assert layout([]) == ("", "")
    assert layout([L("   ", 0, 0, 10)]) == ("", "")


# --------------------------------------------------------------------------- loading / preparing
def test_transparent_png_is_laid_on_white(tmp_path):
    from PIL import Image

    p = tmp_path / "t.png"
    im = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
    im.putpixel((5, 5), (0, 0, 0, 255))
    im.save(p)
    (rgb,) = load_frames(str(p))
    assert rgb.shape == (20, 40, 3)
    assert tuple(rgb[0, 0]) == (255, 255, 255)
    assert tuple(rgb[5, 5]) == (0, 0, 0)


def test_every_page_of_a_tiff_and_exif_rotation(tmp_path):
    from PIL import Image

    p = tmp_path / "m.tif"
    a = Image.new("RGB", (30, 10), "white")
    b = Image.new("RGB", (30, 10), "black")
    a.save(p, save_all=True, append_images=[b])
    frames = load_frames(str(p))
    assert len(frames) == 2 and frames[1].max() == 0

    q = tmp_path / "r.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6  # stored sideways: show rotated 90°
    Image.new("RGB", (30, 10), "white").save(q, exif=exif)
    (rgb,) = load_frames(str(q))
    assert rgb.shape[:2] == (30, 10)


def test_display_images_follow_what_the_ocr_saw(tmp_path):
    from PIL import Image

    from pdftailor_engine.imagetext import display_images

    plain = tmp_path / "a.png"
    Image.new("RGB", (30, 10), "white").save(plain)
    made = []
    tmp = lambda i: made.append(str(tmp_path / f"f{i}.png")) or made[-1]  # noqa: E731
    assert display_images(str(plain), load_frames(str(plain)), tmp) == [str(plain)]

    q = tmp_path / "r.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.new("RGB", (30, 10), "white").save(q, exif=exif)
    (shown,) = display_images(str(q), load_frames(str(q)), tmp)
    assert shown != str(q) and Image.open(shown).size == (10, 30)  # upright, as read

    t = tmp_path / "m.tif"
    Image.new("RGB", (30, 10), "white").save(t, save_all=True, append_images=[Image.new("RGB", (30, 10), "black")])
    assert len(display_images(str(t), load_frames(str(t)), tmp)) == 2


def test_unreadable_file_is_a_user_error(tmp_path):
    p = tmp_path / "x.png"
    p.write_bytes(b"not a picture")
    with pytest.raises(ValueError, match="無法讀取圖片"):
        load_frames(str(p))


def test_small_dark_screenshot_is_scaled_padded_and_inverted():
    rgb = np.full((300, 600, 3), 30, np.uint8)
    p = prepare(rgb)
    assert p.scale == 3.0 and p.inverted
    assert p.rgb.shape[0] == 900 + 2 * p.pad
    assert p.rgb.mean() > 200
    big = prepare(np.full((2400, 1800, 3), 255, np.uint8))
    assert big.scale == 1.0 and not big.inverted


def test_boxes_map_back_to_the_picture():
    p = imagetext.Prepared(np.zeros((1, 1, 3), np.uint8), 2.0, 16, False)
    (l,) = imagetext.to_original([L("字", 116, 36, 40, 20)], p)
    assert (l.x, l.y, l.w, l.h) == (50, 10, 20, 10)
    (l,) = imagetext.to_original([L("山腰, 早年: 13:00", 0, 0, 1)], p)
    assert l.text == "山腰，早年：13:00"


# --------------------------------------------------------------------------- whole pictures
def _cjk_font():
    pats = [r"C:\Windows\Fonts\msjh.ttc", r"C:\Windows\Fonts\mingliu.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "/usr/share/fonts/**/NotoSansCJK*.ttc"]
    for p in pats:
        hits = glob.glob(p, recursive=True)
        if hits:
            return hits[0]
    return None


def _picture(path, rows, size=28, fg=(20, 20, 20), bg=(255, 255, 255), width=900, pitch=48, x=30):
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.truetype(_cjk_font(), size)
    im = Image.new("RGB", (width, 40 + pitch * len(rows)), bg)
    d = ImageDraw.Draw(im)
    for i, t in enumerate(rows):
        if t:
            d.text((x, 20 + pitch * i), t, font=font, fill=fg)
    im.save(path)
    return str(path)


needs_ocr = pytest.mark.skipif(find_tesseract() is None or _cjk_font() is None, reason="needs an OCR engine and a CJK font")


def _close(a: str, b: str) -> float:
    import difflib

    return difflib.SequenceMatcher(None, a.replace(" ", ""), b.replace(" ", "")).ratio()


@needs_ocr
def test_picture_is_read_in_paragraphs(tmp_path):
    from pdftailor_engine.service import Session

    pic = _picture(tmp_path / "p.png", ["圖片轉文字功能測試", "", "九份位於新北市瑞芳區基隆山山腰，", "早年因金礦開採而興盛。"])
    s = Session()
    try:
        r = s.ocr_image(pic)
    finally:
        s.dispose()
    assert r["frames"] == 1 and r["width"] == 900 and r["images"] == [pic]
    blocks = r["merged"].split("\n\n")
    assert len(blocks) == 2
    assert _close(blocks[0], "圖片轉文字功能測試") > 0.8
    assert _close(blocks[1], "九份位於新北市瑞芳區基隆山山腰，早年因金礦開採而興盛。") > 0.8
    assert r["text"].count("\n") >= 3
    assert all(0 <= l["x"] < 900 for l in r["lines"])


@needs_ocr
def test_small_dark_mode_screenshot_is_read(tmp_path):
    from pdftailor_engine.service import Session

    pic = _picture(tmp_path / "d.png", ["深色模式的截圖文字"], size=15, fg=(230, 230, 230), bg=(32, 33, 36), width=260, pitch=24, x=4)
    s = Session()
    try:
        r = s.ocr_image(pic)
    finally:
        s.dispose()
    assert _close(r["merged"], "深色模式的截圖文字") > 0.7


def test_missing_picture_is_a_user_error(tmp_path):
    from pdftailor_engine.service import EngineError, Session

    s = Session()
    try:
        with pytest.raises(EngineError, match="找不到圖片"):
            s.ocr_image(str(tmp_path / "none.png"))
    finally:
        s.dispose()
