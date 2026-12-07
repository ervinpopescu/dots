#!/usr/bin/env python3

import os
import sys
import json
from pathlib import Path
from markdownTable import markdownTable
from transmission_rpc import Client

# Constants
CONFIG_FILE = Path.home() / ".config" / "transmission" / "creds.json"


def get_credentials():
    # Try Environment Variables first
    user = os.getenv("TRANS_USER")
    password = os.getenv("TRANS_PASS")
    host = os.getenv("TRANS_HOST", "ervinpopescu.ddns.net")

    if user and password:
        return user, password, host

    # Try Config file
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r") as f:
                data = json.load(f)
                return data.get("user"), data.get("password"), data.get("host", host)
        except json.JSONDecodeError:
            print(f"Error: Invalid JSON in {CONFIG_FILE}", file=sys.stderr)

    return None, None, host


def main():
    user, password, host = get_credentials()

    if not user or not password:
        print("Error: Credentials not found.", file=sys.stderr)
        print("Set TRANS_USER and TRANS_PASS environment variables,", file=sys.stderr)
        print(f"or create {CONFIG_FILE} with 'user' and 'password' fields.", file=sys.stderr)
        sys.exit(1)

    try:
        movies = Client(username=user, password=password, host=host, port=9091)
        shows = Client(username=user, password=password, host=host, port=9092)
    except Exception as e:
        print(f"Error connecting to Transmission: {e}", file=sys.stderr)
        sys.exit(1)

    clients = [("Movies", movies), ("Shows", shows)]

    for label, client in clients:
        try:
            torrents = client.get_torrents()
            torrents.sort(key=lambda f: f.name)
        except Exception as e:
            print(f"Error fetching {label}: {e}", file=sys.stderr)
            continue

        if not torrents:
            continue

        l = []
        for t in torrents:
            eta = t.format_eta()
            if eta == "not available":
                eta = "n/a"
            elif eta == "unknown":
                eta = "unk"

            status = t.status
            if status == "downloading":
                status = "down"
            elif status == "seeding":
                status = "up"

            l.append(
                {
                    "NAME": f" {t.name[:26]} ",
                    "STAT": status,
                    "PROG": f" {str(t.progress)} ",
                    "DOWN": f" {str(t.rateDownload / 1000000.0)} ",
                    "ETA": f" {eta} ",
                }
            )

        if l:
            table = (
                markdownTable(l)
                .setParams(row_sep="markdown", quote=False, padding_weight="center")
                .getMarkdown()
            )
            print(table)
            print("\n")


if __name__ == "__main__":
    main()
