"""卖家授权签发工具（不要打包进客户端 EXE）。

用法示例：
  python tools/license_tool.py machine
  python tools/license_tool.py card --count 100 --batch 2026首批 --days 365 --out cards.txt
  python tools/license_tool.py issue --machine XXXX-XXXX-XXXX-XXXX --buyer 张三 --days 365
  python tools/license_tool.py verify --code DHK1....
  python tools/license_tool.py batch --file machines.txt --days 365

私钥默认位于 %USERPROFILE%\\.delta-harmonica-seller\\private_key.json，
可用 --private 指定其他位置。私钥绝对不要发给买家或提交到公开仓库。
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.license import (  # noqa: E402
    CARD_PREFIX,
    LicenseError,
    get_machine_code,
    make_card,
    make_code,
    new_card_key,
    verify_card,
    verify_code,
)


def default_private_key() -> Path:
    return Path.home() / '.delta-harmonica-seller' / 'private_key.json'


def cmd_machine(args: argparse.Namespace) -> int:
    print(get_machine_code(parts=args.parts or None))
    return 0


def _expiry(args: argparse.Namespace) -> str:
    if args.permanent:
        return '永久'
    if args.expires:
        date.fromisoformat(args.expires)
        return args.expires
    return (date.today() + timedelta(days=args.days)).isoformat()


def cmd_issue(args: argparse.Namespace) -> int:
    private = Path(args.private) if args.private else default_private_key()
    if not private.is_file():
        print(f'找不到卖家私钥：{private}', file=sys.stderr)
        return 2
    machine = args.machine.upper().strip()
    payload = {
        'v': 1,
        'm': machine,
        'e': _expiry(args),
        'b': args.buyer,
        's': args.serial,
    }
    try:
        code = make_code(payload, private)
    except (OSError, ValueError, KeyError) as exc:
        print(f'签发失败：{exc}', file=sys.stderr)
        return 1
    if args.out:
        Path(args.out).write_text(code + '\n', encoding='ascii')
        print(f'已写入 {args.out}')
    else:
        print(code)
    return 0


def cmd_card(args: argparse.Namespace) -> int:
    private = Path(args.private) if args.private else default_private_key()
    if not private.is_file():
        print(f'找不到卖家私钥：{private}', file=sys.stderr)
        return 2
    expires = _expiry(args)
    rows = []
    seen: set[str] = set()
    for _ in range(args.count):
        key = new_card_key()
        while key in seen:
            key = new_card_key()
        seen.add(key)
        card = make_card({'v': 2, 'k': key, 'e': expires, 'b': args.batch}, private)
        rows.append(f'{key}\t{expires}\t{card}')
    text = '\n'.join(rows) + '\n'
    if args.out:
        Path(args.out).write_text(text, encoding='ascii')
        print(f'已生成 {args.count} 张卡密 -> {args.out}')
    else:
        print(text, end='')
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    code = args.code or (Path(args.file).read_text(encoding='ascii').strip() if args.file else '')
    try:
        if code.startswith(CARD_PREFIX + '.'):
            card = verify_card(code, check_time=not args.no_time)
            print(f'有效卡密 | 编号 {card.key} | 有效期 {card.expires} | 批次 {card.buyer or "-"}')
            return 0
        lic = verify_code(code, machine=args.machine, check_time=not args.no_time)
    except LicenseError as exc:
        print(f'无效：{exc}', file=sys.stderr)
        return 1
    print(f'有效 | 机器码 {lic.machine} | 有效期 {lic.expires} | 买家 {lic.buyer or "-"} | 序号 {lic.serial or "-"}')
    return 0


def cmd_batch(args: argparse.Namespace) -> int:
    private = Path(args.private) if args.private else default_private_key()
    if not private.is_file():
        print(f'找不到卖家私钥：{private}', file=sys.stderr)
        return 2
    lines = [ln.strip() for ln in Path(args.file).read_text(encoding='utf-8').splitlines()]
    entries: list[tuple[str, str, str]] = []
    for line in lines:
        if not line or line.startswith('#'):
            continue
        parts = [p.strip() for p in line.split(',')]
        entries.append((parts[0].upper(), parts[1] if len(parts) > 1 else '', parts[2] if len(parts) > 2 else ''))
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for machine, buyer, serial in entries:
        payload = {'v': 1, 'm': machine, 'e': _expiry(args), 'b': buyer, 's': serial}
        code = make_code(payload, private)
        target = out_dir / f'{machine}.txt'
        target.write_text(
            f'机器码：{machine}\n买家：{buyer or "-"}\n有效期：{payload["e"]}\n激活码：\n{code}\n',
            encoding='utf-8',
        )
        print(f'{machine} -> {target}')
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='口琴自动演奏器商业版授权工具')
    sub = parser.add_subparsers(dest='command', required=True)

    p_machine = sub.add_parser('machine', help='显示当前电脑的机器码')
    p_machine.add_argument('--parts', nargs='+', help='仅测试用：直接指定硬件标识')
    p_machine.set_defaults(func=cmd_machine)

    p_issue = sub.add_parser('issue', help='为指定机器码签发激活码')
    p_issue.add_argument('--machine', required=True, help='买家的机器码 XXXX-XXXX-XXXX-XXXX')
    p_issue.add_argument('--buyer', default='', help='买家名称/备注')
    p_issue.add_argument('--serial', default='', help='订单号/序列号')
    p_issue.add_argument('--days', type=int, default=365, help='有效天数（默认 365）')
    p_issue.add_argument('--expires', help='到期日期 YYYY-MM-DD')
    p_issue.add_argument('--permanent', action='store_true', help='永久授权')
    p_issue.add_argument('--private', help='卖家私钥路径')
    p_issue.add_argument('--out', help='输出到文件而非标准输出')
    p_issue.set_defaults(func=cmd_issue)

    p_card = sub.add_parser('card', help='批量预生成通用卡密（买家无需发机器码，输卡密自动绑定本机）')
    p_card.add_argument('--count', type=int, default=1, help='生成张数（默认 1）')
    p_card.add_argument('--batch', default='', help='批次/备注')
    p_card.add_argument('--days', type=int, default=365, help='有效天数（默认 365）')
    p_card.add_argument('--expires', help='到期日期 YYYY-MM-DD')
    p_card.add_argument('--permanent', action='store_true', help='永久授权')
    p_card.add_argument('--private', help='卖家私钥路径')
    p_card.add_argument('--out', help='输出到文件（TSV：编号、有效期、卡密）')
    p_card.set_defaults(func=cmd_card)

    p_verify = sub.add_parser('verify', help='校验激活码或卡密')
    p_verify.add_argument('--code', help='激活码内容')
    p_verify.add_argument('--file', help='从文件读取激活码')
    p_verify.add_argument('--machine', help='指定机器码（默认当前电脑）')
    p_verify.add_argument('--no-time', action='store_true', help='跳过有效期检查')
    p_verify.set_defaults(func=cmd_verify)

    p_batch = sub.add_parser('batch', help='批量签发：每行 机器码,买家,序号')
    p_batch.add_argument('--file', required=True, help='机器码清单')
    p_batch.add_argument('--out-dir', default='issued', help='激活码输出目录')
    p_batch.add_argument('--days', type=int, default=365)
    p_batch.add_argument('--expires')
    p_batch.add_argument('--permanent', action='store_true')
    p_batch.add_argument('--private')
    p_batch.set_defaults(func=cmd_batch)
    return parser


if __name__ == '__main__':
    parser = build_parser()
    args = parser.parse_args()
    raise SystemExit(args.func(args))
