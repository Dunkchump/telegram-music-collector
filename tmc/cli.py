import argparse
from dotenv import load_dotenv
from .db import Database
from .importer import import_json


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(prog="tmc", description="Telegram Music Collector — batch import")
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import", help="Process a Telegram Desktop JSON export")
    imp.add_argument("json_file")
    imp.add_argument("--sender-id", help="Only process messages from this Telegram sender ID")
    sub.add_parser("stats", help="Show local collection statistics")
    args = parser.parse_args(); db = Database()
    if args.command == "import": print(import_json(args.json_file, db, sender_id=args.sender_id))
    elif args.command == "stats": print(db.stats())


if __name__ == "__main__": main()
