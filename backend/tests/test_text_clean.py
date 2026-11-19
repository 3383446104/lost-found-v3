# -*- coding: utf-8 -*-
"""标题关键词化（`app/utils/text_clean.py`）测试。

用例取自**生产库真实标题**（lost_found.db 全 42 条），覆盖：

1. 「地点 + 动作 + 量词 + 物品」的标准捡到句式；
2. 「谁的 X 丢在…」与「谁的 X」两种领属句式；
3. 社交化口语（「有没有人…啊」「哪个宝子…吗」）；
4. **不该动**的纯名词标题（幂等性）；
5. 残缺标题剥空时**退回原串**，不产出比原文更差的短串。
"""
import os
import sys

import pytest

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.utils.text_clean import clean_title  # noqa: E402


@pytest.mark.parametrize("raw,expected", [
    # 标准捡到句式
    ("操场捡到一个宿舍房卡", "宿舍房卡"),
    ("捡到一个身份证", "身份证"),
    ("路边看到一个身份证", "身份证"),
    ("捡到一张假条", "假条"),
    ("S2-403捡到一个充电宝", "充电宝"),
    ("三教505捡到一个U盘", "U盘"),
    ("实验室捡到一个手串", "手串"),
    ("在二教404发现一个落下的保温杯", "保温杯"),
    ("谁在S3-205教室落下一部手机", "手机"),
    ("捡到一个丢失左边耳朵的蓝牙耳机", "左边耳朵的蓝牙耳机"),
    # 领属句式
    ("谁的衣服丢在了3号教学楼303教室", "衣服"),
    ("谁的卡套", "卡套"),
    # 口语/语气词
    ("哪个宝子捡到了我的伞啊", "伞"),
    ("有没有人捡到一个书包挂件啊", "书包挂件"),
    ("有人捡到一把伞吗，条纹图案的", "伞，条纹图案"),
    ("有没有谁捡到了这个带卡通图案的蓝牙耳机", "带卡通图案的蓝牙耳机"),
    # 纯名词：一个字都不该动
    ("黑色中性笔", "黑色中性笔"),
    ("蓝牙耳机", "蓝牙耳机"),
    ("眼镜", "眼镜"),
    ("手机充电器", "手机充电器"),
    # 句首量词
    ("一本蓝色的笔记本", "蓝色的笔记本"),
])
def test_clean_title(raw, expected):
    assert clean_title(raw) == expected


@pytest.mark.parametrize("raw", [
    "黑色中性笔", "蓝牙耳机", "宿舍房卡", "U盘", "伞",
])
def test_clean_title_is_idempotent(raw):
    """幂等：向量已按清洗后文本编码，反复跑不能继续缩短。"""
    assert clean_title(clean_title(raw)) == clean_title(raw)


def test_empty_input():
    assert clean_title("") == ""
    assert clean_title(None) == ""


def test_falls_back_to_original_when_nothing_extractable():
    """残缺标题剥完为空 → 退回原串（宁可原样，也不要更差的短串）。"""
    assert clean_title("谁在落下") == "谁在落下"
