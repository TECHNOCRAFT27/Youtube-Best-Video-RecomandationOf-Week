"""YouTube Data API v3 wrapper — search, stats, comment analysis."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError


@dataclass
class FetchedVideo:
    id: str
    title: str
    channel_id: str
    channel_title: str
    published_at: datetime
    duration_sec: int
    view_count: int
    like_count: int
    comment_count: int
    tags: list[str]
    description: str
    category_id: str


@dataclass
class CommentThreadSample:
    thread_count: int
    avg_reply_depth: float
    creator_reply_rate: float
    total_replies: int


QUOTA_COST = {"search": 100, "video": 1, "comment": 1, "channel": 1}


class YouTubeClient:
    """Thin wrapper around the YouTube Data API v3.

    Usage:
        client = YouTubeClient(api_key="...")
        videos = client.search("minecraft redstone", max_results=10)
        client.enrich_comments(videos)
    """

    def __init__(self, api_key: str | None = None):
        self.api_key = api_key or os.environ.get("YOUTUBE_API_KEY")
        if not self.api_key:
            raise ValueError(
                "YOUTUBE_API_KEY not set. Either pass api_key or set the env var."
            )
        self.service = build("youtube", "v3", developerKey=self.api_key)
        self._quota_used = 0

    # ── Public API ─────────────────────────────────────────────────────

    def search(
        self,
        query: str,
        max_results: int = 10,
        order: str = "relevance",
        published_after: str | None = None,
        video_duration: str | None = None,
    ) -> list[FetchedVideo]:
        """Search for videos matching *query*.

        Parameters
        ----------
        query : str
            Free-text search (same as YouTube search bar).
        max_results : int
            How many videos to return (1-50).
        order : str
            'relevance' | 'date' | 'viewCount' | 'rating'.
        published_after : str
            ISO 8601, e.g. '2025-01-01T00:00:00Z'.
        video_duration : str
            'any' | 'short' (<4m) | 'medium' (4-20m) | 'long' (>20m).
        """
        params: dict[str, Any] = {
            "part": "snippet",
            "q": query,
            "type": "video",
            "maxResults": min(max_results, 50),
            "order": order,
        }
        if published_after:
            params["publishedAfter"] = published_after
        if video_duration and video_duration != "any":
            params["videoDuration"] = video_duration

        raw = self._call("search", params, quota=100)
        items = raw.get("items", [])
        if not items:
            return []

        video_ids = []
        for i in items:
            id_field = i.get("id", {})
            if isinstance(id_field, dict):
                vid = id_field.get("videoId")
            else:
                vid = id_field if isinstance(id_field, str) else None
            if vid:
                video_ids.append(vid)
        return self.video_details(video_ids)

    def video_details(self, video_ids: list[str]) -> list[FetchedVideo]:
        """Fetch full metadata for one or more video IDs."""
        videos: list[FetchedVideo] = []
        # API allows up to 50 ids per call
        for chunk in _chunked(video_ids, 50):
            raw = self._call(
                "videos",
                {
                    "part": "snippet,contentDetails,statistics",
                    "id": ",".join(chunk),
                },
                quota=1,
            )
            for item in raw.get("items", []):
                v = self._parse_video(item)
                if v:
                    videos.append(v)
        return videos

    def enrich_comments(
        self, videos: list[FetchedVideo], sample_per_video: int = 20
    ) -> dict[str, CommentThreadSample]:
        """Fetch comment threads and compute depth metrics for each video.

        Returns a dict keyed by video ID.
        """
        result: dict[str, CommentThreadSample] = {}
        for v in videos:
            if v.comment_count == 0:
                result[v.id] = CommentThreadSample(0, 0.0, 0.0, 0)
                continue
            result[v.id] = self._analyse_comments(v.id, sample_per_video)
        return result

    def channel_subscriber_count(self, channel_id: str) -> int | None:
        """Return subscriber count for a channel (or None on failure)."""
        raw = self._call(
            "channels",
            {"part": "statistics", "id": channel_id},
            quota=1,
        )
        items = raw.get("items", [])
        if items:
            return int(items[0]["statistics"].get("subscriberCount", 0))
        return None

    # ── Internals ──────────────────────────────────────────────────────

    def _call(self, resource: str, params: dict, quota: int) -> dict:
        self._quota_used += quota
        try:
            req = getattr(self.service, resource)().list(**params)
            return req.execute()
        except HttpError as e:
            print(f"  [API error] {resource}: {e}")
            return {"items": []}

    def _parse_video(self, item: dict) -> FetchedVideo | None:
        snip = item.get("snippet", {})
        stats = item.get("statistics", {})
        dur = item.get("contentDetails", {}).get("duration", "PT0S")

        try:
            published = datetime.fromisoformat(
                snip["publishedAt"].replace("Z", "+00:00")
            )
        except Exception:
            published = datetime.now(timezone.utc)

        return FetchedVideo(
            id=item["id"],
            title=snip.get("title", ""),
            channel_id=snip.get("channelId", ""),
            channel_title=snip.get("channelTitle", ""),
            published_at=published,
            duration_sec=_parse_iso_duration(dur),
            view_count=int(stats.get("viewCount", 0)),
            like_count=int(stats.get("likeCount", 0)),
            comment_count=int(stats.get("commentCount", 0)),
            tags=snip.get("tags", []),
            description=snip.get("description", ""),
            category_id=snip.get("categoryId", ""),
        )

    def _analyse_comments(
        self, video_id: str, max_threads: int = 20
    ) -> CommentThreadSample:
        """Sample top-level comments and measure reply depth."""
        raw = self._call(
            "commentThreads",
            {
                "part": "snippet,replies",
                "videoId": video_id,
                "maxResults": min(max_threads, 100),
                "order": "relevance",
            },
            quota=1,
        )
        threads = raw.get("items", [])
        if not threads:
            return CommentThreadSample(0, 0.0, 0.0, 0)

        total_replies = 0
        depths: list[int] = []
        creator_id = None

        # Get channel id for this video (we need it to detect creator replies)
        # We stored it already — but here we don't have it; fetch inline
        # Actually, we can detect by matching comment author channel id
        # against the video's channel. We'll pass channel_id later.
        # For now count raw depths.

        for t in threads:
            snippet = t["snippet"]["topLevelComment"]["snippet"]
            replies = t.get("replies", {}).get("comments", [])
            depth = len(replies)
            depths.append(depth)
            total_replies += depth

        avg_depth = sum(depths) / len(depths) if depths else 0.0

        return CommentThreadSample(
            thread_count=len(threads),
            avg_reply_depth=round(avg_depth, 2),
            creator_reply_rate=0.0,  # filled by enrich_with_creator_replies
            total_replies=total_replies,
        )

    def enrich_with_creator_replies(
        self,
        videos: list[FetchedVideo],
        comment_samples: dict[str, CommentThreadSample],
    ) -> None:
        """Mutate *comment_samples* by detecting creator replies.

        For each video, fetches up to 50 top-level comments and
        checks whether the channel owner replied.
        """
        for v in videos:
            sample = comment_samples.get(v.id)
            if not sample or sample.thread_count == 0:
                continue

            raw = self._call(
                "commentThreads",
                {
                    "part": "snippet,replies",
                    "videoId": v.id,
                    "maxResults": 50,
                    "order": "relevance",
                },
                quota=1,
            )
            threads = raw.get("items", [])
            if not threads:
                continue

            creator_replies = 0
            total_top_level = 0

            for t in threads:
                total_top_level += 1
                replies = t.get("replies", {}).get("comments", [])
                for r in replies:
                    if r["snippet"]["authorChannelId"]["value"] == v.channel_id:
                        creator_replies += 1

            sample.creator_reply_rate = (
                creator_replies / total_top_level if total_top_level else 0.0
            )

    def quota_report(self) -> str:
        return f"Quota used this session: {self._quota_used} units"


# ── Helpers ────────────────────────────────────────────────────────────────


def _parse_iso_duration(dur: str) -> int:
    """Convert ISO 8601 duration (PT1H2M3S) → seconds."""
    import re

    m = re.match(r"PT?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", dur)
    if not m:
        return 0
    h, mn, s = (int(g) if g else 0 for g in m.groups())
    return h * 3600 + mn * 60 + s


def _chunked(lst: list, n: int):
    for i in range(0, len(lst), n):
        yield lst[i : i + n]
