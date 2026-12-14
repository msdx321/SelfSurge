import argparse
import sys

from converters.loon import convert_lpx
from fetch import fetch_lpx, plugin_url


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Convert a Loon LPX plugin to a Surge module."
    )
    parser.add_argument("url", help="URL of the LPX plugin")
    args = parser.parse_args()

    try:
        url = plugin_url(args.url)
        sys.stdout.write(convert_lpx(fetch_lpx(url), source_url=url))
    except (OSError, UnicodeError, ValueError) as error:
        parser.exit(1, f"selfsurge: {error}\n")


if __name__ == "__main__":
    main()
