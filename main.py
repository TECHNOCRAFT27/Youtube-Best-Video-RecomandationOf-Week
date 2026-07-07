#!/usr/bin/env python3
"""yt-recommend — find videos YouTube's algorithm hides.

Usage:
  uv run main.py                          interactive mode
  uv run main.py --topic "keyword"        quick search
  uv run main.py --setup                  set API key + configure profile
  uv run main.py --configure              edit your profile
"""

from __future__ import annotations

import argparse
import json
import math
import os
import webbrowser
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.prompt import Prompt, IntPrompt, FloatPrompt, Confirm
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich import box
from rich.text import Text
from rich.style import Style

try:
    from questionary import select
    HAS_QUESTIONARY = True
except ImportError:
    HAS_QUESTIONARY = False

from youtube_client import YouTubeClient, FetchedVideo, CommentThreadSample

console = Console()
PROFILE_PATH = Path("profile.json")
HISTORY_PATH = Path(".topic_history.json")


# ─── User Profile ──────────────────────────────────────────────────────────

@dataclass
class UserProfile:
    topics: list[str] = field(default_factory=lambda: ["minecraft redstone"])
    preferred_channels: list[str] = field(default_factory=list)
    min_views: int = 0
    max_views: int = 100_000_000
    min_duration_sec: int = 120
    max_duration_sec: int = 7200
    max_results: int = 20
    published_within_days: int = 365
    weights: dict[str, float] = field(default_factory=lambda: {
        "comment_rate": 3.0,
        "thread_depth": 4.0,
        "creator_reply": 2.5,
        "share_rate": 2.0,
        "like_rate": 1.0,
        "retention": 1.5,
    })


# ─── Scoring ───────────────────────────────────────────────────────────────

@dataclass
class ScoredVideo:
    video: FetchedVideo
    comments: CommentThreadSample | None
    score: float

    def __lt__(self, other: ScoredVideo) -> bool:
        return self.score < other.score


def score_video(v: FetchedVideo, comments: CommentThreadSample | None, profile: UserProfile) -> float:
    w = profile.weights
    vv = max(v.view_count, 1)
    cr = v.comment_count / vv
    lr = v.like_count / vv
    retention_proxy = min(cr * 100 + lr * 10, 1.0)
    depth_score = 0.0
    creator_bonus = 1.0
    share_rate = 0.0
    if comments:
        depth_score = math.log2(2 + comments.avg_reply_depth)
        creator_bonus = 1.0 + comments.creator_reply_rate
        share_rate = min(comments.thread_count / max(vv, 1) * 2, 0.5)
    channel_bonus = 1.3 if v.channel_title in profile.preferred_channels else 1.0
    days_old = (datetime.now(timezone.utc) - v.published_at).days
    recency = max(0, 1.0 - days_old / 365)
    score = (
        w["comment_rate"] * cr
        + w["thread_depth"] * cr * depth_score
        + w["creator_reply"] * (comments.creator_reply_rate if comments else 0)
        + w["share_rate"] * share_rate
        + w["like_rate"] * lr
        + w["retention"] * retention_proxy
        + recency * 0.5
    ) * creator_bonus * channel_bonus
    return round(score, 6)


# ─── Profile I/O ───────────────────────────────────────────────────────────

def load_profile() -> UserProfile:
    if PROFILE_PATH.exists():
        data = json.loads(PROFILE_PATH.read_text())
        return UserProfile(**data)
    return UserProfile()


def save_profile(profile: UserProfile) -> None:
    PROFILE_PATH.write_text(json.dumps(asdict(profile), indent=2))


def load_topic_history() -> list[str]:
    if HISTORY_PATH.exists():
        return json.loads(HISTORY_PATH.read_text())
    return []


def save_topic_history(topic: str) -> None:
    history = load_topic_history()
    history = [t for t in history if t != topic]
    history.insert(0, topic)
    HISTORY_PATH.write_text(json.dumps(history[:50]))


# ─── Formatting ────────────────────────────────────────────────────────────

def fmt_duration(sec: int) -> str:
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def fmt_views(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def score_style(s: float) -> Style:
    if s >= 4:
        return Style(color="bright_green", bold=True)
    if s >= 2.5:
        return Style(color="yellow")
    return Style(dim=True)


# ─── Banner ────────────────────────────────────────────────────────────────

BANNER = r"""
[bold bright_yellow]   __  ___      __                                    __  [/]
[bold bright_yellow]  /  |/  /___  / /____  _________  ____ ___  ___  / /__[/]
[bold bright_yellow] / /|_/ / __ \/ __/ _ \/ ___/ __ \/ __ `__ \/ _ \/ //_/[/]
[bold bright_yellow]/ /  / / /_/ / /_/  __/ /  / /_/ / / / / / /  __/ ,<   [/]
[bold bright_yellow]/_/  /_/\____/\__/\___/_/   \____/_/ /_/ /_/\___/_/|_|  [/]
[dim]     find videos YouTube's algorithm hides[/]
"""


def show_banner():
    console.print(Panel(BANNER, box=box.HEAVY, border_style="bright_yellow", padding=(0, 2)))


# ─── Interactive Profile Setup ──────────────────────────────────────────────

def interactive_profile_setup() -> UserProfile:
    show_banner()
    console.print("[bold]Profile Setup[/]\n")
    p = UserProfile()
    topics_raw = Prompt.ask("[yellow]Topics[/] (comma-separated)", default=", ".join(p.topics))
    p.topics = [t.strip() for t in topics_raw.split(",") if t.strip()]
    channels_raw = Prompt.ask("[yellow]Preferred channels[/] (comma-separated)", default="")
    if channels_raw.strip():
        p.preferred_channels = [c.strip() for c in channels_raw.split(",") if c.strip()]
    p.min_views = IntPrompt.ask("[yellow]Min views[/]", default=p.min_views)
    p.max_views = IntPrompt.ask("[yellow]Max views[/]", default=p.max_views)
    p.min_duration_sec = IntPrompt.ask("[yellow]Min duration (sec)[/]", default=p.min_duration_sec)
    p.max_duration_sec = IntPrompt.ask("[yellow]Max duration (sec)[/]", default=p.max_duration_sec)
    p.max_results = IntPrompt.ask("[yellow]Results per topic[/]", default=p.max_results)
    p.published_within_days = IntPrompt.ask("[yellow]Published within (days)[/]", default=p.published_within_days)
    console.print("\n[bold]Engagement Weights[/] (higher = more important)")
    for key in p.weights:
        p.weights[key] = FloatPrompt.ask(f"[yellow]{key}[/]", default=p.weights[key])
    save_profile(p)
    return p


# ─── API Key Setup ─────────────────────────────────────────────────────────

def setup_api_key():
    show_banner()
    console.print("[bold]YouTube API Key Setup[/]\n")
    console.print("1. Go to [link=https://console.cloud.google.com/apis/credentials]Google Cloud Console[/]")
    console.print("2. Create a project, enable YouTube Data API v3, create an API key\n")
    key = Prompt.ask("[yellow]Paste your API key[/]", password=False)
    Path(".env").write_text(f"YOUTUBE_API_KEY={key}\n")
    console.print("[green]✓[/green] .env created!\n")
    if Confirm.ask("Configure your profile now?", default=True):
        interactive_profile_setup()


# ─── Result Browser ─────────────────────────────────────────────────────────

def browse_results(top: list[ScoredVideo], profile: UserProfile | None = None) -> str | None:
    """Browse results: open videos, export, filter, or search again."""
    if not top:
        return None

    console.print("\n[bold]Results[/]  [dim](number = open · 0 = menu · n = new search · e = export · f = filter)[/]")
    for i, sv in enumerate(top, 1):
        v = sv.video
        age = (datetime.now(timezone.utc) - v.published_at).days
        console.print(f"  [bold]{i:2d}.[/] {sv.score:.4f}  {v.title[:60]}  [dim]{v.channel_title[:20]}[/]  {fmt_views(v.view_count)}  {age:3d}d")

    while True:
        try:
            inp = Prompt.ask("[dim]Action[/]", default="0").strip().lower()
            if inp == "0":
                return None
            if inp == "e":
                _export_results(top)
                continue
            if inp == "n":
                return "new_search"
            if inp == "f" and profile is not None:
                _adjust_filters(profile)
                return "refilter"
            idx = int(inp) - 1
            if 0 <= idx < len(top):
                _open_video(top[idx])
            else:
                console.print("[yellow]Invalid — 0=menu  n=search  e=export  f=filter[/]")
        except (ValueError, EOFError):
            return None

    return None


def _open_video(sv: ScoredVideo):
    """Open video in browser and show detail panel."""
    v = sv.video
    url = f"https://youtu.be/{v.id}"
    console.print(Panel(
        f"[bold]{v.title}[/]\n"
        f"[dim]{v.channel_title}[/]  ·  {fmt_duration(v.duration_sec)}  ·  "
        f"{fmt_views(v.view_count)} views  ·  {sv.score:.4f} score\n"
        f"[link={url}]{url}[/]",
        title="🎬 Opening",
        border_style="green",
    ))
    try:
        webbrowser.open(url)
    except Exception:
        console.print(f"[yellow]Open manually:[/] {url}")


def _adjust_filters(profile: UserProfile):
    """Let user temporarily adjust filters and re-run the search."""
    console.print("\n[bold]Adjust Filters[/] (current values shown, Enter = keep)")
    profile.min_views = IntPrompt.ask("[yellow]Min views[/]", default=profile.min_views)
    profile.max_views = IntPrompt.ask("[yellow]Max views[/]", default=profile.max_views)
    profile.min_duration_sec = IntPrompt.ask("[yellow]Min duration (sec)[/]", default=profile.min_duration_sec)
    profile.max_duration_sec = IntPrompt.ask("[yellow]Max duration (sec)[/]", default=profile.max_duration_sec)
    profile.published_within_days = IntPrompt.ask("[yellow]Published within (days)[/]", default=profile.published_within_days)
    console.print("[green]Filters updated. Re-running...[/]\n")


def _export_results(scored: list[ScoredVideo]):
    """Export top results as JSON."""
    data = []
    for sv in scored:
        v = sv.video
        cs = sv.comments
        data.append({
            "title": v.title,
            "channel": v.channel_title,
            "url": f"https://youtu.be/{v.id}",
            "score": sv.score,
            "views": v.view_count,
            "likes": v.like_count,
            "comments": v.comment_count,
            "duration_sec": v.duration_sec,
            "published": v.published_at.isoformat(),
            "thread_depth": cs.avg_reply_depth if cs else None,
            "creator_reply_rate": cs.creator_reply_rate if cs else None,
        })

    path = f"yt_recommend_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    Path(path).write_text(json.dumps(data, indent=2))
    console.print(f"[green]✓[/green] Exported to {path}")


# ─── Search & Score Pipeline ───────────────────────────────────────────────

def run_pipeline(profile: UserProfile, topics: list[str] | None = None):
    """Search → score → rank → browse."""
    profile.topics = topics or profile.topics
    console.print(f"[dim]Topics:[/] {', '.join(profile.topics)}")
    console.print()

    try:
        client = YouTubeClient()
    except ValueError:
        console.print("[red]✗[/] YOUTUBE_API_KEY not set. Run [bold]uv run main.py --setup[/]")
        return

    all_videos: list[FetchedVideo] = []
    seen_ids: set[str] = set()
    total_from_api = 0
    filtered_reasons: dict[str, int] = {"views": 0, "duration": 0}
    since_dt = datetime.now(timezone.utc) - timedelta(days=profile.published_within_days)
    since = since_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as p:
        for topic in profile.topics:
            task = p.add_task(f"[cyan]searching[/] {topic[:50]}...", total=None)
            results = client.search(query=topic, max_results=profile.max_results, order="relevance", published_after=since)
            total_from_api += len(results)
            for v in results:
                if v.id in seen_ids:
                    continue
                if not (profile.min_views <= v.view_count <= profile.max_views):
                    filtered_reasons["views"] += 1
                    continue
                if not (profile.min_duration_sec <= v.duration_sec <= profile.max_duration_sec):
                    filtered_reasons["duration"] += 1
                    continue
                seen_ids.add(v.id)
                all_videos.append(v)
            p.remove_task(task)

    if not all_videos:
        console.print("[yellow]⚠ No videos found for:[/] " + ", ".join(profile.topics))
        console.print("  [dim]Possible reasons:[/]")
        if total_from_api == 0:
            console.print("  [dim]• Topic doesn't exist or is misspelled[/]")
            console.print(f"  [dim]• No recent videos in the time window ({profile.published_within_days}d)[/]")
        else:
            console.print(f"  [dim]• {total_from_api} videos found by API, but ALL were filtered out[/]")
            if filtered_reasons["views"] > 0:
                console.print(f"  [dim]• {filtered_reasons['views']} removed by min_views={profile.min_views:,}[/]")
            if filtered_reasons["duration"] > 0:
                console.print(f"  [dim]• {filtered_reasons['duration']} removed by duration filters[/]")
            adj = Confirm.ask("[yellow]Adjust filters and try again?[/]", default=True)
            if adj:
                _adjust_filters(profile)
                run_pipeline(profile, profile.topics)
        return

    if len(all_videos) < 5:
        console.print(f"[yellow]⚠ Only {len(all_videos)} videos matched[/] (API returned {total_from_api})")
        if filtered_reasons["views"] > 0:
            console.print(f"  [dim]  {filtered_reasons['views']} filtered by min_views={profile.min_views:,}[/]")

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as p:
        task = p.add_task("[magenta]analysing comments...[/]", total=None)
        comment_samples = client.enrich_comments(all_videos, sample_per_video=20)
        client.enrich_with_creator_replies(all_videos, comment_samples)
        p.remove_task(task)

    scored: list[ScoredVideo] = []
    for v in all_videos:
        cs = comment_samples.get(v.id)
        s = score_video(v, cs, profile)
        scored.append(ScoredVideo(v, cs, s))
    scored.sort(reverse=True)

    # ── Results table ──────────────────────────────────────────────────
    table = Table(box=box.ROUNDED, border_style="bright_blue", title="Top Videos", title_style="bold")
    table.add_column("#", style="dim", width=3)
    table.add_column("Score", width=7)
    table.add_column("Title", width=45)
    table.add_column("Channel", width=22)
    table.add_column("Views", width=9)
    table.add_column("Comments", width=9)
    table.add_column("Depth", width=6)
    table.add_column("Reply", width=5)

    for i, sv in enumerate(scored[:10], 1):
        v = sv.video
        cs = sv.comments
        title = v.title[:44] + ("…" if len(v.title) > 44 else "")
        depth = f"{cs.avg_reply_depth:.1f}" if cs else "—"
        reply = f"{cs.creator_reply_rate:.0%}" if cs else "—"
        table.add_row(
            str(i),
            Text(f"{sv.score:.4f}", style=score_style(sv.score)),
            title, v.channel_title[:21],
            fmt_views(v.view_count), fmt_views(v.comment_count), depth, reply,
        )

    console.print()
    console.print(table)
    console.print(f"\n[dim]{client.quota_report()}[/]")

    # Detail panels
    console.print("\n[bold]Top picks[/]")
    for i, sv in enumerate(scored[:5], 1):
        v = sv.video
        cs = sv.comments
        age = (datetime.now(timezone.utc) - v.published_at).days
        detail = (
            f"[dim]#{i} [/][bold]{v.title}[/]\n"
            f"  [dim]{v.channel_title}[/]  ·  {fmt_duration(v.duration_sec)}  ·  "
            f"{fmt_views(v.view_count)} views  ·  {age}d ago\n"
            f"  [link=https://youtu.be/{v.id}]https://youtu.be/{v.id}[/]"
        )
        if cs:
            detail += f"\n  [green]▼[/] {cs.thread_count} threads  ·  ↳ depth {cs.avg_reply_depth:.1f}  ·  ↩ creator {cs.creator_reply_rate:.0%}"
        console.print(Panel(detail, box=box.SIMPLE, border_style="dim"))

    # Browse results after search
    console.print()
    action = browse_results(scored[:15], profile)
    if action == "new_search":
        return
    if action == "refilter":
        console.print("[green]Re-running with adjusted filters...[/]\n")
        run_pipeline(profile, profile.topics)
        return


# ─── Interactive Menu ──────────────────────────────────────────────────────

def interactive_menu():
    """Show the interactive menu with arrow-key navigation.

    Uses questionary.select() for menu (arrow keys work).
    Uses Prompt.ask() from rich for text input (works everywhere).
    """
    profile = load_profile()

    while True:
        show_banner()
        console.print(Panel(
            "[dim]Topics:[/] " + ", ".join(profile.topics[:3]) +
            ("..." if len(profile.topics) > 3 else "") +
            "\n[dim]Keys:[/] ↑↓ navigate · enter select · esc/ctrl+c quit",
            box=box.SIMPLE, border_style="bright_blue",
        ))

        if not HAS_QUESTIONARY:
            console.print("[yellow]Install questionary for menu: uv pip install questionary[/]")
            console.print("Fallback: use [bold]--topic[/] for quick search.\n")
            topic = Prompt.ask("[yellow]Enter a topic to search[/]")
            if topic:
                save_topic_history(topic.strip())
                run_pipeline(profile, [topic.strip()])
            break

        action = select(
            "What would you like to do?",
            choices=[
                "🔍  Quick search",
                "🔥  Trending now",
                "📂  Browse history",
                "⚙️   Configure profile",
                "🔑  Set API key",
                "🚪  Exit",
            ],
            qmark="▶",
        ).ask()

        if action is None or action == "🚪  Exit":
            break

        if action == "🔑  Set API key":
            setup_api_key()
            profile = load_profile()
            continue

        if action == "⚙️   Configure profile":
            interactive_profile_setup()
            profile = load_profile()
            continue

        if action == "🔍  Quick search":
            topic = Prompt.ask("[yellow]Enter a topic to search[/]")
            if topic and topic.strip():
                save_topic_history(topic.strip())
                run_pipeline(profile, [topic.strip()])
            continue

        if action == "🔥  Trending now":
            topic = Prompt.ask("[yellow]Trending topic[/]", default="")
            run_pipeline(profile, [topic.strip()] if topic.strip() else profile.topics)
            continue

        if action == "📂  Browse history":
            _browse_history(profile)
            continue


def _browse_history(profile: UserProfile):
    """Show recent search history and pick one to search again."""
    history = load_topic_history()
    if not history:
        console.print("[yellow]No search history yet.[/]")
        return

    topics = history[:20]
    topics.append("🔙  Back to menu")

    picked = select("Pick a past search:", choices=topics, qmark="📂").ask()
    if picked and picked != "🔙  Back to menu":
        run_pipeline(profile, [picked])


# ─── CLI ───────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="yt-recommend — find videos YouTube's algorithm hides",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples:
  uv run main.py                          Interactive menu (arrow keys)
  uv run main.py --topic "minecraft"      Quick CLI search
  uv run main.py --setup                  Set API key + configure profile
  uv run main.py --configure              Edit your profile
        """,
    )
    parser.add_argument("--topic", "-t", action="append", help="Topic to search (repeatable)")
    parser.add_argument("--setup", action="store_true", help="Set up API key and profile")
    parser.add_argument("--configure", action="store_true", help="Edit your profile")
    parser.add_argument("--version", "-v", action="version", version="yt-recommend 0.3.0")

    args = parser.parse_args()
    load_dotenv()

    if args.setup:
        setup_api_key()
        return

    if args.configure:
        interactive_profile_setup()
        return

    if not os.environ.get("YOUTUBE_API_KEY"):
        show_banner()
        console.print("[yellow]⚠ No API key found.[/]")
        if Confirm.ask("Set one up now?", default=True):
            setup_api_key()
            return
        else:
            console.print("Run [bold]uv run main.py --setup[/] when ready.")
            return

    profile = load_profile()

    if args.topic:
        run_pipeline(profile, args.topic)
        return

    # Interactive menu with arrow keys (Quick search → text prompt)
    interactive_menu()


if __name__ == "__main__":
    main()
