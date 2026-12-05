#!/usr/bin/env python3
"""Manual RSS collection into INBOX. No scheduler, no DB writes."""
import argparse, json, os
from unsheltered.services.feeds import add_feed, list_feeds, poll_all

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.environ.get("UNSHELTERED_FEEDS_DIR", "data/feeds"))
    ap.add_argument("--inbox", default=os.environ.get("UNSHELTERED_INBOX_DIR", "inbox"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add"); a.add_argument("url"); a.add_argument("--project", required=True); a.add_argument("--title", default="")
    sub.add_parser("list"); sub.add_parser("poll")
    run = sub.add_parser("run"); run.add_argument("--interval", type=int, default=60)
    args = ap.parse_args()
    if args.cmd == "add":
        print(json.dumps(add_feed(args.root, args.url, project_id=args.project, title=args.title), ensure_ascii=False))
    elif args.cmd == "list":
        print(json.dumps(list_feeds(args.root), ensure_ascii=False, indent=2))
    elif args.cmd == "run":
        from unsheltered.services.feed_scheduler import FeedScheduler
        sched = FeedScheduler(args.root, args.inbox, interval=args.interval)
        sched.start()
        try:
            while True:
                import time; time.sleep(1)
        except KeyboardInterrupt:
            sched.stop()
    else:
        print(json.dumps(poll_all(args.root, args.inbox), ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
