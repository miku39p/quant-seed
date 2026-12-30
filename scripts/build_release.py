"""Build both wheels and a hash-locked install list using the development venv."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from zipfile import ZipFile

from setuptools_scm import get_version

ROOT = Path(__file__).resolve().parents[1]
QLIB = ROOT / "refs/qlib"


def git(*args, cwd=QLIB):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


def pinned_commit():
    if not (QLIB / ".git").exists():
        raise SystemExit("请先初始化 refs/qlib 子模块")
    commit = git("rev-parse", "HEAD")
    if git("status", "--porcelain"):
        raise SystemExit("Qlib 有未提交改动，请先在子模块内提交")
    if git("rev-parse", ":refs/qlib", cwd=ROOT) != commit:
        raise SystemExit("子模块提交与主项目记录不一致，请核对后执行 git add refs/qlib")
    return commit


def build_env(release):
    env = {**os.environ, "SETUPTOOLS_SCM_PRETEND_VERSION_FOR_PYQLIB": release}
    # 部分系统 Python 把开发头文件单独安装到了虚拟环境中。
    include = Path(sys.prefix) / "include"
    headers = include / f"python{sys.version_info.major}.{sys.version_info.minor}"
    if (headers / "Python.h").is_file():
        paths = [str(headers), str(include)]
        if env.get("CPATH"):
            paths.append(env["CPATH"])
        env["CPATH"] = os.pathsep.join(paths)
    return env


def write_release_config(bundle, package):
    """Ship runtime settings with automatic cleanup and market downloads disabled."""
    from contextlib import chdir

    from ashare_quant.cleanup import load_retention
    from ashare_quant.config import trading_options
    from ashare_quant.data.schedule import load_settings
    from ashare_quant.provenance import project_info
    from ashare_quant.web.resources import load_resources

    with chdir(ROOT):
        settings = {"trading": trading_options({}), "cleanup": {**vars(load_retention()), "auto_clean": False}}
        settings["resources"] = vars(load_resources())
        settings["market"] = dict(load_settings(), auto_update=False)
        metadata = project_info()
    (bundle / "configs").mkdir(exist_ok=True)
    (bundle / "configs/runtime.json").write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    (package / "_build_info.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")


def build():
    commit = pinned_commit()
    if git("status", "--porcelain", cwd=ROOT):
        raise SystemExit("主仓库有未提交改动，请提交后再构建发布包")
    version = get_version(root=str(QLIB), local_scheme="no-local-version")
    release = f"{version}+quantseed.g{commit}"
    metadata = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    config = tomllib.loads(metadata)
    output = ROOT / "dist" / f"quant-seed-{config['project']['version']}-{commit[:12]}"
    output.parent.mkdir(exist_ok=True)
    if output.exists():
        raise SystemExit(f"{output} 已存在，请归档旧产物或更新项目版本")

    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        work = Path(tmp)
        bundle = work / "bundle"
        bundle.mkdir()
        requirements = bundle / "requirements.txt"
        subprocess.run([
            "uv", "export", "--locked", "--no-dev", "--no-emit-local",
            "--no-annotate", "--no-header", "-o", requirements,
        ], cwd=ROOT, check=True, stdout=subprocess.DEVNULL)

        # 从 Git 提取纯净源码，避免带入 editable 构建留下的扩展和缓存。
        archive = work / "qlib.zip"
        source = work / "qlib"
        git("archive", "--format=zip", "-o", archive, commit)
        with ZipFile(archive) as z:
            z.extractall(source)
        constraints = work / "constraints.txt"
        constraints.write_text("\n".join(config["tool"]["uv"]["build-constraint-dependencies"]) + "\n", encoding="utf-8")
        cmd = ["uv", "build", "--wheel", "--python", sys.executable,
               "--out-dir", bundle, "--no-create-gitignore", "--no-build-logs"]
        subprocess.run([*cmd, "--build-constraints", constraints, source], check=True, cwd=work,
                       env=build_env(release))
        if not list(bundle.glob(f"pyqlib-{release}-*.whl")):
            raise RuntimeError(f"Qlib wheel 版本与 {release} 不一致")
        shutil.copyfile(source / "LICENSE", bundle / "QLIB-LICENSE")
        # 仅打包仓库自带的示例，避免将本地实验配置带入发布目录。
        examples = Path("configs/strategies")
        (bundle / examples).mkdir(parents=True)
        for example in ("momentum", "reversal", "double_ma", "combined", "allocation", "compare", "compare_universes"):
            shutil.copy(ROOT / examples / f"{example}.json", bundle / examples)
        shutil.copy(ROOT / "docs/config/config.schema.json", bundle)

        # 只修改临时副本。即使用户单独安装主 wheel，也只能匹配这次构建的 Qlib。
        app = work / "app"
        shutil.copytree(ROOT / "src", app / "src", ignore=shutil.ignore_patterns("__pycache__"))
        write_release_config(bundle, app / "src/ashare_quant")
        pinned = metadata.replace('"pyqlib"', f'"pyqlib=={release}"')
        if f"pyqlib=={release}" not in tomllib.loads(pinned)["project"]["dependencies"]:
            raise RuntimeError("请核对 pyproject.toml 中的 pyqlib 依赖声明")
        (app / "pyproject.toml").write_text(pinned, encoding="utf-8")
        subprocess.run([*cmd, "--no-sources", app], cwd=work, check=True)
        with requirements.open("a", encoding="utf-8") as fp:
            for wheel in sorted(bundle.glob("*.whl")):
                digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
                fp.write(f"./{wheel.name} --hash=sha256:{digest}\n")
        bundle.rename(output)
    print(f"发布目录 {output}")


if __name__ == "__main__":
    build()
