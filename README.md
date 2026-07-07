# yt-recommend

<video controls src="screenrecording-2026-07-07_14-37-44.mp4" title="Title"></video>



Find videos YouTube's algorithm hides — ranked by **real engagement**, not popularity.

YouTube optimises for watch time and CTR. This tool ranks by **comment depth**, **discussion quality**, **creator-audience interaction**, and signals that measure whether a video is *meaningful*, not just viral.

## How it works

```
Your profile (topics, weights, filters)
         │
         ▼  YouTube Data API
    Search for videos ──────────────────► Raw results
         │
         ▼  Comment thread analysis
    Measure engagement depth ───────────► Reply chains, creator replies
         │
         ▼  Scoring formula
    Score = Σ(weight × signal / views) ──► comment_rate × thread_depth
         │                                 creator_reply × share_rate
         ▼
    Ranked results (best first)
```

Each signal is **normalised by view count** so a 10K-view video with deep discussion beats a 1M-view video with dead comments.

## Features

| Feature | Description |
|---|---|
| **Arrow-key navigation** | Select topics, browse results, open videos — all with ↑↓ arrows |
| **Quick search** | Type a topic, get ranked results in seconds |
| **Autocomplete** | Recent topics saved and suggested as you type |
| **Result browser** | Arrow through results → open in browser, export to JSON, or search again |
| **Adjustable weights** | Tune how much comment depth, creator replies, shares, etc. matter to you |
| **Filters** | Min/max views, duration, recency, preferred channels |
| **Export** | Save results as JSON for further analysis |
| **Topic history** | Last 50 topics remembered across sessions |

## Setup

### 1. Get a YouTube Data API key

- Go to [Google Cloud Console](https://console.cloud.google.com/apis/credentials)
- Create a project, enable **YouTube Data API v3**
- Create an API key

### 2. Configure

```bash
uv run main.py --setup
```

This walks you through:
- Setting your API key (saved to `.env`)
- Configuring your topic interests, filters, and engagement weights (saved to `profile.json`)

Or configure manually:

```bash
# .env
YOUTUBE_API_KEY=your_key_here
```

## Usage

### Interactive mode (arrows + autocomplete)

```bash
uv run main.py
```

Shows a menu:
- **Quick search** — type any topic
- **Browse saved topics** — pick from history with arrow keys
- **Configure profile** — update your preferences
- **Set API key** — reconfigure

After results load, **browse with arrow keys** → press enter to open a video in your browser, export as JSON, or search again.

### Quick CLI search

```bash
uv run main.py --topic "minecraft redstone" -t "ai"
```

### Commands

| Command | What it does |
|---|---|
| `uv run main.py` | Interactive mode (arrow-key navigation) |
| `uv run main.py --topic "query"` | Quick search one or more topics |
| `uv run main.py --setup` | First-time API key + profile setup |
| `uv run main.py --configure` | Edit your profile |
| `uv run main.py --version` | Show version |

## Scoring formula

```
score = (
    w_comment × comment_rate
  + w_depth   × comment_rate × log₂(2 + thread_depth)
  + w_reply   × creator_reply_rate
  + w_share   × share_rate
  + w_like    × like_rate
  + w_retain  × retention_proxy
) × creator_bonus × channel_bonus
```

All rates are `signal ÷ views` so engagement *density* matters more than raw popularity.

## Project structure

```
main.py              ← CLI tool (profile, scoring, interactive loop)
youtube_client.py    ← YouTube Data API v3 wrapper (search, stats, comments)
profile.json         ← Your preferences (auto-created)
.env                 ← API key (never committed)
```

## The gap this fills

YouTube's algorithm optimises for **watch time** and **session duration**. It misses:

- Videos with deep **comment discussions** (reply chains)
- **Creator replies** to the audience (community building)
- **Emotional resonance** — content you remember days later
- **Long-form quality** buried under shorts

This tool finds what YouTube hides: videos with **high engagement quality**, not just high view counts.
