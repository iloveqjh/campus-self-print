"""Restore a validated backup to a new directory without overwriting live data."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.app.maintenance import restore_backup, validate_backup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backup', type=Path, required=True)
    parser.add_argument('--data-dir', type=Path, default=ROOT/'backend/restored-data')
    parser.add_argument('--confirm', action='store_true', help='Create the new recovered data directory.')
    args = parser.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    try:
        if not args.confirm:
            result = validate_backup(args.backup)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            print('当前只做检查。停服后加 --confirm 恢复到新的空目录，原数据保持不动。')
            return 0
        result = restore_backup(args.backup, args.data_dir)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        print('下一步：停止候选版服务，在 .local.env 设置 PRINT_DATA_DIR='+str(args.data_dir.resolve()))
        print('重新启动候选版，在后台核实恢复后的订单并手动恢复设备接单。原数据目录保留，可改回原配置回滚。')
        return 0
    except Exception as exc:
        print('恢复未完成：'+str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
