"""Check trusted strategy expressions before either research or backtesting."""

from pathlib import Path


def validate_expressions(expressions, data=None):
    from qlib.config import C
    from qlib.data.base import Expression
    from qlib.data.data import ExpressionD
    from qlib.data.ops import Delta, Operators

    from .. import qlib_ops

    if data is not None or not C.registered:
        provider = {} if data is None else {"provider_uri": str(Path(data).resolve())}
        qlib_ops.initialize(**provider)
    elif Operators.EMA is not qlib_ops.EMA:
        Operators.register([qlib_ops.Delta, qlib_ops.EMA])

    def looks_ahead(node):
        # Qlib's Delta uses shift(N) but reports no future window for negative N.
        if isinstance(node, Delta) and node.N < 0:
            return True
        return any(looks_ahead(child) for child in vars(node).values() if isinstance(child, Expression))

    for field in expressions:
        expr = ExpressionD.get_expression_instance(field)
        if expr.get_extended_window_size()[1] != 0 or looks_ahead(expr):
            raise ValueError(f"信号表达式引用未来数据，{field}")
