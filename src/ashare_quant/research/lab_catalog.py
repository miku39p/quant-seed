"""Static operator, field, direction and form metadata for the custom factor lab."""

import re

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


def catalog_payload(factors):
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
        "factors": factors,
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
