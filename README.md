# LinkedIn Idea Generator

Every week it reads what is getting outsized engagement in a person's niche on LinkedIn, X and Reddit, plus the week's
news (Google News and accounts on X that break news first), and writes that week's **LinkedIn** post drafts into Notion.
X, Reddit and the news are only read for ideas; everything written is for LinkedIn.

Drafts are split across four content pillars, and the running total stays on these shares:

| Pillar | Share | Job |
| --- | --- | --- |
| Newsjacking | 40% | Reach: react to this week's news and viral threads. Each card links the exact post to screenshot. |
| Authority | 30% | Proof: frameworks, teardowns, how-tos. |
| Conversion | 20% | Capture: one pain, one owned asset, one comment or DM call to action. |
| Personal | 10% | Preference: clever, not confessional. |

With 5 drafts a week that is 2 Newsjacking, 2 Authority and 1 Conversion one week, then 2 Newsjacking, 1 Authority,
1 Conversion and 1 Personal the next. Each draft is **Text Only**, **Graphic** or **GIF**.

It works for any LinkedIn profile. Each person is a **profile** with their own niche, brand folder, run history and
Notion workspace.

## Easiest way to use it (no technical steps)

1. Open the **LinkedIn Idea Generator** folder on the Desktop.
2. Double-click **Start LinkedIn Idea Generator.command** (on Windows: the **.bat** file). The first time, macOS may ask
   for permission: right-click the file, choose **Open**, then **Open** again. The app opens in your browser.
3. Each person has a card with:
   - **Auto**: switch it on and the week's drafts are made by themselves once a week (pick the day; 8:00 on this
     computer's clock). The app has to be open; if it was closed at that time, it runs as soon as you open it.
   - **Make drafts now**: make this week's drafts right away (5 to 10 minutes).
4. To add someone, open **Add a new person** and paste their LinkedIn link.

Close the Terminal window to stop the app.

## The Notion board (the weekly flow)

Each card on the person's **Drafts** board is one LinkedIn post. Drag cards between columns:

1. **Idea → In Progress**: for a **Graphic** or **GIF** card the app makes the picture in the person's brand style
   (2 to 4 minutes), puts it on the card under **Visual** and moves the card to **Review**. **Text Only** cards go
   straight to Review. Newsjacking cards have a yellow **Screenshot this** box with the link and the line to box in red.
2. **Review**: edit the post text in the card if you want. Picture not right? Write what to change in **Design Notes**
   and drag the card to **Re-design**: a new version replaces the old one and the card comes back to Review.
   (A Text Only card dragged to Re-design gets a picture.)
3. **Approved**: the card gets the next free posting slot and moves to **Scheduled** (see the **Calendar** view).
   Zoya posts Monday, Wednesday and Friday at 09:00 (Los Angeles time): Authority goes on Wednesdays, Newsjacking on
   Mondays and Fridays, Conversion and Personal on Fridays. Publishing stays manual: post it on its day, then drag it
   to **Published**.

The app checks Notion every 2 minutes while it is open (or click **Check Notion now**). To check every 10 minutes even
when the app is closed, run `scripts/install-sync.sh` once. Command line: `python -m linkedin_idea_generator sync <slug>`.
Posting days and times live in `data/profiles/<slug>/profile.json` under `"schedule"` (timezone, days, linkedin_times,
pillar_days; days are 0 = Monday).

## Brand folder

`data/profiles/<slug>/brand/` steers the voice and the pictures (all optional):

- `content-strategy.md`, `brand-questionnaire.md`, `newsjacking-rules.md` (any `*.md`): Claude reads these before
  writing; they outrank everything else. The original documents are kept in `source/`.
- `tone-examples.md`: the person's real posts grouped by pillar.
- `brand.json`: name, title, company, website, colours, font and style notes for the pictures.
- `avatar.jpg`: the round photo in every picture's footer.
- `references/*.jpg`: the person's own graphics; Claude looks at these to match their style.

To update a document, replace the `.md` file (copy the text out of the Word file).

## How it works

1. **Niche capture** (`add-profile`): scrapes the LinkedIn profile and latest posts (Apify); Claude writes the niche and,
   per content pillar, where to look (LinkedIn searches, X searches, X accounts to track, subreddits, Google News
   searches). Saved to `data/profiles/<slug>/niche.json` (`pillar_sources`); edit it to steer the research.
2. **Collect** (`run`): each pillar's searches run in parallel (Apify). Every post is tagged with its pillar.
3. **Outliers**: each post's engagement (likes + 3×comments + 4×shares) divided by the median for the same platform
   and search. `8.0` means eight times the typical post on that topic this week. News is kept newest first.
4. **Drafts**: Claude gets the strongest material per pillar, the brand folder and the tone examples, and writes the
   week's drafts with the exact pillar split, using skills from
   [timscheuerai/linkedin-funnel](https://github.com/timscheuerai/linkedin-funnel) (vendored in `skills/`, MIT).
5. **Notion**: per profile, a "<Name> · Content Engine" page with the niche, a **Drafts** database (Posts board grouped
   by Status with cards showing Date, Pillar, Format and Visual; Calendar; Table), an **Inspiration** database of the
   posts and articles that inspired the drafts, and a **Week of …** brief with the trends. Also saved locally in
   `data/profiles/<slug>/runs/`.
6. **Pictures** (`design.py`): Claude designs the picture as HTML in the person's design system while looking at their
   own graphics, Chrome renders it (1080×1350 PNG, or an 810×1012 GIF that builds up step by step), and Claude checks
   the render and fixes overlaps once. Files are kept in `data/profiles/<slug>/visuals/`.

The generator never publishes anything; it fills the Drafts board for a human to edit and post.

## Setup

```bash
python3 -m venv .venv && ./.venv/bin/pip install -r requirements-local.txt
cp .env.example .env   # fill in the keys
```

Pictures are drawn with Google Chrome. Without Chrome, run `./.venv/bin/python -m playwright install chromium` once.

**Notion:** create an internal integration (notion.so/profile/integrations), put its secret in `NOTION_TOKEN`, then open
the page the generator should build under and add the integration via **••• → Connections**. Put that page's URL in
`NOTION_PARENT_PAGE_ID`. Give the integration the **Read comments** capability if you want comments on a card to count
as re-design feedback.

The Drafts board columns are Idea, In Progress, Needs Changes, Re-design, Review (Zoya), Approved, Scheduled and
Published. Set `REVIEWER_NAME` in `.env` to change the "Review (Zoya)" column name. Older boards are updated
automatically the first time the app looks at them (the old "Ready To Pass To Design" column becomes "Re-design").

**Google Sheets (optional):** create a service account in Google Cloud Console, enable the Sheets API, download its
JSON key into this folder, set `GOOGLE_SERVICE_ACCOUNT_FILE`, and share a spreadsheet with the service account email
(Editor) and set `GOOGLE_SHEET_ID`. Each run then appends to **Ideas** and **Inspiration** tabs.

## Command line

```bash
./.venv/bin/python -m linkedin_idea_generator add-profile https://www.linkedin.com/in/<someone>/ --slug someone
./.venv/bin/python -m linkedin_idea_generator run someone            # last 7 days; --days 3 for a shorter window
./.venv/bin/python -m linkedin_idea_generator publish someone        # send the latest run to Notion again
./.venv/bin/python -m linkedin_idea_generator auto                   # run every profile whose weekly Auto is due
./.venv/bin/python -m linkedin_idea_generator profiles
```

A run takes 5 to 10 minutes and uses about $0.60 of Apify credit plus one Claude call. Each picture is two Claude calls.

## Weekly Auto when the app is closed (macOS)

`scripts/install-weekly.sh` installs a launchd job that checks every hour and runs `auto`, so profiles with Auto on
get their drafts even when the app is closed.
