# -*- coding: utf-8 -*-

DESCRIPTION = """Report, per day, phone photos the Nextcloud app backed up and the Immich app didn't (see mydiary/phone_backup_check.py).

Columns:
  nextcloud     images in Nextcloud's phone-upload folder that day
  not indexed   of those, files Immich's archive library hasn't indexed; matched by filename instead
  missing       Nextcloud photos with no matching Immich app upload
  immich only   Immich app uploads with no matching Nextcloud photo (also worth a look)
  no key        photos with no camera number or capture time, which can't be matched

Exits non-zero if anything is missing. Run it inside the backend container,
where IMMICH_URL reaches Immich and the Nextcloud credentials are set. Record
results as counts only: --names prints filenames, which carry capture times,
so keep them out of anything committed."""

import argparse
import sys

import pendulum

from mydiary.immich_port import immich_from_env
from mydiary.nextcloud_connector import MyDiaryNextcloud
from mydiary.phone_backup_check import capture_window, compare

# (DayReport attribute, heading)
COLUMNS = [("not_indexed", "not indexed"), ("missing", "missing"), ("immich_only", "immich only"), ("no_key", "no key")]


def row(label: str, cells) -> str:
    widths = [len("nextcloud")] + [len(heading) for _, heading in COLUMNS]
    return f"{label:<10}  " + "  ".join(f"{c:>{w}}" for c, w in zip(cells, widths))


def main(args) -> int:
    last = pendulum.parse(args.end, tz="local") if args.end else pendulum.today(tz="local")
    first = pendulum.parse(args.start, tz="local") if args.start else last.subtract(days=6)
    days = [first.add(days=i) for i in range((last - first).in_days() + 1)]

    nextcloud = MyDiaryNextcloud()
    paths = {d.date(): nextcloud.get_filepaths_for_day(d) for d in days}
    # a day wider on each side: a Nextcloud filename's day can be off by the
    # phone's time-zone changes, and its upload must still be in reach
    window = capture_window(first.subtract(days=1).date(), last.add(days=1).date())
    reports = compare(paths, immich_from_env().list_assets(*window))

    print(row("day", ["nextcloud"] + [heading for _, heading in COLUMNS]))
    for r in reports:
        print(row(r.day.isoformat(), [r.nextcloud] + [len(getattr(r, attr)) for attr, _ in COLUMNS]))
        if args.names:
            for attr, heading in COLUMNS:
                for name in getattr(r, attr):
                    print(f"    {heading}: {name}")
    totals = {attr: sum(len(getattr(r, attr)) for r in reports) for attr, _ in COLUMNS}
    print(row("total", [sum(r.nextcloud for r in reports)] + list(totals.values())))
    return 1 if totals["missing"] else 0


def parse_args():
    parser = argparse.ArgumentParser(description=DESCRIPTION, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", help="first day, YYYY-MM-DD (default: six days before --end)")
    parser.add_argument("--end", help="last day, YYYY-MM-DD (default: today)")
    parser.add_argument("--names", action="store_true", help="list the filenames behind each count")
    return parser.parse_args()


if __name__ == "__main__":
    sys.exit(main(parse_args()))
