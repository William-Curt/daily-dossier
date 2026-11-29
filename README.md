# The Vigil

A one-page headline sheet in the style of the Drudge Report: top news and world
news, S2 Underground's daily Wire and videos, OSINT and defence analysis, cars,
philosophy, and theology. Every headline links to the original site.

## How it works

1. `feeds.toml` lists the sections and the RSS/Atom feeds in each.
2. `build.py` fetches every feed, keeps the newest headlines in each section
   (dropping duplicates), and writes `site/index.html` from the template `page.html`.
3. On GitHub, `.github/workflows/publish.yml` runs `build.py` every 30 minutes
   and publishes the `site/` folder with GitHub Pages.

It uses only Python's standard library (Python 3.11 or newer), so there is
nothing to install.

## Run it on this Mac

```bash
python3 build.py
```

then open `site/index.html` in a browser. To test every feed without writing
anything:

```bash
python3 build.py --check
```

Run the tests with `python3 -m unittest`.

## Change what it shows

Edit `feeds.toml`: add a line to a section's `feeds` list, delete one, or move
a section to another `column`. Run `python3 build.py --check` to make sure a
new feed works. A YouTube channel's feed is
`https://www.youtube.com/feeds/videos.xml?channel_id=UC...` with the channel's ID.

On the page:

- **Red** headlines are new since you last opened the page on that device
  (counting back at most 2 hours; on a first visit, under 30 minutes old).
- **Grey** headlines are ones you have already opened.
- A **Video** tag marks a YouTube video. On S2's Wire, the tag beside the written
  brief opens the video of the same day.
- The big headline is Google News's number-one US story at build time, and
  the lines above it are its next stories.
- Feeds that failed on the last build are named at the bottom of the page.
- Top News and World put politics and defence first. Sports and pop culture
  move to the "Sports & Pop Culture" section at the bottom. The word lists
  that decide this are in `topics.toml`. The big headline is Google News's
  highest-ranked politics or defence story.
- Videos (S2's Wires and Intel Updates, the YouTube channels) play in a window
  inside the page. Cmd-click opens them on YouTube instead.
- The price ticker across the top is TradingView's free widget. The
  symbols are listed under `ticker` in `feeds.toml`.
- The Economy & Stability tiles come from FRED (St. Louis Fed) at each
  rebuild; each shows the date its figure refers to. They are listed under
  `[[indicator]]` in `feeds.toml`. On GitHub they need a free FRED API key
  (fred.stlouisfed.org → My Account → API Keys) saved as the repository secret
  `FRED_API_KEY`, because FRED's plain download refuses GitHub's servers.
  On the Mac no key is needed.
- A picture saved as `site/backdrop.jpg` is shown faded, in black and white, behind the page.
  It is Johann Georg Melchior Schmidtner's *Mary, Untier of Knots* (c. 1700, St. Peter am Perlach,
  Augsburg), public domain, from Wikimedia Commons (`File:Mary-Untier-of-Knots-1.jpg`), cropped from its frame.
- Ads, shopping deals and sponsored posts are left out when the site labels
  them (a "Deals" or "Sponsored" tag, or an address under `/shopping/`). If one
  gets through anyway, add a word from its headline to `skip_titles_containing`
  in `feeds.toml`.

## Install it as an app

Once the page is online:

- **iPhone:** open it in Safari, tap Share, then *Add to Home Screen*.
- **Android:** open it in Chrome, open the menu, then *Add to Home screen* or *Install app*.
- **Mac:** in Safari, *File → Add to Dock*; in Chrome, the menu's *Cast, save, and share → Install page as app*.

It opens in its own window, refreshes itself when you come back to it after
10 minutes, and shows the last headlines it loaded when there is no signal.

## The Mac app

`sh mac/build_app.sh` builds `The Vigil.app` and puts it in your
Applications folder (the one in your home folder). Drag it to the Dock.

Once, before building: in Keychain Access choose **Certificate Assistant →
Create a Certificate**, name it `The Vigil Local Signing`, Identity Type
**Self Signed Root**, Certificate Type **Code Signing**. The build signs with
it, so every build has the same identity and macOS's keychain questions
(e.g. "The Vigil WebCrypto Master Key") are answered once, not after every
rebuild. Without it the build still works, signed ad hoc.

- One window, four pages: **Headlines** (this site), **Situation Map**
  (monitor-the-situation.com), **Intel** and **Library**, switched from the toolbar,
  with ⌘1 to ⌘4, or ⌃Tab. Each stays loaded once opened, so the map keeps
  its place. ⌘R reloads the page you're on; ⇧⌘R gathers fresh headlines.
- Headlines open in a reading pane on the right of the window, beside the
  headlines (which keep your zoom; articles open at normal size). Each one you open joins the list
  down the pane's left edge and stays loaded (up to ten), so you can flip
  between several; ⇧-click queues one without leaving the article you're on.
  The videos and audio you play from the headlines join the same list (▶ and ♪;
  click one to play it again). The list is saved per day in
  `~/Library/Application Support/The Vigil/Read/`: **Seen Today** (toolbar, ⌘E)
  shows today's and the past week's.
  ⌘-click opens a headline in your normal browser instead; the pane's ↗ does the
  same for the article you're reading.
- Videos and S2's audio play in a
  player docked in the window's bottom-right corner, which stays put while you
  switch pages. Videos open on YouTube's own page there, so after
  **Player → Sign in to YouTube…** your account applies (no ads with YouTube Premium).
- **Drudge | NYT | WSJ** (toolbar, and the View menu) open those sites in the reading pane.
- **Daily readings** (under the date) opens today's Mass readings from the USCCB in a
  panel on the right (⌘D); the line under the date names the day in the Church's calendar.
- If YouTube sign-in fails in the app, the player's ↗ button continues the video in your
  normal browser at the same second.
- Zoom: pinch on the trackpad (Headlines, Intel and Library; the map keeps its own
  pinch), or ⌘= / ⌘− / ⌘0 for a larger or smaller text size, remembered per page.
- **Refresh** (under the date, and in the toolbar) asks GitHub to gather fresh
  headlines now and reloads when they are published (about a minute). On a phone
  or in a browser the same button just reloads the page.
- **Intel** (third tab): every Intel Summary Claude writes is saved with the time
  it was written, in `~/Library/Application Support/The Vigil/Intel summaries/`,
  and listed there newest first; each says when its headlines were gathered.
- **Library** (fourth tab): the saved **Reading lists** (in `.../The Vigil/Reading lists/`)
  and **Article chats** (in `.../The Vigil/Chats/`), each chat shown with the article it
  came from. Under a chat you can ask more (the answer is saved with it); **Delete chat**
  moves it to the Mac's Trash, and **Undo** puts it back.
- **Ask Claude about an article**: the **Ask Claude** button in the reading pane (or ⌘K) opens
  a chat card that floats over the article; drag it by its top strip, resize it from
  its corner. It defaults to Opus 5.5 at medium effort (menus on the card change
  that). Claude gets the article's text and the conversation so far, with no tools.
  The chat is saved with the article, and the article's row in Seen Today shows "· chat".
- **Intel summary** and **Reading list** (under the date) ask Claude for an
  S2-style intel update of everything gathered, or reading suggestions tied to
  the news. They default to Opus 5.5 at high effort; the panel's menus change
  that. They run Claude Code's command-line tool (`claude`) with your own Claude
  sign-in and no tools, so they count toward your Claude plan's usage. Sign
  the tool in once with `claude auth login`. The instructions Claude gets are in
  `prompts.toml`.

## Things to know about GitHub

- GitHub pauses scheduled runs in a public repository after 60 days without
  any commit. It sends an email first; re-enable it from the repository's
  Actions tab, or push any small change.
- Scheduled runs can start a few minutes late when GitHub is busy.
- A GitHub Pages site on a free account is public: anyone with the address can
  read the page and the feed list.
