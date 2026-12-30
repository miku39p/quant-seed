"""Compose, validate and store custom daily factors without handwritten formulas."""

from __future__ import annotations

import json
import math
import re
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

import numpy as np
from jsonschema import Draft202012Validator

from ..strategies._expressions import validate_expressions
from ..storage import create_schema, migrate, insert_row, sqlite_database, update_row
from .params import coerce_number, resolve_parameters

DATABASE = Path("state/custom-factors.db")
SCHEMA_VERSION = 2
MAX_FACTORS = 50
MAX_NODES = 48
MAX_DEPTH = 8
MAX_PARAMS = 12
PARAM_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
ALLOWED_SPEC = {"title", "description", "direction", "tree", "parameters"}
DIRECTIONS = {
    "high": {
        "title": "分数越高越好",
        "description": "检验和后续使用时，数值更大的股票排在前面。适合均线、动量这类越大越强的指标。",
    },
    "low": {
        "title": "分数越低越好",
        "description": "保存时对公式结果取相反数，使较小的原始值得到更高分数。适合波动率、振幅这类越小越稳的指标。",
    },
}

FIELDS = {
    "$open": {
        "title": "开盘价",
        "description": "当日复权开盘价。适合比较开盘相对位置，不包含未来交易日。",
    },
    "$close": {
        "title": "收盘价",
        "description": "当日复权收盘价。日频因子最常用的价格，信号在收盘后计算。",
    },
    "$high": {
        "title": "最高价",
        "description": "当日复权最高价。常用于振幅、突破和价格区间。",
    },
    "$low": {
        "title": "最低价",
        "description": "当日复权最低价。常与最高价一起描述当天波动范围。",
    },
    "$volume": {
        "title": "成交量",
        "description": "当日成交股数。用来衡量交易活跃程度，尚未换成金额。",
    },
    "$amount": {
        "title": "成交额",
        "description": "当日成交金额。比成交量更接近资金规模，适合量价结合。",
    },
    "$factor": {
        "title": "复权因子",
        "description": "把原始价格调整到可比口径的系数。价格字段已经复权，一般不必再乘它。",
    },
}

EXCLUDED_OPERATORS = frozenset({
    "P", "PRef", "PFeature", "Rolling", "Feature", "ChangeInstrument", "Mask", "TResample",
})

_EXPR = "expr"
_WINDOW = "window"
_LAG = "lag"
_QUANTILE = "quantile"


def _arg(name, title, description, kind=_EXPR):
    return {"name": name, "title": title, "description": description, "kind": kind}


def _op(title, description, group, args):
    return {"title": title, "description": description, "group": group, "arity": len(args), "args": args}


_SERIES = _arg("feature", "序列", "要计算的行情字段，或前面节点得到的中间结果。")
_LEFT = _arg("left", "左侧", "运算左边的序列或数值。")
_RIGHT = _arg("right", "右侧", "运算右边的序列或数值。")
_WINDOW_ARG = _arg(
    "window", "窗口",
    "回看的交易日数量，必须是正整数。窗口越大，结果越平滑，也需要更多历史数据。",
    _WINDOW,
)
_LAG_ARG = _arg(
    "lag", "回看天数",
    "向前取多少个交易日之前的值，必须是正整数。不能填 0 或负数，以免用到未来或无效位置。",
    _LAG,
)

OPERATORS = {
    "Ref": _op("滞后引用", "取出若干交易日之前的序列值。例如 Ref($close, 5) 是 5 日前收盘价。", "引用",
               [_SERIES, _LAG_ARG]),
    "Mean": _op("均值", "窗口内的算术平均，相当于移动平均线。", "滚动窗口", [_SERIES, _WINDOW_ARG]),
    "Sum": _op("求和", "窗口内各日数值相加。适合累计成交量、累计收益等。", "滚动窗口", [_SERIES, _WINDOW_ARG]),
    "Std": _op("标准差", "窗口内的样本波动程度。数值越大表示起伏越剧烈。", "滚动窗口", [_SERIES, _WINDOW_ARG]),
    "Var": _op("方差", "标准差的平方，同样衡量窗口内波动，单位是原序列单位的平方。", "滚动窗口", [_SERIES, _WINDOW_ARG]),
    "Skew": _op("偏度", "窗口内分布是否左右不对称。正值偏右尾，负值偏左尾。", "滚动窗口", [_SERIES, _WINDOW_ARG]),
    "Kurt": _op("峰度", "窗口内极端值是否比正态分布更多。峰度高表示更容易出现大幅跳动。", "滚动窗口", [_SERIES, _WINDOW_ARG]),
    "Max": _op("最大值", "窗口内出现过的最大数值。", "滚动窗口", [_SERIES, _WINDOW_ARG]),
    "Min": _op("最小值", "窗口内出现过的最小数值。", "滚动窗口", [_SERIES, _WINDOW_ARG]),
    "IdxMax": _op("最大值位置", "最大值出现在窗口中的位置，从 1 开始计数。越接近窗口长度，表示高点越靠近今天。", "滚动窗口",
                  [_SERIES, _WINDOW_ARG]),
    "IdxMin": _op("最小值位置", "最小值出现在窗口中的位置，从 1 开始计数。越接近窗口长度，表示低点越靠近今天。", "滚动窗口",
                  [_SERIES, _WINDOW_ARG]),
    "Med": _op("中位数", "窗口内排序后位于中间的数值，比均值更不容易被极端值拉动。", "滚动窗口", [_SERIES, _WINDOW_ARG]),
    "Mad": _op("平均绝对偏差", "窗口内各点与均值的平均绝对距离，是另一种波动度量。", "滚动窗口", [_SERIES, _WINDOW_ARG]),
    "Rank": _op("时序排名", "当前值在窗口内的百分位，范围大约 0 到 1。接近 1 表示接近窗口内高位。", "滚动窗口",
                [_SERIES, _WINDOW_ARG]),
    "Count": _op("有效个数", "窗口内非缺失值的个数。可用来检查停牌或缺行情。", "滚动窗口", [_SERIES, _WINDOW_ARG]),
    "Delta": _op("差分", "当前值减去若干交易日前的值。正数表示这段时间上升。", "滚动窗口", [_SERIES, _LAG_ARG]),
    "Slope": _op("斜率", "窗口内序列对时间做直线拟合得到的斜率。正值表示这段时间整体向上。", "滚动窗口",
                 [_SERIES, _WINDOW_ARG]),
    "Rsquare": _op("拟合优度", "窗口内直线拟合的 R²，范围 0 到 1。越接近 1，走势越接近一条直线。", "滚动窗口",
                   [_SERIES, _WINDOW_ARG]),
    "Resi": _op("回归残差", "当前值减去窗口直线拟合值。正值表示高于趋势线。", "滚动窗口", [_SERIES, _WINDOW_ARG]),
    "EMA": _op("指数均值", "指数加权移动平均，越靠近今天的权重越大。窗口是平滑跨度。", "滚动窗口", [_SERIES, _WINDOW_ARG]),
    "WMA": _op("加权均值", "线性加权移动平均，窗口内越靠近今天的权重越大。", "滚动窗口", [_SERIES, _WINDOW_ARG]),
    "Quantile": _op("分位数", "窗口内指定分位点的数值。0.5 接近中位数，0.8 接近偏高位置。", "滚动窗口", [
        _SERIES, _WINDOW_ARG,
        _arg("quantile", "分位点", "0 到 1 之间的小数。0 是窗口最小值，1 是窗口最大值。", _QUANTILE),
    ]),
    "Corr": _op("相关系数", "两个序列在窗口内的线性相关，范围约 -1 到 1。接近 1 表示同向变动。", "双序列窗口", [
        _arg("left", "左侧序列", "第一个序列，例如收盘价或收益率。"),
        _arg("right", "右侧序列", "第二个序列，例如成交量。"),
        _WINDOW_ARG,
    ]),
    "Cov": _op("协方差", "两个序列在窗口内共同变动的程度。符号表示同向或反向，大小受原单位影响。", "双序列窗口", [
        _arg("left", "左侧序列", "第一个序列。"),
        _arg("right", "右侧序列", "第二个序列。"),
        _WINDOW_ARG,
    ]),
    "Abs": _op("绝对值", "去掉正负号，只保留大小。", "逐日变换", [_SERIES]),
    "Sign": _op("符号", "正数变为 1，负数变为 -1，零仍为 0。", "逐日变换", [_SERIES]),
    "Log": _op("对数", "自然对数。要求输入为正数，常用于压缩价格或成交额的量级。", "逐日变换", [_SERIES]),
    "Not": _op("逻辑非", "把条件结果反过来：真变假，假变真。", "逐日变换", [
        _arg("condition", "条件", "要取反的比较或逻辑结果。"),
    ]),
    "Power": _op("乘方", "左侧的右侧次方。例如 Power($close, 2) 是收盘价的平方。", "四则运算", [
        _arg("base", "底数", "被乘方的序列或数值。"),
        _arg("exponent", "指数", "乘方次数，可以是常数，例如 2 表示平方。"),
    ]),
    "Add": _op("加法", "左右两侧相加。", "四则运算", [_LEFT, _RIGHT]),
    "Sub": _op("减法", "左侧减去右侧。", "四则运算", [_LEFT, _RIGHT]),
    "Mul": _op("乘法", "左右两侧相乘。", "四则运算", [_LEFT, _RIGHT]),
    "Div": _op("除法", "左侧除以右侧。右侧为 0 时结果无效。", "四则运算", [_LEFT, _RIGHT]),
    "Greater": _op("取较大值", "逐日比较左右两侧，留下较大的那个数。这不是“是否大于”的判断。", "比较", [_LEFT, _RIGHT]),
    "Less": _op("取较小值", "逐日比较左右两侧，留下较小的那个数。这不是“是否小于”的判断。", "比较", [_LEFT, _RIGHT]),
    "Gt": _op("大于", "左侧大于右侧时为真，否则为假。常作为 If 的条件。", "比较", [_LEFT, _RIGHT]),
    "Ge": _op("大于等于", "左侧大于或等于右侧时为真。", "比较", [_LEFT, _RIGHT]),
    "Lt": _op("小于", "左侧小于右侧时为真。", "比较", [_LEFT, _RIGHT]),
    "Le": _op("小于等于", "左侧小于或等于右侧时为真。", "比较", [_LEFT, _RIGHT]),
    "Eq": _op("等于", "左右两侧相等时为真。价格很少精确相等，使用时要谨慎。", "比较", [_LEFT, _RIGHT]),
    "Ne": _op("不等于", "左右两侧不相等时为真。", "比较", [_LEFT, _RIGHT]),
    "And": _op("逻辑与", "左右两个条件同时为真时结果为真。", "逻辑", [_LEFT, _RIGHT]),
    "Or": _op("逻辑或", "左右两个条件至少有一个为真时结果为真。", "逻辑", [_LEFT, _RIGHT]),
    "If": _op("条件选择", "条件为真时取“成立时”，否则取“不成立时”。", "逻辑", [
        _arg("condition", "条件", "比较或逻辑运算的结果，用来决定走哪一支。"),
        _arg("when_true", "成立时", "条件为真时采用的序列或数值。"),
        _arg("when_false", "不成立时", "条件为假时采用的序列或数值。"),
    ]),
}

FORM = {
    "title": {"title": "因子名称", "description": "显示在检验列表和策略说明中的中文名称，1 至 64 个字。"},
    "description": {"title": "因子说明", "description": "用一两句话写清这个分数在衡量什么，最多 300 字。"},
    "direction": {"title": "分数方向", "description": "决定原始公式值变大还是变小代表更值得买入。"},
    "tree": {"title": "公式拼接", "description": "只能通过选择字段、常数、参数和运算来组成公式，不能手写表达式。"},
    "parameters": {"title": "可调参数", "description": "公式里用到的名字，例如 lookback。检验时可以改默认值，不必改公式结构。"},
    "expression": {"title": "生成公式", "description": "根据当前拼接自动生成的公式，只读，用来核对结果。可调参数会保留名字，例如 lookback。"},
}

NODE_KINDS = {
    "field": {"title": "行情字段", "description": "直接使用本地日线中的开高低收、成交量、成交额或复权因子。"},
    "number": {"title": "常数", "description": "固定数字，例如比较阈值 0，或乘方次数 2。"},
    "param": {"title": "可调参数", "description": "引用下方参数表中的名字。保存后可在检验时改数值。"},
    "call": {"title": "运算", "description": "选择一个 Qlib 运算，再为它的每个输入继续拼接。"},
}

PARAM_FIELDS = {
    "name": {"title": "参数名", "description": "公式中引用的英文名字，以小写字母开头，只能包含小写字母、数字和下划线。"},
    "title": {"title": "显示名称", "description": "检验表单上看到的中文名称，例如“回看天数”。"},
    "description": {"title": "参数含义（选填）", "description": "可选。用来说明这个参数改变后，因子计算会怎样变化。不填也可以保存。"},
    "type": {"title": "数值类型", "description": "整数用于窗口和天数；小数用于分位点、阈值或乘方次数。"},
    "default": {"title": "默认值", "description": "新建检验时自动填入的数值，必须落在最小和最大范围内。"},
    "minimum": {"title": "最小值", "description": "检验时允许填入的下限。窗口类参数通常至少为 1。"},
    "maximum": {"title": "最大值", "description": "检验时允许填入的上限，用来避免窗口过大导致预热不足。"},
}

SCHEMA = """
    CREATE TABLE IF NOT EXISTS factors (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT UNIQUE NOT NULL,
        title TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        direction TEXT NOT NULL CHECK(direction IN ('high', 'low')),
        spec TEXT NOT NULL,
        favorite INTEGER NOT NULL DEFAULT 0,
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    );
"""


_write = threading.RLock()
_local = threading.local()


@contextmanager
def submission_guard():
    """Serialize short candidate and factor edits, including nested admission and daily calls."""
    import fcntl

    with _write:
        if getattr(_local, "held", False):
            yield
            return
        DATABASE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (DATABASE.parent / "candidate-submission.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            _local.held = True
            try:
                yield
            finally:
                _local.held = False


def _upgrade(db, version):
    columns = {r[1] for r in db.execute("PRAGMA table_info(factors)")}
    if not columns:
        create_schema(db, SCHEMA)
    elif "favorite" not in columns:
        db.execute("ALTER TABLE factors ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0")


@contextmanager
def database():
    with sqlite_database(DATABASE) as db:
        migrate(db, SCHEMA_VERSION, _upgrade)
        yield db


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _text(value, label, lo, hi):
    if not isinstance(value, str) or not lo <= len(value.strip()) <= hi or any(ord(c) < 32 and c not in "\n\t" for c in value):
        raise ValueError(f"{label}应为 {lo} 至 {hi} 个字符")
    if any(ord(c) < 32 and c not in "\n" for c in value.strip()):
        raise ValueError(f"{label}不能包含控制字符")
    return value.strip()


def lab_catalog():
    """Fields, operators and form labels, each with a Chinese explanation."""
    return {
        "fields": FIELDS,
        "operators": {
            name: {k: spec[k] for k in ("title", "description", "group", "arity", "args")}
            for name, spec in OPERATORS.items()
        },
        "excluded": sorted(EXCLUDED_OPERATORS),
        "directions": DIRECTIONS,
        "node_kinds": NODE_KINDS,
        "param_fields": PARAM_FIELDS,
        "form": FORM,
        "limits": {"max_factors": MAX_FACTORS, "max_nodes": MAX_NODES, "max_depth": MAX_DEPTH, "max_params": MAX_PARAMS},
        "factors": list_factors(),
        "default_tree": {
            "kind": "call",
            "op": "Mean",
            "args": [
                {"kind": "field", "name": "$close"},
                {"kind": "param", "name": "lookback"},
            ],
        },
        "default_parameters": {
            "lookback": {
                "title": "回看天数",
                "description": "计算滚动窗口时向前回看的交易日数。",
                "type": "integer",
                "minimum": 1,
                "maximum": 250,
                "default": 20,
            }
        },
    }


def _clean_parameters(raw):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("可调参数必须是对象")
    if len(raw) > MAX_PARAMS:
        raise ValueError(f"最多设置 {MAX_PARAMS} 个可调参数")
    cleaned = {}
    for name, field in raw.items():
        if not isinstance(name, str) or not PARAM_NAME.fullmatch(name):
            raise ValueError("参数名须以小写字母开头，只能包含小写字母、数字和下划线")
        if not isinstance(field, dict):
            raise ValueError(f"参数 {name} 的定义无效")
        unknown = set(field) - {"title", "description", "type", "minimum", "maximum", "default"}
        if unknown:
            raise ValueError(f"参数 {name} 包含不支持的字段：{', '.join(sorted(unknown))}")
        kind = field.get("type", "integer")
        if kind not in ("integer", "number"):
            raise ValueError(f"参数 {name} 只支持整数或小数")
        title = _text(field.get("title") or name, f"参数 {name} 的显示名称", 1, 32)
        description = field.get("description", "")
        if description is None:
            description = ""
        if not isinstance(description, str) or len(description.strip()) > 200:
            raise ValueError(f"参数 {name} 的说明最多 200 个字符")
        item = {"title": title, "description": description.strip(), "type": kind}
        for bound in ("minimum", "maximum"):
            if bound in field and field[bound] is not None:
                item[bound] = _as_number(field[bound], f"参数 {name} 的{PARAM_FIELDS[bound]['title']}", kind)
        if "minimum" in item and "maximum" in item and item["minimum"] > item["maximum"]:
            raise ValueError(f"参数 {name} 的最小值不能大于最大值")
        if "default" not in field:
            raise ValueError(f"参数 {name} 缺少默认值")
        item["default"] = _as_number(field["default"], f"参数 {name} 的默认值", kind)
        if not Draft202012Validator(item).is_valid(item["default"]):
            raise ValueError(f"参数 {name} 的默认值超出允许范围")
        cleaned[name] = item
    return cleaned


def _as_number(value, label, kind):
    return coerce_number(value, label, kind)


def _resolve_params(schema, raw):
    return resolve_parameters(schema, raw)


def _fmt_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("常数必须为有限数值")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, int):
        return str(value)
    text = format(float(value), ".12g")
    if text in {"nan", "inf", "-inf"}:
        raise ValueError("常数必须为有限数值")
    return text


class _Walk:
    def __init__(self, parameters, values, keep_names):
        self.parameters = parameters
        self.values = values
        self.keep_names = keep_names
        self.nodes = 0
        self.used = set()

    def node(self, raw, depth, expect):
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise ValueError(f"公式节点不能超过 {MAX_NODES} 个")
        if depth > MAX_DEPTH:
            raise ValueError(f"公式嵌套不能超过 {MAX_DEPTH} 层")
        if not isinstance(raw, dict) or "kind" not in raw:
            raise ValueError("请用拼接方式组成公式，每个节点都要选择类型")
        kind = raw["kind"]
        if kind == "field":
            self._keys(raw, {"kind", "name"})
            name = raw.get("name")
            if name not in FIELDS:
                raise ValueError(f"未知行情字段：{name}")
            if expect != _EXPR:
                raise ValueError("窗口、回看天数和分位点不能直接使用行情字段")
            return name
        if kind == "number":
            self._keys(raw, {"kind", "value"})
            return self._number(raw.get("value"), expect)
        if kind == "param":
            self._keys(raw, {"kind", "name"})
            name = raw.get("name")
            if name not in self.parameters:
                raise ValueError(f"公式引用了未定义的参数 {name}")
            self.used.add(name)
            if self.keep_names:
                if expect == _WINDOW and self.parameters[name]["type"] != "integer":
                    raise ValueError(f"窗口参数 {name} 必须是整数")
                if expect == _LAG and self.parameters[name]["type"] != "integer":
                    raise ValueError(f"回看参数 {name} 必须是整数")
                return name
            return self._number(self.values[name], expect)
        if kind == "call":
            self._keys(raw, {"kind", "op", "args"})
            if expect != _EXPR:
                raise ValueError("窗口、回看天数和分位点只能使用常数或可调参数")
            op = raw.get("op")
            if op in EXCLUDED_OPERATORS or op not in OPERATORS:
                raise ValueError(f"不支持的运算：{op}")
            args = raw.get("args")
            spec = OPERATORS[op]
            if not isinstance(args, list) or len(args) != spec["arity"]:
                raise ValueError(f"{op} 需要 {spec['arity']} 个输入")
            rendered = [self.node(child, depth + 1, arg["kind"]) for child, arg in zip(args, spec["args"])]
            if not self.keep_names:
                # A rolling input must be a time series. A binary operator may also take a scalar.
                required = 2 if op in ("Corr", "Cov") else 1
                if op in ("Ref", "Not", "If") or len(args) == 1 or any(
                        a["kind"] in (_LAG, _WINDOW) for a in spec["args"]):
                    if any("$" not in arg for arg in rendered[:required]):
                        raise ValueError(f"{op} 需要行情序列，不能使用纯常数")
                elif not any("$" in arg for arg in rendered):
                    raise ValueError(f"{op} 需要至少一个行情序列")
            return f"{op}({', '.join(rendered)})"
        raise ValueError("请用拼接方式组成公式，节点类型只能是行情字段、常数、可调参数或运算")

    def _number(self, value, expect):
        if expect == _WINDOW:
            number = _as_number(value, "窗口", "integer")
            if number < 1:
                raise ValueError("窗口必须为正整数")
            return str(number)
        if expect == _LAG:
            number = _as_number(value, "回看天数", "integer")
            if number < 1:
                raise ValueError("回看天数必须为正整数，不能引用未来数据")
            return str(number)
        if expect == _QUANTILE:
            number = _as_number(value, "分位点", "number")
            if not 0 <= number <= 1:
                raise ValueError("分位点必须在 0 到 1 之间")
            return _fmt_number(number)
        return _fmt_number(value)

    @staticmethod
    def _keys(raw, allowed):
        extra = set(raw) - allowed
        if extra:
            raise ValueError(f"节点包含不支持的字段：{', '.join(sorted(extra))}")


@lru_cache(maxsize=256)
def _warmup(expression):
    """Validate an expression and cache its required historical window."""
    from qlib.data.data import ExpressionD

    validate_expressions([expression])
    size, _ = ExpressionD.get_expression_instance(expression).get_extended_window_size()
    if not np.isfinite(size):
        raise ValueError("公式需要无限历史窗口，请改用固定回看天数")
    return int(size)


def _clean_spec(body, *, require_text):
    if not isinstance(body, dict):
        raise ValueError("请提交因子配置")
    if "formula" in body or "expression" in body:
        raise ValueError("请用拼接方式组成公式，不能手写表达式")
    unknown = set(body) - ALLOWED_SPEC
    if unknown:
        raise ValueError(f"包含不支持的字段：{', '.join(sorted(unknown))}")
    tree = body.get("tree")
    parameters = _clean_parameters(body.get("parameters"))
    direction = body.get("direction", "high")
    if direction not in DIRECTIONS:
        raise ValueError("分数方向只能是越高越好或越低越好")
    spec = {"direction": direction, "tree": tree, "parameters": parameters}
    if require_text:
        spec["title"] = _text(body.get("title"), "因子名称", 1, 64)
        description = body.get("description", "")
        if description is None:
            description = ""
        if not isinstance(description, str) or len(description.strip()) > 300:
            raise ValueError("因子说明最多 300 个字符")
        spec["description"] = description.strip()
    else:
        spec["title"] = (body.get("title") or "").strip() if isinstance(body.get("title"), str) else ""
        spec["description"] = (body.get("description") or "").strip() if isinstance(body.get("description"), str) else ""
    return spec


def compile_factor(body, params=None, *, keep_names=False, calculate_warmup=True):
    spec = _clean_spec(body, require_text=False)
    resolved = _resolve_params(spec["parameters"], params)
    walk = _Walk(spec["parameters"], resolved, keep_names)
    expression = walk.node(spec["tree"], 1, _EXPR)
    unused = set(spec["parameters"]) - walk.used
    if unused:
        raise ValueError(f"存在未使用的参数：{', '.join(sorted(unused))}")
    valued = expression if not keep_names else _Walk(spec["parameters"], resolved, False).node(spec["tree"], 1, _EXPR)
    if "$" not in valued:
        raise ValueError("因子必须引用行情序列")
    formula = expression if keep_names else _Walk(spec["parameters"], resolved, True).node(spec["tree"], 1, _EXPR)
    warmup = _warmup(valued) if calculate_warmup else None
    if spec["direction"] == "low":
        scored = f"Mul({valued}, -1)"
        scored_formula = f"Mul({formula}, -1)"
    else:
        scored = valued
        scored_formula = formula
    return {
        "title": spec["title"],
        "description": spec["description"],
        "direction": spec["direction"],
        "tree": spec["tree"],
        "parameters": spec["parameters"],
        "params": resolved,
        "expression": scored,
        "formula": scored_formula,
        "warmup": warmup,
    }


def preview_factor(body, params=None):
    # Formula previews only need structural validation and generated text. The
    # historical warmup calculation is deferred to save and execution paths.
    compiled = compile_factor(body, params=params, calculate_warmup=False)
    return {
        "expression": compiled["expression"],
        "formula": compiled["formula"],
        "params": compiled["params"],
        "warmup": compiled["warmup"],
        "direction": compiled["direction"],
    }


def _row(record):
    spec = json.loads(record["spec"])
    compiled = compile_factor(spec)
    return {
        "id": record["id"],
        "key": record["key"],
        "title": record["title"],
        "description": record["description"],
        "direction": record["direction"],
        "tree": spec["tree"],
        "parameters": spec["parameters"],
        "expression": compiled["expression"],
        "formula": compiled["formula"],
        "warmup": compiled["warmup"],
        "favorite": bool(record["favorite"]),
        "created": record["created"],
        "updated": record["updated"],
    }


def list_factors():
    if not DATABASE.is_file():
        return []
    with database() as db:
        rows = db.execute("SELECT * FROM factors ORDER BY id").fetchall()
    return [_row(row) for row in rows]


def get_factor(factor_id):
    if type(factor_id) is not int or factor_id < 1:
        raise ValueError("因子编号无效")
    with database() as db:
        row = db.execute("SELECT * FROM factors WHERE id = ?", (factor_id,)).fetchone()
    if row is None:
        raise FileNotFoundError
    return _row(row)


_pinned = ContextVar("pinned_factors", default=None)


@contextmanager
def pinned_factors(records):
    """Keep every step of a queued study on its submitted custom definitions."""
    token = _pinned.set(records)
    try:
        yield
    finally:
        _pinned.reset(token)


def find_factor(key):
    if _pinned.get() is not None and isinstance(key, str):
        return _pinned.get().get(key)
    if not isinstance(key, str) or not DATABASE.is_file():
        return None
    with database() as db:
        row = db.execute("SELECT * FROM factors WHERE key = ?", (key,)).fetchone()
    return None if row is None else _row(row)


@submission_guard()
def create_factor(body):
    spec = _clean_spec(body, require_text=True)
    compiled = compile_factor(spec)
    stored = {
        "title": spec["title"],
        "description": spec["description"],
        "direction": spec["direction"],
        "tree": spec["tree"],
        "parameters": spec["parameters"],
    }
    now = _now()
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        count = db.execute("SELECT COUNT(*) FROM factors").fetchone()[0]
        if count >= MAX_FACTORS:
            raise ValueError(f"最多保存 {MAX_FACTORS} 个自定义因子")
        factor_id = insert_row(db, "factors", dict(
            key="pending", title=spec["title"], description=spec["description"],
            direction=spec["direction"], spec=_json(stored), created=now, updated=now,
        ))
        update_row(db, "factors", {"key": f"custom_{factor_id}"}, "id=?", (factor_id,))
    return get_factor(factor_id) | {"compiled": compiled["expression"]}


@submission_guard()
def update_factor(factor_id, body):
    current = get_factor(factor_id)
    spec = _clean_spec(body, require_text=True)
    compile_factor(spec)
    stored = {
        "title": spec["title"],
        "description": spec["description"],
        "direction": spec["direction"],
        "tree": spec["tree"],
        "parameters": spec["parameters"],
    }
    with database() as db:
        db.execute(
            "UPDATE factors SET title = ?, description = ?, direction = ?, spec = ?, updated = ? WHERE id = ?",
            (spec["title"], spec["description"], spec["direction"], _json(stored), _now(), current["id"]),
        )
    return get_factor(factor_id)


def set_favorite(factor_id, body):
    if not isinstance(body, dict) or set(body) != {"favorite"}:
        raise ValueError("只能修改收藏状态")
    if type(body["favorite"]) is not bool:
        raise ValueError("收藏状态无效")
    current = get_factor(factor_id)
    with database() as db:
        db.execute("UPDATE factors SET favorite = ? WHERE id = ?", (int(body["favorite"]), current["id"]))
    return get_factor(factor_id)


@submission_guard()
def delete_factor(factor_id):
    current = get_factor(factor_id)
    if current["favorite"]:
        raise ValueError("请先取消收藏再删除")
    with database() as db:
        db.execute("DELETE FROM factors WHERE id = ?", (current["id"],))
    return {"ok": True}


def signal_display(record):
    compiled = compile_factor({
        "title": record["title"],
        "description": record["description"],
        "direction": record["direction"],
        "tree": record["tree"],
        "parameters": record["parameters"],
    })
    direction = DIRECTIONS[record["direction"]]
    return {
        "title": record["title"],
        "description": record["description"] or compiled["formula"],
        "style": "自定义因子",
        "logic": f"{direction['title']}。{direction['description']}",
        "formula": compiled["formula"],
        "risk": "自定义因子只使用本地日线字段和所选运算。窗口越大，需要的预热交易日越多。",
        "parameters": record["parameters"],
        "custom": True,
        "id": record["id"],
    }


class CustomFactor:
    """Score a saved composition using the generated Qlib expression."""

    def __init__(self, record):
        self.record = record
        self.parameters = record["parameters"]
        self._compiled_cache = {}

    def _compiled(self, args):
        key = tuple(getattr(args, name) for name in self.parameters)
        if key not in self._compiled_cache:
            params = dict(zip(self.parameters, key, strict=True))
            self._compiled_cache[key] = compile_factor({
                "title": self.record["title"],
                "description": self.record["description"],
                "direction": self.record["direction"],
                "tree": self.record["tree"],
                "parameters": self.record["parameters"],
            }, params=params)
        return self._compiled_cache[key]

    def history(self, args):
        return self._compiled(args)["warmup"]

    def fields(self, args):
        return {"score": self._compiled(args)["expression"]}

    def score(self, sample, args):
        return sample.score

    def rank_targets(self, sample, args, *, scores_out=None):
        valid = sample.loc[np.isfinite(sample.close) & (sample.close > 0)]
        scores = self.score(valid, args).reindex(valid.index)
        ranked = valid.assign(score=scores).loc[np.isfinite(scores)]
        if len(ranked) < args.count:
            from ..strategies._base import InsufficientCandidates
            raise InsufficientCandidates(f"有效成分仅 {len(ranked)} 只，不足以选出 {args.count} 只")
        if scores_out is not None:
            scores_out.append(ranked["score"].astype(float))
        return ranked.sort_index().nlargest(args.count, "score")

    def description(self, args):
        compiled = self._compiled(args)
        return f"{self.record['title']}：{compiled['expression']}"


def load_signal(name):
    from .. import strategies

    if isinstance(name, str) and name in strategies.available():
        return strategies.load(name)
    record = find_factor(name)
    if record is None:
        raise ValueError(f"未知评分信号：{name}")
    return CustomFactor(record)


def display_signal(name, parameters):
    from ..strategy_display import strategy_display

    record = find_factor(name)
    if record is not None:
        return signal_display(record)
    return strategy_display(name, parameters)


def known_signal(name):
    from .. import strategies

    return isinstance(name, str) and (name in strategies.available() or find_factor(name) is not None)
