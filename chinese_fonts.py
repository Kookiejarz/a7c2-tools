"""Restore Sony's 2.01 Chinese fonts on bodies that left the factory without them.

Some bodies (for example Japanese CX89700_J1 units that never ran an official
card update) lack /tmp/images. With Chinese enabled in the language list,
scrolling to Simplified/Traditional Chinese then restarts the camera. This tool
copies the three official files from the user's own BODYDATA.DAT; it does not
change programs, /usr, settings or the language list.
"""
import argparse
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parent


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    descriptions = {
        'inspect': 'Read-only: list the three /tmp/images fonts and the current UI language',
        'restore': 'Copy the three official fonts from --source to /tmp/images',
        'remove': 'Undo a restore recorded in this work directory (not while the UI language is Chinese)',
    }
    for name, description in descriptions.items():
        command = commands.add_parser(name, help=description, description=description)
        command.add_argument('--firmware-version', required=True, choices=['2.01'])
        command.add_argument('--work-dir', type=Path, default=Path('chinese-fonts-work'))
        command.add_argument('--source', help='Official ILCE-7CM2 2.01 BODYDATA.DAT or a prepared font folder')
        if name != 'inspect':
            command.add_argument('--power-confirmed', action='store_true',
                                 help='Battery at least 50%% or continuous power is connected')
    args = parser.parse_args(argv)
    try:
        if sys.version_info < (3, 10) or struct.calcsize('P') != 8:
            raise ValueError('64-bit Python 3.10+ is required')
        sys.path.insert(0, str(ROOT / 'src'))
        from desktopapp.worker import setup_runtime
        setup_runtime()
        from desktopapp.regionfontsdevice import execute
        result = execute(args.command, args.work_dir, source=args.source,
                         power_confirmed=getattr(args, 'power_confirmed', False))
        print('Completed. Camera USB I/O has ended.')
        for row in result['files']:
            state = 'present' if row['present'] else 'missing'
            if 'official' in row:
                state += ', official 2.01' if row['official'] else ', NOT the official file'
            print('  /tmp/images/%s: %s' % (row['name'], state))
        if result['stages']:
            print('  Leftover staging files:', ', '.join(result['stages']))
        print('UI language id (RAM/saved):', result['languages'].get('ram'), '/', result['languages'].get('saved'))
        print('Private report:', result['report'])
        if args.command == 'restore':
            print('Unplug USB. First only scroll the language list and confirm both Chinese rows render')
            print('without a restart. Only then select Chinese and restart the camera once.')
        return 0
    except KeyboardInterrupt:
        print('Interrupted. Preserve the work folder; run inspect before another write.', file=sys.stderr)
        return 130
    except Exception as exc:
        print('Stopped: ' + str(exc), file=sys.stderr)
        print('Preserve the work folder. Do not blindly repeat an interrupted operation.', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
