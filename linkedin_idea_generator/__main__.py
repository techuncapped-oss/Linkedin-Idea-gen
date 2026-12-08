"""
LinkedIn Idea Generator command line.

  python -m linkedin_idea_generator add-profile <linkedin url> [--slug name]   add a person and capture their niche
  python -m linkedin_idea_generator profiles                                   list profiles
  python -m linkedin_idea_generator niche <slug>                               re-capture the niche from LinkedIn
  python -m linkedin_idea_generator run <slug> [--days 7] [--no-notion]        find outliers and news, write this week's drafts
  python -m linkedin_idea_generator publish <slug> [--run <folder>]            send a finished run to Notion (no re-scraping)
  python -m linkedin_idea_generator run-all [--days 7]                         run every profile
  python -m linkedin_idea_generator sync <slug>                                 make pictures for cards moved to In Progress
                                                                                or Re-design, schedule cards moved to Approved
  python -m linkedin_idea_generator sync-all                                    the same for every profile
  python -m linkedin_idea_generator auto                                        run every profile whose weekly Auto is due
"""
import argparse
import json
import sys

from linkedin_idea_generator import approvals, niche, pipeline, profiles


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="linkedin_idea_generator", description="Trend-to-ideas agent for any LinkedIn profile.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add-profile", help="add a person by LinkedIn URL and capture their niche")
    a.add_argument("url")
    a.add_argument("--slug", help="short name to refer to this profile (default: from the URL)")
    sub.add_parser("profiles", help="list profiles")
    n = sub.add_parser("niche", help="re-capture a profile's niche from LinkedIn")
    n.add_argument("slug")
    r = sub.add_parser("run", help="collect outliers and news and write this week's drafts")
    r.add_argument("slug")
    r.add_argument("--days", type=int, default=7)
    r.add_argument("--no-notion", action="store_true")
    pb = sub.add_parser("publish", help="send a finished run to Notion without scraping again")
    pb.add_argument("slug")
    pb.add_argument("--run", default="", help="run folder name (default: latest)")
    sy = sub.add_parser("sync", help="make pictures for In Progress / Re-design cards and schedule Approved cards")
    sy.add_argument("slug")
    sub.add_parser("sync-all", help="sync every profile")
    sub.add_parser("auto", help="run every profile whose weekly Auto is due")
    ra = sub.add_parser("run-all", help="run every profile")
    ra.add_argument("--days", type=int, default=7)
    args = ap.parse_args(argv)

    try:
        if args.cmd == "add-profile":
            p = profiles.create(args.url, slug=args.slug)
            print(f"Added '{p['slug']}'. Capturing the niche from LinkedIn…")
            nz = niche.capture(p)
            print(f"{nz['founder']['name']}: {nz['niche_summary']}\nPillars: {', '.join(x['name'] for x in nz['pillars'])}")
            print(f"Review or edit {niche.niche_path(p['slug'])}, then run: python -m linkedin_idea_generator run {p['slug']}")
        elif args.cmd == "profiles":
            for p in profiles.all_profiles():
                print(f"{p['slug']:<30} {p.get('name') or '':<28} {p['linkedin_url']}")
        elif args.cmd == "niche":
            nz = niche.capture(profiles.get(args.slug))
            print(json.dumps({k: v for k, v in nz.items() if k != "voice_samples"}, indent=2, ensure_ascii=False))
        elif args.cmd == "run":
            print(json.dumps(pipeline.run(args.slug, days=args.days, write_notion=not args.no_notion), indent=2))
        elif args.cmd == "publish":
            print(json.dumps(pipeline.publish(args.slug, args.run), indent=2))
        elif args.cmd == "sync":
            print(json.dumps(approvals.sync(args.slug), indent=2))
        elif args.cmd == "sync-all":
            for p in profiles.all_profiles():
                print(f"== {p['slug']}")
                print(json.dumps(approvals.sync(p["slug"]), indent=2))
        elif args.cmd == "auto":
            for p in profiles.all_profiles():
                if pipeline.auto_due(p):
                    print(f"== {p['slug']} (weekly auto)")
                    pipeline.mark_auto_attempt(p["slug"])
                    try:
                        print(json.dumps(pipeline.run(p["slug"]), indent=2))
                    except Exception as e:  # keep going for the other profiles
                        pipeline.mark_auto_attempt(p["slug"], error=str(e))
                        print(f"failed: {e}")
        elif args.cmd == "run-all":
            for p in profiles.all_profiles():
                print(f"== {p['slug']}")
                try:
                    print(json.dumps(pipeline.run(p["slug"], days=args.days), indent=2))
                except Exception as e:  # keep going for the other profiles
                    print(f"failed: {e}")
    except (ValueError, RuntimeError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
