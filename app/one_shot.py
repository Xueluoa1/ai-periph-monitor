"""Headless one-shot entry points shared by the bundled launcher and source UI."""
import sys

FLAGS = {'--once', '--bridge-once'}
EXPLICIT_MODES = {'--ui', '--debugger', '--install', '--uninstall'}


def requested(args):
    return not FLAGS.isdisjoint(args) and EXPLICIT_MODES.isdisjoint(args)


def run(*, quiet=False):
    import shared_readings as shared

    try:
        snapshot = shared.collect(force=True, wait_for_publication=True)
    except OSError as exc:
        if sys.stderr and not quiet:
            try:
                print(f'电量采集未完成：{exc}', file=sys.stderr)
            except (OSError, ValueError):
                pass
        return 1
    if quiet or sys.stdout is None:
        return 0
    try:
        rows = shared.readings_from(snapshot)
        if not rows:
            print('未检测到已连接的无线外设')
        for row in rows:
            if row.level is not None:
                status = f' [{row.status}]' if row.status and row.status not in ('未知', '状态未知') else ''
                print(f'{row.title} ({row.subtitle}): {shared.level_text(row)}{status}   {row.detail}')
                if row.extra:
                    print(f'    {row.extra}')
            elif row.level_label:
                print(f'{row.title}: {row.level_label} · {row.detail}')
            else:
                print(f'{row.title} ({row.subtitle}): 读取失败 —— {row.error}')
    except (OSError, ValueError):
        pass  # The files have already been published, even if stdout was closed.
    return 0
