"""HTTP handlers for reusable signal-level and account-level risk control presets."""

from .. import risk
from ..config import BENCHMARKS, DEFAULT_BENCHMARK


def overview():
    return dict(
        **risk.grouped_presets(),
        benchmarks=BENCHMARKS,
        default_benchmark=DEFAULT_BENCHMARK,
        cap_modes=risk.CAP_MODE_LABELS,
    )


def detail(preset_id):
    return risk.get_preset(preset_id)


def create(body):
    if not isinstance(body, dict):
        raise ValueError("请提交风控模板配置")
    unknown = set(body) - {"name", "kind", "description", "config"}
    if unknown:
        raise ValueError(f"包含不支持的字段：{', '.join(sorted(unknown))}")
    return risk.create_preset(
        name=body.get("name"),
        kind=body.get("kind"),
        config=body.get("config"),
        description=body.get("description", ""),
    )


def update(preset_id, body):
    if not isinstance(body, dict):
        raise ValueError("请提交风控模板修改内容")
    unknown = set(body) - {"name", "description", "config"}
    if unknown:
        raise ValueError(f"包含不支持的字段：{', '.join(sorted(unknown))}")
    return risk.update_preset(
        preset_id,
        name=body.get("name"),
        config=body.get("config"),
        description=body.get("description"),
    )


def delete(preset_id):
    return risk.delete_preset(preset_id)
