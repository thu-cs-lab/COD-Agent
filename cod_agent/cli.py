"""``cod-agent`` command line."""

from __future__ import annotations

import argparse
import codecs
import sys
from pathlib import Path

from cod_agent import PRODUCT_NAME, __version__
from cod_agent.providers import DEFAULT_CONTEXT_WINDOW

OUTPUT_ERRORS = "cod_agent_fallback"
# Redirected output uses the ANSI code page.  The Chinese one (GBK) has no
# check marks, so a saved `cod-agent doctor` report would show "?" for both
# results; a terminal window shows the originals.
_FALLBACKS = {"✓": ("√", "v"), "✗": ("×", "x"), "⚠": ("!",)}


def _output_fallback(exc: UnicodeError) -> tuple[str, int]:
    if not isinstance(exc, UnicodeEncodeError):
        raise exc
    out = []
    for char in exc.object[exc.start:exc.end]:
        for candidate in (*_FALLBACKS.get(char, ()), "?"):
            try:
                candidate.encode(exc.encoding)
            except (UnicodeError, LookupError):
                continue
            out.append(candidate)
            break
    return "".join(out), exc.end


def configure_output(streams: tuple[object, ...] | None = None) -> None:
    """Never fail on characters the output encoding lacks; show close substitutes."""
    codecs.register_error(OUTPUT_ERRORS, _output_fallback)
    for stream in streams if streams is not None else (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors=OUTPUT_ERRORS)  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def _libos_version() -> str:
    try:
        from importlib.metadata import version

        return version("agent-libos")
    except Exception:  # noqa: BLE001
        return "?"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cod-agent",
        description="计算机组成原理实验排障助手（不代写实验代码）。不带子命令时在当前目录打开交互界面。",
    )
    parser.add_argument("--version", action="version",
                        version=f"{PRODUCT_NAME} {__version__} (agent-libos {_libos_version()})")
    parser.add_argument("-C", "--project", default=".", help="实验项目目录（默认当前目录）")
    parser.add_argument("--language", choices=("zh", "en"), help="界面语言（默认跟随系统）")
    sub = parser.add_subparsers(dest="command", metavar="命令")

    setup = sub.add_parser(
        "setup", help="配置模型服务和 API Key",
        description="配置模型服务（任何兼容 OpenAI Chat Completions 接口的服务）和 API Key。不带选项时逐项询问；"
                    "给出下面任一选项时不询问，没给出的项沿用当前设置。")
    setup.add_argument("--base-url", metavar="URL", help="服务地址（Base URL，通常以 /v1 结尾）")
    setup.add_argument("--model", help="模型名称")
    setup.add_argument("--context-window", type=_token_count, metavar="N",
                       help=f"上下文窗口 token 数，例如 131072（128k 表示 128000，默认 {DEFAULT_CONTEXT_WINDOW}）")
    setup.add_argument("--key-env", metavar="VAR", help="从该环境变量读取 API Key")
    setup.add_argument("--key-stdin", action="store_true", help="从标准输入读取 API Key")
    setup.add_argument("--no-test", action="store_true", help="保存前不测试连接")

    doctor = sub.add_parser("doctor", help="检查工具链、项目目录和模型连接")
    doctor.add_argument("--no-model", action="store_true", help="不发送测试请求")

    docs = sub.add_parser("docs", help="课程文档索引")
    docs.add_argument("action", choices=("update", "status", "import"),
                      help="update 从课程网站下载/更新，status 查看状态，import 导入安装包附带的索引")
    docs.add_argument("path", nargs="?", help="import 时：安装包里的 course-docs 文件夹或 search_index.json")

    report = sub.add_parser("report", help="导出 AI 使用记录（Markdown，写实验报告用）")
    report.add_argument("--lab", help="只导出某个实验（如 lab3）")
    return parser


def _token_count(text: str) -> int:
    from cod_agent.providers import parse_token_count

    value = parse_token_count(text)
    if value is None:
        raise argparse.ArgumentTypeError("请输入 token 数，例如 131072（128k 表示 128000）")
    return value


def _setup(args: argparse.Namespace) -> int:
    from cod_agent.wizard import interactive_setup, read_key_from, scripted_setup

    options = (args.base_url, args.model, args.context_window, args.key_env)
    if args.key_stdin or args.no_test or any(value is not None for value in options):
        key = read_key_from(args.key_env, args.key_stdin)
        if args.key_env and not key:
            print(f"环境变量 {args.key_env} 没有设置或为空。", file=sys.stderr)
            return 2
        return scripted_setup(base_url=args.base_url, model=args.model, context_window=args.context_window,
                              key=key, run_test=not args.no_test)
    if not sys.stdin.isatty():
        print("交互式设置需要在终端中运行；脚本中请使用 --base-url、--model 和 --key-stdin。", file=sys.stderr)
        return 2
    return interactive_setup()


def _doctor(args: argparse.Namespace) -> int:
    from cod_agent.doctor import run_doctor
    from cod_agent.settings import load_settings

    print(run_doctor(Path(args.project), load_settings(), live_model=not args.no_model), end="")
    return 0


def _docs(args: argparse.Namespace) -> int:
    from cod_agent.docs_index import DocsIndex

    index = DocsIndex()
    if args.action == "update":
        return index.update_with_progress(print)
    if args.action == "import":
        if not args.path:
            print("用法：cod-agent docs import <安装包里的 course-docs 文件夹>", file=sys.stderr)
            return 2
        return index.import_with_progress(Path(args.path), print)
    if args.path:
        print(f"docs {args.action} 不接受路径参数。", file=sys.stderr)
        return 2
    status = index.status()
    print(status.describe(chinese=True))
    print(f"缓存目录：{status.cache_dir}")
    if status.available:
        print(f"来源：{status.source_url or '未知'}")
        print(f"大小：{status.size_bytes} 字节；上次检查：{status.checked_at or status.fetched_at or '未知'}")
    return 0


def _report(args: argparse.Namespace) -> int:
    from cod_agent.labs import lab
    from cod_agent.usage_log import export_report

    if args.lab and lab(args.lab) is None:
        print(f"没有这个实验：{args.lab}", file=sys.stderr)
        return 2
    project = Path(args.project).resolve()
    report = export_report(project, lab=args.lab)
    print(f"已导出 {report.turns} 轮记录：{report.path}")
    if report.other_labs:
        print(f"另有 {report.other_labs} 轮属于其他实验，未导出；去掉 --lab 即可导出全部。")
    return 0


def main(argv: list[str] | None = None) -> int:
    configure_output()
    args = _parser().parse_args(argv)
    from cod_agent.launcher import drop_unusable_proxies

    # The same proxy handling for every command: setup and doctor test the
    # model, docs update downloads, the workbench (and its first-run wizard) chats.
    for note in drop_unusable_proxies():
        print(note, file=sys.stderr)
    try:
        if args.command == "setup":
            return _setup(args)
        if args.command == "doctor":
            return _doctor(args)
        if args.command == "docs":
            return _docs(args)
        if args.command == "report":
            return _report(args)
        from cod_agent.launcher import run_workbench

        return run_workbench(Path(args.project), language=args.language)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - one readable line instead of a traceback
        from agent_libos.models.exceptions import LibOSError

        if isinstance(exc, (LibOSError, OSError, ValueError)):
            print(f"COD-Agent 出错：{exc}", file=sys.stderr)
            return 1
        raise


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
