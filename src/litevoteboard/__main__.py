"""管理用CLI: python -m litevoteboard <command>"""

from __future__ import annotations

import argparse
import sys

from . import media, pages, services
from .core import build_context
from .hooks import Invalid


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="litevoteboard")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("build", help="write every page as static HTML")
    sub.add_parser("purge", help="remove all static HTML")
    sub.add_parser("cleanup", help="delete uploads that were never posted (older than 24h)")
    p = sub.add_parser("promote", help="make a registered user an admin")
    p.add_argument("username")
    p = sub.add_parser("add-category", help="add a category")
    p.add_argument("slug")
    p.add_argument("name")
    args = parser.parse_args(argv)

    ctx = build_context()
    t = ctx.i18n.translator(ctx.i18n.default)  # CLI はサイトの既定言語で表示する
    try:
        if args.command == "build":
            count = pages.build_all(ctx)
            print(t("cli.built", count=count, path=ctx.settings.site_dir))
        elif args.command == "purge":
            ctx.cache.purge_all()
            print(t("cli.purged"))
        elif args.command == "cleanup":
            print(t("cli.cleaned", count=media.cleanup(ctx)))
        elif args.command == "promote":
            services.promote(ctx, args.username)
            print(t("cli.promoted", name=args.username))
        elif args.command == "add-category":
            services.add_category(ctx, None, args.slug, args.name)
            print(t("cli.category_added", slug=args.slug))
    except Invalid as exc:
        print(t("cli.error", message=t(exc.key, **exc.params)), file=sys.stderr)
        return 1
    except services.NotFound:
        print(t("cli.error", message=t("cli.not_found")), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
